"""Persistence of chat turns. Every function runs in a short transaction.

At most one answer per session is ``streaming``: the partial unique index
``uq_messages_one_streaming`` enforces it across workers. A stream that crashed
leaves its row ``streaming``; rows not touched for longer than the stale timeout
are closed as ``error`` / ``interrupted``.
"""

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import and_, func, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from magi.balthasar.models import UsageEvent
from magi.casper.models import ChatSession, Message, MessageStatus, User
from magi.orchestrator.history import estimate_tokens

STREAMING_INDEX = "uq_messages_one_streaming"
ERROR_INTERRUPTED = "interrupted"


class StreamInProgress(Exception):
    """The session already has an answer streaming."""


@dataclass(frozen=True)
class OpenedTurn:
    user_message_id: uuid.UUID
    assistant_message_id: uuid.UUID


async def expire_stale(
    db: AsyncSession,
    *,
    now: datetime,
    cutoff: datetime,
    session_id: uuid.UUID | None = None,
) -> int:
    """Close ``streaming`` rows not touched since ``cutoff``. The caller commits."""
    stmt = (
        update(Message)
        .where(Message.status == MessageStatus.STREAMING.value, Message.updated_at < cutoff)
        .values(
            status=MessageStatus.ERROR.value,
            error_kind=ERROR_INTERRUPTED,
            completed_at=now,
            updated_at=now,
        )
    )
    if session_id is not None:
        stmt = stmt.where(Message.session_id == session_id)
    result = await db.execute(stmt)
    return int(result.rowcount)  # type: ignore[attr-defined]


async def session_messages(db: AsyncSession, session_id: uuid.UUID) -> list[Message]:
    stmt = select(Message).where(Message.session_id == session_id).order_by(Message.seq)
    return list((await db.execute(stmt)).scalars())


HISTORY_MAX_ROWS = 200


async def recent_complete(
    db: AsyncSession, session_id: uuid.UUID, *, budget: int, max_rows: int = HISTORY_MAX_ROWS
) -> list[Message]:
    """The newest ``complete`` messages, oldest first, enough to fill ``budget`` tokens.

    Loads newest first and stops once the estimated size exceeds the budget (the row
    that crosses it is kept so a pair is never cut in half), with a hard row cap.
    """
    stmt = (
        select(Message)
        .where(Message.session_id == session_id, Message.status == MessageStatus.COMPLETE.value)
        .order_by(Message.seq.desc())
        .limit(max_rows)
    )
    kept: list[Message] = []
    used = 0
    for message in (await db.execute(stmt)).scalars():
        kept.append(message)
        used += estimate_tokens(message.content)
        if used > budget:
            break
    kept.reverse()
    return kept


def _question() -> Any:
    """The user message an answer replies to: the one right before it."""
    return aliased(Message, name="question")


async def count_user_streaming(db: AsyncSession, user_id: uuid.UUID) -> int:
    """Answers currently streaming to questions asked by ``user_id``, in any session."""
    question = _question()
    stmt = (
        select(func.count())
        .select_from(Message)
        .join(
            question,
            and_(question.session_id == Message.session_id, question.seq == Message.seq - 1),
        )
        .where(question.author_id == user_id, Message.status == MessageStatus.STREAMING.value)
    )
    return int((await db.execute(stmt)).scalar_one())


async def user_streaming(db: AsyncSession, user_id: uuid.UUID) -> list[uuid.UUID]:
    """The answers streaming to questions asked by ``user_id``."""
    question = _question()
    stmt = (
        select(Message.id)
        .join(
            question,
            and_(question.session_id == Message.session_id, question.seq == Message.seq - 1),
        )
        .where(question.author_id == user_id, Message.status == MessageStatus.STREAMING.value)
    )
    return list((await db.execute(stmt)).scalars())


async def answer_askers(
    db: AsyncSession, answer_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, uuid.UUID | None]:
    """Who asked the question each answer replies to (None: unknown)."""
    if not answer_ids:
        return {}
    question = _question()
    rows = await db.execute(
        select(Message.id, question.author_id)
        .join(
            question,
            and_(question.session_id == Message.session_id, question.seq == Message.seq - 1),
        )
        .where(Message.id.in_(list(answer_ids)))
    )
    return {row[0]: row[1] for row in rows.all()}


@dataclass(frozen=True, slots=True)
class Person:
    display_name: str = ""
    # The account was deleted: the name is only a placeholder.
    deleted: bool = False


async def people_of(
    db: AsyncSession, user_ids: Iterable[uuid.UUID | None]
) -> dict[uuid.UUID | None, Person]:
    """Who the users are, by id."""
    ids = {i for i in user_ids if i is not None}
    if not ids:
        return {}
    rows = await db.execute(
        select(User.id, User.display_name, User.deleted_at).where(User.id.in_(ids))
    )
    return {user_id: Person(name, gone is not None) for user_id, name, gone in rows.all()}


