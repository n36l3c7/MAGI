"""Run one chat turn: build the context, stream the answer, persist both.

An answer is one step or more. A step is one model call; when it ends with tool calls, they
are carried out (``tool_runner``) and their results are sent with everything before them, in
the next step. Each step is announced (``phase`` ``balthasar`` with its number, then
``tools`` while its calls run) and starts the text again: the answer is the text of the last
one. Before each step the access of the asker, the budget of the provider and the AT Field
of all the material are checked again. A limit (steps, time, context, a loop) closes the run
with one more step in which the model may not call tools; a budget that runs out ends it.
What a step was sent is the saved context, plus what is stored with the steps before it.

A turn runs on its own, not tied to the request that asked: events go to a ``TurnSink``
(the live hub), which fans them out to whoever is listening. Phases are streamed as they
start: ``melchior`` (search), ``at_field`` (collections left out for this provider;
older turns that do not fit are then summarized), ``balthasar`` (the second barrier and
the model). No database connection is held while waiting for the embedding model or the
provider: partial text and the final state are written in short transactions of their
own. The context actually sent is saved in the transaction that closes the answer,
whatever the outcome (complete, error or cancelled). The answer's provenance closure
(the documents of its context and of the history answers sent with it) is written as
soon as the context is assembled, before the provider is called: whatever text the row
ever holds, even after a crash, is covered by it. The sink then learns the assembled
context, so it can decide who may read the answer before any text.

An answer survives the process that writes it: each step is saved with what the next one is
built from (``checkpoint``). When the process stops cleanly the answer is left as it is
(``suspended``) and another process goes on from the last finished step (``Turn.resumed``),
with the same limits and every check made again. A step that had not ended keeps its row, as
interrupted, and is made again under the next number.
"""

import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from typing import Any, Protocol

import anyio
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar import at_field, catalog, costs
from magi.balthasar.at_field import ATFieldViolation
from magi.balthasar.dispatch import dispatch
from magi.balthasar.registry import ProviderLease, ProviderUnavailable, registry
from magi.balthasar.types import (
    TOOLS_UNSUPPORTED,
    ChatMessage,
    ChatRequest,
    ContextItem,
    Done,
    ModelInfo,
    ProviderError,
    ProviderPayload,
    TextDelta,
    TextReset,
    ToolCall,
    Usage,
)
from magi.casper import audit, budget, instance_settings, notify
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.clock import Clock
from magi.casper.models import Grounding, MessageStatus, RunLimit, User
from magi.db import get_sessionmaker
from magi.orchestrator import (
    attachments,
    checkpoint,
    pipeline,
    prompt,
    queries,
    runs,
    store,
    summary,
    tool_provenance,
    tool_runner,
)
from magi.orchestrator.checkpoint import message_tokens as _tokens
from magi.orchestrator.context import FileStatus
from magi.orchestrator.grounding import grounding_of
from magi.orchestrator.history import estimate_tokens
from magi.orchestrator.models import StepStatus
from magi.orchestrator.pipeline import PreparedContext, TurnInput
from magi.orchestrator.tool_runner import ToolRunner
from magi.orchestrator.tools import Tool

log = logging.getLogger(__name__)

# Partial text is written at most this often while streaming.
PERSIST_INTERVAL_SECONDS = 1.0

ERROR_MESSAGES: dict[str, str] = {
    "auth": "The provider rejected the configured credentials",
    "rate_limit": "The provider is rate limiting requests; try again later",
    "unavailable": "The provider is unavailable",
    "bad_request": "The provider rejected the request",
    "unknown": "The provider request failed",
    "at_field": "Some material may not be sent to this provider",
    "access_revoked": "You can no longer ask questions in this session",
    "internal": "The answer could not be completed",
    "budget_exceeded": "The monthly budget of this provider is exhausted",
    "no_answer": "The model ended without an answer",
    "interrupted": "The answer was interrupted",
}


def error_event(code: str) -> dict[str, str]:
    """The data of an ``error`` event, the same as that of ``answer.error``."""
    return {"code": code, "message": ERROR_MESSAGES.get(code, ERROR_MESSAGES["internal"])}


# Less room than this for tool results closes the run.
MIN_RESULTS_TOKENS = 500
_CLOSING = " Do not call any more tools: answer now with what you have, and say what is missing."
NOTICES: dict[RunLimit, str] = {
    RunLimit.STEPS: "The limit of steps of this answer is reached." + _CLOSING,
    RunLimit.TIME: "The time limit of this answer is reached." + _CLOSING,
    RunLimit.CONTEXT: "There is no more room for the results of tools." + _CLOSING,
    RunLimit.LOOP: "The same call was repeated with the same arguments." + _CLOSING,
    RunLimit.TOKENS: "The limit of tokens of this answer is reached." + _CLOSING,
    RunLimit.WAITING: "This answer has waited for people as long as it may." + _CLOSING,
}


class TurnSink(Protocol):
    """Receives the events of a turn: ``phase``, ``delta``, ``reset``, ``done`` and
    ``error`` with today's payloads, ``saved`` (``{}``) once the text so far is written,
    ``run`` (``{}``) once the state of the steps and of their tool calls changed (it is in the
    database, with the documents behind it), ``closed`` (``{"grounding"}``) once the answer row
    is closed, whatever the outcome, and the assembled context before generation."""

    async def publish(self, event: str, data: dict[str, Any]) -> None: ...

    async def context_ready(self, prepared: PreparedContext) -> None: ...


