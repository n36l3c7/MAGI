"""The TLP marking of a whole text file, whatever its size.

The kind of file is told from its content. A STIX bundle or a MISP event that can be read in
full is judged from its fields, as an import is. Any other JSON (damaged, or over the limits of
those readers) is searched from one end to the other for the ways the two formats write a
level; an indicator file that ends half way is RED, since what is missing may say so. Anything
else is read as text. The file is read a piece at a time: only JSON within
``base.MAX_INPUT_BYTES`` is ever held in memory.
"""

import codecs
import json
import re
from collections.abc import Iterator
from pathlib import Path, PurePosixPath

from magi.melchior.formats import base, ioc_list, stix
from magi.melchior.formats.base import FormatError, stricter
from magi.melchior.formats.detect import parse_json

# Characters looked at together, and those of the piece before seen again: more than any
# form searched for takes.
_PIECE = 1024 * 1024
_OVERLAP = 1024
# What is enough to tell a list of indicators.
_SAMPLE_CHARS = 256 * 1024

_LEVEL = r"(white|clear|green|amber(?:[+_]strict)?|red)"
# Repetitions are bounded: the time is linear whatever the file holds.
_FIELDS = re.compile(
    # A whole string (a MISP tag, a STIX 2.1 name), or its first line.
    rf'"\s{{0,8}}tlp\s{{0,8}}:\s{{0,8}}{_LEVEL}\s{{0,8}}(?:"|\\[nr])'
    # "definition": {"tlp": "red"}
    rf'|"tlp"\s{{0,64}}:\s{{0,64}}"\s{{0,8}}(?:tlp\s{{0,8}}:\s{{0,8}})?{_LEVEL}\s{{0,8}}"',
    re.IGNORECASE,
)
_KNOWN_ID = re.compile(r"marking-definition--([0-9a-f-]{36})", re.IGNORECASE)
_STIX = re.compile(r'"type"\s{0,64}:\s{0,64}"bundle"|"object_marking_refs"')
# "Event" alone is also what exported Windows logs have.
_MISP_EVENT = re.compile(r'"Event"\s{0,64}:\s{0,64}\{')
_MISP_FIELD = re.compile(r'"(?:Attribute|Orgc|threat_level_id)"\s{0,64}:')
# A letter, digit or sign that JSON lets anybody write as a number.
_ESCAPED = re.compile(r"\\u00([2-7][0-9a-fA-F])")


def _pieces(path: Path) -> Iterator[str]:
    decoder = codecs.getincrementaldecoder("utf-8-sig")()
    with path.open("rb") as handle:
        while data := handle.read(_PIECE):
            yield decoder.decode(data).replace("\r\n", "\n").replace("\r", "\n")


def _overlapping(path: Path) -> Iterator[str]:
    before = ""
    for piece in _pieces(path):
        window = before + piece
        yield window
        before = window[-_OVERLAP:]


def _line_windows(path: Path) -> Iterator[tuple[str, bool, bool]]:
    """The file as runs of whole lines, and whether each is its start or its end. Of a line
    far longer than one that can hold a marking, only the end is kept."""
    text, head = "", True
    for piece in _pieces(path):
        text += piece
        if len(text) < 2 * _PIECE:
            continue
        cut = text.rfind("\n", 0, _PIECE) + 1
        if not cut:
            end = text.find("\n", _PIECE)
            text = text[(end if end >= 0 else len(text)) - _OVERLAP :]
            continue
        yield text[:cut], head, False
        head = False
        # The last lines again: a marking may go on to the next one.
        text = text[text.rfind("\n", 0, max(cut - _OVERLAP, 0)) + 1 or cut :]
    yield text, head, True


def _first_character(path: Path) -> str:
    for piece in _pieces(path):
        if found := piece.lstrip()[:1]:
            return found
    return ""


def _is_list(path: Path, filename: str) -> bool:
    if PurePosixPath(filename).suffix.lower() not in (".csv", ".txt"):
        return False
    sample = next(_pieces(path), "")
    if len(sample) > _SAMPLE_CHARS:
        sample = sample[: sample.rfind("\n", 0, _SAMPLE_CHARS) + 1]
    try:
        return ioc_list.parse(sample) is not None
    except FormatError:
        return True


def _in_text(path: Path, filename: str) -> str | None:
    found: str | None = None
    if _is_list(path, filename):
        # A list of indicators has no sentences: any marking counts.
        for window in _overlapping(path):
            found = stricter(found, base.marked_tlp(window))
        return found
    for text, head, tail in _line_windows(path):
        found = stricter(found, base.read_markings(text, head=head, tail=tail).level)
    return found


def _search_json(path: Path, *, whole: bool | None) -> str | None:
    """The strictest level written anywhere in JSON that was not read. ``whole``: whether
    it is known to be complete; None: judged by how it ends."""
    found: str | None = None
    is_stix = event = field = False
    last = ""
    for raw in _overlapping(path):
        last = raw.rstrip()[-1:] or last
        text = raw
        if "\\u00" in raw:
            text = _ESCAPED.sub(lambda m: chr(int(m.group(1), 16)), raw)
        for match in _FIELDS.finditer(text):
            name = (match.group(1) or match.group(2)).lower().replace("+", "_")
            found = stricter(found, "clear" if name == "white" else name)
        for known in _KNOWN_ID.finditer(text):
            found = stricter(found, stix.WELL_KNOWN_TLP.get(known.group(1).lower()))
        is_stix = is_stix or _STIX.search(text) is not None
        event = event or _MISP_EVENT.search(text) is not None
        field = field or _MISP_FIELD.search(text) is not None
    if whole is None:
        whole = last in ("}", "]")
    if not whole and (is_stix or (event and field)):
        return "red"
    return found


def _in_json(path: Path, filename: str) -> str | None:
    whole: bool | None = None
    if path.stat().st_size <= base.MAX_INPUT_BYTES:
        text = "".join(_pieces(path)).strip()
        try:
            data = json.loads(text)
            parsed = parse_json(data)
            if parsed is not None:
                if parsed.format == base.FORMAT_STIX:
                    data = stix.without_unused_markings(data)
                return stricter(parsed.tlp, base.read_markings_in_json(data).level)
            whole = True
        except (FormatError, RecursionError):  # over a limit
            whole = True
        except ValueError:
            # Several values one after the other (a log) are complete all the same.
            try:
                json.JSONDecoder().raw_decode(text)
                whole = True
            except RecursionError:
                whole = True
            except ValueError:
                whole = False
    return stricter(_search_json(path, whole=whole), _in_text(path, filename))


def marking_in_file(path: Path, filename: str) -> str | None:
    """The strictest TLP a UTF-8 text file is marked with, or None. A level only mentioned
    in a sentence is none. Synchronous, and it reads all of it: call from a worker thread."""
    if _first_character(path) in ("{", "["):
        return _in_json(path, filename)
    return _in_text(path, filename)
