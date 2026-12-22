"""Chat messages: read a session's history, send a message and stream the answer.

Reading follows the session rule (``magi.casper.session_access``). Asking needs the
``write`` level (the owner, or a participant with ``sessions.collaborate``) and the
floor: retrieval then acts with the identity and permissions of whoever asks. The answer
runs on the server (``magi.casper.live``): the asker's stream is one more listener, and
closing it does not stop the answer; only ``stop`` does (wherever the answer runs). The
request's database session is closed before streaming starts.
"""

import uuid
from datetime import timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import func, select

from magi.balthasar.registry import ProviderLease, ProviderUnavailable, registry
from magi.casper import budget, floor, instance_settings, live, permissions, session_access
from magi.casper.deps import AuthContext, ClockDep, DbSession, api_error, hold_account, require
from magi.casper.models import Message, MessageStatus, SessionVisibility, User
from magi.casper.routes.common import Pagination
from magi.casper.routes.live import AccessMark
from magi.casper.schemas import (
    CitationOut,
    FeedbackSummaryOut,
    MessageCreate,
    MessageOut,
    MyFeedbackOut,
    Page,
)
from magi.casper.sse import Emit, EventStreamResponse
from magi.orchestrator import feedback, store
from magi.orchestrator.pipeline import PastMessage, TurnInput
from magi.orchestrator.queries import (
    NOT_REVIEWED,
    Viewer,
    message_citations,
    review_dates,
    withheld_answers,
)
from magi.orchestrator.turn import Turn, abort_turn

router = APIRouter(prefix="/sessions", tags=["messages"])

Member = Annotated[AuthContext, Depends(require(permissions.SESSIONS_USE))]

CODE_STREAM_IN_PROGRESS = "stream_in_progress"
CODE_NOT_STREAMING = "not_streaming"
CODE_STOP_NOT_ALLOWED = "stop_not_allowed"
CODE_MESSAGE_NOT_FOUND = "message_not_found"


