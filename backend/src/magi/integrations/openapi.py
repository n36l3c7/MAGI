"""The operations of Nik as MAGI may offer them, from the OpenAPI document of the instance.

Everything is decided here by rules of MAGI on method and path. What the document says about an
operation (``x-nik-tool``) can only make it stricter.

Arguments of a tool: one property for each parameter of the path and of the query, ``body`` for
the JSON body, ``if_match`` for an entity tag. Nothing else of a request can be set, and what goes
in the path is checked again when it is built (``fits``). Of what the values may be, MAGI checks
what it can: a limit it has no check for (``pattern``), a schema that contains itself or is too
long is left out of the schema, the description says that Nik validates it, and the operation
says what was left out (``loosened``). Unavailable, with the reason, is only what MAGI could not
send: a file, a form, a header of Nik's own.

What is offered is less than what Nik publishes, so whether an operation is still the one that was
approved is told by ``definition``, a hash of all that Nik says of it (``_Definitions``).
"""

import hashlib
import json
import re
from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Final
from urllib.parse import unquote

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
# To tell a definition: the parts one operation refers to, and what is read for all operations.
MAX_PARTS = 2_000
MAX_DEFINED_CHARS = 4 * MAX_DOCUMENT_BYTES

METHODS = ("get", "head", "post", "put", "patch", "delete")
_SAFE_METHODS = ("get", "head")
_PARAMETER = re.compile(r"\{([^{}/]+)\}")
# Whole segments: a literal, or one parameter.
_TEMPLATE = re.compile(r"/api(?:/(?:[A-Za-z0-9._~\-]+|\{[A-Za-z0-9_\-]+\}))+")
_ODD = re.compile(r"[^A-Za-z0-9_-]+")

# Never tools, whatever an administrator enables: one of these is a word of the path.
EXCLUDED = re.compile(
    r"(?:auth|authentication|login|logout|signin|signout|sso|saml|oidc|oauth2?|mfa|2fa|totp"
    r"|passwords?|passwd|(?:api)?keys?|tokens?|users?|roles?|permissions?|admins?"
    r"|policy|policies|backups?|recovery|settings?|configs?|configuration|secrets?|credentials?"
    r"|webhooks?|hooks?|metrics)"
)
# The same, of two words.
_PAIRS = frozenset({("second", "factor"), ("two", "factor"), ("sign", "in"), ("sign", "out")})
# Whole branches: addresses and credentials of the connectors.
_BRANCHES = (("automation", "instances"),)
_WORD = re.compile(r"[A-Z]?[a-z0-9]+|[A-Z0-9]+(?![a-z])")
# A parameter that is a secret makes the address one.
_SECRETS = re.compile(r"(?:tokens?|secrets?|passwords?|credentials?)")
# POST operations that only read, by the last segment of the path. Short on purpose.
READ_ONLY_POSTS = frozenset({"query", "search", "parse", "validate", "plan"})
# POST operations of Nik that only read and that the words above do not say so: whole paths, each
# one checked in the code of Nik. Read only while Nik also declares them ``read``: this list alone
# is not enough, and neither is the declaration. Kept short on purpose: checks of a query and dry
# runs. ``POST /api/audit/chain/verify`` is not here (it writes to the audit log of Nik and to the
# state of its chain), and neither are the operations that try a connector, a rule or a script:
# they run code or reach another system, which a model does not do without a confirmation.
DECLARED_READ_POSTS = frozenset(
    {
        "/api/query/check",
        "/api/query/aggregate",
        "/api/packs/dependencies",
        "/api/incidents/bulk/plan",
        "/api/artifacts/bulk/plan",
        "/api/iocs/bulk/plan",
    }
)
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
        # What the systems Nik is connected to can be asked (an EDR, a SIEM): the read commands
        # of its connectors, which ``PINNED_QUERIES`` runs.
        "/api/playground/queries",
    }
)
# The same for a POST that only reads: declared only while it is a read, so a hint of Nik that
# makes it a write takes it away from the start as well.
PINNED_QUERIES = frozenset({"/api/playground/query"})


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
    # (argument, name in the address).
    in_query: tuple[tuple[str, str], ...] = ()
    # What the schema of the arguments does not say, and only the other side checks.
    loosened: tuple[str, ...] = ()
    # What Nik says its key needs, one of them. Shown to administrators, never used to decide.
    nik_permission: tuple[str, ...] = ()
    # Of all that Nik publishes of it. None: it cannot be told when it changes (``_Definitions``),
    # and it is unavailable.
    definition: str | None = None
    # Something is not in the fields above: a limit that was left out, a schema or a text that
    # was cut.
    cut: bool = False

    @property
    def pinned(self) -> bool:
        place = shape(self.template)
        if self.method == "POST":
            return place in PINNED_QUERIES and self.kind is ToolKind.READ
        return self.method == "GET" and place in PINNED


