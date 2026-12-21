"""How an answer rests on its sources, computed from the saved text.

``grounding_of(answer, valid_citations)`` looks at the answer as written, never at what
the model says about itself:

- ``none``: no valid citation (a label the parser matched against the context sent).
- ``partial``: valid citations, but at least one substantive paragraph has none.
- ``sourced``: valid citations and every substantive paragraph is covered.

Paragraphs. The answer is split into blocks at blank lines; a fenced code block and a
table are one paragraph each, a list gives one paragraph per item, a heading is one
paragraph. A paragraph is *substantive* when its text, with Markdown syntax and
citation labels stripped, is at least ``SUBSTANTIVE_CHARS`` characters long.

Coverage. A paragraph is covered when a valid citation appears inside it. A paragraph
ending with a colon introduces the blocks that follow it (a list, a code block, a
table) up to the next ordinary paragraph: a citation anywhere in that group covers the
whole group.

Not counted against the answer: a paragraph that lists sources (``Sources:`` and the
like), a courtesy line, and a statement that the information is missing or not in the
material (in Italian or English).
"""

import re
from dataclasses import dataclass, field
from typing import Literal

from magi.orchestrator import prompt

GroundingLabel = Literal["sourced", "partial", "none"]

SUBSTANTIVE_CHARS = 120

_FENCE = re.compile(r"^\s*(```|~~~)")
_LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d{1,3}[.)])\s+")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s")
_TABLE_ROW = re.compile(r"^\s*\|")

_LABELS = re.compile(r"\[\s*[sS]\d{1,4}(?:\s*[,;]\s*[sS]\d{1,4})*\s*\]")
_LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
_MARKUP = re.compile(r"[*_`~|>#]+")
_SPACE = re.compile(r"\s+")

_SOURCES_HEADING = re.compile(
    r"^\W*(sources?|fonti|references?|riferimenti|bibliograph(?:y|ia)|citations?|citazioni)"
    r"\b\W*",
    re.IGNORECASE,
)
_COURTESY = re.compile(
    r"\b(let me know|hope (this|it) helps|feel free|happy to help|any (other|further) "
    r"questions?|fammi sapere|spero (che )?(sia|ti sia|possa essere) (utile|d'aiuto)|"
    r"resto a disposizione|non esitare|sono a disposizione)\b",
    re.IGNORECASE,
)
_MISSING = re.compile(
    r"\b("
    # English
    r"(is|are|was|were) not (found|available|present|covered|mentioned|included|described)"
    r"|(does|do|did) not (mention|cover|contain|say|include|describe|address|specify)"
    r"|no (relevant )?(information|material|reference material|details?|sources?|documents?|data)"
    r"( (was|were|is|are))? (found|available|about|on|regarding|for)"
    r"|(could|can)( ?not|n't) (find|locate|determine)"
    r"|(i|we) (do not|don't) have (any )?(information|details|material)"
    r"|not in the (reference )?(material|knowledge base|sources?|documents?)"
    r"|outside (of )?the (reference )?(material|knowledge base)"
    # Italian
    r"|non (è|sono) (stat[oaie] )?(trovat[oaie]|presenti?|disponibil[ei]|menzionat[oaie]|"
    r"riportat[oaie]|descritt[oaie]|indicat[oaie])"
    r"|non (contiene|contengono|menziona|menzionano|riporta|riportano|descrive|descrivono|"
    r"indica|indicano|specifica|specificano|tratta|trattano|copre|coprono)"
    r"|nessun[ao]? (informazione|informazioni|documento|materiale|fonte|riferimento|dato)"
    r"|non (ho|abbiamo|ci sono|esistono) (informazioni|dati|dettagli|riferimenti|fonti)"
    r"|non (trovo|ho trovato|riesco a trovare)"
    r"|(fuori|al di fuori) (dal|del) materiale"
    r")\b",
    re.IGNORECASE,
)


