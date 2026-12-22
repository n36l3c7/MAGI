"""STIX 2.1 bundles.

Reads indicators (simple ``=`` patterns only), cyber observables, malware, tools, threat
actors, intrusion sets, campaigns, attack patterns, vulnerabilities, reports, identities,
relationships and TLP marking definitions. Anything not understood is rendered as text and
never turned into an entity. External references are shown as text, never fetched.
"""

import re
from typing import Any

from magi.melchior.formats import base
from magi.melchior.formats.base import FormatError, Row, StructuredImport

_NAMED = {
    "malware": "Malware",
    "tool": "Tools",
    "threat-actor": "Threat actors",
    "intrusion-set": "Intrusion sets",
    "campaign": "Campaigns",
    "identity": "Identities",
    "attack-pattern": "Attack patterns",
    "vulnerability": "Vulnerabilities",
    "course-of-action": "Courses of action",
}
_WELL_KNOWN_TLP = {
    "613f2e26-407d-48c7-9eca-b8e91df99dc9": "clear",
    "94868c89-83c2-464b-929b-a1a8aa3c8487": "clear",
    "34098fce-860f-48ae-8e50-ebd3cc5e41da": "green",
    "f88d31f6-486f-44da-b317-01333bde0b82": "amber",
    "826578e1-40ad-459f-bc73-ede076f81f37": "amber_strict",
    "5e57c739-391a-4eb3-b6be-7d15ca92d5ed": "red",
}
_TLP_NAMES = {
    "white": "clear",
    "clear": "clear",
    "green": "green",
    "amber": "amber",
    "amber+strict": "amber_strict",
    "amber_strict": "amber_strict",
    "red": "red",
}

_PATH = r"[a-z][a-z0-9-]*:[A-Za-z0-9_.\-\[\]*']+"
_COMPARISON = rf"(?:{_PATH})\s*=\s*'(?:[^'\\]|\\.)*'"
_BRACKET = rf"\[\s*{_COMPARISON}(?:\s+(?:AND|OR)\s+{_COMPARISON})*\s*\]"
_GRAMMAR = re.compile(rf"^\s*{_BRACKET}(?:\s+(?:AND|OR)\s+{_BRACKET})*\s*$")
_COMP = re.compile(rf"({_PATH})\s*=\s*'((?:[^'\\]|\\.)*)'")
_SOURCES_OK = {"mitre-attack", "mitre-mobile-attack", "mitre-pre-attack", "capec"}


def looks_like(data: Any) -> bool:
    return (
        isinstance(data, dict)
        and data.get("type") == "bundle"
        and isinstance(data.get("objects"), list)
    )


def _unescape(value: str) -> str:
    return re.sub(r"\\(.)", r"\1", value)


def _path_entity(path: str, value: str) -> tuple[str, str] | None:
    obj, _, prop = path.partition(":")
    value = _unescape(value)
    kind: str | None = None
    if obj in ("ipv4-addr", "ipv6-addr") and prop == "value":
        kind = "ip"
    elif obj == "domain-name" and prop == "value":
        kind = "domain"
    elif obj == "url" and prop == "value":
        kind = "url"
    elif obj == "email-addr" and prop == "value":
        kind = "email"
    elif obj == "file" and prop == "name":
        kind = "filename"
    elif obj == "file" and prop.startswith("hashes."):
        kind = "hash"
    elif obj == "autonomous-system" and prop == "number":
        kind, value = "asn", f"AS{value}"
    if kind is None:
        return None
    norm = base.normalized(kind, value)
    return (kind, norm) if norm is not None else None


def parse_pattern(pattern: Any) -> list[tuple[str, str]]:
    """Entities of a simple STIX pattern; ``[]`` for anything beyond the supported grammar."""
    if not isinstance(pattern, str) or len(pattern) > 4000 or not _GRAMMAR.match(pattern):
        return []
    out: list[tuple[str, str]] = []
    for m in _COMP.finditer(pattern):
        found = _path_entity(m.group(1), m.group(2))
        if found is not None:
            out.append(found)
    return out