@dataclass(frozen=True, slots=True)
class Catalogue:
    version: str
    operations: tuple[Operation, ...]
    # Every (method, path) of the document, what is excluded included.
    routes: tuple[tuple[str, str], ...]
    excluded: int = 0
    by_name: Mapping[str, Operation] = field(default_factory=dict)
    # Of the definitions of all the operations, by name.
    definition: str = ""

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


def _words(text: str) -> list[str]:
    return [w.lower() for w in _WORD.findall(text)]


def _readings(text: str) -> tuple[list[str], list[str]]:
    """The words of ``text`` whatever its case, and with a new one at each change of case too:
    ``uSERS`` is one word, ``apiKeys`` two."""
    return re.findall(r"[a-z0-9]+", text.lower()), _words(text)


def _has_excluded(text: str) -> bool:
    return any(
        any(map(EXCLUDED.fullmatch, words))
        or any(pair in _PAIRS for pair in zip(words, words[1:], strict=False))
        for words in _readings(text)
    )


def _only_excluded(text: str) -> bool:
    """Whether ``text`` says nothing but excluded words ("users", "API keys", "second-factor")."""
    for reading in _readings(text):
        words = [w for w in reading if w not in ("api", "and")]
        if words and (
            all(map(EXCLUDED.fullmatch, words))
            or (len(words) == 2 and (words[0], words[1]) in _PAIRS)
        ):
            return True
    return False


def _in_branch(segments: list[str]) -> bool:
    return any(
        tuple(segments[at : at + len(branch)]) == branch
        for branch in _BRANCHES
        for at in range(len(segments))
    )


def is_excluded(template: str, tags: tuple[str, ...], hint: Mapping[str, Any]) -> bool:
    for segment in template.split("/")[2:]:
        if segment.startswith("{"):
            if any(_SECRETS.fullmatch(w) for words in _readings(segment) for w in words):
                return True
        elif _has_excluded(segment):
            return True
    if _in_branch(_segments(template)) or any(map(_only_excluded, tags)):
        return True
    return hint.get("exclude") not in (None, False)


def fits(operation: "Operation", path: str) -> bool:
    """The last look at a path built for ``operation``: it has its very segments, and no value put
    where a parameter goes is the name of something excluded, which may be there without being in
    the document. A value that only contains such a word (``backup-srv-01``) is a value."""
    template, parts = operation.template.split("/"), path.split("/")
    if len(template) != len(parts):
        return False
    values = [unquote(part) for part in parts]
    for expected, part, value in zip(template, parts, values, strict=True):
        if not expected.startswith("{"):
            if part != expected:
                return False
        elif not value or "/" in value or _only_excluded(value):
            return False
    return not _in_branch([value.lower() for value in values])


def kind_of(method: str, template: str, hint: Mapping[str, Any]) -> tuple[ToolKind, bool]:
    """(kind, destructive) by method and path; a hint only adds, but for the paths of
    ``DECLARED_READ_POSTS``."""
    words = {w for s in _segments(template) if not s.startswith("{") for w in re.split(r"[-_]", s)}
    destructive = method == "delete" or (
        method not in _SAFE_METHODS and any(DESTRUCTIVE.fullmatch(w) for w in words)
    )
    reads = method in _SAFE_METHODS or (
        method == "post" and _segments(template)[-1] in READ_ONLY_POSTS and not destructive
    )
    if method == "post" and shape(template) in DECLARED_READ_POSTS and hint.get("kind") == "read":
        reads, destructive = True, False
    if hint.get("destructive") not in (None, False):
        destructive = True
    if hint.get("changes_outside") not in (None, False) or hint.get("kind") not in (None, "read"):
        reads = False
    return (ToolKind.READ if reads and not destructive else ToolKind.WRITE), destructive


