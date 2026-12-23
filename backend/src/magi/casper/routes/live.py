"""Live channel of a session: the event stream, the draft and the floor.

Any reader of a session may listen; drafting needs the ``write`` level. The floor is
checked and changed under the session row lock (``magi.casper.floor``); a draft is
kept only while it is being typed (``magi.casper.live``), never logged or audited.

An API key may read the event stream of a session its owner may read; the draft and floor
routes refuse it (``magi.casper.api_keys``).
"""

import uuid
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Response, status
from pydantic import AfterValidator, StringConstraints

from magi.casper import floor, instance_settings, live, permissions, session_access
from magi.casper.deps import AuthContext, ClockDep, DbSession, api_error, require
from magi.casper.schemas import MESSAGE_MAX_LENGTH, StrictModel, no_nul
from magi.casper.sse import Emit, EventStreamResponse
from magi.orchestrator import store

router = APIRouter(prefix="/sessions", tags=["live"])

Member = Annotated[AuthContext, Depends(require(permissions.SESSIONS_USE))]

CODE_DRAFT_RATE_LIMITED = "draft_rate_limited"
CODE_DRAFT_TOO_LONG = "draft_too_long"
CODE_STREAM_IN_PROGRESS = "stream_in_progress"
CODE_TOO_MANY_LIVE_STREAMS = "too_many_live_streams"


def access_mark(session_id: uuid.UUID) -> live.Mark:
    """The session's access generation, taken before the caller's access is checked
    (declared before the authentication dependency, which FastAPI resolves in order)."""
    return live.hub.mark(session_id)


AccessMark = Annotated[live.Mark, Depends(access_mark)]


class DraftPut(StrictModel):
    # Empty clears the text but keeps the floor.
    text: Annotated[str, StringConstraints(max_length=MESSAGE_MAX_LENGTH), AfterValidator(no_nul)]


def _streaming_conflict() -> Exception:
    return api_error(
        status.HTTP_409_CONFLICT,
        CODE_STREAM_IN_PROGRESS,
        "An answer is streaming in this session",
    )


@router.get(
    "/{session_id}/events",
    response_class=Response,
    responses={200: {"content": {"text/event-stream": {}}, "description": "Live events"}},
)
async def events(
    session_id: uuid.UUID, mark: AccessMark, ctx: Member, db: DbSession, clock: ClockDep
) -> Response:
    try:
        found = await session_access.load(db, ctx, session_id)
        sub = live.Subscriber(
            session_id=session_id,
            user_id=ctx.user.id,
            display_name=ctx.user.display_name,
            login_session_id=None if ctx.login is None else ctx.login.id,
            api_key_id=None if ctx.api_key is None else ctx.api_key.id,
            clock=clock,
            kind=live.Kind.EVENTS,
            level=found.level,
            include_shared=ctx.has(permissions.DOCUMENTS_READ_SHARED),
            granted=ctx.permissions,
            mark=mark,
        )
        try:
            await live.connect(db, found.chat, sub)
        except live.TooManyStreams:
            raise api_error(
                status.HTTP_429_TOO_MANY_REQUESTS,
                CODE_TOO_MANY_LIVE_STREAMS,
                "Too many live views are open; close one first",
            ) from None
    finally:
        # No pooled connection is held while the stream is open.
        await db.close()

    async def stream(emit: Emit) -> None:
        await live.pump(sub, emit)

    async def gone() -> None:
        live.hub.detach(sub)

    return EventStreamResponse(stream, on_abort=gone)


@router.put("/{session_id}/draft", status_code=status.HTTP_204_NO_CONTENT)
async def put_draft(
    session_id: uuid.UUID, body: DraftPut, ctx: Member, db: DbSession, clock: ClockDep
) -> Response:
    """Publish the draft: takes the floor if free, renews it if held by the caller."""
    settings = instance_settings.effective()
    found = await session_access.load(db, ctx, session_id, lock=True)
    session_access.require_write(found)
    if len(body.text) > settings.draft_max_chars:
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            CODE_DRAFT_TOO_LONG,
            f"A draft may be at most {settings.draft_max_chars} characters long",
        )
    chat = found.chat
    if chat.archived_at is not None:
        raise api_error(status.HTTP_409_CONFLICT, "session_archived", "The session is archived")
    if not live.hub.draft_allowed(session_id, ctx.user.id, settings.draft_min_interval_ms):
        raise api_error(
            status.HTTP_429_TOO_MANY_REQUESTS, CODE_DRAFT_RATE_LIMITED, "Drafts are sent too often"
        )
    now = clock.now()
    await store.expire_stale(
        db,
        now=now,
        cutoff=now - timedelta(seconds=settings.chat_stream_stale_seconds),
        session_id=chat.id,
    )
    if await store.has_streaming(db, chat.id):
        raise _streaming_conflict()
    until = now + timedelta(seconds=settings.floor_idle_seconds)
    try:
        state, _ = await floor.claim(db, chat, ctx.user.id, now, until=until)
    except floor.FloorTaken as exc:
        raise exc.http() from None
    await live.save_draft(db, session_id, ctx.user.id, body.text)
    await db.commit()
    live.hub.floor_changed(session_id, state, clock)
    live.hub.set_draft(session_id, ctx.user.id, body.text)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/{session_id}/draft", status_code=status.HTTP_204_NO_CONTENT)
async def delete_draft(
    session_id: uuid.UUID, ctx: Member, db: DbSession, clock: ClockDep
) -> Response:
    """Drop the caller's draft and release the floor if they hold it (idempotent). The
    hold of a streaming answer stays until the answer ends."""
    chat = (await session_access.load(db, ctx, session_id, lock=True)).chat
    released = floor.release(chat, ctx.user.id, draft_hold_only=True)
    await live.save_draft(db, session_id, ctx.user.id, "")
    await db.commit()
    live.hub.clear_draft(session_id, ctx.user.id)
    if released:
        live.hub.floor_changed(session_id, floor.FREE, clock)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{session_id}/floor/take", status_code=status.HTTP_204_NO_CONTENT)
async def take_floor(
    session_id: uuid.UUID, ctx: Member, db: DbSession, clock: ClockDep
) -> Response:
    """The owner takes the floor from anybody; the previous holder's draft is dropped."""
    chat = (await session_access.load(db, ctx, session_id, lock=True)).chat
    session_access.require_owner(chat, ctx)
    now = clock.now()
    await store.expire_stale(
        db,
        now=now,
        cutoff=now - timedelta(seconds=instance_settings.effective().chat_stream_stale_seconds),
        session_id=chat.id,
    )
    if await store.has_streaming(db, chat.id):
        raise _streaming_conflict()
    until = now + timedelta(seconds=instance_settings.effective().floor_idle_seconds)
    state, _ = await floor.claim(db, chat, ctx.user.id, now, until=until, force=True)
    await live.drop_others_drafts(db, session_id, ctx.user.id)
    await db.commit()
    live.hub.floor_changed(session_id, state, clock)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
