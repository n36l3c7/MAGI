"""The caller's own session labels and pins: ``sessions.use``.

Labels belong to a user and have no nesting. Nobody sees another user's: another user's
label id answers 404, like one that does not exist. A label or a pin can be put on any
session the caller may read. They change nothing of the session, so they are not audited.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError

from magi.casper import permissions, session_access
from magi.casper.deps import AuthContext, DbSession, api_error, hold_account, require
from magi.casper.models import SessionLabel, SessionLabelLink, SessionPin
from magi.casper.schemas import (
    Listing,
    SessionLabelBody,
    SessionLabelOut,
)

router = APIRouter(tags=["session labels"])

Member = Annotated[AuthContext, Depends(require(permissions.SESSIONS_USE))]

# Labels of one user.
MAX_LABELS = 100


def _not_found() -> Exception:
    return api_error(status.HTTP_404_NOT_FOUND, "label_not_found", "Label not found")


def _taken() -> Exception:
    return api_error(status.HTTP_409_CONFLICT, "label_exists", "You already have this label")


def _done() -> Response:
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def _mine(db: DbSession, ctx: AuthContext, label_id: uuid.UUID) -> SessionLabel:
    stmt = (
        select(SessionLabel)
        .where(SessionLabel.id == label_id, SessionLabel.user_id == ctx.user.id)
        .with_for_update()
    )
    label = (await db.execute(stmt)).scalar_one_or_none()
    if label is None:
        raise _not_found()
    return label


async def _commit(db: DbSession) -> None:
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise _taken() from None


@router.get("/session-labels")
async def list_labels(ctx: Member, db: DbSession) -> Listing[SessionLabelOut]:
    rows = await db.execute(
        select(SessionLabel)
        .where(SessionLabel.user_id == ctx.user.id)
        .order_by(func.lower(SessionLabel.name), SessionLabel.id)
    )
    return Listing.of([SessionLabelOut(id=label.id, name=label.name) for label in rows.scalars()])


@router.post("/session-labels", status_code=status.HTTP_201_CREATED)
async def create_label(body: SessionLabelBody, ctx: Member, db: DbSession) -> SessionLabelOut:
    # Alone: two requests of the user cannot both pass the limit.
    await hold_account(db, ctx, alone=True)
    count = await db.execute(
        select(func.count()).select_from(SessionLabel).where(SessionLabel.user_id == ctx.user.id)
    )
    if count.scalar_one() >= MAX_LABELS:
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "too_many_labels", "You have too many labels"
        )
    label = SessionLabel(user_id=ctx.user.id, name=body.name)
    db.add(label)
    await _commit(db)
    await db.refresh(label)
    return SessionLabelOut(id=label.id, name=label.name)


@router.patch("/session-labels/{label_id}")
async def rename_label(
    label_id: uuid.UUID, body: SessionLabelBody, ctx: Member, db: DbSession
) -> SessionLabelOut:
    await hold_account(db, ctx)
    label = await _mine(db, ctx, label_id)
    label.name = body.name
    await _commit(db)
    return SessionLabelOut(id=label_id, name=body.name)


@router.delete("/session-labels/{label_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_label(label_id: uuid.UUID, ctx: Member, db: DbSession) -> Response:
    await hold_account(db, ctx)
    await db.delete(await _mine(db, ctx, label_id))
    await db.commit()
    return _done()


@router.put(
    "/session-labels/{label_id}/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def label_session(
    label_id: uuid.UUID, session_id: uuid.UUID, ctx: Member, db: DbSession
) -> Response:
    await hold_account(db, ctx)
    await session_access.load(db, ctx, session_id)
    await _mine(db, ctx, label_id)
    await db.execute(
        insert(SessionLabelLink)
        .values(label_id=label_id, session_id=session_id)
        .on_conflict_do_nothing()
    )
    await db.commit()
    return _done()


@router.delete(
    "/session-labels/{label_id}/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def unlabel_session(
    label_id: uuid.UUID, session_id: uuid.UUID, ctx: Member, db: DbSession
) -> Response:
    """Allowed whether the session is still readable or not: it is the caller's label."""
    await hold_account(db, ctx)
    await _mine(db, ctx, label_id)
    await db.execute(
        delete(SessionLabelLink).where(
            SessionLabelLink.label_id == label_id, SessionLabelLink.session_id == session_id
        )
    )
    await db.commit()
    return _done()


@router.put("/sessions/{session_id}/pin", status_code=status.HTTP_204_NO_CONTENT)
async def pin_session(session_id: uuid.UUID, ctx: Member, db: DbSession) -> Response:
    await hold_account(db, ctx)
    await session_access.load(db, ctx, session_id)
    await db.execute(
        insert(SessionPin)
        .values(user_id=ctx.user.id, session_id=session_id)
        .on_conflict_do_nothing()
    )
    await db.commit()
    return _done()


@router.delete("/sessions/{session_id}/pin", status_code=status.HTTP_204_NO_CONTENT)
async def unpin_session(session_id: uuid.UUID, ctx: Member, db: DbSession) -> Response:
    await hold_account(db, ctx)
    # Like every route of a session: whoever cannot read it is told it is not there.
    await session_access.load(db, ctx, session_id)
    await db.execute(
        delete(SessionPin).where(
            SessionPin.user_id == ctx.user.id, SessionPin.session_id == session_id
        )
    )
    await db.commit()
    return _done()