# --- definitions -----------------------------------------------------------------------

# They say nothing of what a call does.
_NOT_DEFINING = frozenset({"operationId", "tags", "responses"})
# What leads to another part. The last two are of JSON Schema and depend on who refers.
_REFERENCES = ("$ref", "$dynamicRef", "$recursiveRef")


class _Definitions:
    """The hash of each operation as Nik publishes it: method, path, the operation, the parameters
    of its path, and whatever they refer to, directly or not. Each part is read once and stands
    for itself by its own hash, so parts that refer to each other end.

    ``Unrepresentable`` when a change could go unseen: there is too much to read, or something it
    refers to is not in the document."""

    def __init__(self, document: Mapping[str, Any]) -> None:
        self.document = document
        self.left = MAX_DEFINED_CHARS
        self.parts: dict[str, tuple[str, frozenset[str]]] = {}

    def of(
        self, method: str, template: str, item: Mapping[str, Any], operation: Mapping[str, Any]
    ) -> str:
        try:
            own, wanted = self._read(
                {
                    "method": method,
                    "path": template,
                    "parameters": item.get("parameters"),
                    "operation": {k: v for k, v in operation.items() if k not in _NOT_DEFINING},
                }
            )
            found: dict[str, str] = {}
            waiting = set(wanted)
            while waiting:
                reference = waiting.pop()
                if len(found) >= MAX_PARTS:
                    raise _TooLarge
                if reference not in self.parts:
                    self.parts[reference] = self._read(self._target(reference))
                found[reference], more = self.parts[reference]
                waiting |= more - found.keys()
            return self._read([own, found])[0]
        except (_TooLarge, RecursionError, TypeError, ValueError):
            raise Unrepresentable(
                "a definition that is too large to tell when it changes"
            ) from None

    def _read(self, value: Any) -> tuple[str, frozenset[str]]:
        """(hash, references in it)."""
        if self.left <= 0:
            raise _TooLarge
        text = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        self.left -= len(text)
        if self.left <= 0:
            raise _TooLarge
        references: set[str] = set()
        waiting = [value]
        while waiting:
            part = waiting.pop()
            if isinstance(part, Mapping):
                references.update(r for k in _REFERENCES if isinstance(r := part.get(k), str))
                references.update(self._mapped(part.get("discriminator")))
                waiting.extend(part.values())
            elif isinstance(part, list):
                waiting.extend(part)
        return (
            hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest(),
            frozenset(references),
        )

    def _mapped(self, discriminator: Any) -> Iterator[str]:
        """The schemas a discriminator names: by reference, or by their name alone."""
        mapping = discriminator.get("mapping") if isinstance(discriminator, Mapping) else None
        for named in mapping.values() if isinstance(mapping, Mapping) else ():
            if isinstance(named, str):
                bare = re.fullmatch(r"[A-Za-z0-9._-]+", named)
                yield f"#/components/schemas/{named}" if bare else named

    def _target(self, reference: str) -> Any:
        """What is there. Only a place in this document can be followed."""
        lost = Unrepresentable("a reference to something that is not in the description")
        if not reference.startswith("#/"):
            raise lost
        found: Any = self.document
        for part in reference[2:].split("/"):
            key = part.replace("~1", "/").replace("~0", "~")
            if isinstance(found, Mapping):
                key = key if key in found else unquote(key)
                if key not in found:
                    raise lost
                found = found[key]
            elif isinstance(found, list) and key.isdecimal() and int(key) < len(found):
                found = found[int(key)]
            else:
                raise lost
        return found


# --- schemas ---------------------------------------------------------------------------

_KEPT = frozenset(
    {
        *("type", "enum", "const", "required", "minLength", "maxLength", "minItems", "maxItems"),
        *("minimum", "maximum", "description", "default", "format", "deprecated"),
    }
)
# They describe and restrict nothing that is not said by the other keywords. Any other keyword is a
# limit MAGI does not check.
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