@router.get("/{session_id}/messages")
async def list_messages(
    session_id: uuid.UUID, ctx: Member, db: DbSession, page: Pagination
) -> Page[MessageOut]:
    chat = (await session_access.load(db, ctx, session_id)).chat
    total = (
        await db.execute(
            select(func.count()).select_from(Message).where(Message.session_id == session_id)
        )
    ).scalar_one()
    rows = (
        await db.execute(
            select(Message, User.display_name, User.deleted_at)
            .outerjoin(User, User.id == Message.author_id)
            .where(Message.session_id == session_id)
            .order_by(Message.seq)
            .limit(page.limit)
            .offset(page.offset)
        )
    ).all()
    messages = [m for m, _, _ in rows]
    authors = {m.id: (name, gone is not None) for m, name, gone in rows}
    # The question of the first answer may be on the page before.
    askers = await store.answer_askers(db, [m.id for m in messages if m.role == "assistant"])
    askers |= {m.id: m.author_id for m in messages if m.role == "user"}
    people = await store.people_of(db, askers.values())
    viewer = Viewer(ctx.user.id, ctx.has(permissions.DOCUMENTS_READ_SHARED), ctx.narrowed)
    answers = [m.id for m in messages if m.role == "assistant"]
    # Citations come back filtered for the caller in SQL: a personal source of the
    # owner never shows up for someone else reading a shared session.
    cited = await message_citations(db, answers, viewer)
    reviews = await review_dates(
        db, {c.document_id for sources in cited.values() for c in sources}, viewer
    )
    # Answers withheld from this reader (see ``queries.withheld_answers``).
    redacted = await withheld_answers(db, chat, viewer, messages)
    mine, counts = await feedback.mine_and_counts(
        db, [a for a in answers if a not in redacted], ctx.user.id
    )

    def out(m: Message) -> MessageOut:
        base = MessageOut.model_validate(m).model_copy(
            update={
                "author_display_name": authors[m.id][0],
                "author_deleted": authors[m.id][1],
                "asked_by": live.asked_by(askers.get(m.id), people.get(askers.get(m.id))),
            }
        )
        if m.id in redacted:
            # Nothing that tells the size, timing or ending of the withheld text.
            return base.model_copy(
                update={
                    "content": "",
                    "citations": [],
                    "redacted": True,
                    "input_tokens": None,
                    "output_tokens": None,
                    "stop_reason": None,
                    "error_kind": None,
                    "completed_at": None,
                    "provider": None,
                    "model": None,
                    "grounding": None,
                    "model_knowledge": None,
                    "suggestions": [],
                    "my_feedback": None,
                    "feedback_summary": None,
                }
            )
        update: dict[str, Any] = {}
        if m.role == "assistant" and m.status == MessageStatus.COMPLETE.value:
            own = mine.get(m.id)
            up, down = counts.get(m.id, (0, 0))
            update["feedback_summary"] = FeedbackSummaryOut(up=up, down=down)
            if own is not None:
                update["my_feedback"] = MyFeedbackOut.model_validate(
                    {"rating": own.rating, "reasons": list(own.reasons), "note": own.note}
                )
        return base.model_copy(
            update={
                **update,
                "citations": [
                    CitationOut(
                        label=c.label,
                        document_id=c.document_id,
                        version=c.version,
                        title=c.title,
                        heading_path=c.heading_path,
                        **reviews.get(c.document_id, NOT_REVIEWED).payload(ctx.now.date()),
                    )
                    for c in cited.get(m.id, [])
                ],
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
    session_id: uuid.UUID,
    body: MessageCreate,
    mark: AccessMark,
    ctx: Member,
    db: DbSession,
    clock: ClockDep,
) -> Response:
    settings = instance_settings.effective()
    lease: ProviderLease | None = None
    try:
        # Serializes concurrent starts of the same user across sessions (the cap below).
        await hold_account(db, ctx, alone=True)
        found = await session_access.load(db, ctx, session_id, lock=True)
        session_access.require_write(found)
        chat = found.chat
        if chat.archived_at is not None:
            raise api_error(status.HTTP_409_CONFLICT, "session_archived", "The session is archived")
        try:
            config = await registry.load(db, chat.provider)
            lease = await registry.acquire(config)
        except ProviderUnavailable as exc:
            raise api_error(status.HTTP_409_CONFLICT, exc.code, exc.message) from None

        now = clock.now()
        # Before anything is stored, searched or sent: a provider over its monthly
        # budget with the hard stop on takes no new question.
        try:
            await budget.enforce(chat.provider, now)
        except budget.BudgetExceeded:
            raise api_error(
                status.HTTP_409_CONFLICT,
                budget.CODE_BUDGET_EXCEEDED,
                "The monthly budget of this provider is exhausted",
            ) from None
        await store.expire_stale(
            db,
            now=now,
            cutoff=now - timedelta(seconds=settings.chat_stream_stale_seconds),
            session_id=chat.id,
        )
        # One streaming answer per session and a cap per asking user.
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
            opened = await store.open_turn(db, chat, body.content, now, author_id=ctx.user.id)
        except store.StreamInProgress:
            raise api_error(
                status.HTTP_409_CONFLICT,
                CODE_STREAM_IN_PROGRESS,
                "An answer is already streaming in this session",
            ) from None
        # One writer at a time: the floor is taken if free, and kept for the answer.
        try:
            held, _ = await floor.claim(db, chat, ctx.user.id, now, until=None)
        except floor.FloorTaken as exc:
            raise exc.http() from None
        question = await db.get(Message, opened.user_message_id)
        assert question is not None  # noqa: S101 - flushed by open_turn
        message = live.question_payload(question, store.Person(ctx.user.display_name))
        people = await store.people_of(db, [m.author_id for m in previous])
        await live.save_started(
            db,
            message_id=opened.assistant_message_id,
            session_id=chat.id,
            asker_id=ctx.user.id,
            owner_id=chat.owner_id,
            api_key_id=None if ctx.api_key is None else ctx.api_key.id,
        )
        await db.commit()
        turn_input = TurnInput(
            session_id=chat.id,
            owner_id=chat.owner_id,
            acknowledged_authors=chat.acknowledged_authors,
            owner_since=chat.owner_transferred_at,
            # Retrieval acts as whoever asks, with their own permissions.
            asker_id=ctx.user.id,
            include_shared=ctx.has(permissions.DOCUMENTS_READ_SHARED),
            provider_id=chat.provider,
            model=chat.model,
            max_tokens=settings.chat_max_tokens,
            question=body.content,
            question_message_id=opened.user_message_id,
            previous=[
                PastMessage(
                    m.id,
                    m.role,
                    m.content,
                    m.status,
                    people.get(m.author_id, store.Person()).display_name,
                    m.seq,
                )
                for m in previous
            ],
            # Read under the session row lock, which sharing also takes: a session cannot
            # become shared while this answer streams (sharing waits, then refuses).
            session_shared=chat.visibility == SessionVisibility.SHARED.value,
            model_knowledge=chat.model_knowledge,
            suggestions=settings.suggestions_enabled and chat.suggestions_enabled,
            instructions=chat.instructions or "",
            asker_name=ctx.user.display_name,
            api_key=ctx.key_ref,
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
    answer = live.LiveTurn(
        hub=live.hub,
        session_id=session_id,
        message_id=opened.assistant_message_id,
        asker_id=ctx.user.id,
        asker_name=ctx.user.display_name,
        started_at=now,
        owner_id=turn_input.owner_id,
        clock=clock,
        api_key_id=None if ctx.api_key is None else ctx.api_key.id,
    )
    mine = live.Subscriber(
        session_id=session_id,
        user_id=ctx.user.id,
        display_name=ctx.user.display_name,
        login_session_id=None if ctx.login is None else ctx.login.id,
        api_key_id=None if ctx.api_key is None else ctx.api_key.id,
        clock=clock,
        kind=live.Kind.DIRECT,
        level=found.level,
        include_shared=turn_input.include_shared,
        mark=mark,
    )
    answer.direct.append(mine)
    try:
        # An answer of another process that ended just now is closed for the listeners first.
        await live.sync_answer(session_id)
        live.hub.turn_started(answer, message, held)
        live.manager.start(turn, answer)
    except BaseException:
        if not live.manager.running(turn.message_id):
            live.hub.turn_ended(answer)
            await abort_turn(turn)
            await answer.retire()
        raise

    async def stream(emit: Emit) -> None:
        await live.pump(mine, emit)

    async def gone() -> None:
        live.hub.detach(mine)

    return EventStreamResponse(stream, on_abort=gone)


@router.post("/{session_id}/messages/{message_id}/stop", status_code=status.HTTP_204_NO_CONTENT)
async def stop_message(
    session_id: uuid.UUID, message_id: uuid.UUID, ctx: Member, db: DbSession
) -> Response:
    """Stop a running answer: its asker or the session owner. It ends as cancelled."""
    try:
        found = await session_access.load(db, ctx, session_id)
        role = (
            await db.execute(
                select(Message.role).where(
                    Message.id == message_id, Message.session_id == session_id
                )
            )
        ).scalar_one_or_none()
        if role != "assistant":
            raise api_error(status.HTTP_404_NOT_FOUND, CODE_MESSAGE_NOT_FOUND, "Message not found")
        if not found.owned:
            askers = await store.answer_askers(db, [message_id])
            if askers.get(message_id) != ctx.user.id:
                raise api_error(
                    status.HTTP_403_FORBIDDEN,
                    CODE_STOP_NOT_ALLOWED,
                    "Only who asked or the session owner can stop this answer",
                )
    finally:
        await db.close()
    if not await live.stop_answer(message_id):
        raise api_error(status.HTTP_409_CONFLICT, CODE_NOT_STREAMING, "The answer is not running")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
