"""Format detection from the content: the extension only chooses which readers to try."""

import json
from pathlib import PurePosixPath
from typing import Any

from magi.melchior.formats import base, ioc_list, misp, stix
from magi.melchior.formats.base import FormatError, StructuredImport


def _load_json(text: str, *, strict: bool) -> Any | None:
    head = text.lstrip()[:1]
    if head not in ("{", "["):
        return None
    if len(text.encode("utf-8", "ignore")) > base.MAX_INPUT_BYTES:
        if strict:
            raise FormatError("structured_too_large", "The file is too large to read as indicators")
        return None
    try:
        return json.loads(text)
    except RecursionError:
        raise FormatError("structured_too_deep", "The file is nested too deeply") from None
    except ValueError:
        return None


def parse_json(data: Any) -> StructuredImport | None:
    """The parsed import when decoded JSON is STIX or MISP. Raises ``FormatError`` when it
    breaks a limit."""
    if stix.looks_like(data):
        return stix.parse(data)
    if misp.looks_like(data):
        return misp.parse(data)
    return None


def detect_and_parse(filename: str, text: str) -> StructuredImport | None:
    """The parsed import when ``text`` is STIX, MISP or an indicator list, else ``None``.

    JSON is tried for ``.json`` and ``.txt`` files, lists for ``.csv`` and ``.txt``; Markdown
    and PDF files never reach this function. Raises ``FormatError`` when a recognised file
    breaks a limit.
    """
    ext = PurePosixPath(filename).suffix.lower()
    if ext in (".json", ".txt"):
        data = _load_json(text, strict=ext == ".json")
        if data is not None:
            return parse_json(data)
    if ext in (".csv", ".txt"):
        return ioc_list.parse(text)
    return None
