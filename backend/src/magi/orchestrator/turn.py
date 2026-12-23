"""Run one chat turn: build the context, stream the answer, persist both.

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
"""

import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

import anyio
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar import catalog, costs
from magi.balthasar.at_field import ATFieldViolation
from magi.balthasar.dispatch import dispatch
from magi.balthasar.registry import ProviderLease
from magi.balthasar.types import ChatRequest, Done, ProviderError, TextDelta, TextReset, Usage
from magi.casper import audit, instance_settings
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.clock import Clock
from magi.casper.models import Grounding, MessageStatus, User
from magi.db import get_sessionmaker
from magi.orchestrator import attachments, pipeline, prompt, queries, store, summary
from magi.orchestrator.context import FileStatus
from magi.orchestrator.grounding import grounding_of
from magi.orchestrator.pipeline import PreparedContext, TurnInput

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
}


class TurnSink(Protocol):
    """Receives the events of a turn: ``phase``, ``delta``, ``reset``, ``done`` and
    ``error`` with today's payloads, ``saved`` (``{}``) once the text so far is written,
    ``closed`` (``{"grounding"}``) once the answer row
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


@dataclass
class _Progress:
    parts: list[str] = field(default_factory=list)
    usage: Usage | None = None
    stop_reason: str | None = None
    last_persist: float = field(default_factory=time.monotonic)
    context: PreparedContext | None = None
    # True once the request may have left (the AT Field check passed): from then on the
    # context is saved with the answer.
    dispatched: bool = False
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


async def _write_provenance(turn: Turn, prepared: PreparedContext) -> None:
    """Record the provenance closure before any text exists (fails the turn otherwise)."""
    async with get_sessionmaker()() as db:
        pipeline.add_provenance(db, turn.message_id, prepared.provenance)
        attachments.add_provenance(db, turn.message_id, prepared.attachments)
        await db.commit()


async def _write_partial(turn: Turn, progress: _Progress) -> None:
    progress.last_persist = time.monotonic()
    async with get_sessionmaker()() as db:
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
        )
        if extras:
            # The event's actor is whoever asked: their request was blocked.
            asker = await db.get(User, turn.input.asker_id) if progress.blocked else None
            await _record_extras(db, turn, progress, asker)
        await db.commit()
        if extras:
            progress.saved = True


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
    """The turn was stopped before it ran: close the answer as cancelled, release the
    lease."""
    try:
        await _safe_finalize(turn, _Progress(), MessageStatus.CANCELLED)
    finally:
        await turn.lease.release()


async def _heartbeat(turn: Turn, progress: _Progress) -> None:
    """Keep the ``streaming`` row alive while the provider is quiet, so the stale-stream
    expiry never closes a healthy answer. Listeners get their own keep-alives."""
    interval = turn.heartbeat_seconds
    while True:
        await anyio.sleep(interval)
        now = time.monotonic()
        if now - progress.last_persist >= interval:
            progress.last_persist = now
            try:
                async with get_sessionmaker()() as db:
                    await store.touch(db, turn.message_id, turn.clock.now())
                    await db.commit()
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
            "personal_sources_disabled": inp.session_shared,
        },
    )
    budget = await pipeline.context_budget(turn.lease, inp.model, inp.max_tokens)
    retrieval = await pipeline.retrieve(inp, query, vector, warnings)
    await send(
        "phase",
        {
            "phase": "at_field",
            "excluded": retrieval.at_field_excluded,
            # A number only; who else may see it is decided by the live channel.
            "retrieved_count": len(retrieval.retrieved),
        },
    )
    assembly = pipeline.assemble(inp, retrieval, budget)
    async with anyio.create_task_group() as tg:
        # A model may be writing the summary: the answer row must not look abandoned.
        tg.start_soon(_heartbeat, turn, progress)
        assembly = await summary.extend(
            inp, retrieval, assembly, turn.lease, budget, turn.clock.now()
        )
        tg.cancel_scope.cancel()
    return PreparedContext(inp, retrieval, assembly)


async def _generate(turn: Turn, prepared: PreparedContext, send: Send, progress: _Progress) -> None:
    """Phase ``balthasar``: second barrier, then stream the answer. Raises on failure."""
    inp, assembly = turn.input, prepared.assembly
    messages = await attachments.with_images(assembly.messages, assembly.images)
    reasoning = False
    if inp.reasoning:
        info = await catalog.describe(
            turn.lease.config, inp.model, seconds=pipeline.MODEL_INFO_TIMEOUT_SECONDS
        )
        reasoning = info is not None and info.reasoning is True
    # Last before sending: what is read here must be as fresh as it can be.
    items = await pipeline.second_barrier(inp, assembly)
    request = ChatRequest(
        model=inp.model,
        system=assembly.system,
        messages=messages,
        max_tokens=inp.max_tokens,
        reasoning=reasoning,
    )
    progress.context = prepared
    progress.dispatched = True
    try:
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
            elif isinstance(event, Usage):
                progress.usage = event
            elif isinstance(event, Done):
                progress.stop_reason = event.stop_reason
    except ATFieldViolation as exc:
        # Raised before anything was sent.
        progress.dispatched = False
        progress.blocked = exc
        raise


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
        try:
            prepared = await _prepare(turn, send, progress)
        except Exception as exc:
            log.error("Building the context failed: %s", type(exc).__name__)
            failure = "internal"
        if prepared is not None:
            try:
                await _write_provenance(turn, prepared)
            except Exception as exc:
                log.error("Saving the provenance failed: %s", type(exc).__name__)
                failure, prepared = "internal", None

        if prepared is not None:
            # Who may read the answer is decided here, before any text exists.
            await sink.context_ready(prepared)
            await send("phase", {"phase": "balthasar"})
            async with anyio.create_task_group() as tg:
                tg.start_soon(_heartbeat, turn, progress)
                try:
                    await _generate(turn, prepared, send, progress)
                except ProviderError as exc:
                    failure = exc.kind
                except ATFieldViolation:
                    failure = "at_field"
                except pipeline.AskerRevoked:
                    failure = "access_revoked"
                except Exception as exc:
                    log.error("Chat turn failed: %s", type(exc).__name__)
                    failure = "internal"
                finally:
                    tg.cancel_scope.cancel()

        if failure is None and prepared is not None:
            progress.cited = prompt.parse_citations(progress.text, prepared.assembly.labels())
            closed = await _finalize(turn, progress, MessageStatus.COMPLETE)
            await _announce_closed(send, progress)
            if closed is MessageStatus.COMPLETE:
                turn.finished = FinishedAnswer(
                    progress.text,
                    prepared.provenance,
                    bool(prepared.assembly.items),
                    prepared.attachments,
                )
                await _read_cost(turn, progress)
                await _read_sources(turn, progress)
                await send("done", _done_payload(turn, progress))
            else:
                await send("error", {"kind": "internal", "message": ERROR_MESSAGES["internal"]})
        else:
            failure = failure or "internal"
            await _finalize(turn, progress, MessageStatus.ERROR, error_kind=failure)
            await _announce_closed(send, progress)
            message = ERROR_MESSAGES.get(failure, ERROR_MESSAGES["internal"])
            await send("error", {"kind": failure, "message": message})
    except anyio.get_cancelled_exc_class():
        with anyio.CancelScope(shield=True):
            progress.cited = []
            await _safe_finalize(turn, progress, MessageStatus.CANCELLED)
            await _announce_closed(send, progress)
        raise
    except Exception as exc:
        log.error("Chat turn could not be saved: %s", type(exc).__name__)
        with anyio.CancelScope(shield=True):
            progress.cited = []
            await _safe_finalize(turn, progress, MessageStatus.ERROR, "internal")
            await _announce_closed(send, progress)
    finally:
        with anyio.CancelScope(shield=True):
            await turn.lease.release()


async def _safe_finalize(
    turn: Turn, progress: _Progress, status: MessageStatus, error_kind: str | None = None
) -> None:
    try:
        await _finalize(turn, progress, status, error_kind)
    except Exception as exc:
        # The stale-stream sweep closes the row later.
        log.error("Could not finalize a chat message: %s", type(exc).__name__)