@dataclass
class Turn:
    session_id: uuid.UUID
    message_id: uuid.UUID
    lease: ProviderLease
    input: TurnInput
    clock: Clock
    heartbeat_seconds: float
    # Set once the answer is saved as complete: what the suggestions are made from.
    finished: "FinishedAnswer | None" = None
    # ``MessageRun.claim_id``: this process writes the answer as long as it holds it. None: the
    # answer has no such row.
    claim: uuid.UUID | None = None
    # The answer goes on from its steps.
    resumed: bool = False
    # The process is stopping: the answer is left for another one, not closed.
    suspended: bool = False
    # The answer is not this process's any more (suspended, or taken over): it did not end.
    left: bool = False

    @property
    def provider_id(self) -> str:
        return self.lease.config.id


@dataclass(frozen=True)
class FinishedAnswer:
    text: str
    # Provenance closure of the answer (``PreparedContext.provenance``).
    provenance: frozenset[uuid.UUID]
    # Whether it was given any reference material.
    has_material: bool
    # Closure of attachments of the answer (``PreparedContext.attachments``).
    attachments: frozenset[uuid.UUID] = frozenset()
    # Tool results with restrictions of their own behind it.
    calls: frozenset[uuid.UUID] = frozenset()


def _sum(*values: int | None) -> int | None:
    known = [v for v in values if v is not None]
    return sum(known) if known else None


@dataclass
class _Progress:
    # The text of the current step.
    parts: list[str] = field(default_factory=list)
    # What the current step used; ``spent``: the steps before it.
    step_usage: Usage | None = None
    spent: list[Usage] = field(default_factory=list)
    # Tokens of the steps so far, input and output: estimated for a provider that does not say.
    tokens: int = 0
    # The row of the usage ledger, once a step was accounted.
    usage_event: uuid.UUID | None = None
    step: int = 0
    # The tool calls of the current step.
    calls: list[ToolCall] = field(default_factory=list)
    payload: ProviderPayload | None = None
    # ``available`` or ``unsupported`` once tools were declared, or could not be.
    tools: str | None = None
    limit: RunLimit | None = None
    runner: ToolRunner | None = None
    stop_reason: str | None = None
    last_persist: float = field(default_factory=time.monotonic)
    context: PreparedContext | None = None
    # True once the request may have left (the AT Field check passed): from then on the
    # context is saved with the answer.
    dispatched: bool = False
    # Why the run stopped being this process's, or was told to stop.
    ended: "store.Superseded | store.StopRequested | None" = None
    blocked: ATFieldViolation | None = None
    cited: list[str] = field(default_factory=list)
    # The context (and audit event) are written once, with the first successful close.
    saved: bool = False
    # Computed from the text as saved when the answer closes.
    grounding: str | None = None
    # What the answer cost, a decimal number; None: no known price.
    cost: str | None = None
    # Review state of the cited documents, read when the answer is complete.
    reviews: dict[uuid.UUID, queries.ReviewDates] = field(default_factory=dict)
    # The cited documents the asker may still read, checked when the answer is saved. None
    # is named without it.
    readable: set[uuid.UUID] = field(default_factory=set)

    @property
    def text(self) -> str:
        return "".join(self.parts)

    @property
    def usage(self) -> Usage | None:
        """All the steps together."""
        used = [*self.spent, *([self.step_usage] if self.step_usage is not None else [])]
        if len(used) < 2:
            return used[0] if used else None
        return Usage(
            input_tokens=_sum(*(u.input_tokens for u in used)),
            output_tokens=_sum(*(u.output_tokens for u in used)),
            reasoning_tokens=_sum(*(u.reasoning_tokens for u in used)),
        )


async def _write_provenance(
    turn: Turn, prepared: PreparedContext, state: checkpoint.Resumed
) -> None:
    """Record the provenance closure before any text exists (fails the turn otherwise)."""
    async with get_sessionmaker()() as db:
        whole = await checkpoint.lock_documents(db, prepared)
        await store.hold(db, turn.message_id, turn.claim)
        await pipeline.add_provenance(db, turn.message_id, prepared.provenance)
        await attachments.add_provenance(db, turn.message_id, prepared.attachments)
        await tool_provenance.add(db, turn.message_id, prepared.past_calls)
        if state.prepared is None and whole:
            await checkpoint.save_base(db, turn.message_id, prepared)
        await db.commit()


async def _write_partial(turn: Turn, progress: _Progress) -> None:
    progress.last_persist = time.monotonic()
    async with get_sessionmaker()() as db:
        await store.hold(db, turn.message_id, turn.claim)
        await store.save_partial(db, turn.message_id, progress.text, turn.clock.now())
        await db.commit()


