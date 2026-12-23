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

from sqlalchemy import ColumnElement, Select, and_, func, insert, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from magi.balthasar.models import UsageEvent
from magi.casper.models import ChatSession, Message, MessageAttachment, MessageStatus, User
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


def turn_start(question_id: uuid.UUID) -> Any:
    """Where the turn of a question begins (a scalar subquery): the position of its first
    variant. The history of a question ends before it, so a variant never reads another."""
    first = aliased(Message)
    asked = aliased(Message)
    return (
        select(first.seq)
        .join(asked, first.id == func.coalesce(asked.replaces_id, asked.id))
        .where(asked.id == question_id)
        .scalar_subquery()
    )


async def recent_complete(
    db: AsyncSession,
    session_id: uuid.UUID,
    *,
    budget: int,
    max_rows: int = HISTORY_MAX_ROWS,
    before: int | None = None,
) -> list[Message]:
    """The newest ``complete`` messages (active variants; ``before``: up to that position,
    excluded), oldest first, enough to fill ``budget`` tokens.

    Loads newest first and stops once the estimated size exceeds the budget (the row
    that crosses it is kept so a pair is never cut in half), with a hard row cap.
    """
    stmt = (
        select(Message)
        .where(
            Message.session_id == session_id,
            Message.status == MessageStatus.COMPLETE.value,
            Message.active,
        )
        .order_by(Message.seq.desc())
        .limit(max_rows)
    )
    if before is not None:
        stmt = stmt.where(Message.seq < before)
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


def asked_by(question: Any) -> ColumnElement[uuid.UUID | None]:
    """Whose answer ``Message`` is: who had it written, with their rights and at their
    expense. Who asked ``question``, unless somebody else asked it again."""
    return func.coalesce(Message.run_by_id, question.author_id)


async def count_user_streaming(db: AsyncSession, user_id: uuid.UUID) -> int:
    """Answers currently streaming for ``user_id`` (``asked_by``), in any session."""
    question = _question()
    stmt = (
        select(func.count())
        .select_from(Message)
        .join(
            question,
            and_(question.session_id == Message.session_id, question.seq == Message.seq - 1),
        )
        .where(asked_by(question) == user_id, Message.status == MessageStatus.STREAMING.value)
    )
    return int((await db.execute(stmt)).scalar_one())


async def user_streaming(db: AsyncSession, user_id: uuid.UUID) -> list[uuid.UUID]:
    """The answers streaming for ``user_id`` (``asked_by``)."""
    question = _question()
    stmt = (
        select(Message.id)
        .join(
            question,
            and_(question.session_id == Message.session_id, question.seq == Message.seq - 1),
        )
        .where(asked_by(question) == user_id, Message.status == MessageStatus.STREAMING.value)
    )
    return list((await db.execute(stmt)).scalars())


async def answer_askers(
    db: AsyncSession, answer_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, uuid.UUID | None]:
    """Whose each answer is (``asked_by``; None: unknown)."""
    if not answer_ids:
        return {}
    question = _question()
    rows = await db.execute(
        select(Message.id, asked_by(question))
        .join(
            question,
            and_(question.session_id == Message.session_id, question.seq == Message.seq - 1),
        )
        .where(Message.id.in_(list(answer_ids)))
    )
    return {row[0]: row[1] for row in rows.all()}


async def question_authors(
    db: AsyncSession, answer_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, uuid.UUID | None]:
    """Who asked the question each answer replies to, whoever had it answered: to show it,
    never to decide who may read what (``answer_askers``)."""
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


def answers_to(question_ids: Sequence[uuid.UUID]) -> Select[uuid.UUID, Message]:
    """(question id, its answer) of each question."""
    question = _question()
    return (
        select(question.id, Message)
        .join(
            question,
            and_(question.session_id == Message.session_id, question.seq == Message.seq - 1),
        )
        .where(question.id.in_(list(question_ids)))
    )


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


