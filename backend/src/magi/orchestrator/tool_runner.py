"""The tool calls of one answer: who may make them, what they return, what is recorded.

``offer`` decides the tools declared to the model when a run starts. ``ToolRunner`` carries
out the calls of each step, one after the other, and turns each into the exact text the model
gets back. For every call the tool, the rights of the runner and the AT Field are read again
from the database; nothing decided at the start is trusted.

A ``write`` tool runs only the arguments that are stored with the call, and only while they
have the hash they had when they were shown for confirmation. The definition that runs is the
one read right before: if it is not the one that was confirmed, the call is asked again. Its
call is marked as running, and audited, in one transaction before anything happens outside. One
that began and cannot be said to have ended is ``effect_unknown``, and that very call is not
made again without a person.

What a result is made of is recorded in the transaction that stores it, before the model or
any listener gets it: from then on the answer is withheld from whoever may not read it.
"""

import json
import logging
import time
import uuid
from collections import Counter
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any

import anyio
from sqlalchemy import literal, not_, select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar.types import ToolCall, ToolResult
from magi.casper import audit, instance_settings, notify
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.clock import Clock
from magi.casper.models import User
from magi.db import get_sessionmaker
from magi.melchior import access
from magi.melchior.models import Document
from magi.orchestrator import calls as model_calls
from magi.orchestrator import context, pipeline, prompt, runs, store, tool_provenance
from magi.orchestrator.checkpoint import Calls, dump_items
from magi.orchestrator.context import Item
from magi.orchestrator.history import estimate_tokens
from magi.orchestrator.models import (
    OPEN,
    WAITING,
    CallDecision,
    CallStatus,
    ItemOrigin,
    ToolCallRecord,
    ToolKind,
)
from magi.orchestrator.pipeline import TurnInput
from magi.orchestrator.tools import (
    EffectUnknown,
    Tool,
    ToolContext,
    ToolFailed,
    ToolOutput,
    ToolPassage,
    ToolScope,
    builtin,
    catalogue,
    fingerprint,
    registry,
    schema,
)

log = logging.getLogger(__name__)

# How often a waiting call is read again, whatever wakes it earlier.
POLL_SECONDS = 5.0
# The same call with the same arguments this many times is a loop.
SAME_CALL_LIMIT = 3
# Questions to people in one answer.
MAX_QUESTIONS = 5
MAX_ARGUMENTS_CHARS = 100_000
# Less room than this is not worth another passage.
MIN_PASSAGE_CHARS = 200
# Tools are not declared when they would take more than this share of the context.
MAX_TOOLS_SHARE = 0.25

BLOCKED = (
    "The tool returned something that may not be sent to this model provider (AT Field), so it "
    "was left out. Say so in the answer."
)

# What the model is told of a write that may have happened.
UNKNOWN_EFFECT = prompt.UNKNOWN_EFFECT

Send = Callable[[str, dict[str, Any]], Awaitable[None]]


# --- offering --------------------------------------------------------------------------


async def _provider_allowed(
    db: AsyncSession, provider_id: str, tlp: str | None, providers: Iterable[str] | None
) -> bool:
    if providers is not None and provider_id not in providers:
        return False
    if tlp is None:
        return True
    return bool(
        (await db.execute(select(access.tlp_allows(provider_id, literal(tlp))))).scalar_one()
    )


def _undeclared(tool: Tool) -> bool:
    """A tool of another source that says nothing of who may receive its results: nobody."""
    return tool.external and (tool.result_tlp is None or tool.allowed_providers is None)


async def _usable(db: AsyncSession, inp: TurnInput, granted: frozenset[str]) -> dict[str, Tool]:
    """The tools the runner may use now, for this provider, as they are set."""
    scope = ToolScope(inp.session_id, inp.asker_id, inp.provider_id)
    found = await registry.collect(db, scope)
    settings = await runs.tool_settings(db)
    usable: dict[str, Tool] = {}
    # A source may have hundreds of tools, all with the same restrictions.
    passes: dict[tuple[str | None, frozenset[str] | None], bool] = {}
    for name, declared in found.items():
        setting = settings.get(name)
        tool = runs.as_set(declared, setting)
        if not runs.is_enabled(tool, setting) or tool.permission not in granted:
            continue
        if not tool.requires <= granted or _undeclared(tool):
            continue
        restrictions = (tool.result_tlp, tool.allowed_providers)
        if restrictions not in passes:
            passes[restrictions] = await _provider_allowed(db, inp.provider_id, *restrictions)
        if passes[restrictions]:
            usable[name] = tool
    return usable


def _operations(usable: Mapping[str, Tool], source: str) -> list[Tool]:
    """What the doors of ``source`` lead to."""
    return [t for t in usable.values() if t.source == source and not t.catalogue]


async def offer(inp: TurnInput) -> tuple[Tool, ...]:
    """The tools to declare for an answer."""
    async with get_sessionmaker()() as db:
        try:
            now_inp, granted = await pipeline.as_of_now(db, inp)
        except pipeline.AskerRevoked:  # the barrier ends the answer
            return ()
        usable = await _usable(db, now_inp, granted)
    # The doors to a catalogue only when there is something behind them.
    behind = {t.source for t in usable.values() if not t.declared}
    return tuple(
        t for t in usable.values() if t.declared and (not t.catalogue or t.source in behind)
    )