async def _record_extras(
    db: AsyncSession, turn: Turn, progress: _Progress, asker: User | None
) -> None:
    if progress.saved:
        return
    if progress.dispatched and progress.context is not None:
        await pipeline.add_context(db, progress.context, turn.message_id, progress.cited)
    if progress.blocked is not None:
        audit.record(
            db,
            asker,
            AuditAction.AT_FIELD_BLOCKED,
            AuditTarget.SESSION,
            turn.session_id,
            {
                "provider": progress.blocked.provider_id,
                "collection_ids": list(progress.blocked.collection_ids),
                **(
                    {"attachment_ids": list(progress.blocked.attachment_ids)}
                    if progress.blocked.attachment_ids
                    else {}
                ),
                "message_id": str(turn.message_id),
            },
            at=turn.clock.now(),
            # Private sessions: shown to the owner (the only one who can ask there) only
            # (sharing waits for the stream).
            personal=not turn.input.session_shared,
            api_key_public_id=turn.input.api_key.public_id if turn.input.api_key else None,
        )


def _grounding(progress: _Progress) -> str | None:
    """Grounding of the text as it is saved: citations count only when they match a
    label of the context actually sent. No text, no grounding."""
    text = progress.text
    if not text.strip():
        return None
    assembly = progress.context.assembly if progress.context is not None else None
    labels = assembly.labels() if assembly is not None else []
    label = grounding_of(text, prompt.parse_citations(text, labels))
    # Files were given and no source was: the answer is not "without sources" the way one
    # that ignored its sources is.
    if label == "none" and not labels and assembly is not None:
        if any(f.status in (FileStatus.SENT, FileStatus.CUT) for f in assembly.files):
            return Grounding.ATTACHMENTS.value
    return label


async def _close(
    turn: Turn,
    progress: _Progress,
    status: MessageStatus,
    error_kind: str | None,
    *,
    minimal: bool,
    extras: bool,
) -> None:
    usage = progress.usage
    async with get_sessionmaker()() as db:
        await store.hold(db, turn.message_id, turn.claim)
        await store.finalize(
            db,
            turn.message_id,
            status=status,
            content=progress.text.replace("\x00", "") if minimal else progress.text,
            now=turn.clock.now(),
            stop_reason=None if minimal else progress.stop_reason,
            input_tokens=None if minimal or not usage else usage.input_tokens,
            output_tokens=None if minimal or not usage else usage.output_tokens,
            reasoning_tokens=None if minimal or not usage else usage.reasoning_tokens,
            error_kind=(error_kind[:32] if error_kind else None) if minimal else error_kind,
            grounding=progress.grounding,
            tools=progress.tools,
            limit_reached=None if progress.limit is None else progress.limit.value,
            usage_event=progress.usage_event,
        )
        await _close_steps(db, turn, progress, status, error_kind, minimal=minimal)
        if extras:
            # The event's actor is whoever asked: their request was blocked.
            asker = await db.get(User, turn.input.asker_id) if progress.blocked else None
            await _record_extras(db, turn, progress, asker)
        await db.commit()
        if extras:
            progress.saved = True


_STEP_STATUS = {
    MessageStatus.COMPLETE: StepStatus.COMPLETE,
    MessageStatus.CANCELLED: StepStatus.CANCELLED,
}


async def _close_steps(
    db: AsyncSession,
    turn: Turn,
    progress: _Progress,
    status: MessageStatus,
    error_kind: str | None,
    *,
    minimal: bool,
) -> None:
    """The last step ends with the answer, and nothing of the run stays open."""
    step_status = _STEP_STATUS.get(status, StepStatus.ERROR)
    now = turn.clock.now()
    usage = None if minimal else progress.step_usage
    await runs.end_step(
        db,
        turn.message_id,
        progress.step,
        step_status,
        text=progress.text.replace("\x00", "") if minimal else progress.text,
        stop_reason=None if minimal else progress.stop_reason,
        error_kind=(error_kind[:32] if error_kind else None),
        input_tokens=None if usage is None else usage.input_tokens,
        output_tokens=None if usage is None else usage.output_tokens,
        reasoning_tokens=None if usage is None else usage.reasoning_tokens,
        completed_at=now,
    )
    await store.close_run(db, [turn.message_id], step_status, now, error=error_kind)


async def _finalize(
    turn: Turn, progress: _Progress, status: MessageStatus, error_kind: str | None = None
) -> MessageStatus:
    """Close the answer row, with the context sent and any audit event, in one
    transaction. If the database rejects a value, retry with minimal message data (the
    context still in the same transaction); if even that fails, close the row alone, and
    never as ``complete`` when the context of a dispatched request was lost: such an
    answer would enter history without a record of its sources."""
    progress.grounding = _grounding(progress)
    try:
        await _close(turn, progress, status, error_kind, minimal=False, extras=True)
        return status
    except store.Superseded:
        raise
    except Exception as exc:
        log.warning("Finalizing with full data failed (%s); retrying minimal", type(exc).__name__)
    try:
        await _close(turn, progress, status, error_kind, minimal=True, extras=True)
        return status
    except Exception as exc:
        log.warning("Saving the context failed (%s); closing the answer", type(exc).__name__)
    if progress.dispatched and not progress.saved:
        status, error_kind = MessageStatus.ERROR, "internal"
    await _close(turn, progress, status, error_kind, minimal=True, extras=False)
    return status


async def abort_turn(turn: Turn) -> None:
    """The turn was stopped before it ran: close the answer as cancelled (or leave it, when
    the process stops), release the lease."""
    try:
        await _stopped(turn, _Progress())
    finally:
        await turn.lease.release()


