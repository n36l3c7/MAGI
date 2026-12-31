"""Feedback on answers: thumbs with reasons, a review list and counts per model.

Leaving feedback needs only the right to read the answer (the session is readable and the
answer is not withheld from the caller): anything else gets the 404 of an unknown message.
The review list needs ``feedback.read`` and still shows only feedback on answers the
caller may read: the permission opens the list, never a session or an answer.
"""

import uuid
from datetime import datetime
from typing import Annotated, Self

from fastapi import APIRouter, Depends, Query, Response, status
from pydantic import BaseModel, Field, StringConstraints, model_validator
from sqlalchemy import delete, literal_column, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from magi.casper import audit, notify, permissions, session_access
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.deps import AuthContext, ClockDep, DbSession, api_error, hold_account, require
from magi.casper.models import (
    FEEDBACK_NOTE_MAX_CHARS,
    AnswerFeedback,
    ChatSession,
    FeedbackReason,
    Message,
    MessageStatus,
)
from magi.casper.routes.chat_sessions import private
from magi.casper.routes.common import Pagination
from magi.casper.routes.common import date_bound as _bound
from magi.casper.schemas import (
    FeedbackRatingName,
    FeedbackReasonName,
    GroundingName,
    Listing,
    MyFeedbackOut,
    StrictModel,
)
from magi.orchestrator import feedback as feedback_queries
from magi.orchestrator.queries import Viewer, withheld_answers

router = APIRouter(tags=["feedback"])

Member = Annotated[AuthContext, Depends(require(permissions.SESSIONS_USE))]
Reviewer = Annotated[AuthContext, Depends(require(permissions.FEEDBACK_READ))]

CODE_MESSAGE_NOT_FOUND = "message_not_found"
MAX_REASONS = len(FeedbackReason)


class FeedbackPut(StrictModel):
    rating: FeedbackRatingName
    reasons: list[FeedbackReasonName] = Field(default_factory=list, max_length=MAX_REASONS)
    note: Annotated[str, StringConstraints(max_length=FEEDBACK_NOTE_MAX_CHARS)] | None = None

    @model_validator(mode="after")
    def _reasons_only_with_down(self) -> Self:
        if self.reasons and self.rating != "down":
            raise ValueError("reasons are only allowed with a down rating")
        if len(set(self.reasons)) != len(self.reasons):
            raise ValueError("reasons must not repeat")
        return self


class FeedbackItemOut(BaseModel):
    id: uuid.UUID
    rating: FeedbackRatingName
    reasons: list[FeedbackReasonName]
    note: str | None
    created_at: datetime
    author_name: str
    session_id: uuid.UUID
    session_title: str
    message_id: uuid.UUID
    question_excerpt: str
    provider: str | None
    model: str | None
    grounding: GroundingName | None


class FeedbackListOut(BaseModel):
    items: list[FeedbackItemOut]
    total: int


class FeedbackSummaryRowOut(BaseModel):
    provider: str
    model: str
    up: int
    down: int


def _not_found() -> Exception:
    return api_error(status.HTTP_404_NOT_FOUND, CODE_MESSAGE_NOT_FOUND, "Message not found")


async def _readable_answer(
    db: DbSession, ctx: AuthContext, session_id: uuid.UUID, message_id: uuid.UUID
) -> tuple[Message, ChatSession]:
    """A complete answer of a session the caller may read and that is not withheld from
    them; 404 (the body of an unknown message, or of an unknown session) otherwise."""
    chat = (await session_access.load(db, ctx, session_id)).chat
    message = (
        await db.execute(
            select(Message).where(Message.id == message_id, Message.session_id == session_id)
        )
    ).scalar_one_or_none()
    if (
        message is None
        or message.role != "assistant"
        or message.status != MessageStatus.COMPLETE.value
    ):
        raise _not_found()
    viewer = Viewer(ctx.user.id, ctx.has(permissions.DOCUMENTS_READ_SHARED), ctx.narrowed)
    if message.id in await withheld_answers(db, chat, viewer, [message]):
        raise _not_found()
    return message, chat