def declaration_tokens(tools: Sequence[Tool]) -> int:
    """What declaring the tools takes of the context, their note included."""
    if not tools:
        return 0
    declared = json.dumps([t.declaration() for t in tools], ensure_ascii=False)
    return estimate_tokens(declared) + estimate_tokens(prompt.TOOLS_NOTE)


# --- arguments -------------------------------------------------------------------------


def _clean(value: Any) -> Any:
    """``value`` without what a database cannot hold: NUL and lone surrogates."""
    if isinstance(value, str):
        return value.replace("\x00", "").encode("utf-8", "ignore").decode("utf-8")
    if isinstance(value, dict):
        return {str(_clean(k)): _clean(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_clean(v) for v in value]
    return value


def _hides_text(value: Any) -> bool:
    """Whether a text in ``value`` holds characters a person would not see."""
    if isinstance(value, str):
        return any(ch in prompt.INVISIBLE or (ch < " " and ch not in "\t\n\r") for ch in value)
    if isinstance(value, dict):
        return any(_hides_text(k) or _hides_text(v) for k, v in value.items())
    return isinstance(value, list) and any(_hides_text(v) for v in value)


def _problem(call: ToolCall, tool: Tool, arguments: dict[str, Any]) -> str | None:
    """Why the arguments cannot be used."""
    if call.invalid_arguments is not None:
        return "The arguments are not a valid JSON object."
    try:
        if len(json.dumps(arguments, allow_nan=False)) > MAX_ARGUMENTS_CHARS:
            return "The arguments are too long."
    except ValueError:
        return "The arguments hold a number that is not valid."
    if wrong := schema.problems(arguments, tool.parameters):
        return "The arguments do not fit the tool: " + "; ".join(wrong) + "."
    if tool.kind is ToolKind.WRITE and _hides_text(arguments):
        return "The arguments hold invisible characters."
    return None


# --- running ---------------------------------------------------------------------------


@dataclass(slots=True)
class _Rendered:
    text: str
    items: list[Item] = field(default_factory=list)
    truncated: bool = False


def _target(tool: Tool | None) -> dict[str, str | None]:
    """The request a call of ``tool`` is, for its record."""
    method, template = (None, None) if tool is None or tool.http is None else tool.http
    return {"http_method": method, "http_template": template}


class ToolRunner:
    def __init__(
        self,
        inp: TurnInput,
        message_id: uuid.UUID,
        tools: Sequence[Tool],
        items: list[Item],
        clock: Clock,
        send: Send,
        *,
        claim: uuid.UUID | None = None,
        before: Calls | None = None,
    ) -> None:
        # ``before``: what the calls made before an interruption leave to these.
        before = before or Calls()
        self.claim = claim
        self.inp = inp
        self.message_id = message_id
        self.offered = {tool.name: tool for tool in tools}
        # Those of the assembled context: what a tool finds is added.
        self.items = items
        self.clock = clock
        self.send = send
        # Behind the results so far: every document, and the calls with restrictions of
        # their own.
        self.documents: set[uuid.UUID] = before.documents
        self.calls: set[uuid.UUID] = before.restricted
        # Tools (title by name) whose result was left out for the provider.
        self.blocked: dict[str, str] = before.blocked
        # Seconds this process spent waiting for people.
        self.paused = 0.0
        self.looping = before.looping
        self._waited = timedelta(seconds=before.waited)
        # No time is left to wait for people.
        self.waited_out = self._waited >= self._most_waiting()
        self._questions = before.questions
        # Tokens the results may still take, set by the loop before each step.
        self.room = 0
        self._seen: Counter[tuple[str, str]] = before.seen

    async def run(
        self,
        step: int,
        calls: Sequence[ToolCall],
        known: Mapping[int, ToolCallRecord] | None = None,
    ) -> list[ToolResult]:
        """Carry out the calls of a step, in order. One result for each, whatever happens.
        ``known``: the calls recorded before an interruption, by position."""
        results: list[ToolResult] = []
        for ordinal, call in enumerate(calls, start=1):
            row = (known or {}).get(ordinal)
            if row is None:
                text, failed = await self._one(step, ordinal, call)
            else:
                text, failed = await self._take_up(step, row)
            self.room -= estimate_tokens(text)
            results.append(ToolResult(call.id, call.name, text, failed))
        return results

    async def _one(self, step: int, ordinal: int, call: ToolCall) -> tuple[str, bool]:
        tool = self.offered.get(call.name)
        arguments = _clean(call.arguments)
        refused: tuple[str, str] | None = None
        if ordinal > (most := instance_settings.effective().tool_calls_per_step):
            refused = ("too_many_calls", f"Not carried out: at most {most} calls in one step.")
        elif tool is None:
            refused = ("unknown_tool", "There is no tool with that name.")
        elif (problem := _problem(call, tool, arguments)) is not None:
            refused = ("invalid_arguments", problem)
        if refused is not None:
            storable = self._storable(arguments)
            return await self._refuse(step, ordinal, call.name, tool, storable, *refused)
        assert tool is not None  # noqa: S101 - refused above
        if tool.catalogue == catalogue.CALL:
            # From here on the call is one of the tool it names, and of nothing else.
            name, inner = catalogue.target(arguments)
            found = await self._behind(tool.source, name)
            if found is None:
                message = "There is no such operation, or it may not be used here."
                return await self._refuse(
                    step, ordinal, tool.name, tool, arguments, "unknown_operation", message
                )
            tool, arguments = found, inner
            call = replace(call, name=tool.name, arguments=inner)
            if (problem := _problem(call, tool, arguments)) is not None:
                storable = self._storable(arguments)
                return await self._refuse(
                    step, ordinal, tool.name, tool, storable, "invalid_arguments", problem
                )
        key = (tool.name, fingerprint(arguments))
        self._seen[key] += 1
        if self._seen[key] >= SAME_CALL_LIMIT:
            self.looping = True
            message = "Not carried out: this very call was made before, with the same result."
            return await self._refuse(step, ordinal, tool.name, tool, arguments, "loop", message)
        now_inp, current = await self._current(tool.name)
        if current is None:
            message = "The tool is not available any more."
            return await self._refuse(
                step, ordinal, tool.name, tool, arguments, "not_available", message
            )
        # What runs is the tool as it is now, also when it changed since it was declared.
        if (problem := _problem(call, current, arguments)) is not None:
            return await self._refuse(
                step, ordinal, tool.name, current, arguments, "invalid_arguments", problem
            )
        tool = current
        if tool.name == builtin.ASK and tool.handler is None:
            return await self._ask(step, ordinal, tool, arguments)
        if tool.kind is ToolKind.WRITE:
            return await self._write(step, ordinal, tool, arguments)
        call_id, stored = await self._record(
            step, ordinal, tool, arguments, CallStatus.RUNNING, started_at=self.clock.now()
        )
        await self.send("run", {})
        return await self._execute(call_id, step, tool, stored, now_inp)

    async def _take_up(self, step: int, row: ToolCallRecord) -> tuple[str, bool]:
        """Go on with a call from where an interruption left it. One that ended keeps its
        result; a read is made again; a write that had begun is ``effect_unknown`` and is not;
        one that waits goes on waiting, and a decision taken meanwhile counts."""
        status = CallStatus(row.status)
        cut_off = status is CallStatus.RUNNING or (
            status is CallStatus.CANCELLED and row.error == store.ERROR_INTERRUPTED
        )
        if row.result_text and not cut_off and status.value not in OPEN:
            return row.result_text, status is not CallStatus.DONE
        if row.kind == ToolKind.WRITE.value and cut_off:
            async with get_sessionmaker()() as db:
                await store.hold(db, self.message_id, self.claim)
                now = self.clock.now()
                text = await store.effect_unknown(db, self.message_id, row.id, row.tool, now)
                await db.commit()
            await self.send("run", {})
            return text, True
        now_inp, current = await self._current(row.tool)
        # As it was asked for: whether it still is that is decided before it runs.
        tool = current or Tool(
            name=row.tool,
            title=row.title,
            description="",
            parameters={},
            kind=ToolKind(row.kind),
            permission=row.permission,
            handler=None,
        )
        arguments = dict(row.arguments)
        if row.question is not None:
            return await self._reply(row.id, tool, began=row.requested_at)
        if row.kind == ToolKind.WRITE.value:
            asks = row.decision not in (CallDecision.SAFE.value, CallDecision.REMEMBERED.value)
            began: datetime | None = row.requested_at
            if status is CallStatus.APPROVED:
                if current is None:
                    return await self._gone(row.id, tool)
                # What allowed it is looked at again, as of now.
                if asks:
                    allowed = await self._still_approved(row)
                else:
                    allowed = await self._allowed_already(tool, arguments) is not None
                    began = None
                if not allowed:
                    asks, began = True, None
                    status, values = (
                        CallStatus.AWAITING_CONFIRMATION,
                        {"expires_at": self._expiry()},
                    )
                    if not await self._ask_again(row.id, tool, status, values):
                        return await self._gone(row.id, tool)
            # Asked again, it is asked as it is now.
            shown = tool.fingerprint if asks and began is None else row.fingerprint
            return await self._carry_out(
                row.id, step, tool, shown, arguments, asks=asks, began=began
            )
        if current is None or current.kind.value != row.kind:
            return await self._gone(row.id, tool)
        async with get_sessionmaker()() as db:
            await store.hold(db, self.message_id, self.claim, begins=True)
            await runs.change_call(
                db,
                row.id,
                [status],
                status=CallStatus.RUNNING.value,
                started_at=self.clock.now(),
                completed_at=None,
                error=None,
            )
            await db.commit()
        await self.send("run", {})
        return await self._execute(row.id, step, current, arguments, now_inp)

    async def _still_approved(self, row: ToolCallRecord) -> bool:
        """Whether what a person allowed before an interruption still stands: in time, and by
        somebody who may still allow it."""
        if row.decided_by is None or row.expires_at is None or row.expires_at <= self.clock.now():
            return False
        async with get_sessionmaker()() as db:
            return await runs.may_approve(
                db, self.inp.session_id, row.decided_by, row.permission or None
            )

    async def _gone(self, call_id: uuid.UUID, tool: Tool) -> tuple[str, bool]:
        message = "Not carried out: the tool changed or is not available any more."
        text = prompt.tool_result(tool.name, message, error="true")
        async with get_sessionmaker()() as db:
            await store.hold(db, self.message_id, self.claim)
            # Also one that was closed when the answer was interrupted.
            await runs.change_call(
                db, call_id, [CallStatus.CANCELLED], status=CallStatus.RUNNING.value
            )
            await self._finish(call_id, tool, CallStatus.FAILED, text, db=db, error="not_available")
            await db.commit()
        await self.send("run", {})
        return text, True

    @staticmethod
    def _storable(arguments: dict[str, Any]) -> dict[str, Any]:
        try:
            short = len(json.dumps(arguments, allow_nan=False)) <= MAX_ARGUMENTS_CHARS
        except ValueError:
            short = False
        return arguments if short else {}

    async def _current(self, name: str) -> tuple[TurnInput, Tool | None]:
        """The runner's rights now, and the tool of that name as it is now, if they may still
        use it. ``AskerRevoked`` ends the run."""
        async with get_sessionmaker()() as db:
            now_inp, granted = await pipeline.as_of_now(db, self.inp)
            return now_inp, (await _usable(db, now_inp, granted)).get(name)

    async def _behind(self, source: str, name: str) -> Tool | None:
        """The operation ``name`` of ``source``, if the runner may use it now."""
        async with get_sessionmaker()() as db:
            now_inp, granted = await pipeline.as_of_now(db, self.inp)
            usable = await _usable(db, now_inp, granted)
        return next((t for t in _operations(usable, source) if t.name == name), None)

    async def _find(self, source: str, query: str) -> ToolOutput:
        async with get_sessionmaker()() as db:
            now_inp, granted = await pipeline.as_of_now(db, self.inp)
            usable = await _usable(db, now_inp, granted)
        operations = _operations(usable, source)
        found = catalogue.search(operations, query)
        text = catalogue.describe(found, len(operations))
        return ToolOutput(text, summary=f"{len(found)} operations found")

    # recording

    async def _record(
        self,
        step: int,
        ordinal: int,
        tool: Tool,
        arguments: dict[str, Any],
        status: CallStatus,
        **values: Any,
    ) -> tuple[uuid.UUID, dict[str, Any]]:
        """Store a call. Returns its id and the arguments as they are stored: the only ones
        used from here on, and the ones the hash is of."""
        async with get_sessionmaker()() as db:
            await store.hold(db, self.message_id, self.claim, begins=True)
            row = ToolCallRecord(
                message_id=self.message_id,
                step=step,
                ordinal=ordinal,
                tool=tool.name,
                title=tool.shown,
                kind=tool.kind.value,
                permission=tool.permission,
                destructive=tool.destructive,
                arguments=arguments,
                fingerprint=tool.fingerprint,
                **_target(tool),
                status=status.value,
                requested_at=self.clock.now(),
                **values,
            )
            db.add(row)
            await db.flush()
            await db.refresh(row, ["id", "arguments"])
            stored = dict(row.arguments)
            row.arguments_hash = fingerprint(stored)
            call_id = row.id
            await self._tell_people(db, status)
            await db.commit()
        return call_id, stored

    async def _tell_people(self, db: AsyncSession, status: CallStatus) -> None:
        """A run nobody is watching (a playbook asked) waits for somebody."""
        if status.value not in WAITING:
            return
        await notify.guarded(
            db,
            "of a waiting run",
            lambda: notify.run_waits(
                db,
                session_id=self.inp.session_id,
                message_id=self.message_id,
                for_answer=status is CallStatus.AWAITING_ANSWER,
            ),
        )

    async def _refuse(
        self,
        step: int,
        ordinal: int,
        name: str,
        tool: Tool | None,
        arguments: dict[str, Any],
        code: str,
        message: str,
    ) -> tuple[str, bool]:
        """Record a call that is not carried out, and tell the model why."""
        shown = model_calls.clean_text(name, one_line=True)[:64] or "unknown"
        text = prompt.tool_result(shown, prompt.escape_text(message), error="true")
        now = self.clock.now()
        async with get_sessionmaker()() as db:
            await store.hold(db, self.message_id, self.claim)
            db.add(
                ToolCallRecord(
                    message_id=self.message_id,
                    step=step,
                    ordinal=ordinal,
                    tool=shown,
                    title=tool.shown if tool is not None else "",
                    kind=tool.kind.value if tool is not None else ToolKind.READ.value,
                    permission=tool.permission if tool is not None else "",
                    destructive=tool is not None and tool.destructive,
                    arguments=arguments,
                    arguments_hash=fingerprint(arguments),
                    fingerprint=tool.fingerprint if tool is not None else "",
                    **_target(tool),
                    status=CallStatus.FAILED.value,
                    error=code,
                    result_text=text,
                    requested_at=now,
                    completed_at=now,
                )
            )
            await db.commit()
        await self.send("run", {})
        return text, True

    async def _finish(
        self,
        call_id: uuid.UUID,
        tool: Tool,
        status: CallStatus,
        text: str,
        *,
        db: AsyncSession | None = None,
        **values: object,
    ) -> None:
        """Close a call with its result, in ``db``'s transaction (or one of its own)."""
        if db is None:
            async with get_sessionmaker()() as own:
                await self._finish(call_id, tool, status, text, db=own, **values)
                await own.commit()
            return
        await store.hold(db, self.message_id, self.claim)
        await runs.change_call(
            db,
            call_id,
            [CallStatus(s) for s in OPEN],
            status=status.value,
            result_text=text,
            completed_at=self.clock.now(),
            **values,
        )
        if tool.kind is ToolKind.WRITE and status is not CallStatus.DENIED:
            await self._audit(
                db,
                AuditAction.TOOL_CALL_FINISHED,
                call_id,
                tool,
                {
                    "status": status.value,
                    **({"error": values["error"]} if "error" in values else {}),
                },
            )

    async def _audit(
        self,
        db: AsyncSession,
        action: AuditAction,
        call_id: uuid.UUID,
        tool: Tool,
        details: Mapping[str, object],
        *,
        actor: bool = True,
    ) -> None:
        audit.record(
            db,
            await db.get(User, self.inp.asker_id) if actor else None,
            action,
            AuditTarget.TOOL_CALL,
            call_id,
            {
                "session_id": str(self.inp.session_id),
                "message_id": str(self.message_id),
                "tool": tool.name,
                **details,
            },
            at=self.clock.now(),
            personal=not self.inp.session_shared,
            api_key_public_id=self.inp.api_key.public_id if self.inp.api_key else None,
        )

    # waiting for people

    async def _wait(
        self,
        call_id: uuid.UUID,
        tool: Tool,
        waiting: CallStatus,
        began: datetime | None = None,
    ) -> tuple[ToolCallRecord, str]:
        """Wait until somebody decides, or the time is over. Returns the call and the name of
        who decided. ``AskerRevoked`` as soon as the runner loses access. ``began``: it waits
        since then, not since now."""
        started, began = time.monotonic(), began or self.clock.now()
        ended: datetime | None = None
        event = runs.waiting(call_id)
        await self.send("run", {})
        try:
            while True:
                async with get_sessionmaker()() as db:
                    await pipeline.as_of_now(db, self.inp)
                    row, name = (
                        await db.execute(
                            # access: internal — the call this very run waits for
                            select(ToolCallRecord, User.display_name)
                            .outerjoin(User, User.id == ToolCallRecord.decided_by)
                            .where(ToolCallRecord.id == call_id)
                        )
                    ).one()
                if row.status != waiting.value:
                    ended = row.decided_at
                    await self.send("run", {})
                    return row, name or ""
                now = self.clock.now()
                if row.expires_at is not None and row.expires_at <= now:
                    await self._expire(call_id, tool, waiting, now)
                    continue
                with anyio.move_on_after(POLL_SECONDS):
                    await event.wait()
                    event.clear()
        finally:
            runs.done_waiting(call_id)
            self.paused += time.monotonic() - started
            self._waited += max((ended or self.clock.now()) - began, timedelta())
            self.waited_out = self._waited >= self._most_waiting()

    async def _expire(
        self, call_id: uuid.UUID, tool: Tool, waiting: CallStatus, now: datetime
    ) -> None:
        """Nobody decided in time: a confirmation is refused, a question goes unanswered."""
        asked = waiting is CallStatus.AWAITING_ANSWER
        async with get_sessionmaker()() as db:
            await store.hold(db, self.message_id, self.claim)
            changed = await runs.change_call(
                db,
                call_id,
                [waiting],
                status=(CallStatus.CANCELLED if asked else CallStatus.DENIED).value,
                decision=CallDecision.EXPIRED.value,
                decided_at=now,
            )
            if changed:
                await self._audit(
                    db,
                    AuditAction.TOOL_CALL_UNANSWERED if asked else AuditAction.TOOL_CALL_DENIED,
                    call_id,
                    tool,
                    {"decision": CallDecision.EXPIRED.value},
                    actor=False,
                )
            await db.commit()

    @staticmethod
    def _most_waiting() -> timedelta:
        return timedelta(hours=instance_settings.effective().run_max_wait_hours)

    def _expiry(self) -> datetime:
        """When a call that waits from now on expires: with the time of the run, at the
        latest."""
        hours = timedelta(hours=instance_settings.effective().tool_confirmation_hours)
        left = max(self._most_waiting() - self._waited, timedelta())
        return self.clock.now() + min(hours, left)

    async def _ask(
        self, step: int, ordinal: int, tool: Tool, arguments: dict[str, Any]
    ) -> tuple[str, bool]:
        self._questions += 1
        if self._questions > MAX_QUESTIONS:
            message = f"Not asked: at most {MAX_QUESTIONS} questions in one answer."
            return await self._refuse(
                step, ordinal, tool.name, tool, arguments, "too_many_questions", message
            )
        question = {
            "question": model_calls.clean_text(str(arguments["question"])),
            "options": [
                model_calls.clean_text(str(o), one_line=True) for o in arguments["options"]
            ],
        }
        call_id, _ = await self._record(
            step,
            ordinal,
            tool,
            arguments,
            CallStatus.AWAITING_ANSWER,
            question=question,
            expires_at=self._expiry(),
        )
        return await self._reply(call_id, tool)

    async def _reply(
        self, call_id: uuid.UUID, tool: Tool, began: datetime | None = None
    ) -> tuple[str, bool]:
        """Wait for the reply to a question, and give it to the model."""
        row, name = await self._wait(call_id, tool, CallStatus.AWAITING_ANSWER, began)
        if row.decision not in (CallDecision.ANSWER.value, CallDecision.PLAYBOOK.value):
            message = "Nobody replied in time. Go on without the reply, and say what is missing."
            text = prompt.tool_result(tool.name, message, error="true")
            async with get_sessionmaker()() as db:
                await runs.change_call(
                    db,
                    call_id,
                    [CallStatus.CANCELLED],
                    result_text=text,
                    error="expired",
                    completed_at=self.clock.now(),
                )
                await db.commit()
            await self.send("run", {})
            return text, True
        reply = prompt.escape_text(row.decision_note or "")
        if row.decision == CallDecision.PLAYBOOK.value:
            text = prompt.tool_result(tool.name, reply, answered_by="playbook")
        else:
            text = prompt.tool_result(
                tool.name, reply, answered_by="person", replied_by=name or "unknown"
            )
        await self._finish(call_id, tool, CallStatus.DONE, text, summary="Answered")
        await self.send("run", {})
        return text, False

    async def _allowed_already(
        self, tool: Tool, arguments: dict[str, Any]
    ) -> dict[str, Any] | None:
        """What allows the call without asking anybody; None: a person has to."""
        async with get_sessionmaker()() as db:
            if await runs.effect_unknown(db, self.inp.session_id, tool, arguments):
                return None
            now = self.clock.now()
            if runs.is_safe(tool, (await runs.tool_settings(db)).get(tool.name)):
                return {"decision": CallDecision.SAFE.value, "decided_at": now}
            if self.inp.unattended:
                # An approval was given for what people ask in the session, not for what a
                # playbook makes of it with nobody there.
                return None
            known = await runs.approval_of(db, self.inp.session_id, tool)
        if known is None:
            return None
        return {
            "decision": CallDecision.REMEMBERED.value,
            "decided_by": known.approved_by,
            "decided_at": now,
        }

    async def _write(
        self, step: int, ordinal: int, tool: Tool, arguments: dict[str, Any]
    ) -> tuple[str, bool]:
        allowed = await self._allowed_already(tool, arguments)
        values = allowed or {"expires_at": self._expiry()}
        status = CallStatus.APPROVED if allowed else CallStatus.AWAITING_CONFIRMATION
        call_id, _ = await self._record(step, ordinal, tool, arguments, status, **values)
        return await self._carry_out(
            call_id, step, tool, tool.fingerprint, arguments, asks=allowed is None
        )

    async def _carry_out(
        self,
        call_id: uuid.UUID,
        step: int,
        tool: Tool,
        shown: str,
        arguments: dict[str, Any],
        *,
        asks: bool,
        began: datetime | None = None,
    ) -> tuple[str, bool]:
        """Make a recorded write call, once a person allowed it if one has to (``asks``).
        ``shown``: the fingerprint of the definition it was asked, or allowed, with."""
        stored: dict[str, Any] | None = None
        while True:
            called = tool.name
            if asks:
                row, name = await self._wait(call_id, tool, CallStatus.AWAITING_CONFIRMATION, began)
                began = None
                if row.status != CallStatus.APPROVED.value:
                    return await self._denied(row, tool, name)
                # A refresh may have given the operation another name meanwhile.
                called = row.tool
            now_inp, current = await self._current(called)
            if current is None:
                break
            if current.fingerprint == shown:
                stored = await self._start(call_id, current)
                break
            # Not what was allowed. The arguments stay the ones of the call.
            if schema.problems(arguments, current.parameters):
                break
            tool, shown = current, current.fingerprint
            allowed = await self._allowed_already(tool, arguments)
            values = allowed or {"expires_at": self._expiry()}
            status = CallStatus.APPROVED if allowed else CallStatus.AWAITING_CONFIRMATION
            if not await self._ask_again(call_id, tool, status, values):
                break
            asks = allowed is None
        if stored is None or current is None:
            return await self._gone(call_id, tool)
        await self.send("run", {})
        return await self._execute(call_id, step, current, stored, now_inp)

    async def _ask_again(
        self, call_id: uuid.UUID, tool: Tool, status: CallStatus, values: Mapping[str, Any]
    ) -> bool:
        """The tool changed after its call was allowed: the call stands as a new one of the
        tool as it is now. False: it was closed meanwhile."""
        async with get_sessionmaker()() as db:
            await store.hold(db, self.message_id, self.claim, begins=True)
            changed = await runs.change_call(
                db,
                call_id,
                [CallStatus.APPROVED],
                **{
                    "status": status.value,
                    "title": tool.shown,
                    "permission": tool.permission,
                    "destructive": tool.destructive,
                    "fingerprint": tool.fingerprint,
                    **_target(tool),
                    "decision": None,
                    "decided_by": None,
                    "decided_at": None,
                    "decision_note": None,
                    "expires_at": None,
                    **values,
                },
            )
            if changed:
                await self._tell_people(db, status)
            await db.commit()
        return changed

    async def _denied(self, row: ToolCallRecord, tool: Tool, name: str) -> tuple[str, bool]:
        if row.decision == CallDecision.EXPIRED.value:
            message = "Not carried out: nobody confirmed the call in time."
        else:
            message = "Not carried out: a person refused the call. Do not try it again as it is."
            if row.decision_note:
                message += f"\nTheir note: {row.decision_note}"
        text = prompt.tool_result(
            tool.name, prompt.escape_text(message), denied="true", replied_by=name
        )
        async with get_sessionmaker()() as db:
            await runs.change_call(
                db,
                row.id,
                [CallStatus.DENIED],
                result_text=text,
                completed_at=self.clock.now(),
            )
            await db.commit()
        await self.send("run", {})
        return text, True

    async def _start(self, call_id: uuid.UUID, tool: Tool) -> dict[str, Any] | None:
        """Mark a confirmed call as running and audit it, before it has any effect. Returns
        the stored arguments; None when they are not the ones that were confirmed.
        ``Superseded``, and nothing runs, when another process goes on with the answer;
        ``StopRequested`` when somebody stopped it."""
        async with get_sessionmaker()() as db:
            await store.hold(db, self.message_id, self.claim, begins=True)
            row = (
                await db.execute(
                    # access: internal — the call about to run, for the one who runs it
                    select(ToolCallRecord).where(ToolCallRecord.id == call_id).with_for_update()
                )
            ).scalar_one()
            if (
                row.status != CallStatus.APPROVED.value
                or row.fingerprint != tool.fingerprint
                or row.arguments_hash != fingerprint(row.arguments)
            ):
                return None
            row.status, row.started_at = CallStatus.RUNNING.value, self.clock.now()
            arguments = dict(row.arguments)
            await self._audit(
                db,
                AuditAction.TOOL_CALL_EXECUTED,
                call_id,
                tool,
                {
                    "arguments_hash": row.arguments_hash,
                    "decision": row.decision,
                    "decided_by": None if row.decided_by is None else str(row.decided_by),
                },
            )
            await db.commit()
        return arguments

    # results

    async def _execute(
        self, call_id: uuid.UUID, step: int, tool: Tool, arguments: dict[str, Any], inp: TurnInput
    ) -> tuple[str, bool]:
        async with get_sessionmaker()() as db:
            _, granted = await pipeline.as_of_now(db, self.inp)
        ctx = ToolContext(inp, self.message_id, call_id, step, self.clock.now(), granted)
        writes = tool.kind is ToolKind.WRITE
        unknown = CallStatus.EFFECT_UNKNOWN if writes else CallStatus.FAILED
        try:
            with anyio.fail_after(instance_settings.effective().tool_timeout_seconds):
                if tool.catalogue == catalogue.FIND:
                    output = await self._find(tool.source, str(arguments["query"]))
                else:
                    assert tool.handler is not None  # noqa: S101 - handled in ``_one``
                    output = await tool.handler(ctx, arguments)
        except pipeline.AskerRevoked:
            raise
        except ToolFailed as exc:
            status = unknown if isinstance(exc, EffectUnknown) else CallStatus.FAILED
            return await self._fail(call_id, tool, status, exc)
        except TimeoutError:
            failure = ToolFailed("timeout", "The tool did not answer in time.")
            return await self._fail(call_id, tool, unknown, failure)
        except Exception as exc:
            log.warning("Tool %s failed: %s", tool.name, type(exc).__name__)
            return await self._fail(
                call_id, tool, unknown, ToolFailed("failed", "The tool failed.")
            )
        try:
            text = await self._deliver(call_id, step, tool, output)
        except pipeline.AskerRevoked:
            raise
        except ToolFailed as exc:
            return await self._fail(call_id, tool, unknown, exc)
        except Exception as exc:
            log.warning("Result of tool %s lost: %s", tool.name, type(exc).__name__)
            lost = ToolFailed("not_recorded", "The result of the tool could not be recorded.")
            return await self._fail(call_id, tool, unknown, lost)
        await self.send("run", {})
        return text, False

    async def _fail(
        self, call_id: uuid.UUID, tool: Tool, status: CallStatus, failure: ToolFailed
    ) -> tuple[str, bool]:
        """Record a call that failed. What the tool said may come from an outside system: it
        has the restrictions of a result, and is checked like one."""
        tlp = _strictest(tool.result_tlp, failure.tlp)
        providers = _both(tool.allowed_providers, failure.providers)
        async with get_sessionmaker()() as db:
            inp, _ = await pipeline.as_of_now(db, self.inp)
            allowed = await self._may_receive(db, inp, tool, tlp, providers)
            message = failure.message if allowed else BLOCKED
            body = context._cut(message, self._cap() // 4, estimate_tokens)
            if status is CallStatus.EFFECT_UNKNOWN:
                body += "\n" + UNKNOWN_EFFECT
            text = prompt.tool_result(tool.name, body, error="true")
            await self._finish(
                call_id,
                tool,
                status,
                text,
                db=db,
                error=failure.code,
                result_tlp=tlp,
                result_providers=None if providers is None else sorted(providers),
                at_field_blocked=not allowed,
            )
            restricted = allowed and (tlp is not None or providers is not None)
            if restricted:
                await tool_provenance.add(db, self.message_id, [call_id])
            if not allowed:
                await self._audit_blocked(db, call_id, tool, inp.provider_id)
            await db.commit()
        if restricted:
            self.calls.add(call_id)
        if not allowed:
            self.blocked[tool.name] = tool.shown
        await self.send("run", {})
        return text, True

    @staticmethod
    async def _may_receive(
        db: AsyncSession,
        inp: TurnInput,
        tool: Tool,
        tlp: str | None,
        providers: frozenset[str] | None,
    ) -> bool:
        """Whether the provider of the answer may receive a result with these restrictions."""
        if _undeclared(tool):
            return False
        return await _provider_allowed(db, inp.provider_id, tlp, providers)

    async def _audit_blocked(
        self, db: AsyncSession, call_id: uuid.UUID, tool: Tool, provider_id: str
    ) -> None:
        await self._audit(
            db, AuditAction.AT_FIELD_BLOCKED, call_id, tool, {"provider": provider_id}
        )

    def _cap(self) -> int:
        """Characters the next result may take."""
        most = instance_settings.effective().tool_result_max_chars
        return max(MIN_PASSAGE_CHARS, min(most, self.room * 4))

    async def _deliver(self, call_id: uuid.UUID, step: int, tool: Tool, output: ToolOutput) -> str:
        """Check a result against the AT Field as it is now, and store it with everything it
        is made of. Returns the text for the model."""
        tlp = _strictest(tool.result_tlp, output.tlp)
        providers = _both(tool.allowed_providers, output.providers)
        documents = output.document_ids | {p.passage.document_id for p in output.passages}
        async with get_sessionmaker()() as db:
            inp, _ = await pipeline.as_of_now(db, self.inp)
            if not await self._may_receive(db, inp, tool, tlp, providers):
                text = prompt.tool_result(tool.name, BLOCKED, withheld="true")
                await self._finish(
                    call_id,
                    tool,
                    CallStatus.DONE,
                    text,
                    db=db,
                    summary="Left out by the AT Field",
                    at_field_blocked=True,
                    result_tlp=tlp,
                )
                await self._audit_blocked(db, call_id, tool, inp.provider_id)
                await db.commit()
                self.blocked[tool.name] = tool.shown
                return text
            readable = await pipeline.fresh_access(
                db,
                inp.asker_id,
                inp.include_shared,
                documents,
                include_own_personal=inp.own_personal,
            )
            # Locked until the commit: a deletion waits, and then finds what is saved here.
            # access: internal — ids of the documents behind the result, checked just above
            held = await db.execute(
                select(Document.id)
                .where(Document.id.in_(documents), not_(access.emptied_document()))
                .order_by(Document.id)
                .with_for_update(read=True, key_share=True)
            )
            usable = {d for d, a in readable.items() if inp.provider_id in a.effective}
            if documents - (usable & set(held.scalars())):
                raise ToolFailed("not_available", "The result is not available any more.")
            rendered = self._render(step, tool, output)
            await self._finish(
                call_id,
                tool,
                CallStatus.DONE,
                rendered.text,
                db=db,
                summary=model_calls.clean_text(output.summary, one_line=True)[:500],
                truncated=rendered.truncated,
                result_tlp=tlp,
                result_providers=None if providers is None else sorted(providers),
                web_url=output.web_url,
                result_view=None if output.view is None else dict(output.view),
                found=None if self.claim is None else dump_items(rendered.items),
            )
            versions = {p.passage.document_id: p.passage.version_id for p in output.passages}
            await runs.add_documents(
                db, self.message_id, call_id, documents, {**output.versions, **versions}
            )
            restricted = tlp is not None or providers is not None
            if restricted:
                await tool_provenance.add(db, self.message_id, [call_id])
            await db.commit()
        self.items.extend(rendered.items)
        self.documents |= documents
        if restricted:
            self.calls.add(call_id)
        return rendered.text

    def _label(self, document_id: uuid.UUID, new: Mapping[uuid.UUID, str]) -> str:
        for item in self.items:
            if item.passage.document_id == document_id:
                return item.label
        if document_id in new:
            return new[document_id]
        used = [int(i.label[1:]) for i in self.items] + [int(label[1:]) for label in new.values()]
        return f"S{max(used, default=0) + 1}"

    def _render(self, step: int, tool: Tool, output: ToolOutput) -> _Rendered:
        """The text for the model, within the room there is, and the sources it adds."""
        room = self._cap()
        labels: dict[uuid.UUID, str] = {}
        sent = {i.passage.chunk_id for i in self.items if i.passage.chunk_id is not None}
        parts: list[str] = []
        items: list[Item] = []
        truncated = False
        if output.text:
            text = prompt.escape_text(output.text)
            if len(text) > room:
                text, truncated = context._cut(output.text, room // 4, estimate_tokens), True
            room -= len(text)
            parts.append(text)
        for found in output.passages:
            passage = found.passage
            label = self._label(passage.document_id, labels)
            labels[passage.document_id] = label

            def element(
                text: str | None,
                found: ToolPassage = found,
                label: str = label,
                cut: bool = False,
            ) -> str:
                attributes = dict(found.attributes)
                if cut:
                    attributes["part"] = "beginning"
                return prompt.tool_source(
                    label, found.passage.title, attributes, found.passage.heading_path, text
                )

            if passage.chunk_id is not None and passage.chunk_id in sent:
                parts.append(element(None))
                room -= len(parts[-1])
                continue
            content = prompt.escape_text(passage.text)
            rest = room - len(element("", cut=True))
            if rest < min(MIN_PASSAGE_CHARS, len(content)):
                truncated = True
                break
            cut = len(content) > rest
            if cut:
                content = context._cut(passage.text, max(1, rest // 4), estimate_tokens)
            truncated = truncated or cut or found.partial
            parts.append(element(content, cut=cut))
            room -= len(parts[-1])
            items.append(
                Item(
                    ordinal=len(self.items) + len(items),
                    label=label,
                    origin=ItemOrigin.RETRIEVED.value,
                    passage=passage,
                    content=content,
                    token_count=estimate_tokens(content),
                    step=step + 1,
                )
            )
        flag = {"truncated": "true"} if truncated else {}
        return _Rendered(prompt.tool_result(tool.name, "\n".join(parts), **flag), items, truncated)


def _strictest(*levels: str | None) -> str | None:
    known = [level for level in levels if level is not None]
    if not known:
        return None
    order = pipeline.TLP_SEVERITY
    # A level nobody knows counts as the strictest.
    return min((level if level in order else order[0] for level in known), key=order.index)


def _both(a: frozenset[str] | None, b: frozenset[str] | None) -> frozenset[str] | None:
    if a is None or b is None:
        return b if a is None else a
    return a & b
