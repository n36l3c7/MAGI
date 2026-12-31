"""In-app notifications of the signed-in user, and their switches per kind.

Any signed-in user, for their own notifications only: someone else's id gets the 404 of
an unknown one. What an item shows (``params``, ``link``) is computed now, with the
caller's rights (``magi.casper.notify.render``). Reading, deleting and the switches are
the caller's own state and are not audited.
"""

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from magi.casper import mail, notification_stream, notify, permissions
from magi.casper.deps import AuthContext, ClockDep, DbSession, api_error, hold_account, require_any
from magi.casper.notification_models import (
    EXTRA_PREFERENCES,
    Notification,
    NotificationPreference,
)
from magi.casper.schemas import StrictModel
from magi.casper.sse import Emit, EventStreamResponse

router = APIRouter(prefix="/notifications", tags=["notifications"])

# Any signed-in member, whatever their permissions: each one reads only their own.
Member = Annotated[AuthContext, Depends(require_any(*sorted(permissions.ALL_PERMISSIONS)))]

CODE_NOT_FOUND = "notification_not_found"
CODE_UNKNOWN_KIND = "unknown_kind"
MAX_LIMIT = 100


class NotificationOut(BaseModel):
    id: uuid.UUID
    kind: str
    created_at: datetime
    read_at: datetime | None
    # session_title, document_title, actor_name, level, scope ("team"), provider_name, percent,
    # month, run_label and a run's outcome (status, cases, failed_cases, recall_at_5,
    # recall_at_10, mrr, off_topic_rejection), key_name, stage (soon, due) and review_by of a
    # review, status of a share request: each only when the caller may read the target now.
    params: dict[str, str]
    # {type: session|document|run|provider|api_keys|share_request, id, message_id?,
    # comment_id?}; null when not readable.
    link: dict[str, str] | None
    # The account of ``actor_name`` was deleted. False when no actor is shown.
    actor_deleted: bool


class NotificationListOut(BaseModel):
    items: list[NotificationOut]
    total: int
    # The caller's unread notifications, whatever the filters.
    unread: int


def _not_found() -> Exception:
    return api_error(status.HTTP_404_NOT_FOUND, CODE_NOT_FOUND, "Notification not found")


async def _preferences(db: DbSession, user_id: uuid.UUID) -> dict[str, bool]:
    stored = dict(
        (
            await db.execute(
                select(NotificationPreference.kind, NotificationPreference.enabled).where(
                    NotificationPreference.user_id == user_id
                )
            )
        ).all()
    )
    return {
        k: k in notify.ALWAYS_ON or bool(stored.get(k, True))
        for k in (*notify.KINDS, *EXTRA_PREFERENCES)
    }


@router.get("/preferences")
async def get_preferences(ctx: Member, db: DbSession) -> dict[str, bool]:
    return await _preferences(db, ctx.user.id)


@router.patch("/preferences")
async def update_preferences(body: dict[str, bool], ctx: Member, db: DbSession) -> dict[str, bool]:
    """A partial or full map of kinds (and ``session.team_shared``) to switches. An
    unknown one, or one that cannot be switched off, changes nothing."""
    unknown = sorted(set(body) - set(notify.KINDS) - set(EXTRA_PREFERENCES))
    if unknown:
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            CODE_UNKNOWN_KIND,
            f"Unknown notification kind: {unknown[0][:64]}",
        )
    refused = sorted(kind for kind, on in body.items() if not on and kind in notify.ALWAYS_ON)
    if refused:
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "notification_always_on",
            f"This kind cannot be switched off: {refused[0]}",
        )
    await hold_account(db, ctx)
    for kind, enabled in body.items():
        await db.execute(
            pg_insert(NotificationPreference)
            .values(user_id=ctx.user.id, kind=kind, enabled=enabled)
            .on_conflict_do_update(
                index_elements=[NotificationPreference.user_id, NotificationPreference.kind],
                set_={"enabled": enabled},
            )
        )
    await db.commit()
    return await _preferences(db, ctx.user.id)


class EmailPreferencesOut(BaseModel):
    # Whether this instance can send alerts at all.
    mail_enabled: bool
    # One switch per kind that can be sent by e-mail; a kind left out cannot.
    kinds: dict[str, bool]


class EmailPreferencesPatch(StrictModel):
    kinds: dict[str, bool] = Field(default_factory=dict)
    # Of the instance, not the caller's: accepted so that an answer can be sent back, ignored.
    mail_enabled: bool | None = None


async def _email_switches(db: DbSession, user_id: uuid.UUID) -> dict[str, bool]:
    on = set(
        (
            await db.execute(
                select(NotificationPreference.kind).where(
                    NotificationPreference.user_id == user_id,
                    NotificationPreference.email.is_(True),
                )
            )
        ).scalars()
    )
    return {kind: kind in on for kind in notify.KINDS if kind in notify.MAILABLE}


async def _email_answer(db: DbSession, user_id: uuid.UUID) -> EmailPreferencesOut:
    # Alerts go out only with mail on and a public URL for their links.
    return EmailPreferencesOut(
        mail_enabled=mail.recovery_available(await mail.load(db)),
        kinds=await _email_switches(db, user_id),
    )