async def _heartbeat(turn: Turn, progress: _Progress, scope: anyio.CancelScope) -> None:
    """Keep the ``streaming`` row alive while the provider is quiet, so the stale-stream
    expiry never closes a healthy answer. Listeners get their own keep-alives. ``scope`` is
    cancelled when the answer is not this process's any more, or somebody stopped it."""
    interval = turn.heartbeat_seconds
    while True:
        await anyio.sleep(interval)
        now = time.monotonic()
        if now - progress.last_persist >= interval:
            progress.last_persist = now
            try:
                async with get_sessionmaker()() as db:
                    await store.hold(db, turn.message_id, turn.claim, begins=True)
                    await store.touch(db, turn.message_id, turn.clock.now())
                    await db.commit()
            except (store.Superseded, store.StopRequested) as exc:
                progress.ended = exc
                scope.cancel()
                return
            except Exception as exc:
                log.warning("Could not refresh a streaming message: %s", type(exc).__name__)


Send = Callable[[str, dict[str, Any]], Awaitable[None]]


async def _prepare(turn: Turn, send: Send, progress: _Progress) -> PreparedContext:
    """Phases ``melchior`` and ``at_field``: search and context assembly, with a summary of
    the older turns when they do not fit."""
    inp = turn.input
    query = pipeline.search_query(
        inp.question, inp.previous, instance_settings.effective().context_followup_words
    )
    vector, warnings = await pipeline.embed_query(query)
    await send(
        "phase",
        {
            "phase": "melchior",
            "warnings": list(warnings),
            # A shared session never uses personal documents.
            "personal_sources_disabled": not inp.own_personal,
        },
    )
    room = await pipeline.context_budget(turn.lease, inp.model, inp.max_tokens)
    tools, tool_tokens = await _offer(turn, progress, room)
    retrieval = await pipeline.retrieve(inp, query, vector, warnings)
    retrieval.tools, retrieval.tool_tokens = tools, tool_tokens
    await send(
        "phase",
        {
            "phase": "at_field",
            "excluded": retrieval.at_field_excluded,
            # A number only; who else may see it is decided by the live channel.
            "retrieved_count": len(retrieval.retrieved),
        },
    )
    assembly = pipeline.assemble(inp, retrieval, room)
    async with anyio.create_task_group() as tg:
        # A model may be writing the summary: the answer row must not look abandoned.
        tg.start_soon(_heartbeat, turn, progress, tg.cancel_scope)
        assembly = await summary.extend(
            inp, retrieval, assembly, turn.lease, room, turn.clock.now()
        )
        tg.cancel_scope.cancel()
    if progress.ended is not None:
        raise progress.ended
    return PreparedContext(inp, retrieval, assembly)


async def _restore(turn: Turn, send: Send, state: checkpoint.Resumed) -> PreparedContext:
    """The context of an answer that goes on from its steps, announced like a new one."""
    prepared = state.prepared
    assert prepared is not None  # noqa: S101 - a step finished
    await send(
        "phase",
        {
            "phase": "melchior",
            "warnings": list(prepared.retrieval.warnings),
            "personal_sources_disabled": not turn.input.own_personal,
        },
    )
    await send(
        "phase",
        {
            "phase": "at_field",
            "excluded": prepared.retrieval.at_field_excluded,
            "retrieved_count": len(prepared.retrieval.retrieved),
        },
    )
    return prepared


async def _take_up(turn: Turn, progress: _Progress) -> checkpoint.Resumed:
    """The state of the answer: nothing for a new one. For one that goes on, who asked must
    still be allowed to (``AskerRevoked``), and has the rights of now."""
    if not turn.resumed:
        return checkpoint.Resumed()
    tools = await tool_runner.offer(turn.input)
    async with get_sessionmaker()() as db:
        state = await checkpoint.restore(db, turn.message_id, turn.input, tools)
    progress.spent, progress.tokens = list(state.spent), state.tokens
    progress.usage_event = state.usage_event
    if state.prepared is not None:
        progress.tools = "available"
        # The steps before were sent with it: it is saved with the answer, however it ends.
        progress.context, progress.dispatched = state.prepared, True
    async with get_sessionmaker()() as db:
        turn.input, _ = await pipeline.as_of_now(db, turn.input)
    if state.prepared is not None:
        state.prepared.input = turn.input
    return state


async def _offer(turn: Turn, progress: _Progress, room: int) -> tuple[tuple[Tool, ...], int]:
    """The tools to declare, and the tokens they take. None for a model that cannot use
    them, nor when they would take too much of a small context."""
    info = await _model_info(turn)
    if info is not None and info.tools is False:
        progress.tools = "unsupported"
        return (), 0
    try:
        tools = await tool_runner.offer(turn.input)
    except Exception as exc:
        log.warning("No tools for an answer: %s", type(exc).__name__)
        return (), 0
    tokens = tool_runner.declaration_tokens(tools)
    if not tools or tokens > room * tool_runner.MAX_TOOLS_SHARE:
        return (), 0
    progress.tools = "available"
    return tools, tokens


async def _model_info(turn: Turn) -> ModelInfo | None:
    return await catalog.describe(
        turn.lease.config, turn.input.model, seconds=pipeline.MODEL_INFO_TIMEOUT_SECONDS
    )


