"""The operations of Nik as MAGI may offer them, from the OpenAPI document of the instance.

Everything is decided here by rules of MAGI on method and path. What the document says about an
operation (``x-nik-tool``) can only make it stricter, and an operation whose arguments cannot be
checked in full is listed as unavailable, with the reason: never offered with a looser schema.

Arguments of a tool: one property for each parameter of the path and of the query, ``body`` for
the JSON body, ``if_match`` for an entity tag. Nothing else of a request can be set.
"""

import hashlib
import json
import re
from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Final

from magi.orchestrator.calls import clean_text
from magi.orchestrator.models import ToolKind
from magi.orchestrator.tools import MAX_DESCRIPTION_CHARS, MAX_SCHEMA_BYTES, SEPARATOR, schema

SOURCE: Final = "nik"
PREFIX: Final = SOURCE + SEPARATOR
MAX_DOCUMENT_BYTES: Final = 10 * 1024 * 1024
MAX_OPERATIONS: Final = 1500
MAX_NAME_CHARS = 64
# Schemas met while one operation is resolved: a document can be small and unfold into a lot.
MAX_NODES = 5_000

METHODS = ("get", "head", "post", "put", "patch", "delete")
_SAFE_METHODS = ("get", "head")
_PARAMETER = re.compile(r"\{([^{}/]+)\}")
# Whole segments: a literal, or one parameter.
_TEMPLATE = re.compile(r"/api(?:/(?:[A-Za-z0-9._~\-]+|\{[A-Za-z0-9_\-]+\}))+")
_ODD = re.compile(r"[^A-Za-z0-9_-]+")

# Never tools, whatever an administrator enables: one of these is a segment of the path.
EXCLUDED = re.compile(
    r"(?:auth|login|logout|sign-?in|sso|saml|oidc|oauth2?|mfa|totp|passwords?"
    r"|(?:api[-_]?)?keys?|tokens?|users?|roles?|permissions?|admins?"
    r"|backups?|recovery|settings|configs?|configuration|secrets?|credentials?"
    r"|webhooks?|hooks?|metrics)"
)
# An address that is a secret itself.
_BY_SECRET = re.compile(r"\{[a-z_\-]*(?:token|secret|password)s?\}")
# POST operations that only read, by the last segment of the path. Short on purpose.
READ_ONLY_POSTS = frozenset({"query", "search", "parse", "validate", "plan"})
# What cannot be undone, or stands for many changes, or approves something in Nik itself.
DESTRUCTIVE = re.compile(
    r"(?:archive|purge|delete|remove|erase|wipe|destroy|clear|merge|bulk|approvals?|approve)"
)

# Declared to the model when their operation is enabled; the others are found by searching.
PINNED = frozenset(
    {
        "/api/incidents/by-number/{}",
        "/api/incidents/{}",
        "/api/incidents/{}/context",
        "/api/incidents/{}/iocs",
        "/api/search",
        "/api/model-view",
        "/api/model-view/search",
        "/api/model-view/{}",
        "/api/model-view/{}/{}",
    }
)


class Unrepresentable(Exception):
    """Why the arguments of an operation cannot be offered. The message is for administrators."""


@dataclass(frozen=True, slots=True)
class Operation:
    name: str
    method: str
    template: str
    title: str
    description: str
    tags: tuple[str, ...]
    kind: ToolKind
    destructive: bool
    # None: it is unavailable.
    parameters: Mapping[str, Any] | None
    unavailable: str | None = None
    # Names of the arguments that go in the path and in the query.
    in_path: tuple[str, ...] = ()
    in_query: tuple[str, ...] = ()

    @property
    def pinned(self) -> bool:
        return self.method == "GET" and shape(self.template) in PINNED