@dataclass(frozen=True, slots=True)
class LastTurn:
    """The last turn of a session, the only one that takes new variants: the history of
    every later question was built on the variant that was active then."""

    # First question and first answer: what ``replaces_id`` names. ``start``: position.
    question_id: uuid.UUID
    answer_id: uuid.UUID
    start: int
    messages: Sequence[Message]


async def last_turn(db: AsyncSession, session_id: uuid.UUID) -> LastTurn | None:
    """The caller holds the session row lock."""
    newest = (
        await db.execute(
            select(Message)
            .where(Message.session_id == session_id, Message.role == "user")
            .order_by(Message.seq.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if newest is None:
        return None
    first = newest.replaces_id or newest.id
    start = select(Message.seq).where(Message.id == first).scalar_subquery()
    messages = list(
        (
            await db.execute(
                select(Message)
                .where(Message.session_id == session_id, Message.seq >= start)
                .order_by(Message.seq)
            )
        ).scalars()
    )
    if len(messages) < 2:  # pragma: no cover - a question is stored with its answer
        return None
    return LastTurn(messages[0].id, messages[1].id, messages[0].seq, messages)


async def activate(db: AsyncSession, turn: LastTurn, answer: Message | None) -> None:
    """Make ``answer`` and its question the active variant of the turn (None: no variant).
    In two steps: at no moment are two of them active."""
    ids = [m.id for m in turn.messages]
    await db.execute(
        update(Message).where(Message.id.in_(ids), Message.active).values(active=False)
    )
    if answer is not None:
        await db.execute(
            update(Message)
            .where(
                Message.session_id == answer.session_id,
                Message.seq.in_([answer.seq - 1, answer.seq]),
            )
            .values(active=True)
        )


async def open_turn(
    db: AsyncSession,
    chat: ChatSession,
    content: str,
    now: datetime,
    *,
    author_id: uuid.UUID | None = None,
    run_by_id: uuid.UUID | None = None,
    provider: str | None = None,
    model: str | None = None,
    attachment_ids: Sequence[uuid.UUID] = (),
    variant_of: LastTurn | None = None,
    active: bool = True,
) -> OpenedTurn:
    """Save the user message (asked by ``author_id``, the owner by default) and an empty
    ``streaming`` answer. The caller commits. ``run_by_id``: who has the answer written,
    when it is not the author. ``provider`` and ``model``: the session's by default.
    ``variant_of``: another variant of that turn, in place of the active one or (``active``
    false) beside it.

    The caller holds the session row lock (``FOR UPDATE``), which serializes
    ``seq`` allocation; the unique constraints are the backstop.
    """
    if await has_streaming(db, chat.id):
        raise StreamInProgress
    if variant_of is not None and active:
        await activate(db, variant_of, None)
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
        provider=provider or chat.provider,
        model=model or chat.model,
        replaces_id=None if variant_of is None else variant_of.question_id,
        active=active,
        created_at=now,
        updated_at=now,
        completed_at=now,
    )
    answer = Message(
        session_id=chat.id,
        seq=last + 2,
        role="assistant",
        run_by_id=run_by_id,
        content="",
        status=MessageStatus.STREAMING.value,
        provider=provider or chat.provider,
        model=model or chat.model,
        replaces_id=None if variant_of is None else variant_of.answer_id,
        active=active,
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
    db.add_all(
        MessageAttachment(message_id=user.id, attachment_id=attachment_id, ordinal=ordinal)
        for ordinal, attachment_id in enumerate(attachment_ids)
    )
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
    reasoning_tokens: int | None = None,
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
            reasoning_tokens=reasoning_tokens,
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
            [
                "provider_id",
                "model",
                "user_id",
                "input_tokens",
                "output_tokens",
                "reasoning_tokens",
                "created_at",
            ],
            select(
                Message.provider,
                func.coalesce(Message.model, ""),
                asked_by(question),
                Message.input_tokens,
                Message.output_tokens,
                Message.reasoning_tokens,
                Message.created_at,
            )
            .outerjoin(
                question,
                and_(question.session_id == Message.session_id, question.seq == Message.seq - 1),
            )
            .where(Message.id == message_id, Message.provider.is_not(None)),
        )
    )
