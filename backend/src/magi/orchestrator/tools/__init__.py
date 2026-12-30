"""Tools a model may call while it answers: what a tool is, and who offers them.

A tool is code of MAGI, or made at run time by a ``ToolProvider`` (for example from the
description of an external API): the set is asked for again at the start of every run and
before every call, so it can depend on the session and change while MAGI runs.

What the run loop guarantees around a handler (``orchestrator.tool_runner``):

- it runs with the rights of whoever has the answer written, read fresh for each call, and
  only if they hold ``permission``;
- a tool whose result may not reach the provider of the answer (``result_tlp``,
  ``allowed_providers``) is not offered, and what it returns is checked again with the
  restrictions of that very result;
- arguments match ``parameters``, and for ``write`` tools they are the ones a person saw when
  they confirmed the call;
- what the handler returns, a failure included, is escaped, fenced and cut by the loop. A
  handler returns plain text or passages, never markup.

What the registry demands of a source other than MAGI itself: every name starts with the id of
the source (``<source>__<name>``); the TLP of the results, the providers that may receive them
and what carries the call out (``implementation``) are declared; the schema of the arguments
holds only what can be checked. A tool that does not comply is not offered to anybody. Its
tools are off until an administrator switches them on, and write unless the source says that
they only read.
"""

import hashlib
import json
import logging
import re
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Final, Protocol

from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar.types import ToolSpec
from magi.orchestrator.calls import clean_text
from magi.orchestrator.context import Passage
from magi.orchestrator.models import ToolKind
from magi.orchestrator.pipeline import TLP_SEVERITY, TurnInput
from magi.orchestrator.tools import schema

log = logging.getLogger(__name__)

_NAME = re.compile(r"[a-zA-Z0-9_-]{1,64}")
# No double underscore, nor one at the end: a name belongs to one source only.
_SOURCE = re.compile(r"[a-z0-9]+(?:[_-][a-z0-9]+)*")
MAX_SOURCE_CHARS = 30
MAX_DESCRIPTION_CHARS = 1024
MAX_SCHEMA_BYTES = 16 * 1024

# The source of the tools of MAGI itself.
BUILTIN: Final = "builtin"
SEPARATOR: Final = "__"


