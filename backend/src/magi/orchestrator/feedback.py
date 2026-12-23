"""Queries over the feedback left on answers.

Every query that returns feedback, or counts it per answer, applies the access rule inside
the SQL: the session is readable by the caller (``session_access.readable_by``) and the
answer is not withheld from them (``queries.answer_not_withheld``, the rule the message
list applies). Feedback on anything else is not returned and not counted. The only
exception is ``summary``, which by contract returns counts per provider and model over
every answer and nothing else.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

from magi.casper import session_access
from magi.casper.models import (
    AnswerFeedback,
    ChatSession,
    FeedbackRating,
    Message,
    MessageStatus,
    User,
)
from magi.melchior.search import _like_pattern
from magi.orchestrator.models import SessionCollection
from magi.orchestrator.queries import Viewer, answer_not_withheld

EXCERPT_CHARS = 200


@dataclass(frozen=True, slots=True)
class FeedbackRow:
    id: uuid.UUID
    rating: str
    reasons: list[str]
    note: str | None
    created_at: datetime
    author_name: str
    session_id: uuid.UUID
    session_title: str
    message_id: uuid.UUID
    question_excerpt: str
    provider: str | None
    model: str | None
    grounding: str | None


@dataclass(frozen=True, slots=True)
class FeedbackFilters:
    rating: str | None = None
    reason: str | None = None
    provider: str | None = None
    # Part of the comment left with the rating.
    text: str | None = None
    since: datetime | None = None
    # Exclusive upper bound.
    until: datetime | None = None


def readable_answers(viewer: Viewer) -> list[ColumnElement[bool]]:
    """Conditions on ``Message`` (an answer) and ``ChatSession`` (joined): a complete
    answer in a session the viewer may read, not withheld from them."""
    return [
        Message.role == "assistant",
        Message.status == MessageStatus.COMPLETE.value,
        session_access.readable_by(viewer.user_id),
        answer_not_withheld(viewer),
    ]


def _conditions(filters: FeedbackFilters) -> list[ColumnElement[bool]]:
    found: list[ColumnElement[bool]] = []
    if filters.rating is not None:
        found.append(AnswerFeedback.rating == filters.rating)
    if filters.reason is not None:
        found.append(AnswerFeedback.reasons.contains([filters.reason]))
    if filters.provider is not None:
        found.append(Message.provider == filters.provider)
    if filters.text is not None:
        found.append(AnswerFeedback.note.ilike(_like_pattern(filters.text), escape="\\"))
    if filters.since is not None:
        found.append(AnswerFeedback.created_at >= filters.since)
    if filters.until is not None:
        found.append(AnswerFeedback.created_at < filters.until)
    return found


async def list_feedback(
    db: AsyncSession,
    viewer: Viewer,
    filters: FeedbackFilters,
    *,
    limit: int,
    offset: int,
    feedback_id: uuid.UUID | None = None,
) -> tuple[list[FeedbackRow], int]:
    """Feedback on answers the viewer may read, newest first, and how many there are."""
    question = aliased(Message, name="question")
    where = [*readable_answers(viewer), *_conditions(filters)]
    if feedback_id is not None:
        where.append(AnswerFeedback.id == feedback_id)
    else:
        # The list and its count: the variants the sessions go on from.
        where.append(Message.active.is_(True))
    base = (
        select(AnswerFeedback.id)
        .select_from(AnswerFeedback)
        .join(Message, Message.id == AnswerFeedback.message_id)
        .join(ChatSession, ChatSession.id == Message.session_id)
        .join(User, User.id == AnswerFeedback.user_id)
        .where(*where)
    )
    total = (await db.execute(select(func.count()).select_from(base.subquery()))).scalar_one()
    rows = (
        await db.execute(
            select(
                AnswerFeedback.id,
                AnswerFeedback.rating,
                AnswerFeedback.reasons,
                AnswerFeedback.note,
                AnswerFeedback.created_at,
                User.display_name,
                ChatSession.id,
                ChatSession.title,
                Message.id,
                func.left(func.coalesce(question.content, ""), EXCERPT_CHARS),
                Message.provider,
                Message.model,
                Message.grounding,
            )
            .select_from(AnswerFeedback)
            .join(Message, Message.id == AnswerFeedback.message_id)
            .join(ChatSession, ChatSession.id == Message.session_id)
            .join(User, User.id == AnswerFeedback.user_id)
            .outerjoin(
                question,
                and_(
                    question.session_id == Message.session_id,
                    question.seq == Message.seq - 1,
                    question.role == "user",
                ),
            )
            .where(*where)
            .order_by(AnswerFeedback.created_at.desc(), AnswerFeedback.id)
            .limit(limit)
            .offset(offset)
        )
    ).all()
    return [
        FeedbackRow(
            id=r[0],
            rating=r[1],
            reasons=list(r[2]),
            note=r[3],
            created_at=r[4],
            author_name=r[5],
            session_id=r[6],
            session_title=r[7],
            message_id=r[8],
            question_excerpt=r[9],
            provider=r[10],
            model=r[11],
            grounding=r[12],
        )
        for r in rows
    ], int(total)


async def summary(
    db: AsyncSession, viewer: Viewer, *, since: datetime | None, until: datetime | None
) -> list[tuple[str, str, int, int]]:
    """(provider, model, up, down) over the answers the viewer may read: counts only."""
    up = func.count().filter(AnswerFeedback.rating == FeedbackRating.UP.value)
    down = func.count().filter(AnswerFeedback.rating == FeedbackRating.DOWN.value)
    stmt = (
        select(Message.provider, Message.model, up, down)
        .select_from(AnswerFeedback)
        .join(Message, Message.id == AnswerFeedback.message_id)
        .join(ChatSession, ChatSession.id == Message.session_id)
        .where(
            Message.provider.is_not(None),
            Message.model.is_not(None),
            Message.active,
            *readable_answers(viewer),
        )
        .group_by(Message.provider, Message.model)
        .order_by(Message.provider, Message.model)
    )
    if since is not None:
        stmt = stmt.where(AnswerFeedback.created_at >= since)
    if until is not None:
        stmt = stmt.where(AnswerFeedback.created_at < until)
    return [(str(p), str(m), int(u), int(d)) for p, m, u, d in (await db.execute(stmt)).all()]


async def mine_and_counts(
    db: AsyncSession, answer_ids: Sequence[uuid.UUID], user_id: uuid.UUID
) -> tuple[dict[uuid.UUID, AnswerFeedback], dict[uuid.UUID, tuple[int, int]]]:
    """The caller's own feedback and the (up, down) counts, per answer. The caller has
    already established that they may read these answers."""
    if not answer_ids:
        return {}, {}
    ids = list(answer_ids)
    mine = {
        f.message_id: f
        for f in (
            await db.execute(
                select(AnswerFeedback).where(
                    AnswerFeedback.message_id.in_(ids), AnswerFeedback.user_id == user_id
                )
            )
        ).scalars()
    }
    rows = (
        await db.execute(
            select(
                AnswerFeedback.message_id,
                func.count(case((AnswerFeedback.rating == FeedbackRating.UP.value, 1))),
                func.count(case((AnswerFeedback.rating == FeedbackRating.DOWN.value, 1))),
            )
            .where(AnswerFeedback.message_id.in_(ids))
            .group_by(AnswerFeedback.message_id)
        )
    ).all()
    return mine, {r[0]: (int(r[1]), int(r[2])) for r in rows}


@dataclass(frozen=True, slots=True)
class AnswerBasis:
    """What a case draft starts from."""

    question: str
    collection_ids: list[uuid.UUID]
    session_id: uuid.UUID
    message_id: uuid.UUID
    # The session is not shared: audit events about it are for its actor only.
    private: bool


async def answer_basis(
    db: AsyncSession, viewer: Viewer, feedback_id: uuid.UUID
) -> AnswerBasis | None:
    """The question of the turn and the collections of its session, for feedback on an
    answer the viewer may read; None when the feedback does not exist or they may not."""
    question = aliased(Message, name="question")
    row = (
        await db.execute(
            select(Message.id, ChatSession.id, question.content, ChatSession.visibility)
            .select_from(AnswerFeedback)
            .join(Message, Message.id == AnswerFeedback.message_id)
            .join(ChatSession, ChatSession.id == Message.session_id)
            .outerjoin(
                question,
                and_(
                    question.session_id == Message.session_id,
                    question.seq == Message.seq - 1,
                    question.role == "user",
                ),
            )
            .where(AnswerFeedback.id == feedback_id, *readable_answers(viewer))
        )
    ).one_or_none()
    if row is None:
        return None
    message_id, session_id, text, visibility = row
    chosen = (
        (
            await db.execute(
                select(SessionCollection.collection_id)
                .where(SessionCollection.session_id == session_id)
                .order_by(SessionCollection.collection_id)
            )
        )
        .scalars()
        .all()
    )
    return AnswerBasis(text or "", list(chosen), session_id, message_id, visibility != "shared")
