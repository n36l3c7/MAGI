"""Chat messages: read a session's history, send a message and stream the answer.

Reading follows the session rule (owner, or anyone when shared). Sending is for
the owner only. The request's database session is closed before streaming starts.
"""

import uuid
from datetime import timedelta
from functools import partial
from typing import Annotated

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import func, select

from magi.balthasar.registry import ProviderLease, ProviderUnavailable, registry
from magi.casper import permissions
from magi.casper.deps import AuthContext, ClockDep, DbSession, api_error, require
from magi.casper.models import Message, MessageStatus, SessionVisibility, User
from magi.casper.routes.chat_sessions import get_visible_session, require_owner
from magi.casper.routes.common import Pagination
from magi.casper.schemas import CitationOut, MessageCreate, MessageOut, Page
from magi.casper.sse import EventStreamResponse
from magi.config import get_settings
from magi.orchestrator import store
from magi.orchestrator.pipeline import PastMessage, TurnInput
from magi.orchestrator.queries import (
    Viewer,
    answers_with_unreadable_sources,
    message_citations,
)
from magi.orchestrator.turn import Turn, abort_turn, run_turn

router = APIRouter(prefix="/sessions", tags=["messages"])

Member = Annotated[AuthContext, Depends(require(permissions.SESSIONS_USE))]

CODE_STREAM_IN_PROGRESS = "stream_in_progress"


@router.get("/{session_id}/messages")
async def list_messages(
    session_id: uuid.UUID, ctx: Member, db: DbSession, page: Pagination
) -> Page[MessageOut]:
    chat, _ = await get_visible_session(db, ctx, session_id)
    total = (
        await db.execute(
            select(func.count()).select_from(Message).where(Message.session_id == session_id)
        )
    ).scalar_one()
    rows = (
        await db.execute(
            select(Message)
            .where(Message.session_id == session_id)
            .order_by(Message.seq)
            .limit(page.limit)
            .offset(page.offset)
        )
    ).scalars()
    messages = list(rows)
    viewer = Viewer(ctx.user.id, ctx.has(permissions.DOCUMENTS_READ_SHARED))
    answers = [m.id for m in messages if m.role == "assistant"]
    # Citations come back filtered for the caller in SQL: a personal source of the
    # owner never shows up for someone else reading a shared session.
    cited = await message_citations(db, answers, viewer)
    redacted: set[uuid.UUID] = set()
    if chat.owner_id != ctx.user.id:
        # An answer built from material this reader may not read is withheld, except
        # for the owner's personal documents (acknowledged when the session was
        # shared); so is an answer still streaming (its sources are not saved yet).
        redacted = await answers_with_unreadable_sources(
            db, answers, viewer, acknowledged_author=chat.owner_id
        )
        redacted |= {
            m.id
            for m in messages
            if m.role == "assistant" and m.status == MessageStatus.STREAMING.value
        }

    def out(m: Message) -> MessageOut:
        if m.id in redacted:
            return MessageOut.model_validate(m).model_copy(
                update={"content": "", "citations": [], "redacted": True}
            )
        return MessageOut.model_validate(m).model_copy(
            update={
                "citations": [
                    CitationOut(
                        label=c.label,
                        document_id=c.document_id,
                        version=c.version,
                        title=c.title,
                        heading_path=c.heading_path,
                    )
                    for c in cited.get(m.id, [])
                ]
            }
        )

    return Page(
        items=[out(m) for m in messages],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


@router.post(
    "/{session_id}/messages",
    response_class=Response,
    responses={200: {"content": {"text/event-stream": {}}, "description": "Answer stream"}},
)
async def post_message(
    session_id: uuid.UUID, body: MessageCreate, ctx: Member, db: DbSession, clock: ClockDep
) -> Response:
    settings = get_settings()
    lease: ProviderLease | None = None
    try:
        chat, _ = await get_visible_session(db, ctx, session_id, lock=True)
        require_owner(chat, ctx)
        if chat.archived_at is not None:
            raise api_error(status.HTTP_409_CONFLICT, "session_archived", "The session is archived")
        try:
            config = await registry.load(db, chat.provider)
            lease = await registry.acquire(config)
        except ProviderUnavailable as exc:
            raise api_error(status.HTTP_409_CONFLICT, exc.code, exc.message) from None

        now = clock.now()
        await store.expire_stale(
            db,
            now=now,
            cutoff=now - timedelta(seconds=settings.chat_stream_stale_seconds),
            session_id=chat.id,
        )
        # One streaming answer per session and a cap per user. The user row lock
        # serializes concurrent starts of the same user across sessions.
        await db.execute(select(User.id).where(User.id == ctx.user.id).with_for_update())
        if await store.count_user_streaming(db, ctx.user.id) >= settings.chat_max_streams_per_user:
            raise api_error(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "too_many_streams",
                "Too many answers are streaming at the moment; wait for one to finish",
            )
        previous = await store.recent_complete(
            db, chat.id, budget=settings.chat_history_token_budget
        )
        try:
            opened = await store.open_turn(db, chat, body.content, now)
        except store.StreamInProgress:
            raise api_error(
                status.HTTP_409_CONFLICT,
                CODE_STREAM_IN_PROGRESS,
                "An answer is already streaming in this session",
            ) from None
        await db.commit()
        turn_input = TurnInput(
            session_id=chat.id,
            owner_id=chat.owner_id,
            # Retrieval acts as the session owner (the only one who may send).
            include_shared=ctx.has(permissions.DOCUMENTS_READ_SHARED),
            provider_id=chat.provider,
            model=chat.model,
            max_tokens=settings.chat_max_tokens,
            question=body.content,
            question_message_id=opened.user_message_id,
            previous=[PastMessage(m.id, m.role, m.content, m.status) for m in previous],
            # Read under the session row lock, which sharing also takes: a session cannot
            # become shared while this answer streams (sharing waits, then refuses).
            session_shared=chat.visibility == SessionVisibility.SHARED.value,
        )
    except BaseException:
        if lease is not None:
            await lease.release()
        raise
    finally:
        # Nothing below may hold a pooled connection while the provider streams.
        await db.close()

    turn = Turn(
        session_id=session_id,
        message_id=opened.assistant_message_id,
        lease=lease,
        input=turn_input,
        clock=clock,
        heartbeat_seconds=settings.chat_heartbeat_seconds,
    )
    return EventStreamResponse(partial(run_turn, turn), on_abort=partial(abort_turn, turn))