class ToolFailed(Exception):
    """The tool could not do what it was asked. ``code`` is recorded with the call,
    ``message`` is given to the model: it must not say whether something the runner may not
    see exists. It has the restrictions of the tool, and those given here on top. Raise it from
    a ``write`` tool only when nothing was changed: any other exception is recorded as an effect
    that is not known."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        tlp: str | None = None,
        providers: frozenset[str] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code[:32]
        self.message = message
        self.tlp = tlp
        self.providers = providers


class EffectUnknown(ToolFailed):
    """A ``write`` tool that cannot say whether something was changed. From one that reads it is
    a failure like the others."""


@dataclass(frozen=True, slots=True)
class ToolContext:
    """What a handler works with. ``inp`` holds the rights the runner has now."""

    inp: TurnInput
    message_id: uuid.UUID
    call_id: uuid.UUID
    step: int
    now: datetime
    permissions: frozenset[str]


@dataclass(frozen=True, slots=True)
class ToolPassage:
    """A piece of a document. The loop gives it a label, like any source of the answer."""

    passage: Passage
    # Shown to the model next to the title (version, range, reason, score). Names in lower
    # case (``prompt.tool_source``); others are dropped.
    attributes: Mapping[str, str] = field(default_factory=dict)
    # There is more of it than this.
    partial: bool = False


@dataclass(frozen=True, slots=True)
class ToolOutput:
    # Plain text, untrusted.
    text: str = ""
    passages: Sequence[ToolPassage] = ()
    # Documents behind ``text`` (those of ``passages`` are added): only who may read all of
    # them sees the result, and the AT Field is checked on each.
    document_ids: frozenset[uuid.UUID] = frozenset()
    # Version read of the documents behind ``text``, where there is one.
    versions: Mapping[uuid.UUID, uuid.UUID] = field(default_factory=dict)
    # A line for people, with nothing that is not in the result.
    summary: str = ""
    # Restrictions of this result, where they differ from the tool's own.
    tlp: str | None = None
    providers: frozenset[str] | None = None
    # Where people find it in the system it comes from: an address of that system, checked by
    # the source.
    web_url: str | None = None
    # The result as people are shown it, structured; never given to the model.
    view: Mapping[str, Any] | None = None


Handler = Callable[[ToolContext, dict[str, Any]], Awaitable[ToolOutput]]


@dataclass(frozen=True, kw_only=True)
class Tool:
    name: str
    description: str
    # JSON Schema of the arguments, an object (``tools.schema``).
    parameters: Mapping[str, Any]
    # What the code of the source says; nothing said: it writes.
    kind: ToolKind = ToolKind.WRITE
    # The permission the runner needs, and whoever reads the arguments and the result.
    permission: str
    # More permissions the runner needs; who reads the call does not.
    requires: frozenset[str] = frozenset()
    # None: only for what the loop itself carries out (``ask_user``, ``catalogue``).
    handler: Handler | None
    title: str = ""
    # TLP of what it returns; None: that of the documents behind each result.
    result_tlp: str | None = None
    # Providers its results may be sent to; None: no list.
    allowed_providers: frozenset[str] | None = None
    # Cannot be undone: confirmed call by call, never for a session, never safe.
    destructive: bool = False
    # What carries the call out, in a form of the source's own (method, address, version):
    # an approval does not outlive a change of it.
    implementation: str = ""
    # Shown to who confirms a call: method and path, for a tool that is one request to another
    # system. Part of ``implementation`` too.
    http: tuple[str, str] | None = None
    # False: not declared to the model, only reached through the source's ``call_operation``.
    declared: bool = True
    # ``find`` or ``call``: one of the two doors to the tools that are not declared
    # (``tools.catalogue``).
    catalogue: str = ""
    # Who offers it: set by the registry, whatever the source wrote.
    source: str = ""

    def __post_init__(self) -> None:
        if not _NAME.fullmatch(self.name):
            raise ValueError("Invalid tool name")

    @property
    def external(self) -> bool:
        return self.source != BUILTIN

    @property
    def shown(self) -> str:
        return (self.title or self.name)[:200]

    @property
    def spec(self) -> ToolSpec:
        return ToolSpec(self.name, self.description, dict(self.parameters))

    def declaration(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "parameters": dict(self.parameters),
        }

    @property
    def fingerprint(self) -> str:
        """Identifies the definition: an approval or a "safe" mark given to a tool does not
        pass to another one that took its name, or to the same one once it does something
        else."""
        definition = {
            **self.declaration(),
            "title": self.title,
            "kind": self.kind.value,
            "permission": self.permission,
            "result_tlp": self.result_tlp,
            "providers": None if self.allowed_providers is None else sorted(self.allowed_providers),
            "destructive": self.destructive,
            "source": self.source,
            "implementation": self.implementation,
            **({"requires": sorted(self.requires)} if self.requires else {}),
        }
        return fingerprint(definition)


def fingerprint(value: object) -> str:
    """SHA-256 of ``value`` in one canonical JSON form."""
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class ToolScope:
    """Who the tools are for. A provider may leave tools out by it; the loop checks the
    permission and the AT Field of each tool anyway."""

    session_id: uuid.UUID
    user_id: uuid.UUID
    provider_id: str


class ToolProvider(Protocol):
    """A source of tools. ``tools`` is called often: it must be quick, and answer from what
    it already knows. ``scope`` None: every tool, for the administrators' list."""

    @property
    def id(self) -> str: ...

    async def tools(self, db: AsyncSession, scope: ToolScope | None) -> Sequence[Tool]: ...


class ToolRefused(Exception):
    """A tool that may not be offered, and why."""


