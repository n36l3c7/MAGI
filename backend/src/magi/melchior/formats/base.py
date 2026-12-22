"""Shared pieces of the structured-import parsers.

Everything read from an uploaded file is data from an untrusted source: strings are
length-capped and stripped of control characters, Markdown is escaped, nesting and object
counts are bounded, and nothing is ever fetched. Parsers are pure functions of their input.
"""

import re
import unicodedata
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
    "ocr_memory_limit": (
        "OCR ran out of its {limit_mb} MB of memory on {pages} page(s), which were not read"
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


def marked_tlp_in_json(data: Any) -> str | None:
    """``marked_tlp`` over every string of a decoded JSON document (escapes undone)."""
    strings: list[str] = []
    stack = [data]
    while stack:
        node = stack.pop()
        if isinstance(node, str):
            strings.append(node)
        elif isinstance(node, dict):
            stack.extend(node.keys())
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return marked_tlp("\0".join(strings))  # no marking spans two strings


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