class _TooLarge(Exception):
    pass


class _Resolver:
    """Rewrites a schema of the document with the keywords MAGI checks, and none other. The result
    accepts whatever the schema accepts; ``loosened`` is what it accepts beyond that, by name."""

    def __init__(
        self, document: Mapping[str, Any], *, described: bool = True, depth: int | None = None
    ) -> None:
        self.document = document
        # Without: no descriptions nor defaults inside of a body.
        self.described = described
        # Objects and lists deeper than this are free.
        self.depth = depth
        self.nodes = 0
        self.loosened: set[str] = set()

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

    def _free(self, value: Any, why: str) -> dict[str, Any]:
        """In the place of ``value``: anything, or any object where it is one."""
        self.loosened.add(why)
        is_object = isinstance(value, Mapping) and (
            value.get("type") == "object" or ("properties" in value and "type" not in value)
        )
        return {"type": "object"} if is_object else {}

    def schema(self, value: Any, trail: tuple[str, ...] = (), level: int = 0) -> dict[str, Any]:
        self.nodes += 1
        if self.nodes > MAX_NODES:
            raise _TooLarge
        if value is True:
            return {}
        if value is False:
            return self._free(value, "false")
        if not isinstance(value, Mapping):
            raise Unrepresentable("a part of a schema that is not an object")
        if "$ref" in value:
            reference = str(value["$ref"])
            try:
                pointed = self.pointer(reference)
            except Unrepresentable:
                return self._free(None, "reference")
            if reference in trail:
                return self._free(pointed, "recursion")
            target = self.schema(pointed, (*trail, reference), level)
            beside = {k: v for k, v in value.items() if k != "$ref"}
            if not beside:
                return target
            own = self.schema(beside, trail, level)
            if set(own) <= {"description", "default", "deprecated"}:
                return {**target, **own}
            return {"allOf": [target, own]}
        nested = any(k in value for k in ("properties", "items", "additionalProperties"))
        if nested and self.depth is not None and level >= self.depth:
            if value.get("type") == "array":
                self.loosened.add("size")
                return {"type": "array"}
            return self._free(value, "size")
        found: dict[str, Any] = {}
        for keyword, inner in value.items():
            if keyword in _KEPT:
                if self.described or keyword not in ("description", "default"):
                    found[keyword] = inner
            elif keyword == "properties" and isinstance(inner, Mapping):
                found[keyword] = {
                    str(k): self.schema(v, trail, level + 1) for k, v in inner.items()
                }
            elif keyword == "items":
                if "prefixItems" not in value:
                    found[keyword] = self.schema(inner, trail, level + 1)
            elif keyword == "additionalProperties":
                # Without the patterns it would refuse what they name.
                if "patternProperties" not in value:
                    found[keyword] = (
                        inner if isinstance(inner, bool) else self.schema(inner, trail, level + 1)
                    )
            elif keyword in ("anyOf", "oneOf", "allOf") and isinstance(inner, list):
                found[keyword] = [self.schema(v, trail, level) for v in inner]
            elif keyword in ("exclusiveMinimum", "exclusiveMaximum", "nullable"):
                continue  # below
            elif keyword not in _DROPPED and not str(keyword).startswith("x-"):
                self.loosened.add(clean_text(str(keyword), one_line=True)[:40])
        self._exclusive(value, found)
        if "oneOf" in found and self.loosened:
            # What told the forms apart may be gone: more than one can match now.
            found["allOf"] = [*found.get("allOf", ()), {"anyOf": found.pop("oneOf")}]
        if value.get("nullable") is True:
            return self._nullable(found)
        return found

    def _exclusive(self, value: Mapping[str, Any], found: dict[str, Any]) -> None:
        """Exclusive limits, exactly: only whole numbers have a next one. For the others the limit
        itself is accepted too."""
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
            if isinstance(limit, bool) or not isinstance(limit, (int, float)):
                raise Unrepresentable(f"the keyword {keyword} without a number")
            if value.get("type") == "integer" and float(limit).is_integer():
                limit = int(limit) + step
            else:
                self.loosened.add(keyword)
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


