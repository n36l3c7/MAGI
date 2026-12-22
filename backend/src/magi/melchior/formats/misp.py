"""MISP event JSON (an ``Event`` object, a list of them, or a ``response`` of them)."""

import re
from typing import Any

from magi.melchior.formats import base
from magi.melchior.formats.base import FormatError, Row, StructuredImport

_THREAT_LEVELS = {"1": "high", "2": "medium", "3": "low", "4": "undefined"}
_TLP = {
    "tlp:white": "clear",
    "tlp:clear": "clear",
    "tlp:green": "green",
    "tlp:amber": "amber",
    "tlp:amber+strict": "amber_strict",
    "tlp:red": "red",
}
_SIMPLE = {
    "ip-src": "ip",
    "ip-dst": "ip",
    "domain": "domain",
    "hostname": "domain",
    "url": "url",
    "link": "url",
    "uri": "url",
    "md5": "hash",
    "sha1": "hash",
    "sha256": "hash",
    "sha512": "hash",
    "filename": "filename",
    "email": "email",
    "email-src": "email",
    "email-dst": "email",
    "vulnerability": "cve",
    "AS": "asn",
}
_COMPOSITE = {
    "filename|md5": ("filename", "hash"),
    "filename|sha1": ("filename", "hash"),
    "filename|sha256": ("filename", "hash"),
    "filename|sha512": ("filename", "hash"),
    "domain|ip": ("domain", "ip"),
    "ip-src|port": ("ip", None),
    "ip-dst|port": ("ip", None),
    "hostname|port": ("domain", None),
}
_MITRE_ID = re.compile(r"(?<![\w.])T\d{4}(?:\.\d{3})?(?!\w)")


def _events(data: Any) -> list[dict[str, Any]]:
    """The event objects of a decoded document, ``[]`` when it is not MISP JSON."""
    items: list[Any]
    if isinstance(data, dict) and isinstance(data.get("response"), list):
        items = data["response"]
    elif isinstance(data, list):
        items = data
    else:
        items = [data]
    events = [i["Event"] for i in items if isinstance(i, dict) and isinstance(i.get("Event"), dict)]
    return events if len(events) == len([i for i in items if i is not None]) else []


def looks_like(data: Any) -> bool:
    return bool(_events(data))


def _truthy(value: Any) -> bool:
    return value is True or value in (1, "1", "true", "True")


def _attribute(attr: Any, prefix: str) -> list[Row]:
    if not isinstance(attr, dict) or not isinstance(attr.get("type"), str):
        return []
    atype, value = attr["type"], attr.get("value")
    if not isinstance(value, str):
        return []
    comment = base.clean(attr.get("comment"), 200)
    ids = "to_ids: yes" if _truthy(attr.get("to_ids")) else "to_ids: no"
    context = "; ".join(p for p in (prefix, comment, ids) if p)
    if atype in _SIMPLE:
        etype = _SIMPLE[atype]
        norm = base.normalized(etype, f"AS{value}" if etype == "asn" and value.isdigit() else value)
        return [Row(etype, norm, context)] if norm else []
    if atype in _COMPOSITE:
        left, sep, right = value.partition("|")
        kinds = _COMPOSITE[atype]
        out: list[Row] = []
        for kind, part in zip(kinds, (left, right), strict=True):
            if kind is None or not sep:
                continue
            norm = base.normalized(kind, part)
            if norm:
                out.append(Row(kind, norm, context))
        return out
    return []


def _tag_names(event: dict[str, Any]) -> list[str]:
    tags = event.get("Tag")
    if not isinstance(tags, list):
        return []
    return [n for t in tags[:200] if isinstance(t, dict) and (n := base.clean(t.get("name"), 120))]


def _tag_tlp(node: Any) -> str | None:
    """The strictest TLP tag of an event, object or attribute."""
    tags = node.get("Tag") if isinstance(node, dict) else None
    found: str | None = None
    for tag in tags if isinstance(tags, list) else []:
        name = base.clean(tag.get("name"), 120).lower() if isinstance(tag, dict) else ""
        found = base.stricter(found, _TLP.get(name))
    return found


def parse(data: Any) -> StructuredImport:
    """Render decoded MISP JSON (``looks_like`` must hold)."""
    base.check_depth_and_size(data)
    events = _events(data)
    if len(events) > 200:
        raise FormatError("structured_too_large", "The file holds too many events")
    rows: list[Row] = []
    tlp: str | None = None
    attributes = 0
    summaries: list[str] = []
    details: list[str] = []
    other_tags: list[str] = []
    for event in events:
        info = base.clean(event.get("info"), 200)
        date = base.clean(event.get("date"), 20)
        level = _THREAT_LEVELS.get(str(event.get("threat_level_id")), "")
        bits = [b for b in (date, f"threat level {level}" if level else "") if b]
        summaries.append(
            f"- {base.escape(info or 'Event')}" + (f" ({', '.join(bits)})" if bits else "")
        )
        details.append(" · ".join(bits))
        tlp = base.stricter(tlp, _tag_tlp(event))
        for tag in _tag_names(event):
            lowered = tag.lower()
            if lowered in _TLP:
                continue
            if "mitre" in lowered:
                for m in _MITRE_ID.finditer(tag):
                    norm = base.normalized("mitre", m.group(0))
                    if norm:
                        rows.append(Row("mitre", norm, f"tag {tag}"[:120]))
            if tag not in other_tags and len(other_tags) < 50:
                other_tags.append(tag)
        attrs = event.get("Attribute")
        for attr in attrs[: base.MAX_OBJECTS] if isinstance(attrs, list) else []:
            attributes += 1
            tlp = base.stricter(tlp, _tag_tlp(attr))
            rows += _attribute(attr, "")
        objs = event.get("Object")
        for obj in objs[: base.MAX_OBJECTS] if isinstance(objs, list) else []:
            if not isinstance(obj, dict):
                continue
            tlp = base.stricter(tlp, _tag_tlp(obj))
            name = base.clean(obj.get("name"), 60)
            inner = obj.get("Attribute")
            for attr in inner[: base.MAX_OBJECTS] if isinstance(inner, list) else []:
                attributes += 1
                tlp = base.stricter(tlp, _tag_tlp(attr))
                rows += _attribute(attr, f"object {name}" if name else "")
        if attributes > base.MAX_OBJECTS:
            raise FormatError("structured_too_large", "The event holds too many attributes")

    found = base.unique_entities(rows)
    if len(found) > base.MAX_ENTITIES:
        raise FormatError("structured_too_large", "The file holds too many indicators")
    first = base.clean(events[0].get("info"), 200) if events else ""
    lines = [f"# {base.escape(first)}" if first else "# MISP event", ""]
    if tlp:
        lines += [f"TLP: {tlp.replace('_', '+').upper()}", ""]
    if len(events) == 1:
        if details[0]:
            lines += [base.escape(details[0]), ""]
    else:
        lines += ["## Events", "", *summaries, ""]
    if other_tags:
        lines += ["Tags: " + ", ".join(base.escape(t) for t in other_tags), ""]
    lines += base.render_tables(rows)
    lines.append(f"{len(found)} indicators from {attributes} attributes in {len(events)} event(s).")
    return StructuredImport(
        format=base.FORMAT_MISP,
        title=first or None,
        markdown=base.finish_markdown(lines),
        entities=found,
        tlp=tlp,
        warnings=[],
    )