async def has_streaming(db: AsyncSession, session_id: uuid.UUID) -> bool:
    stmt = select(Message.id).where(
        Message.session_id == session_id, Message.status == MessageStatus.STREAMING.value
    )
    return (await db.execute(stmt.limit(1))).first() is not None


async def open_turn(
    db: AsyncSession,
    chat: ChatSession,
    content: str,
    now: datetime,
    *,
    author_id: uuid.UUID | None = None,
) -> OpenedTurn:
    """Save the user message (asked by ``author_id``, the owner by default) and an empty
    ``streaming`` answer. The caller commits.

    The caller holds the session row lock (``FOR UPDATE``), which serializes
    ``seq`` allocation; the unique constraints are the backstop.
    """
    if await has_streaming(db, chat.id):
        raise StreamInProgress
    last = (
        await db.execute(
            select(func.coalesce(func.max(Message.seq), 0)).where(Message.session_id == chat.id)
        )
    ).scalar_one()
    user = Message(
        session_id=chat.id,
        seq=last + 1,
        role="user",
        author_id=author_id if author_id is not None else chat.owner_id,
        content=content,
        status=MessageStatus.COMPLETE.value,
        provider=chat.provider,
        model=chat.model,
        created_at=now,
        updated_at=now,
        completed_at=now,
    )
    answer = Message(
        session_id=chat.id,
        seq=last + 2,
        role="assistant",
        content="",
        status=MessageStatus.STREAMING.value,
        provider=chat.provider,
        model=chat.model,
        # The switch as it is for this turn (read under the session row lock).
        model_knowledge=chat.model_knowledge,
        created_at=now,
        updated_at=now,
    )
    db.add_all([user, answer])
    try:
        await db.flush()
    except IntegrityError as exc:
        if STREAMING_INDEX in str(exc.orig):
            raise StreamInProgress from None
        raise
    await db.execute(update(ChatSession).where(ChatSession.id == chat.id).values(updated_at=now))
    return OpenedTurn(user.id, answer.id)


async def save_partial(
    db: AsyncSession, message_id: uuid.UUID, content: str, now: datetime
) -> None:
    await db.execute(
        update(Message)
        .where(Message.id == message_id, Message.status == MessageStatus.STREAMING.value)
        .values(content=content, updated_at=now)
    )


async def touch(db: AsyncSession, message_id: uuid.UUID, now: datetime) -> None:
    await db.execute(
        update(Message)
        .where(Message.id == message_id, Message.status == MessageStatus.STREAMING.value)
        .values(updated_at=now)
    )


async def finalize(
    db: AsyncSession,
    message_id: uuid.UUID,
    *,
    status: MessageStatus,
    content: str,
    now: datetime,
    stop_reason: str | None = None,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    error_kind: str | None = None,
    grounding: str | None = None,
) -> bool:
    """Close a ``streaming`` answer. False if it was no longer streaming."""
    result = await db.execute(
        update(Message)
        .where(Message.id == message_id, Message.status == MessageStatus.STREAMING.value)
        .values(
            status=status.value,
            content=content,
            stop_reason=stop_reason,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            error_kind=error_kind,
            grounding=grounding,
            completed_at=now,
            updated_at=now,
        )
    )
    closed = bool(result.rowcount)  # type: ignore[attr-defined]
    if closed and (input_tokens is not None or output_tokens is not None):
        await record_usage(db, message_id)
    return closed


async def save_suggestions(
    db: AsyncSession, message_id: uuid.UUID, suggestions: Sequence[str]
) -> None:
    await db.execute(
        update(Message)
        .where(Message.id == message_id, Message.status == MessageStatus.COMPLETE.value)
        .values(suggestions=list(suggestions))
    )


async def record_usage(db: AsyncSession, message_id: uuid.UUID) -> None:
    """Append the answer to the usage ledger (``usage_events``), in the caller's
    transaction: provider, model, tokens, its creation time and who asked."""
    question = _question()
    await db.execute(
        insert(UsageEvent).from_select(
            ["provider_id", "model", "user_id", "input_tokens", "output_tokens", "created_at"],
            select(
                Message.provider,
                func.coalesce(Message.model, ""),
                question.author_id,
                Message.input_tokens,
                Message.output_tokens,
                Message.created_at,
            )
            .outerjoin(
                question,
                and_(question.session_id == Message.session_id, question.seq == Message.seq - 1),
            )
            .where(Message.id == message_id, Message.provider.is_not(None)),
        )
    )
