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
from pydantic import BaseModel
from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert

from magi.casper import notify, permissions
from magi.casper.deps import AuthContext, DbSession, api_error, require_any
from magi.casper.notification_models import Notification, NotificationPreference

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
    # session_title, document_title, actor_name, level, provider_name, run_label, key_name: each
    # only when the caller may read the target now.
    params: dict[str, str]
    # {type: session|document|run|provider|api_keys, id, message_id?}; null when not readable.
    link: dict[str, str] | None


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
    return {kind: bool(stored.get(kind, True)) for kind in notify.KINDS}


@router.get("/preferences")
async def get_preferences(ctx: Member, db: DbSession) -> dict[str, bool]:
    return await _preferences(db, ctx.user.id)


@router.put("/preferences")
async def put_preferences(body: dict[str, bool], ctx: Member, db: DbSession) -> dict[str, bool]:
    """A partial or full map of kinds to switches. An unknown kind changes nothing."""
    unknown = sorted(set(body) - set(notify.KINDS))
    if unknown:
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            CODE_UNKNOWN_KIND,
            f"Unknown notification kind: {unknown[0][:64]}",
        )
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
            )
            for r in rows
        ],
        total=int(total),
        unread=int(unread_total),
    )


@router.post("/read-all", status_code=status.HTTP_204_NO_CONTENT)
async def read_all(ctx: Member, db: DbSession) -> Response:
    await db.execute(
        update(Notification)
        .where(Notification.user_id == ctx.user.id, Notification.read_at.is_(None))
        .values(read_at=ctx.now)
    )
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{notification_id}/read", status_code=status.HTTP_204_NO_CONTENT)
async def read_one(notification_id: uuid.UUID, ctx: Member, db: DbSession) -> Response:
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
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/{notification_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_one(notification_id: uuid.UUID, ctx: Member, db: DbSession) -> Response:
    found = (
        await db.execute(
            delete(Notification)
            .where(Notification.id == notification_id, Notification.user_id == ctx.user.id)
            .returning(Notification.id)
        )
    ).scalar_one_or_none()
    if found is None:
        raise _not_found()
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