def _parameter(resolver: _Resolver, parameter: Mapping[str, Any], where: str) -> dict[str, Any]:
    """The schema of a parameter: of a plain value (or a list of them, in the query), else of a
    text written as the other side expects it."""
    try:
        resolved = resolver.schema(parameter["schema"])
        fits = _scalar(resolved) if where == "path" else _in_query(resolved)
        if fits and not (where == "query" and parameter.get("explode") is False):
            if schema.unsupported({"type": "object", "properties": {"it": resolved}}) is None:
                return resolved
    except (KeyError, _TooLarge, Unrepresentable):
        pass
    resolver.loosened.add("parameter")
    return {"type": "string"}


@dataclass(frozen=True, slots=True)
class _Arguments:
    parameters: dict[str, Any]
    in_path: tuple[str, ...]
    in_query: tuple[tuple[str, str], ...]
    loosened: tuple[str, ...]
    # Without its descriptions and defaults.
    cut: bool


# How much of a body is described, until it fits: (descriptions and defaults, levels).
_ATTEMPTS: tuple[tuple[bool, int | None], ...] = (
    *((True, None), (False, None), (False, 6)),
    *((False, 3), (False, 1), (False, 0)),
)


def _arguments(
    document: Mapping[str, Any],
    item: Mapping[str, Any],
    operation: Mapping[str, Any],
    method: str,
    template: str,
) -> _Arguments:
    """The schema of the arguments, and which of them go in the path and in the query."""
    resolver = _Resolver(document)
    declared: dict[tuple[str, str], Mapping[str, Any]] = {}
    for raw in [*(item.get("parameters") or ()), *(operation.get("parameters") or ())]:
        parameter = resolver.follow(raw)
        declared[(str(parameter.get("in")), str(parameter.get("name")))] = parameter
    properties: dict[str, Any] = {}
    required: list[str] = []
    path: list[str] = []
    query: list[tuple[str, str]] = []
    tagged = method in ("patch", "put")
    in_template = _PARAMETER.findall(template)
    if {"body", "if_match"} & set(in_template) or len(set(in_template)) != len(in_template):
        raise Unrepresentable("a parameter of the path with a name that is taken")
    taken = {"body", "if_match", *in_template}
    wanted: Any = None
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
        if where == "path":
            if name not in in_template:
                continue
            argument = name
            path.append(name)
        else:
            # A name of its own, that a provider accepts.
            argument = _ODD.sub("_", name)[:50] or "query"
            while argument in taken:
                argument = f"query_{argument}"
            query.append((argument, name))
        taken.add(argument)
        resolved = _parameter(resolver, parameter, where)
        if isinstance(text := parameter.get("description"), str) and "description" not in resolved:
            resolved = {**resolved, "description": text}
        properties[argument] = resolved
        if needed or where == "path":
            required.append(argument)
    for name in in_template:
        if name not in path:
            resolver.loosened.add("parameter")
            properties[name] = {"type": "string"}
            path.append(name)
            required.append(name)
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
            wanted = media.get("schema", {})
            properties["body"] = {}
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
    reason = ""
    for described, depth in _ATTEMPTS if wanted is not None else _ATTEMPTS[:1]:
        body_resolver = _Resolver(document, described=described, depth=depth)
        try:
            if wanted is not None:
                properties["body"] = body_resolver.schema(wanted)
        except _TooLarge:
            continue
        parameters = schema.tidy(
            {
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False,
            },
            clean_text,
        )
        if (wrong := _wrong(parameters)) is None:
            loosened = tuple(sorted(resolver.loosened | body_resolver.loosened))
            return _Arguments(parameters, tuple(path), tuple(query), loosened, not described)
        reason = wrong
    raise Unrepresentable(reason or "a schema that is too large")


def _wrong(parameters: dict[str, Any]) -> str | None:
    if wrong := schema.unsupported(parameters):
        return wrong
    try:
        size = len(json.dumps(parameters, allow_nan=False).encode())
    except (TypeError, ValueError):
        return "a schema that is not JSON"
    return "a schema that is too long" if size > MAX_SCHEMA_BYTES else None


# --- the catalogue ---------------------------------------------------------------------

VALIDATED: Final = "Not every limit of the arguments is described here: they are validated by Nik."