async def _record_refusal(turn: Turn, model: str) -> None:
    """The model was offered tools and refused them: it is not offered them again. Never
    fails the answer."""
    try:
        async with get_sessionmaker()() as db:
            if not await catalog.record_tools_refused(db, turn.provider_id, model):
                return
            audit.record(
                db,
                None,
                AuditAction.PROVIDER_MODEL_UPDATED,
                AuditTarget.PROVIDER,
                turn.provider_id,
                {"model": model, "tools": False, "detected": True},
                at=turn.clock.now(),
            )
            await notify.guarded(
                db,
                "model without tools",
                lambda: notify.model_without_tools(db, provider_id=turn.provider_id, model=model),
            )
            await db.commit()
    except Exception as exc:
        log.warning("Could not record a model without tools: %s", type(exc).__name__)


async def _generate(
    turn: Turn,
    prepared: PreparedContext,
    send: Send,
    progress: _Progress,
    state: checkpoint.Resumed,
) -> None:
    """The steps of the answer, from ``state`` on. Raises on failure."""
    inp = turn.input
    info = await _model_info(turn)
    reasoning = inp.reasoning if info is not None and info.reasoning is True else "off"
    settings = instance_settings.effective()
    # How much the context may grow with the results of tools.
    most = max(settings.run_context_token_budget, prepared.assembly.budget)
    if info is not None and info.context_window:
        most = min(most, info.context_window - inp.max_tokens - settings.context_safety_margin)
    runner = progress.runner = ToolRunner(
        inp,
        turn.message_id,
        prepared.retrieval.tools,
        prepared.assembly.items,
        turn.clock,
        send,
        claim=turn.claim,
        before=state.calls,
    )
    started = time.monotonic() - state.active
    base = await attachments.with_images(prepared.assembly.messages, prepared.assembly.images)
    # What the steps so far added: only ever appended to.
    added: list[ChatMessage] = list(state.added)

    async def carry_out(step: int, spoken: ChatMessage, known: dict[int, Any]) -> None:
        """The calls of a finished step (``known``: those already recorded), and their
        results for the next one."""
        runner.room = (
            most - int(prepared.assembly.composition["total"]) - _tokens(added) - _tokens([spoken])
        )
        results = await runner.run(step, spoken.tool_calls, known)
        if runner.blocked:
            _report_blocked(prepared, runner.blocked)
        added.extend([spoken, ChatMessage("user", "", tool_results=tuple(results))])
        prepared.assembly.composition["tool_results"] = _tokens(added)

    if state.last is not None:
        # Before any call that was left: a run that could not go on makes none.
        await _check_carried(turn, prepared, runner, progress)
        await send("run", {})
        await send("phase", {"phase": "tools", "step": state.last.step})
        await carry_out(state.last.step, state.last.turn, state.last.known)
    step = state.step
    while True:
        limit: RunLimit | None = None
        if added:
            runner.room = most - int(prepared.assembly.composition["total"]) - _tokens(added)
            active = time.monotonic() - started - runner.paused
            # Steps that were cut off are not counted: they are made again.
            count = step - state.unfinished
            limit = state.limit or await _limit(turn, runner, count, active, progress.tokens)
        if step == state.step and state.unfinished and progress.tokens >= settings.run_token_budget:
            # The step cut off was already the last one its tokens allowed, or there is nothing
            # to conclude from: each interruption would add another one.
            progress.limit = RunLimit.TOKENS
            raise NoAnswer
        if added or turn.resumed:
            await budget.enforce(turn.provider_id, turn.clock.now())
        notice = "" if limit is None else prompt.run_notice(NOTICES[limit])
        if notice:
            added[-1] = replace(added[-1], content=notice)
        choice = "none" if limit is not None else "auto"
        await _begin_step(turn, progress, step, choice, notice, limit)
        if step > 1:
            await send("reset", {})
            await send("phase", {"phase": "balthasar", "step": step})
        await send("run", {})
        request = ChatRequest(
            model=inp.model,
            system=prepared.assembly.system,
            messages=[*base, *added],
            max_tokens=inp.max_tokens,
            reasoning=reasoning,
            tools=tuple(tool.spec for tool in prepared.retrieval.tools),
            tool_choice="none" if limit is not None else "auto",
        )
        # Last before sending: what is read here must be as fresh as it can be.
        await _renew_lease(turn)
        await _still_ours(turn)
        items = await pipeline.second_barrier(
            inp, prepared.assembly, runner.documents, runner.calls
        )
        progress.context = prepared
        progress.dispatched = True
        try:
            await _stream(turn, request, items, send, progress)
        except ATFieldViolation as exc:
            # Raised before anything of this step was sent.
            progress.dispatched = bool(added)
            progress.blocked = exc
            raise
        except ProviderError as exc:
            if exc.code != TOOLS_UNSUPPORTED or added or not request.tools or progress.text:
                raise
            # The same context without the tools: what they took is kept free, so nothing
            # enters that the provenance does not know.
            await _record_refusal(turn, inp.model)
            progress.tools = "unsupported"
            prepared.retrieval.tools = ()
            prepared.assembly = pipeline.assemble(inp, prepared.retrieval, prepared.assembly.budget)
            runner.items = prepared.assembly.items
            request = replace(request, system=prepared.assembly.system, tools=())
            await _renew_lease(turn)
            await _still_ours(turn)
            items = await pipeline.second_barrier(inp, prepared.assembly)
            await _stream(turn, request, items, send, progress)
        progress.tokens += _used(request, progress)
        calls = progress.calls if progress.stop_reason == "tool_use" else []
        if not calls or limit is not None or not request.tools:
            if added and not progress.text.strip():
                raise NoAnswer
            return
        await _end_step(turn, progress, step)
        await send("run", {})
        await send("phase", {"phase": "tools", "step": step})
        spoken = ChatMessage(
            "assistant", progress.text, tool_calls=tuple(calls), payload=progress.payload
        )
        await carry_out(step, spoken, {})
        step += 1


