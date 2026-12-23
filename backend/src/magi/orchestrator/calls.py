"""Model calls around an answer: summaries, suggestions, judged evaluation.

``complete`` is the one way they reach a provider, and it is as strict as a chat turn: the
monthly budget is checked first; then ``items`` reads the access of every document behind the
request, as the last step before ``dispatch`` checks it and sends; what the call used is added
to the ledger with its purpose, even when it then fails. The text returned is cleaned
(``clean_text``): it can be stored and shown as it is.
"""

import json
import re
import unicodedata
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import aclosing, asynccontextmanager
from datetime import datetime, timedelta
from typing import Any

import anyio
from sqlalchemy import delete, func, insert

from magi.balthasar.dispatch import dispatch
from magi.balthasar.models import ModelCallInFlight, UsageEvent, UsagePurpose
from magi.balthasar.registry import ProviderLease
from magi.balthasar.types import (
    ChatRequest,
    ContextItem,
    ProviderError,
    TextDelta,
    TextReset,
    Usage,
)
from magi.casper import budget
from magi.db import get_sessionmaker
from magi.orchestrator import prompt

# A call still marked in flight this long after its time ran out belongs to a process that
# died.
_IN_FLIGHT_GRACE = timedelta(minutes=1)

_FENCE = re.compile(r"\A```[a-zA-Z]*\s*\n(.*)\n?```\Z", re.DOTALL)


def clean_text(text: str, *, one_line: bool = False) -> str:
    """Text written by a model, safe to store and to show: no control characters (NUL and
    lone surrogates cannot even be stored) and no invisible ones; line breaks and tabs stay
    unless ``one_line``, where every run of white space becomes a space."""
    kept = "".join(
        ch
        if ch in "\n\t" or unicodedata.category(ch) not in ("Cc", "Cf", "Zl", "Zp", "Cs")
        else " "
        for ch in text.replace("\r\n", "\n")
        if ch not in prompt.INVISIBLE and ch != "\x00"
    )
    return " ".join(kept.split()) if one_line else kept.strip()


async def _record(
    provider_id: str,
    model: str,
    usage: Usage,
    *,
    purpose: UsagePurpose,
    user_id: uuid.UUID | None,
    now: datetime,
) -> None:
    if usage.input_tokens is None and usage.output_tokens is None:
        return
    async with get_sessionmaker()() as db:
        db.add(
            UsageEvent(
                provider_id=provider_id,
                model=model,
                user_id=user_id,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                reasoning_tokens=usage.reasoning_tokens,
                purpose=purpose.value,
                created_at=now,
            )
        )
        await db.commit()


@asynccontextmanager
async def _in_flight(
    provider_id: str, request: ChatRequest, purpose: UsagePurpose, timeout_seconds: float
) -> AsyncIterator[None]:
    """Count the call in the budget's worst case, for every process, while it runs."""
    async with get_sessionmaker()() as db:
        call_id = (
            await db.execute(
                insert(ModelCallInFlight)
                .values(
                    provider_id=provider_id,
                    model=request.model,
                    purpose=purpose.value,
                    max_tokens=request.max_tokens,
                    expires_at=func.now() + timedelta(seconds=timeout_seconds) + _IN_FLIGHT_GRACE,
                )
                .returning(ModelCallInFlight.id)
            )
        ).scalar_one()
        await db.execute(delete(ModelCallInFlight).where(ModelCallInFlight.expires_at < func.now()))
        await db.commit()
    try:
        yield
    finally:
        with anyio.CancelScope(shield=True):
            async with get_sessionmaker()() as db:
                await db.execute(delete(ModelCallInFlight).where(ModelCallInFlight.id == call_id))
                await db.commit()


async def complete(
    lease: ProviderLease,
    request: ChatRequest,
    items: Callable[[], Awaitable[Sequence[ContextItem]]],
    *,
    purpose: UsagePurpose,
    user_id: uuid.UUID | None,
    now: datetime,
    timeout_seconds: float,
) -> str:
    """The whole text of one answer. ``items`` reads, fresh, every document whose
    text is in the request, directly or through an answer built on it; it runs after the
    budget check, right before sending, and what it raises is passed on. Raises
    ``BudgetExceeded`` or ``ATFieldViolation`` before anything is sent,
    ``ProviderError`` on failure (a timeout included)."""
    provider_id = lease.config.id
    await budget.enforce(provider_id, now)
    # Counted from here on: its own check above does not count it.
    async with _in_flight(provider_id, request, purpose, timeout_seconds):
        return await _send(
            lease,
            request,
            items,
            purpose=purpose,
            user_id=user_id,
            now=now,
            timeout_seconds=timeout_seconds,
        )


async def _send(
    lease: ProviderLease,
    request: ChatRequest,
    items: Callable[[], Awaitable[Sequence[ContextItem]]],
    *,
    purpose: UsagePurpose,
    user_id: uuid.UUID | None,
    now: datetime,
    timeout_seconds: float,
) -> str:
    provider_id = lease.config.id
    checked = await items()
    parts: list[str] = []
    usage: Usage | None = None
    try:
        with anyio.fail_after(timeout_seconds):
            async with aclosing(  # type: ignore[type-var]  # an async generator
                dispatch(lease.provider, provider_id, request, checked)
            ) as events:
                async for event in events:
                    if isinstance(event, TextDelta):
                        parts.append(event.text.replace("\x00", ""))
                    elif isinstance(event, TextReset):
                        parts.clear()
                    elif isinstance(event, Usage):
                        usage = event
    except TimeoutError:
        raise ProviderError("unavailable", "The provider did not answer in time") from None
    finally:
        if usage is not None:
            with anyio.CancelScope(shield=True):
                await _record(
                    provider_id, request.model, usage, purpose=purpose, user_id=user_id, now=now
                )
    return clean_text("".join(parts))


def parse_object(text: str) -> dict[str, Any] | None:
    """The JSON object a model was asked for, alone or in one code fence; None for
    anything else."""
    clean = text.strip()
    if fenced := _FENCE.match(clean):
        clean = fenced.group(1).strip()
    try:
        value = json.loads(clean)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None