@router.put("/sessions/{session_id}/messages/{message_id}/feedback")
async def put_feedback(
    session_id: uuid.UUID,
    message_id: uuid.UUID,
    body: FeedbackPut,
    ctx: Member,
    db: DbSession,
    clock: ClockDep,
) -> MyFeedbackOut:
    await hold_account(db, ctx)
    message, chat = await _readable_answer(db, ctx, session_id, message_id)
    now = clock.now()
    note = body.note if body.note and body.note.strip() else None
    values = {"rating": body.rating, "reasons": list(body.reasons), "note": note}
    inserted: bool = (
        await db.execute(
            pg_insert(AnswerFeedback)
            .values(
                message_id=message.id,
                user_id=ctx.user.id,
                created_at=now,
                updated_at=now,
                **values,
            )
            .on_conflict_do_update(
                constraint="uq_answer_feedback_message_user", set_={**values, "updated_at": now}
            )
            # True for a new row, false for an update of the caller's earlier feedback.
            .returning(literal_column("xmax = 0"))
        )
    ).scalar_one()
    if inserted:
        # The owner hears of new feedback by someone else, on an answer they may read.
        await notify.feedback_received(
            db,
            session_id=chat.id,
            message_id=message.id,
            owner_id=chat.owner_id,
            actor_id=ctx.user.id,
        )
    # The note is not audited: it is free text about an answer the auditor may not read.
    audit.record(
        db,
        ctx.user,
        AuditAction.FEEDBACK_SET,
        AuditTarget.MESSAGE,
        message.id,
        {"session_id": str(session_id), "rating": body.rating, "reasons": list(body.reasons)},
        at=now,
        personal=private(chat),
    )
    await db.commit()
    return MyFeedbackOut(rating=body.rating, reasons=list(body.reasons), note=note)


@router.delete(
    "/sessions/{session_id}/messages/{message_id}/feedback", status_code=status.HTTP_204_NO_CONTENT
)
async def delete_feedback(
    session_id: uuid.UUID, message_id: uuid.UUID, ctx: Member, db: DbSession, clock: ClockDep
) -> Response:
    await hold_account(db, ctx)
    message, chat = await _readable_answer(db, ctx, session_id, message_id)
    removed = await db.execute(
        delete(AnswerFeedback).where(
            AnswerFeedback.message_id == message.id, AnswerFeedback.user_id == ctx.user.id
        )
    )
    if removed.rowcount:  # type: ignore[attr-defined]
        audit.record(
            db,
            ctx.user,
            AuditAction.FEEDBACK_REMOVED,
            AuditTarget.MESSAGE,
            message.id,
            {"session_id": str(session_id)},
            at=clock.now(),
            personal=private(chat),
        )
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/feedback")
async def list_feedback(
    ctx: Reviewer,
    db: DbSession,
    page: Pagination,
    rating: FeedbackRatingName | None = None,
    reason: FeedbackReasonName | None = None,
    provider: Annotated[str | None, Query(max_length=64)] = None,
    from_: Annotated[str | None, Query(alias="from", max_length=40)] = None,
    to: Annotated[str | None, Query(max_length=40)] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
) -> FeedbackListOut:
    viewer = Viewer(ctx.user.id, ctx.has(permissions.DOCUMENTS_READ_SHARED), ctx.narrowed)
    filters = feedback_queries.FeedbackFilters(
        rating=rating,
        reason=reason,
        provider=provider,
        text=(q or "").strip() or None,
        since=_bound(from_, upper=False),
        until=_bound(to, upper=True),
    )
    rows, total = await feedback_queries.list_feedback(
        db, viewer, filters, limit=page.limit, offset=page.offset
    )
    return FeedbackListOut(
        items=[
            FeedbackItemOut(
                id=r.id,
                rating=r.rating,  # type: ignore[arg-type]
                reasons=r.reasons,  # type: ignore[arg-type]
                note=r.note,
                created_at=r.created_at,
                author_name=r.author_name,
                session_id=r.session_id,
                session_title=r.session_title,
                message_id=r.message_id,
                question_excerpt=r.question_excerpt,
                provider=r.provider,
                model=r.model,
                grounding=r.grounding,  # type: ignore[arg-type]
            )
            for r in rows
        ],
        total=total,
    )


@router.get("/feedback/summary")
async def feedback_summary(
    ctx: Reviewer,
    db: DbSession,
    from_: Annotated[str | None, Query(alias="from", max_length=40)] = None,
    to: Annotated[str | None, Query(max_length=40)] = None,
) -> Listing[FeedbackSummaryRowOut]:
    """Counts per provider and model over the answers the caller may read."""
    viewer = Viewer(ctx.user.id, ctx.has(permissions.DOCUMENTS_READ_SHARED), ctx.narrowed)
    rows = await feedback_queries.summary(
        db, viewer, since=_bound(from_, upper=False), until=_bound(to, upper=True)
    )
    return Listing.of(
        [FeedbackSummaryRowOut(provider=p, model=m, up=u, down=d) for p, m, u, d in rows]
    )
