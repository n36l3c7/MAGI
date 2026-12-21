"""Chat sessions: ``sessions.use``. Private to the owner unless explicitly shared."""

import uuid
from datetime import timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import func, or_, select

from magi.balthasar import service as provider_service
from magi.balthasar.registry import ProviderUnavailable, registry
from magi.casper import audit, permissions
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.deps import AuthContext, DbSession, api_error, require
from magi.casper.models import ChatSession, SessionVisibility, User
from magi.casper.routes.common import Pagination
from magi.casper.schemas import ChatSessionCreate, ChatSessionOut, ChatSessionUpdate, Page
from magi.config import get_settings
from magi.orchestrator import store
from magi.orchestrator.queries import personal_source_count

router = APIRouter(prefix="/sessions", tags=["sessions"])

Member = Annotated[AuthContext, Depends(require(permissions.SESSIONS_USE))]


def _not_found() -> Exception:
    return api_error(status.HTTP_404_NOT_FOUND, "session_not_found", "Session not found")


def _visible(user_id: uuid.UUID) -> object:
    """Own sessions plus shared ones. Applied in the query, never after it."""
    return or_(
        ChatSession.owner_id == user_id,
        ChatSession.visibility == SessionVisibility.SHARED.value,
    )


def _out(chat: ChatSession, owner_name: str, me: uuid.UUID) -> ChatSessionOut:
    return ChatSessionOut(
        id=chat.id,
        owner_id=chat.owner_id,
        owner_display_name=owner_name,
        owned=chat.owner_id == me,
        title=chat.title,
        provider=chat.provider,
        model=chat.model,
        visibility=SessionVisibility(chat.visibility).value,
        created_at=chat.created_at,
        updated_at=chat.updated_at,
        archived_at=chat.archived_at,
    )


async def _owner_name(db: DbSession, owner_id: uuid.UUID) -> str:
    return (await db.execute(select(User.display_name).where(User.id == owner_id))).scalar_one()


async def get_visible_session(
    db: DbSession, ctx: AuthContext, session_id: uuid.UUID, *, lock: bool = False
) -> tuple[ChatSession, str]:
    stmt = (
        select(ChatSession, User.display_name)
        .join(User, User.id == ChatSession.owner_id)
        .where(ChatSession.id == session_id, _visible(ctx.user.id))  # type: ignore[arg-type]
    )
    if lock:
        stmt = stmt.with_for_update(of=ChatSession)
    row = (await db.execute(stmt)).one_or_none()
    if row is None:
        raise _not_found()
    return row[0], row[1]


def private(chat: ChatSession) -> bool:
    """Audit events about a private session are shown only to their actor (the owner);
    those of a shared session to every auditor."""
    return chat.visibility != SessionVisibility.SHARED.value


def require_owner(chat: ChatSession, ctx: AuthContext) -> None:
    if chat.owner_id != ctx.user.id:
        raise api_error(
            status.HTTP_403_FORBIDDEN, "not_session_owner", "Only the owner can change this session"
        )


async def validate_selection(db: DbSession, provider_id: str, model: str) -> None:
    """422 unless the provider exists, is enabled and configured, and offers ``model``.

    The model is checked only when the provider can list its models. The read
    transaction is ended before contacting the provider.
    """
    try:
        config = await registry.load(db, provider_id)
        registry.check_usable(config)
    except ProviderUnavailable as exc:
        raise api_error(status.HTTP_422_UNPROCESSABLE_CONTENT, exc.code, exc.message) from None
    finally:
        # Ends the read transaction (commit, not rollback: loaded objects stay usable).
        await db.commit()
    try:
        await provider_service.check_model(config, model)
    except ProviderUnavailable as exc:
        raise api_error(status.HTTP_422_UNPROCESSABLE_CONTENT, exc.code, exc.message) from None