@dataclass(slots=True)
class _Unit:
    text: str
    kind: str  # "text", "item", "code", "table", "heading"


@dataclass(slots=True)
class _Group:
    units: list[_Unit] = field(default_factory=list)


def _blocks(answer: str) -> list[tuple[str, list[str]]]:
    """(kind, lines) blocks: fenced code blocks, then text split at blank lines."""
    blocks: list[tuple[str, list[str]]] = []
    current: list[str] = []
    code: list[str] | None = None
    fence = ""

    def flush() -> None:
        if current:
            blocks.append(("text", list(current)))
            current.clear()

    for line in answer.replace("\r\n", "\n").split("\n"):
        if code is not None:
            code.append(line)
            if line.strip().startswith(fence):
                blocks.append(("code", code))
                code = None
            continue
        opened = _FENCE.match(line)
        if opened:
            flush()
            fence = opened.group(1)
            code = [line]
            continue
        if line.strip():
            current.append(line)
        else:
            flush()
    if code is not None:  # an unterminated fence runs to the end
        blocks.append(("code", code))
    flush()
    return blocks


def _units(kind: str, lines: list[str]) -> list[_Unit]:
    if kind == "code":
        return [_Unit("\n".join(lines), "code")]
    if all(_TABLE_ROW.match(line) for line in lines):
        return [_Unit("\n".join(lines), "table")]
    units: list[_Unit] = []
    pending: list[str] = []
    pending_kind = "text"

    def close() -> None:
        if pending:
            units.append(_Unit("\n".join(pending), pending_kind))
            pending.clear()

    for line in lines:
        if _HEADING.match(line):
            close()
            units.append(_Unit(line, "heading"))
            pending_kind = "text"
        elif _LIST_ITEM.match(line):
            close()
            pending.append(line)
            pending_kind = "item"
        else:
            pending.append(line)
    close()
    return units


def _groups(answer: str) -> list[_Group]:
    """Units grouped by introduction: a unit ending with a colon takes the following
    lists, code blocks and tables with it."""
    groups: list[_Group] = []
    open_intro: _Group | None = None
    for kind, lines in _blocks(answer):
        for unit in _units(kind, lines):
            if open_intro is not None and unit.kind in ("item", "code", "table"):
                open_intro.units.append(unit)
                continue
            group = _Group([unit])
            groups.append(group)
            introduces = unit.kind in ("text", "item") and unit.text.rstrip().endswith(":")
            open_intro = group if introduces else None
    return groups


def plain(text: str) -> str:
    """``text`` without citation labels and Markdown syntax, whitespace collapsed."""
    text = _LABELS.sub(" ", text)
    text = _LINK.sub(r"\1", text)
    text = "\n".join(_LIST_ITEM.sub("", line) for line in text.split("\n"))
    text = _MARKUP.sub(" ", text)
    return _SPACE.sub(" ", text).strip()


def _exempt(unit: _Unit) -> bool:
    """A paragraph that never counts against the answer."""
    if unit.kind in ("text", "item", "heading"):
        stripped = plain(unit.text)
        if _SOURCES_HEADING.match(stripped):
            return True
        if _COURTESY.search(stripped) and len(stripped) < 2 * SUBSTANTIVE_CHARS:
            return True
        if _MISSING.search(stripped):
            return True
    return False


def _substantive(unit: _Unit) -> bool:
    return len(plain(unit.text)) >= SUBSTANTIVE_CHARS


def grounding_of(answer: str, valid_citations: list[str]) -> GroundingLabel:
    """``sourced``, ``partial`` or ``none`` for ``answer``; ``valid_citations`` are the
    labels it cites that were in the context sent (``prompt.parse_citations``)."""
    if not valid_citations:
        return "none"
    for group in _groups(answer):
        covered = any(prompt.parse_citations(u.text, valid_citations) for u in group.units)
        if covered:
            continue
        if any(_substantive(u) and not _exempt(u) for u in group.units):
            return "partial"
    return "sourced"
