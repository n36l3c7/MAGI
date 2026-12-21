"""Indicator lists: CSV or text, one indicator per line.

Accepted lines: a single indicator (defanged forms allowed) or delimited columns
(``type,value[,comment]``, ``value[,comment]``, or whatever a header row names). A file is
an indicator list only when a clear majority of its non-comment lines are indicators;
anything else (prose, ordinary CSV tables) is left to the normal text path.
"""

import csv
import re

from magi.melchior.formats import base
from magi.melchior.formats.base import FormatError, Row, StructuredImport

MIN_INDICATORS = 2
MIN_SHARE = 0.8
_COMMENT = re.compile(r"^\s*(#|//|;)")
_DELIMITERS = ("\t", ",", ";", "|")

_TYPE_WORDS = {
    "ip": "ip",
    "ipv4": "ip",
    "ipv6": "ip",
    "ip-src": "ip",
    "ip-dst": "ip",
    "ip_address": "ip",
    "domain": "domain",
    "hostname": "domain",
    "fqdn": "domain",
    "host": "domain",
    "url": "url",
    "uri": "url",
    "hash": "hash",
    "md5": "hash",
    "sha1": "hash",
    "sha256": "hash",
    "sha512": "hash",
    "email": "email",
    "email-src": "email",
    "email-dst": "email",
    "filename": "filename",
    "file": "filename",
    "cve": "cve",
    "vulnerability": "cve",
    "asn": "asn",
    "as": "asn",
    "mitre": "mitre",
    "technique": "mitre",
}
_HEADER_VALUE = {"value", "indicator", "ioc", "observable", "artifact"}
_HEADER_TYPE = {"type", "indicator_type", "kind", "category"}
_HEADER_NOTE = {"comment", "comments", "description", "note", "notes", "tags", "context", "source"}
_GUESS_ORDER = ("ip", "domain", "hash", "cve", "url", "email", "asn", "mitre", "filename")


def _resolve(value: str, hint: str | None) -> tuple[str, str] | None:
    """The ``(type, normalised value)`` of one candidate, or ``None``."""
    order = (hint, *_GUESS_ORDER) if hint else _GUESS_ORDER
    for etype in order:
        if etype is None:
            continue
        norm = base.normalized(etype, value)
        if norm is not None:
            return etype, norm
    return None


def _split(line: str) -> list[str]:
    for delim in _DELIMITERS:
        if delim in line:
            try:
                cells = next(csv.reader([line], delimiter=delim))
            except csv.Error:
                cells = line.split(delim)
            return [c.strip() for c in cells]
    return [line.strip()]


def _header(cells: list[str]) -> dict[str, int] | None:
    lowered = [c.strip().strip('"').lower() for c in cells]
    known = _HEADER_VALUE | _HEADER_TYPE | _HEADER_NOTE
    if len(lowered) < 2 or not all(c in known or not c for c in lowered):
        return None
    cols: dict[str, int] = {}
    for i, c in enumerate(lowered):
        if c in _HEADER_VALUE:
            cols.setdefault("value", i)
        elif c in _HEADER_TYPE:
            cols.setdefault("type", i)
        elif c in _HEADER_NOTE:
            cols.setdefault("note", i)
    return cols if "value" in cols else None


def _line(line: str, cols: dict[str, int] | None) -> Row | None:
    whole = _resolve(line.strip().strip('"'), None)
    if whole is not None:
        return Row(whole[0], whole[1])
    cells = _split(line)
    if cols is not None:
        i = cols["value"]
        value = cells[i] if i < len(cells) else ""
        hint = (
            _TYPE_WORDS.get(cells[cols["type"]].lower())
            if cols.get("type", 99) < len(cells)
            else None
        )
        note = cells[cols["note"]] if cols.get("note", 99) < len(cells) else ""
    elif len(cells) >= 2 and cells[0].lower() in _TYPE_WORDS:
        hint, value, note = _TYPE_WORDS[cells[0].lower()], cells[1], " ".join(cells[2:])
    elif len(cells) >= 2:
        hint, value, note = None, cells[0], " ".join(cells[1:])
    else:
        return None
    if not value or any(ch.isspace() for ch in value.strip()):
        return None
    found = _resolve(value, hint)
    if found is None:
        return None
    return Row(found[0], found[1], base.clean(note, 200))


def parse(text: str) -> StructuredImport | None:
    """The parsed list, ``None`` when the text is not an indicator list."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if len(lines) > base.MAX_LINES * 2:
        # Far more lines than any list: look at the head only to decide, then refuse.
        lines_head = lines[:2000]
        if _decide(lines_head)[0] is None:
            return None
        raise FormatError("structured_too_large", "The list has too many lines")
    result = _decide(lines)
    if result[0] is None:
        return None
    rows, comments, skipped = result[0], result[1], result[2]
    if len(rows) > base.MAX_LINES:
        raise FormatError("structured_too_large", "The list has too many lines")
    return _render(rows, comments, skipped)


def _decide(lines: list[str]) -> tuple[list[Row] | None, list[str], int]:
    rows: list[Row] = []
    comments: list[str] = []
    skipped = 0
    cols: dict[str, int] | None = None
    seen_first = False
    considered = 0
    for raw in lines:
        if not raw.strip():
            continue
        if _COMMENT.match(raw):
            if len(comments) < 20:
                comments.append(base.clean(raw.lstrip().lstrip("#/;").strip(), 300))
            continue
        if not seen_first:
            seen_first = True
            cols = _header(_split(raw))
            if cols is not None:
                continue
        considered += 1
        row = _line(raw, cols)
        if row is None:
            skipped += 1
        else:
            rows.append(row)
    if not rows or considered == 0:
        return None, comments, skipped
    needed = 1 if cols is not None else MIN_INDICATORS
    if len(rows) < needed or len(rows) / considered < MIN_SHARE:
        return None, comments, skipped
    return rows, [c for c in comments if c], skipped


def _render(rows: list[Row], comments: list[str], skipped: int) -> StructuredImport:
    found = base.unique_entities(rows)
    if len(found) > base.MAX_ENTITIES:
        raise FormatError("structured_too_large", "The list holds too many indicators")
    warnings: list[str] = []
    if skipped:
        warnings.append(f"{skipped} line(s) were not recognised as indicators and were left out")
    lines = ["# Indicator list", ""]
    for c in comments[:5]:
        lines += [base.escape(c), ""]
    lines += base.render_tables(rows)
    summary = ", ".join(
        f"{n} {base.TYPE_TITLES[t].lower()}"
        for t in base.TYPE_ORDER
        if (n := sum(1 for et, _ in found if et == t))
    )
    lines.append(f"{len(found)} indicators: {summary}.")
    return StructuredImport(
        format=base.FORMAT_IOC_LIST,
        title=None,
        markdown=base.finish_markdown(lines),
        entities=found,
        tlp=None,
        warnings=warnings,
    )