async def _still_ours(turn: Turn) -> None:
    """``Superseded`` or ``StopRequested`` when nothing more of the answer may be sent."""
    async with get_sessionmaker()() as db:
        await store.hold(db, turn.message_id, turn.claim, begins=True)
        await db.commit()


async def _check_carried(
    turn: Turn, prepared: PreparedContext, runner: ToolRunner, progress: _Progress
) -> None:
    """What is checked before each request, for an answer that goes on with the calls of its last
    step: the provider, the claim, who asked, and the AT Field of all it was sent so far."""
    await _renew_lease(turn)
    await _still_ours(turn)
    items = await pipeline.second_barrier(
        turn.input, prepared.assembly, runner.documents, runner.calls
    )
    try:
        at_field.check(turn.provider_id, items)
    except ATFieldViolation as exc:
        progress.blocked = exc
        raise


class NoAnswer(Exception):
    """The last step of a run ended without a text."""


def _used(request: ChatRequest, progress: _Progress) -> int:
    """Input and output tokens of the step that just ended."""
    usage = progress.step_usage
    sent = None if usage is None else usage.input_tokens
    written = None if usage is None else usage.output_tokens
    if sent is None:
        sent = estimate_tokens(request.system or "") + _tokens(list(request.messages))
    if written is None:
        written = estimate_tokens(progress.text)
        written += sum(estimate_tokens(str(c.arguments)) for c in progress.calls)
    return sent + written


def _report_blocked(prepared: PreparedContext, blocked: dict[str, str]) -> None:
    """Results the provider may not receive are in the AT Field report of the answer."""
    known = {e.get("id") for e in prepared.retrieval.at_field_excluded}
    prepared.retrieval.at_field_excluded += [
        e for e in pipeline.tool_entries(blocked) if e["id"] not in known
    ]


async def _limit(
    turn: Turn, runner: ToolRunner, step: int, active: float, spent: int
) -> RunLimit | None:
    """The limit that makes ``step`` the last one. ``active``: seconds of work so far;
    ``spent``: tokens."""
    settings = instance_settings.effective()
    if runner.looping:
        return RunLimit.LOOP
    if runner.waited_out:
        return RunLimit.WAITING
    if spent >= settings.run_token_budget:
        return RunLimit.TOKENS
    if runner.room < MIN_RESULTS_TOKENS:
        return RunLimit.CONTEXT
    if active >= settings.run_max_minutes * 60:
        return RunLimit.TIME
    async with get_sessionmaker()() as db:
        _, granted = await pipeline.as_of_now(db, turn.input)
        allowed = await runs.allowance(
            db,
            turn.session_id,
            turn.message_id,
            granted,
            settings,
            unattended=turn.input.unattended,
        )
    if turn.input.max_steps is not None:
        allowed = min(allowed, turn.input.max_steps)
    return RunLimit.STEPS if step >= allowed else None


async def _begin_step(
    turn: Turn, progress: _Progress, step: int, choice: str, notice: str, limit: RunLimit | None
) -> None:
    if progress.step_usage is not None:
        progress.spent.append(progress.step_usage)
    progress.step, progress.step_usage, progress.stop_reason = step, None, None
    progress.payload = None
    progress.parts.clear()
    if limit is not None:
        progress.limit = limit
    async with get_sessionmaker()() as db:
        await store.hold(db, turn.message_id, turn.claim, begins=True)
        await runs.begin_step(
            db,
            turn.message_id,
            step,
            tool_choice=choice,
            notice=notice,
            limit=limit,
            now=turn.clock.now(),
        )
        await db.commit()


async def _end_step(turn: Turn, progress: _Progress, step: int) -> None:
    """A step that called tools is over: its text and what it used are saved, and count for
    the budget at once; and, in the same transaction, what the next step is built from."""
    usage, total = progress.step_usage, progress.usage
    async with get_sessionmaker()() as db:
        await store.hold(db, turn.message_id, turn.claim)
        await runs.end_step(
            db,
            turn.message_id,
            step,
            StepStatus.COMPLETE,
            model_turn=(
                None
                if turn.claim is None
                else checkpoint.model_turn(progress.calls, progress.payload)
            ),
            text=progress.text,
            stop_reason=progress.stop_reason,
            input_tokens=None if usage is None else usage.input_tokens,
            output_tokens=None if usage is None else usage.output_tokens,
            reasoning_tokens=None if usage is None else usage.reasoning_tokens,
            completed_at=turn.clock.now(),
        )
        event = progress.usage_event
        if total is not None:
            event = await store.account(
                db,
                turn.message_id,
                event,
                input_tokens=total.input_tokens,
                output_tokens=total.output_tokens,
                reasoning_tokens=total.reasoning_tokens,
            )
            await runs.save_usage_event(db, turn.message_id, event)
        await store.save_partial(db, turn.message_id, progress.text, turn.clock.now())
        await db.commit()
    progress.usage_event = event