def _sco(obj: dict[str, Any]) -> list[tuple[str, str]]:
    kind = obj.get("type")
    out: list[tuple[str, str]] = []
    if kind in ("ipv4-addr", "ipv6-addr"):
        norm = base.normalized("ip", obj.get("value"))
        if norm:
            out.append(("ip", norm))
    elif kind in ("domain-name", "url", "email-addr"):
        etype = {"domain-name": "domain", "url": "url", "email-addr": "email"}[kind]
        norm = base.normalized(etype, obj.get("value"))
        if norm:
            out.append((etype, norm))
    elif kind == "file":
        name = base.normalized("filename", obj.get("name"))
        if name:
            out.append(("filename", name))
        hashes = obj.get("hashes")
        if isinstance(hashes, dict):
            for value in list(hashes.values())[:8]:
                norm = base.normalized("hash", value)
                if norm:
                    out.append(("hash", norm))
    elif kind == "autonomous-system":
        number = obj.get("number")
        if isinstance(number, int) and not isinstance(number, bool):
            norm = base.normalized("asn", f"AS{number}")
            if norm:
                out.append(("asn", norm))
    return out


def _external_ids(obj: dict[str, Any]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    refs = obj.get("external_references")
    if not isinstance(refs, list):
        return out
    for ref in refs[:50]:
        if not isinstance(ref, dict):
            continue
        source = base.clean(ref.get("source_name"), 60).lower()
        ext = ref.get("external_id")
        if source in _SOURCES_OK and isinstance(ext, str):
            norm = base.normalized("mitre", ext)
            if norm:
                out.append(("mitre", norm))
        elif source == "cve" and isinstance(ext, str):
            norm = base.normalized("cve", ext)
            if norm:
                out.append(("cve", norm))
    return out


def _marking_table(objects: list[dict[str, Any]]) -> dict[str, str]:
    table = {f"marking-definition--{k}": v for k, v in _WELL_KNOWN_TLP.items()}
    for obj in objects:
        if obj.get("type") != "marking-definition" or not isinstance(obj.get("id"), str):
            continue
        level: str | None = None
        definition = obj.get("definition")
        if isinstance(definition, dict) and isinstance(definition.get("tlp"), str):
            level = _TLP_NAMES.get(definition["tlp"].strip().lower())
        if level is None and isinstance(obj.get("name"), str):
            level = _TLP_NAMES.get(obj["name"].strip().lower().removeprefix("tlp:"))
        if level is not None:
            table[obj["id"]] = level
    return table


def _marking_refs(obj: dict[str, Any]) -> list[str]:
    """The marking definitions an object says it is marked with."""
    refs = obj.get("object_marking_refs")
    granular = obj.get("granular_markings")
    found = [
        *(refs if isinstance(refs, list) else []),
        *(
            g.get("marking_ref")
            for g in (granular if isinstance(granular, list) else [])
            if isinstance(g, dict)
        ),
    ]
    return [r for r in found if isinstance(r, str)]


def without_unused_markings(data: Any) -> Any:
    """The bundle without the marking definitions no object is marked with: their names
    and texts say nothing about the file."""
    objects = [o for o in data["objects"] if isinstance(o, dict)]
    used = {ref for o in objects for ref in _marking_refs(o)}
    kept = [o for o in objects if o.get("type") != "marking-definition" or o.get("id") in used]
    return data | {"objects": kept}


def _label(obj: dict[str, Any]) -> str:
    name = base.clean(obj.get("name"), 120)
    if name:
        return name
    if obj.get("type") == "indicator":
        found = parse_pattern(obj.get("pattern"))
        if found:
            return found[0][1]
    if "value" in obj:
        return base.clean(obj.get("value"), 120)
    sco = _sco(obj)
    return sco[0][1] if sco else base.clean(obj.get("type"), 40)


def parse(data: Any) -> StructuredImport:
    """Render a decoded bundle (``looks_like`` must hold)."""
    base.check_depth_and_size(data)
    raw = data["objects"]
    if len(raw) > base.MAX_OBJECTS:
        raise FormatError("structured_too_large", "The bundle holds too many objects")
    objects = [o for o in raw if isinstance(o, dict) and isinstance(o.get("type"), str)]
    markings = _marking_table(objects)
    by_id = {o["id"]: o for o in objects if isinstance(o.get("id"), str)}

    rows: list[Row] = []
    tlp: str | None = None
    warnings: list[base.Notice] = []
    unsupported = 0
    named: dict[str, list[str]] = {}
    indicator_notes: list[str] = []
    reports: list[dict[str, Any]] = []
    relations: list[str] = []

    for obj in objects:
        kind = str(obj["type"])
        for ref in _marking_refs(obj):
            if ref in markings:
                tlp = base.stricter(tlp, markings[ref])
        if kind == "indicator":
            context = base.clean(obj.get("name"), 120)
            found = parse_pattern(obj.get("pattern"))
            if not found:
                unsupported += 1
                pattern = base.clean(obj.get("pattern"), 300)
                indicator_notes.append(
                    f"- {base.escape(context or 'Indicator')}: pattern {base.code(pattern)}"
                    " (not converted to indicators)"
                )
            rows += [Row(t, v, context) for t, v in found]
        elif kind in _NAMED:
            name = base.clean(obj.get("name"), base.MAX_NAME_CHARS)
            extra = _external_ids(obj)
            if kind == "vulnerability":
                norm = base.normalized("cve", obj.get("name"))
                if norm:
                    extra.append(("cve", norm))
            rows += [Row(t, v, name) for t, v in extra]
            if name:
                named.setdefault(kind, []).append(name)
        elif kind == "report":
            reports.append(obj)
        elif kind == "relationship":
            src, dst = by_id.get(str(obj.get("source_ref"))), by_id.get(str(obj.get("target_ref")))
            verb = base.clean(obj.get("relationship_type"), 60)
            if src is not None and dst is not None and verb and len(relations) < 5000:
                left, right = base.escape(_label(src)), base.escape(_label(dst))
                relations.append(f"- {left} → {base.escape(verb)} → {right}")
        else:
            rows += [Row(t, v, "observable") for t, v in _sco(obj)]

    found_entities = base.unique_entities(rows)
    if len(found_entities) > base.MAX_ENTITIES:
        raise FormatError("structured_too_large", "The bundle holds too many indicators")

    title: str | None = None
    lines: list[str] = []
    for rep in reports[:1]:
        title = base.clean(rep.get("name"), 200) or None
    lines.append(f"# {base.escape(title)}" if title else "# STIX bundle")
    lines.append("")
    if tlp:
        lines += [f"TLP: {tlp.replace('_', '+').upper()}", ""]
    for rep in reports[:20]:
        rname = base.clean(rep.get("name"), 200)
        published = base.clean(rep.get("published"), 40)
        if rname and rep is not reports[0]:
            lines.append(f"## Report: {base.escape(rname)}")
            lines.append("")
        elif published:
            lines += [f"Published: {base.escape(published)}", ""]
        for para in base.paragraphs(rep.get("description")):
            lines += [base.escape(para), ""]
    lines += base.render_tables(rows)
    for kind, title_text in _NAMED.items():
        names = list(dict.fromkeys(named.get(kind, [])))
        if names:
            lines += [f"## {title_text}", ""]
            lines += [f"- {base.escape(n)}" for n in names[:500]]
            lines.append("")
    if indicator_notes:
        lines += ["## Other patterns", "", *indicator_notes[:200], ""]
    if relations:
        lines += ["## Relations", "", *relations, ""]
    lines.append(
        f"{len(found_entities)} indicators from {len(objects)} STIX objects"
        + (f"; {unsupported} pattern(s) not converted." if unsupported else ".")
    )
    if unsupported:
        warnings.append(base.notice("patterns_not_converted", count=unsupported))
    return StructuredImport(
        format=base.FORMAT_STIX,
        title=title,
        markdown=base.finish_markdown(lines),
        entities=found_entities,
        tlp=tlp,
        warnings=warnings,
    )
