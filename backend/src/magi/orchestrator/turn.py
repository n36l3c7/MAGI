"""Run one chat turn: stream the answer to the client and persist it.

No database connection is held while waiting for the provider: partial text and
the final state are written in short transactions of their own.
"""

import logging
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field

import anyio

from magi.balthasar.at_field import ATFieldViolation
from magi.balthasar.dispatch import dispatch
from magi.balthasar.registry import ProviderLease
from magi.balthasar.types import ChatRequest, ContextItem, Done, ProviderError, TextDelta, Usage
from magi.casper.clock import Clock
from magi.casper.models import MessageStatus
from magi.casper.sse import Emit, sse_comment, sse_event
from magi.db import get_sessionmaker
from magi.orchestrator import store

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
    "internal": "The answer could not be completed",
}


@dataclass
class Turn:
    session_id: uuid.UUID
    message_id: uuid.UUID
    lease: ProviderLease
    request: ChatRequest
    clock: Clock
    heartbeat_seconds: float
    items: Sequence[ContextItem] = ()

    @property
    def provider_id(self) -> str:
        return self.lease.config.id


@dataclass
class _Progress:
    parts: list[str] = field(default_factory=list)
    usage: Usage | None = None
    stop_reason: str | None = None
    last_emit: float = field(default_factory=time.monotonic)
    last_persist: float = field(default_factory=time.monotonic)

    @property
    def text(self) -> str:
        return "".join(self.parts)


async def _write_partial(turn: Turn, progress: _Progress) -> None:
    progress.last_persist = time.monotonic()
    async with get_sessionmaker()() as db:
        await store.save_partial(db, turn.message_id, progress.text, turn.clock.now())
        await db.commit()


async def _finalize(
    turn: Turn, progress: _Progress, status: MessageStatus, error_kind: str | None = None
) -> None:
    """Close the answer row. If that fails (a value the database rejects), retry once
    with minimal data so the row is never left ``streaming``."""
    usage = progress.usage
    try:
        async with get_sessionmaker()() as db:
            await store.finalize(
                db,
                turn.message_id,
                status=status,
                content=progress.text,
                now=turn.clock.now(),
                stop_reason=progress.stop_reason,
                input_tokens=usage.input_tokens if usage else None,
                output_tokens=usage.output_tokens if usage else None,
                error_kind=error_kind,
            )
            await db.commit()
    except Exception as exc:
        log.warning("Finalizing with full data failed (%s); retrying minimal", type(exc).__name__)
        async with get_sessionmaker()() as db:
            await store.finalize(
                db,
                turn.message_id,
                status=status,
                content=progress.text.replace("\x00", ""),
                now=turn.clock.now(),
                error_kind=error_kind[:32] if error_kind else None,
            )
            await db.commit()


async def abort_turn(turn: Turn) -> None:
    """The response never started: close the answer as cancelled, release the lease."""
    try:
        await _safe_finalize(turn, _Progress(), MessageStatus.CANCELLED)
    finally:
        await turn.lease.release()


async def _heartbeat(turn: Turn, emit: Emit, progress: _Progress) -> None:
    """Keep the connection and the ``streaming`` row alive while the provider is quiet."""
    interval = turn.heartbeat_seconds
    while True:
        await anyio.sleep(interval)
        now = time.monotonic()
        if now - progress.last_emit >= interval:
            progress.last_emit = now
            await emit(sse_comment())
        if now - progress.last_persist >= interval:
            progress.last_persist = now
            try:
                async with get_sessionmaker()() as db:
                    await store.touch(db, turn.message_id, turn.clock.now())
                    await db.commit()
            except Exception as exc:
                log.warning("Could not refresh a streaming message: %s", type(exc).__name__)


async def run_turn(turn: Turn, emit: Emit) -> None:
    """Producer for ``EventStreamResponse``. Never raises except on cancellation."""
    progress = _Progress()

    async def send(chunk: bytes) -> None:
        progress.last_emit = time.monotonic()
        await emit(chunk)

    try:
        await send(sse_event("phase", {"phase": "balthasar"}))
        failure: str | None = None
        async with anyio.create_task_group() as tg:
            tg.start_soon(_heartbeat, turn, send, progress)
            try:
                async for event in dispatch(
                    turn.lease.provider, turn.provider_id, turn.request, turn.items
                ):
                    if isinstance(event, TextDelta):
                        if not event.text:
                            continue
                        progress.parts.append(event.text)
                        await send(sse_event("delta", {"text": event.text}))
                        if time.monotonic() - progress.last_persist >= PERSIST_INTERVAL_SECONDS:
                            await _write_partial(turn, progress)
                    elif isinstance(event, Usage):
                        progress.usage = event
                    elif isinstance(event, Done):
                        progress.stop_reason = event.stop_reason
            except ProviderError as exc:
                failure = exc.kind
            except ATFieldViolation:
                failure = "at_field"
            except Exception as exc:
                log.error("Chat turn failed: %s", type(exc).__name__)
                failure = "internal"
            finally:
                tg.cancel_scope.cancel()

        if failure is None:
            await _finalize(turn, progress, MessageStatus.COMPLETE)
            usage = progress.usage
            await send(
                sse_event(
                    "done",
                    {
                        "message_id": str(turn.message_id),
                        "stop_reason": progress.stop_reason,
                        "usage": (
                            {
                                "input_tokens": usage.input_tokens,
                                "output_tokens": usage.output_tokens,
                            }
                            if usage
                            else None
                        ),
                    },
                )
            )
        else:
            await _finalize(turn, progress, MessageStatus.ERROR, error_kind=failure)
            message = ERROR_MESSAGES.get(failure, ERROR_MESSAGES["internal"])
            await send(sse_event("error", {"kind": failure, "message": message}))
    except anyio.get_cancelled_exc_class():
        with anyio.CancelScope(shield=True):
            await _safe_finalize(turn, progress, MessageStatus.CANCELLED)
        raise
    except Exception as exc:
        log.error("Chat turn could not be saved: %s", type(exc).__name__)
        with anyio.CancelScope(shield=True):
            await _safe_finalize(turn, progress, MessageStatus.ERROR, "internal")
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