@dataclass(frozen=True, slots=True)
class Catalogue:
    version: str
    operations: tuple[Operation, ...]
    # Every (method, path) of the document, what is excluded included.
    routes: tuple[tuple[str, str], ...]
    excluded: int = 0
    by_name: Mapping[str, Operation] = field(default_factory=dict)

    def offers(self, method: str, template: str) -> bool:
        return any(m == method and shape(t) == template for m, t in self.routes)

    def another_route(self, operation: Operation, path: str) -> bool:
        """Whether ``path``, built for ``operation``, is also the address of another one: a value
        put where a parameter goes (``by-number``) would call something that was not enabled."""
        parts = path.lower().split("/")
        own = operation.template.lower().split("/")
        for method, template in self.routes:
            if method != operation.method or template == operation.template:
                continue
            other = template.lower().split("/")
            if len(other) == len(parts) and all(
                o.startswith("{") or o == p for o, p in zip(other, parts, strict=True)
            ):
                # More literal than ours somewhere: a server may prefer it.
                if any(
                    not o.startswith("{") and w.startswith("{")
                    for o, w in zip(other, own, strict=True)
                ):
                    return True
        return False


def shape(template: str) -> str:
    """A path without the names of its parameters."""
    return _PARAMETER.sub("{}", template)


def _segments(template: str) -> list[str]:
    return [s.lower() for s in template.split("/")[2:]]


def is_excluded(template: str, tags: tuple[str, ...], hint: Mapping[str, Any]) -> bool:
    segments = _segments(template)
    if any(EXCLUDED.fullmatch(s) or _BY_SECRET.fullmatch(s) for s in segments):
        return True
    if any(EXCLUDED.fullmatch(t.strip().lower().replace(" ", "-")) for t in tags):
        return True
    return hint.get("exclude") not in (None, False)


def kind_of(method: str, template: str, hint: Mapping[str, Any]) -> tuple[ToolKind, bool]:
    """(kind, destructive) by method and path; a hint only adds."""
    words = {w for s in _segments(template) if not s.startswith("{") for w in re.split(r"[-_]", s)}
    destructive = method == "delete" or (
        method not in _SAFE_METHODS and any(DESTRUCTIVE.fullmatch(w) for w in words)
    )
    reads = method in _SAFE_METHODS or (
        method == "post" and _segments(template)[-1] in READ_ONLY_POSTS and not destructive
    )
    if hint.get("destructive") not in (None, False):
        destructive = True
    if hint.get("changes_outside") not in (None, False) or hint.get("kind") not in (None, "read"):
        reads = False
    return (ToolKind.READ if reads and not destructive else ToolKind.WRITE), destructive


# --- schemas ---------------------------------------------------------------------------

_KEPT = frozenset(
    {
        *("type", "enum", "const", "required", "minLength", "maxLength", "minItems", "maxItems"),
        *("minimum", "maximum", "description", "default", "format", "deprecated"),
    }
)
# They describe and restrict nothing that is not said by the other keywords.
_DROPPED = frozenset(
    {
        *(
            "title",
            "example",
            "examples",
            "xml",
            "externalDocs",
            "discriminator",
            "readOnly",
            "writeOnly",
        ),
        *("$schema", "$comment", "$id", "$anchor", "$defs", "definitions"),
        *("contentMediaType", "contentEncoding"),
    }
)


