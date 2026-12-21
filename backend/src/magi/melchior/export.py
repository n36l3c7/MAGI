"""Markdown export of a document: YAML front matter plus the text of one version.

Everything that comes from a document (title, tags, collection name) is data written
by someone else: it is quoted in the front matter and escaped in prose, so it can
neither close the front matter nor open a heading or a link. The helpers here are
shared with the session export.
"""

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from magi.melchior.models import Tlp

# From the least to the most restrictive.
TLP_ORDER: tuple[str, ...] = (
    Tlp.CLEAR.value,
    Tlp.GREEN.value,
    Tlp.AMBER.value,
    Tlp.AMBER_STRICT.value,
    Tlp.RED.value,
)
_TLP_LABELS = {
    Tlp.CLEAR.value: "TLP:CLEAR",
    Tlp.GREEN.value: "TLP:GREEN",
    Tlp.AMBER.value: "TLP:AMBER",
    Tlp.AMBER_STRICT.value: "TLP:AMBER+STRICT",
    Tlp.RED.value: "TLP:RED",
}

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]+")
_MARKDOWN_SPECIAL = re.compile(r"([\\`*_\[\]<>#|~&!()])")


def tlp_label(tlp: str) -> str:
    return _TLP_LABELS.get(tlp, "TLP:" + str(tlp).upper())


def strictest_tlp(values: Sequence[str]) -> str | None:
    """The most restrictive of the given TLP values (unknown ones rank highest)."""
    if not values:
        return None
    return max(values, key=lambda v: TLP_ORDER.index(v) if v in TLP_ORDER else len(TLP_ORDER))


def inline(value: str) -> str:
    """One line of prose from untrusted text: control characters and line breaks become
    spaces, Markdown control characters are backslash-escaped."""
    flat = _CONTROL.sub(" ", value).strip()
    return _MARKDOWN_SPECIAL.sub(r"\\\1", flat)


def iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def yaml_quote(value: str) -> str:
    """A YAML double-quoted scalar (JSON strings are valid YAML) that cannot span lines,
    including the Unicode line separators."""
    quoted = json.dumps(value, ensure_ascii=False)
    for char in ("\x7f", "\x85", "\u2028", "\u2029"):
        quoted = quoted.replace(char, f"\\u{ord(char):04x}")
    return quoted


@dataclass(frozen=True, slots=True)
class DocumentExport:
    title: str
    collection: str
    kind: str
    doc_type: str
    tags: Sequence[str]
    tlp: str
    visibility: str
    version: int
    updated_at: datetime
    text_source: str
    content: str


def render_document(doc: DocumentExport) -> str:
    source = "native" if doc.kind == "native" else "imported"
    tags = ", ".join(yaml_quote(t) for t in doc.tags)
    lines = [
        "---",
        f"title: {yaml_quote(doc.title)}",
        f"collection: {yaml_quote(doc.collection)}",
        f"type: {yaml_quote(doc.doc_type)}",
        f"tags: [{tags}]",
        f"tlp: {yaml_quote(tlp_label(doc.tlp))}",
        f"visibility: {yaml_quote(doc.visibility)}",
        f"version: {doc.version}",
        f"updated_at: {yaml_quote(iso(doc.updated_at))}",
        f"source: {source}",
        f"text_source: {yaml_quote(doc.text_source)}",
        "---",
        "",
        doc.content,
    ]
    text = "\n".join(lines)
    return text if text.endswith("\n") else text + "\n"
