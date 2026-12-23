"""Shared pieces of the structured-import parsers.

Everything read from an uploaded file is data from an untrusted source: strings are
length-capped and stripped of control characters, Markdown is escaped, nesting and object
counts are bounded, and nothing is ever fetched. Parsers are pure functions of their input.
"""

import re
import unicodedata
from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from magi.melchior import entities

FORMAT_STIX = "stix"
FORMAT_MISP = "misp"
FORMAT_IOC_LIST = "ioc_list"

# Limits (bytes of input, nesting depth, nodes, indicators, characters per field).
MAX_INPUT_BYTES = 8 * 1024 * 1024
MAX_DEPTH = 24
MAX_NODES = 200_000
MAX_OBJECTS = 20_000
MAX_ENTITIES = 50_000
MAX_LINES = 200_000
MAX_NAME_CHARS = 200
MAX_TEXT_CHARS = 2000
MAX_VALUE_CHARS = 2048
MAX_MARKDOWN_CHARS = 1_500_000

TLP_ORDER = ("clear", "green", "amber", "amber_strict", "red")
TYPE_ORDER = ("ip", "domain", "url", "hash", "email", "filename", "cve", "asn", "mitre")
TYPE_TITLES = {
    "ip": "IP addresses",
    "domain": "Domains",
    "url": "URLs",
    "hash": "File hashes",
    "email": "Email addresses",
    "filename": "File names",
    "cve": "Vulnerabilities (CVE)",
    "asn": "Autonomous systems",
    "mitre": "MITRE ATT&CK techniques",
}