class _Resolver:
    """Rewrites a schema of the document with the keywords MAGI checks, and none other."""

    def __init__(self, document: Mapping[str, Any]) -> None:
        self.document = document
        self.nodes = 0

    def pointer(self, reference: object) -> Any:
        if not isinstance(reference, str) or not reference.startswith("#/"):
            raise Unrepresentable("a reference to another document")
        found: Any = self.document
        for part in reference[2:].split("/"):
            key = part.replace("~1", "/").replace("~0", "~")
            if not isinstance(found, Mapping) or key not in found:
                raise Unrepresentable("a reference to nothing")
            found = found[key]
        return found

    def follow(self, value: Any) -> Any:
        """A parameter or a body, through its references."""
        for _ in range(10):
            if not isinstance(value, Mapping):
                raise Unrepresentable("a part that is not an object")
            if "$ref" not in value:
                return value
            value = self.pointer(value["$ref"])
        raise Unrepresentable("a reference to itself")

    def schema(self, value: Any, trail: tuple[str, ...] = ()) -> dict[str, Any]:
        self.nodes += 1
        if self.nodes > MAX_NODES:
            raise Unrepresentable("a schema that is too large")
        if value is True:
            return {}
        if not isinstance(value, Mapping):
            raise Unrepresentable("a part of a schema that is not an object")
        if "$ref" in value:
            reference = str(value["$ref"])
            if reference in trail:
                raise Unrepresentable("a schema that contains itself")
            target = self.schema(self.pointer(reference), (*trail, reference))
            beside = {k: v for k, v in value.items() if k != "$ref"}
            if not beside:
                return target
            own = self.schema(beside, trail)
            if set(own) <= {"description", "default", "deprecated"}:
                return {**target, **own}
            return {"allOf": [target, own]}
        found: dict[str, Any] = {}
        for keyword, inner in value.items():
            if keyword in _KEPT:
                found[keyword] = inner
            elif keyword == "properties" and isinstance(inner, Mapping):
                found[keyword] = {str(k): self.schema(v, trail) for k, v in inner.items()}
            elif keyword == "items":
                found[keyword] = self.schema(inner, trail)
            elif keyword == "additionalProperties":
                found[keyword] = inner if isinstance(inner, bool) else self.schema(inner, trail)
            elif keyword in ("anyOf", "oneOf", "allOf") and isinstance(inner, list):
                found[keyword] = [self.schema(v, trail) for v in inner]
            elif keyword in ("exclusiveMinimum", "exclusiveMaximum", "nullable"):
                continue  # below
            elif keyword not in _DROPPED and not str(keyword).startswith("x-"):
                raise Unrepresentable(f"the keyword {str(keyword)[:40]}")
        self._exclusive(value, found)
        if value.get("nullable") is True:
            return self._nullable(found)
        return found

    @staticmethod
    def _exclusive(value: Mapping[str, Any], found: dict[str, Any]) -> None:
        """Exclusive limits, exactly: only whole numbers have a next one."""
        for keyword, plain, step in (
            ("exclusiveMinimum", "minimum", 1),
            ("exclusiveMaximum", "maximum", -1),
        ):
            limit = value.get(keyword)
            if limit is None or limit is False:
                continue
            if limit is True:  # OpenAPI 3.0: it qualifies the other keyword
                limit = value.get(plain)
                found.pop(plain, None)
            whole = isinstance(limit, (int, float)) and float(limit).is_integer()
            if value.get("type") != "integer" or not whole:
                raise Unrepresentable(f"the keyword {keyword} on a number")
            limit = int(limit) + step  # type: ignore[arg-type]  # checked just above
            if plain in found:
                limit = max(limit, found[plain]) if step > 0 else min(limit, found[plain])
            found[plain] = limit

    @staticmethod
    def _nullable(found: dict[str, Any]) -> dict[str, Any]:
        return {"anyOf": [found, {"type": "null"}]}


def _scalar(resolved: Mapping[str, Any]) -> bool:
    """Whether every value the schema takes can be written in an address."""
    for keyword in ("anyOf", "oneOf", "allOf"):
        if keyword in resolved:
            return all(_scalar(option) for option in resolved[keyword])
    kinds = resolved.get("type")
    names = [kinds] if isinstance(kinds, str) else kinds
    if names is None:
        return "enum" in resolved or "const" in resolved
    return all(n in ("string", "integer", "number", "boolean", "null") for n in names)


def _in_query(resolved: Mapping[str, Any]) -> bool:
    if _scalar(resolved):
        return True
    for keyword in ("anyOf", "oneOf"):
        if keyword in resolved:
            return all(_in_query(option) for option in resolved[keyword])
    return resolved.get("type") == "array" and _scalar(resolved.get("items") or {})


