"""Check of the arguments of a call against the JSON Schema of its tool.

The part of JSON Schema that tool definitions use: ``type`` (one or a list), ``enum``,
``const``, ``properties``, ``required``, ``additionalProperties``, ``items``, ``anyOf``,
``oneOf``, ``allOf`` and the limits of lengths, sizes and numbers. ``unsupported`` refuses the
rest when a tool is offered (``pattern`` too: a regular expression of somebody else's has no
bound on its time), so nothing in a schema looks checked and is not. ``format`` only describes.
"""

from collections.abc import Callable, Mapping
from typing import Any

from magi.orchestrator import prompt

MAX_DEPTH = 20
MAX_PROBLEMS = 5

_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "number": (int, float),
    "integer": (int,),
    "boolean": (bool,),
    "object": (dict,),
    "array": (list,),
    "null": (type(None),),
}


def _is(value: Any, name: str) -> bool:
    if isinstance(value, bool):
        return name == "boolean"
    if name == "integer" and isinstance(value, float):
        return value.is_integer()
    return isinstance(value, _TYPES.get(name, ()))


# --- the schema itself -----------------------------------------------------------------

_LISTS = ("anyOf", "oneOf", "allOf")
_SIZES = ("minLength", "maxLength", "minItems", "maxItems")
_CHECKED = frozenset(
    {
        *("type", "enum", "const", "properties", "required", "additionalProperties", "items"),
        *_LISTS,
        *_SIZES,
        *("minimum", "maximum"),
    }
)
_DESCRIBING = frozenset(
    {
        *("title", "description", "default", "examples", "format", "deprecated"),
        *("readOnly", "writeOnly", "$schema", "$comment"),
    }
)


def tidy(schema: Any, clean: Callable[[str], str]) -> Any:
    """``schema`` with its titles and descriptions cleaned."""
    if isinstance(schema, Mapping):
        return {
            k: clean(v) if k in ("title", "description") and isinstance(v, str) else tidy(v, clean)
            for k, v in schema.items()
        }
    if isinstance(schema, (list, tuple)):
        return [tidy(v, clean) for v in schema]
    return schema


def unsupported(schema: Any) -> str | None:
    """Why the arguments of a tool could not be checked against ``schema``; None: they can."""
    if not isinstance(schema, Mapping) or schema.get("type") != "object":
        return "it is not of an object"
    return _unsupported(schema, 0)


def _plain(value: Any) -> bool:
    """No character in it that a person would not see."""
    if isinstance(value, str):
        return not any(
            ch in prompt.INVISIBLE or ch < " " or "\ud800" <= ch <= "\udfff" for ch in value
        )
    if isinstance(value, Mapping):
        return all(_plain(k) and _plain(v) for k, v in value.items())
    return not isinstance(value, (list, tuple)) or all(map(_plain, value))


def _unsupported(schema: Any, depth: int) -> str | None:
    if not isinstance(schema, Mapping):
        return "a part of it is not an object"
    if depth > MAX_DEPTH:
        return "it is nested too deeply"
    for keyword in schema:
        if keyword not in _CHECKED and keyword not in _DESCRIBING:
            return f"keyword {str(keyword)[:40]!r}"
    kinds = schema.get("type", "object")
    names = [kinds] if isinstance(kinds, str) else kinds
    if not isinstance(names, list) or not names or any(n not in _TYPES for n in map(str, names)):
        return "an unknown type"
    if "enum" in schema and not (isinstance(schema["enum"], list) and schema["enum"]):
        return "an enum without values"
    if not _plain([schema.get("enum"), schema.get("const"), schema.get("default")]):
        return "a value with invisible characters"
    for keyword in (*_SIZES, "minimum", "maximum"):
        limit = schema.get(keyword, 0)
        if isinstance(limit, bool) or not isinstance(limit, (int, float)):
            return f"{keyword} is not a number"
    properties, required = schema.get("properties", {}), schema.get("required", [])
    if not isinstance(properties, Mapping) or not _plain(list(properties)):
        return "its properties"
    if not isinstance(required, list) or not all(isinstance(r, str) for r in required):
        return "its required properties"
    inner = list(properties.values())
    if "items" in schema:
        inner.append(schema["items"])
    if not isinstance(schema.get("additionalProperties", True), bool):
        inner.append(schema["additionalProperties"])
    for keyword in _LISTS:
        if keyword in schema:
            if not isinstance(schema[keyword], list) or not schema[keyword]:
                return f"{keyword} without forms"
            inner += schema[keyword]
    return next((w for part in inner if (w := _unsupported(part, depth + 1)) is not None), None)


# --- the arguments ---------------------------------------------------------------------


def problems(value: Any, schema: Mapping[str, Any]) -> list[str]:
    """What is wrong with ``value``, in words for the model; empty when it matches. Names of
    fields only, never a value."""
    found: list[str] = []
    _check(value, schema, "arguments", found, 0)
    return found[:MAX_PROBLEMS]


def _same(a: Any, b: Any) -> bool:
    return bool(a == b) and isinstance(a, bool) == isinstance(b, bool)


def _check(value: Any, schema: Any, path: str, found: list[str], depth: int) -> None:
    if not isinstance(schema, Mapping) or len(found) >= MAX_PROBLEMS:
        return
    if depth > MAX_DEPTH:
        found.append(f"{path}: nested too deeply")
        return
    kinds = schema.get("type")
    if kinds is not None:
        names = [kinds] if isinstance(kinds, str) else list(kinds)
        if not any(_is(value, n) for n in names):
            found.append(f"{path}: must be of type {' or '.join(names)}")
            return
    if "enum" in schema and not any(_same(value, e) for e in schema["enum"]):
        found.append(f"{path}: must be one of the listed values")
    if "const" in schema and not _same(value, schema["const"]):
        found.append(f"{path}: must be the fixed value")
    for option in schema.get("allOf", ()):
        _check(value, option, path, found, depth + 1)
    for keyword in ("anyOf", "oneOf"):
        if options := schema.get(keyword):
            matching = 0
            for option in options:
                inner: list[str] = []
                _check(value, option, path, inner, depth + 1)
                matching += not inner
            if matching == 0 or (keyword == "oneOf" and matching > 1):
                found.append(f"{path}: matches none of the accepted forms")
    if isinstance(value, str):
        _limits(len(value), schema, "minLength", "maxLength", f"{path}: length", found)
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        _limits(value, schema, "minimum", "maximum", path, found)
    elif isinstance(value, list):
        _limits(len(value), schema, "minItems", "maxItems", f"{path}: number of items", found)
        for index, item in enumerate(value):
            _check(item, schema.get("items"), f"{path}[{index}]", found, depth + 1)
    elif isinstance(value, dict):
        known = schema.get("properties") or {}
        for name in schema.get("required", ()):
            if name not in value:
                found.append(f"{path}.{name}: missing")
        extra = schema.get("additionalProperties", True)
        for name, item in value.items():
            if name in known:
                _check(item, known[name], f"{path}.{name}", found, depth + 1)
            elif extra is False:
                found.append(f"{path}: has a field that is not accepted")
            else:
                _check(item, extra, f"{path}: a field", found, depth + 1)


def _limits(
    size: float, schema: Mapping[str, Any], low: str, high: str, label: str, found: list[str]
) -> None:
    least, most = schema.get(low), schema.get(high)
    if isinstance(least, (int, float)) and size < least:
        found.append(f"{label} must be at least {least}")
    if isinstance(most, (int, float)) and size > most:
        found.append(f"{label} must be at most {most}")