async def _renew_lease(turn: Turn) -> None:
    """The provider as the database has it now, before each request: it may have been switched
    off, or its key changed or removed, since the last one."""
    try:
        async with get_sessionmaker()() as db:
            config = await registry.load(db, turn.provider_id)
        renewed = await registry.acquire(config)
    except ProviderUnavailable:
        raise ProviderError("unavailable", "The provider is not available any more") from None
    before, turn.lease = turn.lease, renewed
    with anyio.CancelScope(shield=True):
        await before.release()


async def _stream(
    turn: Turn,
    request: ChatRequest,
    items: list[ContextItem],
    send: Send,
    progress: _Progress,
) -> None:
    """One model call: its text goes out as it comes, its tool calls are kept."""
    progress.calls = []
    async for event in dispatch(turn.lease.provider, turn.provider_id, request, items):
        if isinstance(event, TextDelta):
            text = event.text.replace("\x00", "")
            if not text:
                continue
            progress.parts.append(text)
            await send("delta", {"text": text})
            if time.monotonic() - progress.last_persist >= PERSIST_INTERVAL_SECONDS:
                await _write_partial(turn, progress)
                await send("saved", {})
        elif isinstance(event, TextReset):
            # What was streamed so far was reasoning: nothing of it is kept.
            progress.parts.clear()
            await send("reset", {})
            await _write_partial(turn, progress)
            await send("saved", {})
        elif isinstance(event, ToolCall):
            progress.calls.append(event)
        elif isinstance(event, Usage):
            progress.step_usage = event
        elif isinstance(event, Done):
            progress.stop_reason = event.stop_reason
            progress.payload = event.payload


def _done_payload(turn: Turn, progress: _Progress) -> dict[str, object]:
    usage = progress.usage
    assembly = progress.context.assembly if progress.context else None
    # A source that became somebody else's alone while the answer was written is not named.
    shown = {
        item.label
        for item in (assembly.items if assembly else [])
        if item.label in progress.cited and item.passage.document_id in progress.readable
    }
    cited_items = sum(1 for item in assembly.items if item.label in shown) if assembly else 0
    return {
        "message_id": str(turn.message_id),
        "stop_reason": progress.stop_reason,
        "usage": (
            {
                "input_tokens": usage.input_tokens,
                "output_tokens": usage.output_tokens,
                "reasoning_tokens": usage.reasoning_tokens,
                "cost": progress.cost,
                "currency": instance_settings.effective().currency if progress.cost else None,
            }
            if usage
            else None
        ),
        "citations": (
            pipeline.citations(assembly, sorted(shown), progress.reviews, turn.clock.now().date())
            if assembly
            else []
        ),
        "grounding": progress.grounding,
        "step_count": progress.step,
        "tools": progress.tools,
        "limit_reached": None if progress.limit is None else progress.limit.value,
        "context": {
            "total_tokens": assembly.composition["total"] if assembly else 0,
            "items": len(assembly.items) if assembly else 0,
            "cited": cited_items,
        },
        # What became of the question's attachments: ``sent``, ``cut``, ``left_out`` or
        # ``unreadable``.
        "attachments": [
            {"id": str(f.file.id), "status": f.status}
            for f in (assembly.files if assembly else [])
            if f.current
        ],
    }


async def _read_cost(turn: Turn, progress: _Progress) -> None:
    """Best effort: the answer is saved already."""
    if progress.usage is None:
        return
    try:
        async with get_sessionmaker()() as db:
            cost = (await costs.message_costs(db, [turn.message_id])).get(turn.message_id)
        progress.cost = None if cost is None else format(cost, "f")
    except Exception as exc:
        log.warning("Reading the cost of an answer failed: %s", type(exc).__name__)


async def _read_sources(turn: Turn, progress: _Progress) -> None:
    """Which cited documents the asker may still read, and their review state. The answer is
    saved already: without the first, no citation is announced."""
    if not progress.cited or progress.context is None:
        return
    items = progress.context.assembly.items
    ids = {i.passage.document_id for i in items if i.label in progress.cited}
    viewer = queries.Viewer(turn.input.asker_id, turn.input.include_shared)
    try:
        async with get_sessionmaker()() as db:
            reviews = await queries.review_dates(db, ids, viewer)
            # Last, as close as can be to what is sent.
            readable = await queries.readable_documents(db, list(ids), viewer)
        progress.reviews, progress.readable = reviews, readable
    except Exception as exc:
        log.warning("Reading the cited documents failed: %s", type(exc).__name__)


async def _announce_closed(send: Send, progress: _Progress) -> None:
    """Tell the sink the answer row is closed, with its grounding (``closed``: internal,
    never forwarded as is). Best effort."""
    try:
        await send("closed", {"grounding": progress.grounding})
    except Exception as exc:
        log.warning("Could not announce a closed answer: %s", type(exc).__name__)