def _arguments(
    resolver: _Resolver,
    item: Mapping[str, Any],
    operation: Mapping[str, Any],
    method: str,
    template: str,
) -> tuple[dict[str, Any], tuple[str, ...], tuple[str, ...]]:
    """The schema of the arguments, and which of them go in the path and in the query."""
    declared: dict[tuple[str, str], Mapping[str, Any]] = {}
    for raw in [*(item.get("parameters") or ()), *(operation.get("parameters") or ())]:
        parameter = resolver.follow(raw)
        declared[(str(parameter.get("in")), str(parameter.get("name")))] = parameter
    properties: dict[str, Any] = {}
    required: list[str] = []
    path: list[str] = []
    query: list[str] = []
    tagged = method in ("patch", "put")
    for (where, name), parameter in declared.items():
        needed = parameter.get("required") is True
        if where == "header":
            if name.lower() == "if-match":
                tagged = True
            elif needed and name.lower() != "idempotency-key":
                raise Unrepresentable(f"the header {name[:40]}")
            continue
        if where == "cookie":
            if needed:
                raise Unrepresentable("a cookie")
            continue
        if where not in ("path", "query"):
            raise Unrepresentable("a parameter in an unknown place")
        if "schema" not in parameter:
            raise Unrepresentable(f"the parameter {name[:40]} without a schema")
        if name in properties or name in ("body", "if_match"):
            raise Unrepresentable(f"two arguments called {name[:40]}")
        resolved = resolver.schema(parameter["schema"])
        fits = _scalar(resolved) if where == "path" else _in_query(resolved)
        if not fits:
            raise Unrepresentable(f"the parameter {name[:40]}, which is not a plain value")
        if where == "query" and parameter.get("explode") is False:
            raise Unrepresentable(f"the parameter {name[:40]}, a list in one value")
        if isinstance(text := parameter.get("description"), str) and "description" not in resolved:
            resolved = {**resolved, "description": text}
        properties[name] = resolved
        (path if where == "path" else query).append(name)
        if needed or where == "path":
            required.append(name)
    if set(path) != set(_PARAMETER.findall(template)):
        raise Unrepresentable("a path whose parameters are not described")
    if operation.get("requestBody") is not None:
        body = resolver.follow(operation["requestBody"])
        content = body.get("content") or {}
        media = next(
            (v for k, v in content.items() if k.partition(";")[0].strip() == "application/json"),
            None,
        )
        if media is None:
            if body.get("required") is True or method not in ("get", "head"):
                raise Unrepresentable("a body that is not JSON (a file or a form)")
        else:
            properties["body"] = resolver.schema(media.get("schema", {}))
            if body.get("required") is True:
                required.append("body")
    if tagged:
        properties["if_match"] = {
            "type": "string",
            "minLength": 1,
            "maxLength": 200,
            "description": "The etag of the version you read: the change is refused when "
            "somebody changed it since.",
        }
    parameters = {
        "type": "object",
        "properties": properties,
        "required": required,
        "additionalProperties": False,
    }
    return schema.tidy(parameters, clean_text), tuple(path), tuple(query)


def _checked(parameters: dict[str, Any]) -> dict[str, Any]:
    if wrong := schema.unsupported(parameters):
        raise Unrepresentable(wrong)
    try:
        size = len(json.dumps(parameters, allow_nan=False).encode())
    except (TypeError, ValueError):
        raise Unrepresentable("a schema that is not JSON") from None
    if size > MAX_SCHEMA_BYTES:
        raise Unrepresentable("a schema that is too long")
    return parameters


# --- the catalogue ---------------------------------------------------------------------


def _name(operation_id: str) -> str:
    """A name a provider accepts, the same for the same operation as long as it exists."""
    name = PREFIX + (_ODD.sub("_", operation_id).strip("_") or "operation")
    if len(name) <= MAX_NAME_CHARS:
        return name
    digest = hashlib.sha256(operation_id.encode()).hexdigest()[:8]
    return f"{name[: MAX_NAME_CHARS - 9]}_{digest}"


def _described(
    operation: Mapping[str, Any], method: str, template: str, hint: Mapping[str, Any]
) -> tuple[str, str]:
    summary = operation.get("summary")
    text = operation.get("description")
    title = clean_text(summary if isinstance(summary, str) else "", one_line=True)[:200]
    place = f"{method.upper()} {template}"
    notes = [title, clean_text(text) if isinstance(text, str) else "", place]
    if hint.get("changes_outside") not in (None, False):
        notes.append("Acts on other systems.")
    whole = "\n".join(n for n in notes if n)
    if len(whole) > MAX_DESCRIPTION_CHARS:
        room = MAX_DESCRIPTION_CHARS - len(place) - 5
        whole = f"{whole[:room]}...\n{place}"
    return title or place[:200], whole[:MAX_DESCRIPTION_CHARS]