def _name(operation_id: str) -> str:
    """A name a provider accepts, the same for the same operation as long as it exists."""
    name = PREFIX + (_ODD.sub("_", operation_id).strip("_") or "operation")
    if len(name) <= MAX_NAME_CHARS:
        return name
    digest = hashlib.sha256(operation_id.encode()).hexdigest()[:8]
    return f"{name[: MAX_NAME_CHARS - 9]}_{digest}"


def _described(
    operation: Mapping[str, Any],
    method: str,
    template: str,
    hint: Mapping[str, Any],
    loosened: bool,
) -> tuple[str, str, bool]:
    """(title, description, whether something of them was cut)."""
    summary = operation.get("summary")
    text = operation.get("description")
    stated = clean_text(summary if isinstance(summary, str) else "", one_line=True)
    title = stated[:200]
    place = f"{method.upper()} {template}"
    # Last, and never cut.
    end = f"{place}\n{VALIDATED}" if loosened else place
    notes = [title, clean_text(text) if isinstance(text, str) else ""]
    if hint.get("changes_outside") not in (None, False):
        notes.append("Acts on other systems.")
    whole = "\n".join(n for n in [*notes, end] if n)
    cut = len(stated) > len(title) or len(whole) > MAX_DESCRIPTION_CHARS
    if len(whole) > MAX_DESCRIPTION_CHARS:
        room = max(0, MAX_DESCRIPTION_CHARS - len(end) - 5)
        whole = f"{whole[:room]}...\n{end}"
    return title or place[:200], whole[:MAX_DESCRIPTION_CHARS], cut


def _permissions(hint: Mapping[str, Any]) -> tuple[str, ...]:
    """``permission`` of a hint as short lines of text; nothing for any other shape."""
    stated = hint.get("permission")
    found = stated if isinstance(stated, list) else [stated]
    names = (clean_text(n, one_line=True)[:60] for n in found[:10] if isinstance(n, str))
    return tuple(n for n in names if n)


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
    definitions = _Definitions(document)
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
        given = operation.get("operationId")
        name = _name(given if isinstance(given, str) and given else f"{method}_{template}")
        arguments: _Arguments | None = None
        reason: str | None = None
        try:
            arguments = _arguments(document, item, operation, method, template)
        except Unrepresentable as exc:
            reason = clean_text(str(exc), one_line=True)[:200]
        except (AttributeError, TypeError, ValueError, RecursionError):
            reason = "a description that is not valid"
        definition: str | None = None
        try:
            definition = definitions.of(method, template, item, operation)
        except Unrepresentable as exc:
            arguments, reason = None, reason or str(exc)
        loosened = () if arguments is None else arguments.loosened
        title, description, cut = _described(operation, method, template, hint, bool(loosened))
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
                parameters=None if arguments is None else arguments.parameters,
                unavailable=reason,
                in_path=() if arguments is None else arguments.in_path,
                in_query=() if arguments is None else arguments.in_query,
                loosened=loosened,
                nik_permission=_permissions(hint),
                definition=definition,
                cut=cut or bool(loosened) or (arguments is not None and arguments.cut),
            )
        )
    names = Counter(o.name for o in found)
    taken = {PREFIX + "find_operation", PREFIX + "call_operation"}
    unique: list[Operation] = []
    used: set[str] = set()
    for operation in found:
        if names[operation.name] > 1 or operation.name in taken:
            # A name nobody can take the place of: that of its method and path.
            place = f"{operation.method} {operation.template}"
            mark = hashlib.sha256(place.encode()).hexdigest()[:8]
            operation = replace(operation, name=_name(f"{place.lower()}_{mark}"))
            if names[operation.name] or operation.name in used:
                excluded += 1  # somebody chose that name on purpose
                continue
        used.add(operation.name)
        unique.append(operation)
    unique.sort(key=lambda o: o.name)
    return Catalogue(
        version=version[:64],
        operations=tuple(unique),
        routes=tuple((m.upper(), t) for m, t, _, _ in entries),
        excluded=excluded,
        by_name={o.name: o for o in unique},
        definition=digest({o.name: o.definition for o in unique}),
    )


def digest(document: Mapping[str, Any]) -> str:
    canonical = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8", "replace")).hexdigest()