@router.get("/preferences/email")
async def get_email_preferences(ctx: Member, db: DbSession) -> EmailPreferencesOut:
    """The e-mail switch of each kind, off unless switched on. An e-mail goes out only for a
    notification that is also received in the app."""
    return await _email_answer(db, ctx.user.id)


@router.patch("/preferences/email")
async def update_email_preferences(
    patch: EmailPreferencesPatch, ctx: Member, db: DbSession
) -> EmailPreferencesOut:
    """A partial or full map of kinds to e-mail switches. An unknown kind, or one that
    cannot be mailed, changes nothing."""
    body = patch.kinds
    unknown = sorted(set(body) - set(notify.KINDS))
    if unknown:
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            CODE_UNKNOWN_KIND,
            f"Unknown notification kind: {unknown[0][:64]}",
        )
    refused = sorted(kind for kind, on in body.items() if on and kind not in notify.MAILABLE)
    if refused:
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "email_not_available",
            f"This kind is not sent by e-mail: {refused[0]}",
        )
    await hold_account(db, ctx)
    for kind, on in body.items():
        await db.execute(
            pg_insert(NotificationPreference)
            .values(user_id=ctx.user.id, kind=kind, enabled=True, email=on)
            .on_conflict_do_update(
                index_elements=[NotificationPreference.user_id, NotificationPreference.kind],
                set_={"email": on},
            )
        )
    await db.commit()
    return await _email_answer(db, ctx.user.id)


@router.get(
    "/stream",
    response_class=Response,
    responses={200: {"content": {"text/event-stream": {}}, "description": "Changes, live"}},
)
async def stream_notifications(ctx: Member, db: DbSession, clock: ClockDep) -> Response:
    """The caller's own notifications as they change: ids and the unread count. Starts
    with ``notifications.sync``; ends with ``revoked`` when the login or key does."""
    sub = notification_stream.Subscriber(
        user_id=ctx.user.id,
        login_session_id=None if ctx.login is None else ctx.login.id,
        api_key_id=None if ctx.api_key is None else ctx.api_key.id,
        clock=clock,
    )
    # No pooled connection is held while the stream is open.
    await db.close()
    try:
        notification_stream.hub.attach(sub)
    except notification_stream.TooManyStreams:
        raise api_error(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "too_many_live_streams",
            "Too many live views are open; close one first",
        ) from None

    async def stream(emit: Emit) -> None:
        await notification_stream.pump(sub, emit)

    async def gone() -> None:
        notification_stream.hub.detach(sub)

    return EventStreamResponse(stream, on_abort=gone)


@router.get("")
async def list_notifications(
    ctx: Member,
    db: DbSession,
    unread: bool = False,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> NotificationListOut:
    mine = Notification.user_id == ctx.user.id
    conditions = [mine]
    if unread:
        conditions.append(Notification.read_at.is_(None))
    total = (
        await db.execute(select(func.count()).select_from(Notification).where(*conditions))
    ).scalar_one()
    unread_total = (
        await db.execute(
            select(func.count())
            .select_from(Notification)
            .where(mine, Notification.read_at.is_(None))
        )
    ).scalar_one()
    rows = list(
        (
            await db.execute(
                select(Notification)
                .where(*conditions)
                .order_by(Notification.created_at.desc(), Notification.id.desc())
                .limit(limit)
                .offset(offset)
            )
        ).scalars()
    )
    shown = await notify.render(db, ctx.user.id, ctx.permissions, rows, narrowed=ctx.narrowed)
    return NotificationListOut(
        items=[
            NotificationOut(
                id=r.id,
                kind=r.kind,
                created_at=r.created_at,
                read_at=r.read_at,
                params=shown[r.id].params,
                link=shown[r.id].link,
                actor_deleted=shown[r.id].actor_deleted,
            )
            for r in rows
        ],
        total=int(total),
        unread=int(unread_total),
    )


@router.post("/read-all", status_code=status.HTTP_204_NO_CONTENT)
async def read_all(ctx: Member, db: DbSession) -> Response:
    await hold_account(db, ctx)
    found = await db.execute(
        update(Notification)
        .where(Notification.user_id == ctx.user.id, Notification.read_at.is_(None))
        .values(read_at=ctx.now)
        .returning(Notification.id)
    )
    notification_stream.note(db, "read", [(ctx.user.id, item) for item in found.scalars()])
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{notification_id}/read", status_code=status.HTTP_204_NO_CONTENT)
async def read_one(notification_id: uuid.UUID, ctx: Member, db: DbSession) -> Response:
    await hold_account(db, ctx)
    found = (
        await db.execute(
            update(Notification)
            .where(Notification.id == notification_id, Notification.user_id == ctx.user.id)
            .values(read_at=func.coalesce(Notification.read_at, ctx.now))
            .returning(Notification.id)
        )
    ).scalar_one_or_none()
    if found is None:
        raise _not_found()
    notification_stream.note(db, "read", [(ctx.user.id, found)])
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/{notification_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_one(notification_id: uuid.UUID, ctx: Member, db: DbSession) -> Response:
    await hold_account(db, ctx)
    found = (
        await db.execute(
            delete(Notification)
            .where(Notification.id == notification_id, Notification.user_id == ctx.user.id)
            .returning(Notification.id)
        )
    ).scalar_one_or_none()
    if found is None:
        raise _not_found()
    notification_stream.note(db, "deleted", [(ctx.user.id, found)])
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