def _entries(document: Mapping[str, Any]) -> Iterator[tuple[str, str, Mapping[str, Any], Any]]:
    paths = document.get("paths")
    if not isinstance(paths, Mapping):
        return
    for template, item in paths.items():
        if not isinstance(item, Mapping):
            continue
        for method in METHODS:
            if isinstance(item.get(method), Mapping):
                yield method, str(template), item, item[method]


class BadDocument(Exception):
    """The document is not one MAGI can work with. ``code`` is safe to show."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def build(document: Mapping[str, Any]) -> Catalogue:
    """Every operation of ``document`` that may be a tool, unavailable ones included."""
    if not str(document.get("openapi", "")).startswith("3."):
        raise BadDocument("not_openapi")
    entries = list(_entries(document))
    if not entries:
        raise BadDocument("no_operations")
    if len(entries) > MAX_OPERATIONS:
        raise BadDocument("too_many_operations")
    info = document.get("info")
    stated = info.get("version", "") if isinstance(info, Mapping) else ""
    version = clean_text(str(stated), one_line=True)
    found: list[Operation] = []
    excluded = 0
    for method, template, item, operation in entries:
        raw = operation.get("tags")
        tags = tuple(
            clean_text(t, one_line=True)[:60]
            for t in (raw if isinstance(raw, list) else ())
            if isinstance(t, str)
        )[:10]
        hinted = operation.get("x-nik-tool")
        # Anything there that is not understood is not permission: it excludes.
        hint = hinted if isinstance(hinted, Mapping) else {"exclude": hinted is not None}
        if _TEMPLATE.fullmatch(template) is None or ".." in template:
            excluded += 1
            continue
        if is_excluded(template, tags, hint):
            excluded += 1
            continue
        kind, destructive = kind_of(method, template, hint)
        title, description = _described(operation, method, template, hint)
        given = operation.get("operationId")
        name = _name(given if isinstance(given, str) and given else f"{method}_{template}")
        parameters: dict[str, Any] | None = None
        in_path: tuple[str, ...] = ()
        in_query: tuple[str, ...] = ()
        reason: str | None = None
        try:
            parameters, in_path, in_query = _arguments(
                _Resolver(document), item, operation, method, template
            )
            parameters = _checked(parameters)
        except Unrepresentable as exc:
            parameters, reason = None, clean_text(str(exc), one_line=True)[:200]
        except (AttributeError, TypeError, ValueError, RecursionError):
            parameters, reason = None, "a description that is not valid"
        found.append(
            Operation(
                name=name,
                method=method.upper(),
                template=template,
                title=title,
                description=description,
                tags=tags,
                kind=kind,
                destructive=destructive,
                parameters=parameters,
                unavailable=reason,
                in_path=in_path,
                in_query=in_query,
            )
        )
    names = Counter(o.name for o in found)
    taken = {PREFIX + "find_operation", PREFIX + "call_operation"}
    unique: list[Operation] = []
    for operation in found:
        if names[operation.name] > 1 or operation.name in taken:
            # A name of its own, so that it can be listed, and nothing to call.
            place = f"{operation.method} {operation.template}"
            operation = replace(
                operation,
                name=_name(f"unnamed_{place}"),
                parameters=None,
                unavailable="a name used twice",
            )
        unique.append(operation)
    unique.sort(key=lambda o: o.name)
    return Catalogue(
        version=version[:64],
        operations=tuple(unique),
        routes=tuple((m.upper(), t) for m, t, _, _ in entries),
        excluded=excluded,
        by_name={o.name: o for o in unique},
    )


def digest(document: Mapping[str, Any]) -> str:
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8", "replace")).hexdigest()