@router.get("")
async def list_sessions(
    ctx: Member,
    db: DbSession,
    page: Pagination,
    scope: Annotated[Literal["mine", "shared", "all"], Query()] = "all",
    include_archived: bool = False,
) -> Page[ChatSessionOut]:
    conditions: list[object] = [_visible(ctx.user.id)]
    if scope == "mine":
        conditions.append(ChatSession.owner_id == ctx.user.id)
    elif scope == "shared":
        conditions.append(ChatSession.visibility == SessionVisibility.SHARED.value)
    if not include_archived:
        conditions.append(ChatSession.archived_at.is_(None))
    total = (
        await db.execute(select(func.count()).select_from(ChatSession).where(*conditions))  # type: ignore[arg-type]
    ).scalar_one()
    rows = (
        await db.execute(
            select(ChatSession, User.display_name)
            .join(User, User.id == ChatSession.owner_id)
            .where(*conditions)  # type: ignore[arg-type]
            .order_by(ChatSession.updated_at.desc(), ChatSession.id)
            .limit(page.limit)
            .offset(page.offset)
        )
    ).all()
    return Page(
        items=[_out(chat, name, ctx.user.id) for chat, name in rows],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_session(body: ChatSessionCreate, ctx: Member, db: DbSession) -> ChatSessionOut:
    await validate_selection(db, body.provider, body.model)
    chat = ChatSession(
        owner_id=ctx.user.id,
        title=body.title,
        provider=body.provider,
        model=body.model,
        visibility=SessionVisibility.PRIVATE.value,
    )
    db.add(chat)
    await db.flush()
    audit.record(
        db,
        ctx.user,
        AuditAction.SESSION_CREATED,
        AuditTarget.SESSION,
        chat.id,
        {"provider": chat.provider, "model": chat.model},
        at=ctx.now,
        personal=True,  # a new session is private
    )
    await db.commit()
    await db.refresh(chat)
    return _out(chat, ctx.user.display_name, ctx.user.id)


@router.get("/{session_id}")
async def get_session(session_id: uuid.UUID, ctx: Member, db: DbSession) -> ChatSessionOut:
    chat, name = await get_visible_session(db, ctx, session_id)
    return _out(chat, name, ctx.user.id)


@router.patch("/{session_id}")
async def update_session(
    session_id: uuid.UUID, body: ChatSessionUpdate, ctx: Member, db: DbSession
) -> ChatSessionOut:
    fields = body.model_fields_set
    if fields & {"provider", "model"}:
        current, _ = await get_visible_session(db, ctx, session_id)
        require_owner(current, ctx)
        await validate_selection(
            db,
            body.provider if body.provider is not None else current.provider,
            body.model if body.model is not None else current.model,
        )
    chat, name = await get_visible_session(db, ctx, session_id, lock=True)
    require_owner(chat, ctx)
    sharing = (
        "visibility" in fields
        and body.visibility == SessionVisibility.SHARED.value
        and chat.visibility != SessionVisibility.SHARED.value
    )
    acknowledged = False
    if sharing:
        # The same row lock as the start of an answer: an answer streaming now was
        # built for a private session and may be using personal documents.
        await store.expire_stale(
            db,
            now=ctx.now,
            cutoff=ctx.now - timedelta(seconds=get_settings().chat_stream_stale_seconds),
            session_id=chat.id,
        )
        if await store.has_streaming(db, chat.id):
            raise api_error(
                status.HTTP_409_CONFLICT,
                "stream_in_progress",
                "An answer is streaming in this session; share it once the answer is done",
            )
        # The answers may quote documents that are personal to the owner.
        personal = await personal_source_count(db, chat.id, chat.owner_id)
        acknowledged = body.acknowledge_personal_sources
        if personal and not acknowledged:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail={
                    "code": "personal_sources_require_acknowledgement",
                    "message": (
                        "Answers in this session used personal documents; "
                        "set acknowledge_personal_sources to share it anyway"
                    ),
                    "personal_sources": personal,
                },
            )
    # Titles are not written to the log: they may describe private work.
    updated: list[str] = []
    if "title" in fields and body.title is not None and body.title != chat.title:
        chat.title = body.title
        updated.append("title")
    before = {"provider": chat.provider, "model": chat.model}
    if "provider" in fields and body.provider is not None:
        chat.provider = body.provider
    if "model" in fields and body.model is not None:
        chat.model = body.model
    after = {"provider": chat.provider, "model": chat.model}
    if after != before:
        audit.record(
            db,
            ctx.user,
            AuditAction.SESSION_MODEL_CHANGED,
            AuditTarget.SESSION,
            chat.id,
            {"before": before, "after": after},
            at=ctx.now,
            personal=private(chat),
        )
    if "archived" in fields and body.archived is not None:
        if body.archived and chat.archived_at is None:
            chat.archived_at = ctx.now
            updated.append("archived")
        elif not body.archived and chat.archived_at is not None:
            chat.archived_at = None
            updated.append("archived")
    if updated:
        audit.record(
            db,
            ctx.user,
            AuditAction.SESSION_UPDATED,
            AuditTarget.SESSION,
            chat.id,
            {"changed": updated, "archived": chat.archived_at is not None},
            at=ctx.now,
            personal=private(chat),
        )
    if (
        "visibility" in fields
        and body.visibility is not None
        and body.visibility != chat.visibility
    ):
        chat.visibility = body.visibility
        action = (
            AuditAction.SESSION_SHARED
            if body.visibility == "shared"
            else AuditAction.SESSION_UNSHARED
        )
        audit.record(
            db,
            ctx.user,
            action,
            AuditTarget.SESSION,
            chat.id,
            {"acknowledged": acknowledged} if sharing else None,
            at=ctx.now,
            # Sharing and unsharing are shown to every auditor.
            personal=False,
        )
    await db.commit()
    await db.refresh(chat)
    return _out(chat, name, ctx.user.id)


@router.delete("/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_session(session_id: uuid.UUID, ctx: Member, db: DbSession) -> Response:
    chat, _ = await get_visible_session(db, ctx, session_id, lock=True)
    require_owner(chat, ctx)
    audit.record(
        db,
        ctx.user,
        AuditAction.SESSION_DELETED,
        AuditTarget.SESSION,
        chat.id,
        at=ctx.now,
        personal=private(chat),
    )
    await db.delete(chat)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