async def run_turn(turn: Turn, sink: TurnSink) -> None:
    """Run the turn to its end. Never raises except on cancellation; the provider lease
    is always released."""
    progress = _Progress()
    send = sink.publish

    try:
        failure: str | None = None
        prepared: PreparedContext | None = None
        state = checkpoint.Resumed()
        try:
            state = await _take_up(turn, progress)
            if state.prepared is None:
                prepared = await _prepare(turn, send, progress)
                prepared.earlier = state.provenance
            else:
                prepared = await _restore(turn, send, state)
        except pipeline.AskerRevoked:
            failure = "access_revoked"
        except checkpoint.NotResumable:
            failure = store.ERROR_INTERRUPTED
        except (store.Superseded, store.StopRequested):
            raise
        except Exception as exc:
            log.error("Building the context failed: %s", type(exc).__name__)
            failure = "internal"
        if prepared is not None:
            try:
                await _write_provenance(turn, prepared, state)
            except store.Superseded:
                raise
            except Exception as exc:
                log.error("Saving the provenance failed: %s", type(exc).__name__)
                failure, prepared = "internal", None

        if prepared is not None:
            # Who may read the answer is decided here, before any text exists.
            await sink.context_ready(prepared)
            await send("phase", {"phase": "balthasar"})
            async with anyio.create_task_group() as tg:
                tg.start_soon(_heartbeat, turn, progress, tg.cancel_scope)
                try:
                    await _generate(turn, prepared, send, progress, state)
                except (store.Superseded, store.StopRequested) as exc:
                    progress.ended = exc
                except ProviderError as exc:
                    failure = exc.kind
                except ATFieldViolation:
                    failure = "at_field"
                except pipeline.AskerRevoked:
                    failure = "access_revoked"
                except budget.BudgetExceeded:
                    failure = "budget_exceeded"
                    progress.limit = RunLimit.BUDGET
                except NoAnswer:
                    failure = "no_answer"
                except Exception as exc:
                    log.error("Chat turn failed: %s", type(exc).__name__)
                    failure = "internal"
                finally:
                    tg.cancel_scope.cancel()
            if progress.ended is not None:  # raised here: a task group would wrap it
                raise progress.ended

        if failure is None and prepared is not None:
            progress.cited = prompt.parse_citations(progress.text, prepared.assembly.labels())
            closed = await _finalize(turn, progress, MessageStatus.COMPLETE)
            await _announce_closed(send, progress)
            if closed is MessageStatus.COMPLETE:
                runner = progress.runner
                turn.finished = FinishedAnswer(
                    progress.text,
                    prepared.provenance | (runner.documents if runner is not None else set()),
                    bool(prepared.assembly.items),
                    prepared.attachments,
                    prepared.past_calls | (runner.calls if runner is not None else set()),
                )
                await _read_cost(turn, progress)
                await _read_sources(turn, progress)
                await send("done", _done_payload(turn, progress))
            else:
                await send("error", error_event("internal"))
        else:
            failure = failure or "internal"
            await _finalize(turn, progress, MessageStatus.ERROR, error_kind=failure)
            await _announce_closed(send, progress)
            await send("error", error_event(failure))
    except anyio.get_cancelled_exc_class():
        with anyio.CancelScope(shield=True):
            progress.cited = []
            await _stopped(turn, progress)
            if not turn.left:
                await _announce_closed(send, progress)
        raise
    except store.Superseded:
        # Whoever writes it now, or closed it, tells how it ends.
        turn.left = True
        log.info("An answer is not this process's any more")
    except store.StopRequested:
        with anyio.CancelScope(shield=True):
            progress.cited = []
            await _safe_finalize(turn, progress, MessageStatus.CANCELLED)
            await _announce_closed(send, progress)
    except Exception as exc:
        log.error("Chat turn could not be saved: %s", type(exc).__name__)
        with anyio.CancelScope(shield=True):
            progress.cited = []
            await _safe_finalize(turn, progress, MessageStatus.ERROR, "internal")
            await _announce_closed(send, progress)
    finally:
        with anyio.CancelScope(shield=True):
            await turn.lease.release()


async def _stopped(turn: Turn, progress: _Progress) -> None:
    """The turn was cancelled: by a person, and the answer ends; or because the process stops,
    and it is left to be resumed."""
    if turn.suspended and turn.claim is not None:
        try:
            await _suspend(turn, progress)
            return
        except Exception as exc:
            # Still this process's: resumed once it is known to be gone.
            log.error("Could not leave an answer to be resumed: %s", type(exc).__name__)
            return
        finally:
            turn.left = True
    await _safe_finalize(turn, progress, MessageStatus.CANCELLED)


async def _suspend(turn: Turn, progress: _Progress) -> None:
    now = turn.clock.now()
    async with get_sessionmaker()() as db:
        await store.hold(db, turn.message_id, turn.claim)
        if progress.step:
            await runs.save_text(db, turn.message_id, progress.step, progress.text)
            await store.save_partial(db, turn.message_id, progress.text, now)
        await store.interrupt(db, turn.message_id, now)
        await runs.release(db, turn.message_id)
        await store.audit_run(db, AuditAction.ANSWER_INTERRUPTED, turn.message_id, now)
        await db.commit()


async def _safe_finalize(
    turn: Turn, progress: _Progress, status: MessageStatus, error_kind: str | None = None
) -> None:
    try:
        await _finalize(turn, progress, status, error_kind)
    except Exception as exc:
        # The stale-stream sweep closes the row later.
        log.error("Could not finalize a chat message: %s", type(exc).__name__)