class FormatError(Exception):
    """A structured file was recognised but cannot be accepted (limits, damage)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class Row:
    """One indicator occurrence: its normalised type and value plus a short context."""

    type: str
    value: str
    context: str = ""


@dataclass(frozen=True, slots=True)
class Notice:
    """Something worth knowing about an import: a stable code, its figures and the
    sentence for clients that show text."""

    code: str
    params: dict[str, str | int]
    message: str


# Every import warning: code -> English message (its placeholders are the params).
WARNINGS: dict[str, str] = {
    "lines_skipped": ("{count} line(s) were not recognised as indicators and were left out"),
    "patterns_not_converted": (
        "{count} indicator pattern(s) are too complex to convert and are shown as text"
    ),
    "tlp_raised": (
        "The file is marked TLP:{file}, stricter than the TLP:{requested} requested: "
        "the file's level was applied"
    ),
    "tlp_marking_ignored": (
        "The text is marked TLP:{file}: a marking in the text can raise the level but not "
        "lower it below the default"
    ),
    "tlp_mention_found": (
        "The text mentions TLP:{level} inside a sentence, which does not set the level: {passage}"
    ),
    "ocr_memory_limit": (
        "OCR ran out of its {limit_mb} MB of memory on {pages} page(s), which were not read"
    ),
    "image_no_text": (
        "No text was read from the image: {reason} The original is kept and the text is empty"
    ),
}


def notice(code: str, **params: str | int) -> Notice:
    return Notice(code, params, WARNINGS[code].format(**params))


@dataclass(frozen=True, slots=True)
class StructuredImport:
    format: str
    title: str | None
    markdown: str
    entities: list[tuple[str, str]]
    # From marking fields (STIX marking definitions, MISP tags), not from free text.
    tlp: str | None = None
    warnings: list[Notice] = field(default_factory=list)


def stricter(a: str | None, b: str | None) -> str | None:
    """The more restrictive of two TLP names (``None`` means no opinion)."""
    if a is None or a not in TLP_ORDER:
        return b if b in TLP_ORDER else None
    if b is None or b not in TLP_ORDER:
        return a
    return a if TLP_ORDER.index(a) >= TLP_ORDER.index(b) else b


# Between the parts of a marking: white space (any kind), Markdown emphasis, invisible
# characters. Bounded, so matching stays linear.
_GAP = "[\\s*_`~\\\\\\u00ad\\u200b-\\u200f\\u2060\\ufeff]"
_TLP_MARKING = re.compile(
    rf"(?<![^\W_])TLP{_GAP}{{0,20}}[:\uff1a]{_GAP}{{0,20}}"
    rf"(?:(AMBER(?:{_GAP}|[+-]){{0,20}}STRICT)|(AMBER|RED|GREEN|CLEAR|WHITE))(?![^\W_])",
    re.IGNORECASE,
)


def marked_tlp(text: str) -> str | None:
    """The strictest ``TLP:...`` marking written in a text, as a TLP name; None without."""
    found: str | None = None
    for match in _TLP_MARKING.finditer(text):
        name = "amber_strict" if match.group(1) else match.group(2).lower()
        found = stricter(found, "clear" if name == "white" else name)
    return found


# --- markings that set a level, and mere mentions --------------------------------------
#
# A marking in free text counts when it stands alone: its line holds nothing else (but
# decoration and words like "Classification"), or opens with it and says very little more,
# or it is set apart on one of the first or last lines or in the front matter, where
# headers and footers are. A marking inside a sentence is only reported.

EDGE_LINES = 5
PASSAGE_CHARS = 160
# A line longer than this is prose, whatever it holds.
_MARKING_LINE_CHARS = 200
_EDGE_WORDS = 6
_OPENING_WORDS = 3
_LABEL_WORDS = frozenset(
    "classification classificazione classified classificato confidential confidenziale "
    "distribution distribuzione level livello light marcatura marking protocol riservato "
    "sensitivity strictly tlp traffic".split()
)
_WORD = re.compile(r"[^\W_]+")
_DECORATION = " \t\r*_`~#>\"'\u00ad\u200b\u200c\u200d\u2060\ufeff"
_BEFORE = frozenset("|,;:.!?()[]{}<>/\\-=+\u00b7\u2022\u2013\u2014")
_AFTER = _BEFORE - frozenset(".!?")


@dataclass(frozen=True, slots=True)
class Markings:
    # The strictest marking that stands alone: it may raise a document's level.
    level: str | None = None
    # The strictest one written inside a sentence, and where: it changes nothing.
    mention: str | None = None
    passage: str = ""

    def merge(self, other: "Markings") -> "Markings":
        worst = stricter(self.mention, other.mention)
        return Markings(
            stricter(self.level, other.level),
            worst,
            self.passage if worst == self.mention else other.passage,
        )


def _name(match: re.Match[str]) -> str:
    name = "amber_strict" if match.group(1) else match.group(2).lower()
    return "clear" if name == "white" else name


def _stands_alone(line: str, start: int, end: int, *, edge: bool) -> bool:
    """Whether the marking at ``line[start:end]`` is a label and not part of a sentence."""
    if len(line) > _MARKING_LINE_CHARS:
        return False
    words = [w for w in _WORD.findall(_TLP_MARKING.sub(" ", line)) if w.lower() not in _LABEL_WORDS]
    if not words:
        return True
    before = line[:start].rstrip(_DECORATION)
    after = line[end:].lstrip(_DECORATION)
    if (
        not before.strip("([{|-")
        and len(words) <= _OPENING_WORDS
        and not line.rstrip(_DECORATION).endswith((".", "!", "?"))
    ):
        return True
    set_apart = not before or before[-1] in _BEFORE or not after or after[0] in _AFTER
    return edge and set_apart and len(words) <= _EDGE_WORDS


def _edges(lines: Sequence[str], *, head: bool, tail: bool) -> set[int]:
    """The lines where headers, footers and front matter are."""
    filled = [i for i, line in enumerate(lines) if line.strip()]
    edges = {*(filled[:EDGE_LINES] if head else ()), *(filled[-EDGE_LINES:] if tail else ())}
    if head and filled and lines[filled[0]].strip() == "---":
        closing = next((i for i in filled[1:] if lines[i].strip() == "---"), None)
        if closing is not None:
            edges |= {i for i in filled if i <= closing}
    return edges


def read_markings(text: str, *, head: bool = True, tail: bool = True) -> Markings:
    """The ``TLP:...`` markings of a text, told apart from mentions in its sentences. Of a
    part of a longer text, ``head`` and ``tail`` say whether it is its start or its end."""
    matches = list(_TLP_MARKING.finditer(text))
    if not matches:
        return Markings()
    lines = text.split("\n")
    starts = [0]
    for line in lines[:-1]:
        starts.append(starts[-1] + len(line) + 1)
    edges = _edges(lines, head=head, tail=tail)
    found = Markings()
    for match in matches:
        first = bisect_right(starts, match.start()) - 1
        last = bisect_right(starts, match.end() - 1) - 1
        begin, stop = starts[first], starts[last] + len(lines[last])
        level = _name(match)
        alone = stop - begin <= _MARKING_LINE_CHARS and _stands_alone(
            text[begin:stop],
            match.start() - begin,
            match.end() - begin,
            edge=first in edges or last in edges,
        )
        if alone:
            found = found.merge(Markings(level=level))
        elif found.mention is None or stricter(found.mention, level) != found.mention:
            left = max(begin, match.start() - PASSAGE_CHARS // 3)
            passage = clean(text[left : min(stop, left + PASSAGE_CHARS)], PASSAGE_CHARS)
            found = found.merge(Markings(mention=level, passage=passage))
    return found


def read_markings_in_json(data: Any) -> Markings:
    """``read_markings`` over every string of a decoded JSON document, each on its own."""
    found = Markings()
    stack = [data]
    while stack:
        node = stack.pop()
        if isinstance(node, str):
            found = found.merge(read_markings(node))
        elif isinstance(node, dict):
            stack.extend(reversed([x for item in node.items() for x in item]))
        elif isinstance(node, list):
            stack.extend(reversed(node))
    return found


def tlp_label(name: str) -> str:
    return name.replace("_", "+").upper()


def is_stricter(candidate: str, than: str) -> bool:
    return TLP_ORDER.index(candidate) > TLP_ORDER.index(than)


# --- text hygiene --------------------------------------------------------------------

_DROP = {"Cc", "Cf", "Cs", "Co", "Cn"}


def clean(value: Any, limit: int = MAX_NAME_CHARS) -> str:
    """A single-line string: no control or format characters, whitespace collapsed,
    capped at ``limit`` characters. Non-strings become ``""`` (numbers are formatted)."""
    if isinstance(value, bool) or value is None:
        return ""
    if isinstance(value, int | float):
        value = str(value)
    if not isinstance(value, str):
        return ""
    chars = [" " if ch in "\t\n\r\x0b\x0c" else ch for ch in value[: limit * 2]]
    text = "".join(ch for ch in chars if unicodedata.category(ch) not in _DROP)
    return " ".join(text.split())[:limit]


def paragraphs(value: Any, limit: int = MAX_TEXT_CHARS) -> list[str]:
    """Free text as paragraphs: blank lines separate them, other whitespace collapses."""
    if not isinstance(value, str):
        return []
    parts = re.split(r"\n\s*\n", value[: limit * 2].replace("\r\n", "\n").replace("\r", "\n"))
    out: list[str] = []
    budget = limit
    for part in parts:
        text = clean(part, budget)
        if text:
            out.append(text)
            budget -= len(text)
        if budget <= 0:
            break
    return out


_MD_SPECIAL = re.compile(r"([\\`*_\[\]<>#|!~])")
_LIST_START = re.compile(r"^(\d+[.)]|[-+])(?=\s)")


def escape(text: str) -> str:
    """Escape Markdown and HTML specials so the text renders as plain prose."""
    out = _MD_SPECIAL.sub(r"\\\1", text)
    return _LIST_START.sub(lambda m: m.group(0)[:-1] + "\\" + m.group(0)[-1], out)


def code(value: str) -> str:
    """A value as inline code, with the characters that would break a table cell or the
    code span replaced."""
    return "`" + value.replace("`", "'").replace("|", "\\|") + "`"


def cell(text: str) -> str:
    return escape(text) if text else ""


# --- indicators ---------------------------------------------------------------------


def normalized(entity_type: str, raw: Any) -> str | None:
    if not isinstance(raw, str) or len(raw) > MAX_VALUE_CHARS:
        return None
    candidate = "".join(ch for ch in raw if unicodedata.category(ch) not in _DROP)
    return entities.normalize(entity_type, candidate)


def unique_entities(rows: Sequence[Row]) -> list[tuple[str, str]]:
    return list(dict.fromkeys((r.type, r.value) for r in rows))


def check_depth_and_size(root: Any) -> None:
    """Iterative walk: nesting depth and node count are bounded."""
    stack: list[tuple[Any, int]] = [(root, 1)]
    nodes = 0
    while stack:
        node, depth = stack.pop()
        nodes += 1
        if nodes > MAX_NODES:
            raise FormatError("structured_too_large", "The file holds too many elements")
        if depth > MAX_DEPTH:
            raise FormatError("structured_too_deep", "The file is nested too deeply")
        if isinstance(node, dict):
            stack.extend((v, depth + 1) for v in node.values())
        elif isinstance(node, list):
            stack.extend((v, depth + 1) for v in node)


def render_tables(rows: Sequence[Row]) -> list[str]:
    """One Markdown table per indicator type, rows de-duplicated, values as code."""
    lines: list[str] = []
    for etype in TYPE_ORDER:
        seen: dict[tuple[str, str], None] = {}
        for r in rows:
            if r.type == etype:
                seen.setdefault((r.value, r.context), None)
        if not seen:
            continue
        lines += [f"## {TYPE_TITLES[etype]}", "", "| Value | Context |", "| --- | --- |"]
        lines += [f"| {code(v)} | {cell(c)} |" for v, c in seen]
        lines.append("")
    return lines


def finish_markdown(lines: Sequence[str]) -> str:
    text = "\n".join(lines).rstrip() + "\n"
    if len(text) > MAX_MARKDOWN_CHARS:
        raise FormatError("structured_too_large", "The rendered text is too large")
    return text