def _checked(source: str, tool: Tool) -> Tool:
    """``tool`` of ``source`` as it may be offered. ``ToolRefused`` otherwise."""
    if source == BUILTIN:
        return replace(tool, source=BUILTIN)
    if not tool.name.startswith(source + SEPARATOR) or tool.name == source + SEPARATOR:
        raise ToolRefused("its name does not start with its source")
    if tool.kind not in (ToolKind.READ, ToolKind.WRITE):
        raise ToolRefused("it is neither a read nor a write tool")
    if (tool.handler is None) != bool(tool.catalogue):
        raise ToolRefused("nothing carries it out")
    if tool.catalogue and (tool.kind is not ToolKind.READ or not tool.declared):
        raise ToolRefused("it is not a way to the other tools of its source")
    if tool.result_tlp not in TLP_SEVERITY or tool.allowed_providers is None:
        raise ToolRefused("the TLP or the providers of its results are not declared")
    if not tool.implementation:
        raise ToolRefused("what carries it out is not declared")
    description = clean_text(tool.description)
    if len(description) > MAX_DESCRIPTION_CHARS:
        raise ToolRefused("its description is too long")
    try:
        parameters = schema.tidy(tool.parameters, clean_text)
        size = len(json.dumps(parameters, allow_nan=False).encode())
    except (TypeError, ValueError, RecursionError):
        raise ToolRefused("its schema is not JSON") from None
    if size > MAX_SCHEMA_BYTES:
        raise ToolRefused("its schema is too long")
    if wrong := schema.unsupported(parameters):
        raise ToolRefused(f"its schema cannot be checked: {wrong}")
    return replace(
        tool,
        source=source,
        title=clean_text(tool.title, one_line=True),
        description=description,
        parameters=parameters,
        # What cannot be undone changes something.
        kind=ToolKind.WRITE if tool.destructive else tool.kind,
    )


class ToolRegistry:
    def __init__(self) -> None:
        self._providers: dict[str, ToolProvider] = {}
        self._reported: set[tuple[str, str, str]] = set()

    def register(self, provider: ToolProvider) -> None:
        source = provider.id
        if source in self._providers:
            raise ValueError(f"Tools already registered: {source}")
        if len(source) > MAX_SOURCE_CHARS or not _SOURCE.fullmatch(source):
            raise ValueError("Invalid id of a source of tools")
        self._providers[source] = provider

    def unregister(self, provider_id: str) -> None:
        if provider_id == BUILTIN:
            raise ValueError("The tools of MAGI stay")
        self._providers.pop(provider_id, None)

    def _refuse(self, source: str, name: str, reason: str) -> None:
        if (source, name, reason) not in self._reported:  # said once, not at every call
            self._reported.add((source, name, reason))
            log.error("Tool refused: %s/%s: %s", source, name, reason)

    async def collect(self, db: AsyncSession, scope: ToolScope | None) -> dict[str, Tool]:
        """Every tool by name, as its source declares it. A tool that does not comply with the
        rules above is left out, and a name one source uses twice is nobody's. A source that
        fails offers nothing."""
        found: dict[str, Tool] = {}
        for provider_id, provider in list(self._providers.items()):
            try:
                offered = list(await provider.tools(db, scope))
            except Exception as exc:
                log.warning("Tools of %s unavailable: %s", provider_id, type(exc).__name__)
                continue
            names = [tool.name for tool in offered]
            for tool in offered:
                if tool.name in found or names.count(tool.name) > 1:
                    self._refuse(provider_id, tool.name, "its name is taken")
                    continue
                try:
                    found[tool.name] = _checked(provider_id, tool)
                except ToolRefused as exc:
                    self._refuse(provider_id, tool.name, str(exc))
        return found


registry = ToolRegistry()

# Registered before anything else can be: their id and their names are taken from here on.
from magi.orchestrator.tools import builtin  # noqa: E402, F401
