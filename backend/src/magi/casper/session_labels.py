"""A user's own labels and pins on sessions.

Every function here takes the user whose they are: nobody reads another user's. Which
sessions the user may see is decided by ``magi.casper.session_access``; a label or pin on a
session no longer readable stays unused until it is readable again.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import ColumnElement, exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.models import ChatSession, SessionLabel, SessionLabelLink, SessionPin


@dataclass(frozen=True, slots=True)
class Mine:
    """What one user put on one session."""

    # (id, name), by name.
    labels: tuple[tuple[uuid.UUID, str], ...] = ()
    pinned: bool = False


NOTHING = Mine()


def labelled(user_id: uuid.UUID, label_id: uuid.UUID) -> ColumnElement[bool]:
    """Sessions that carry this label of the user. Another user's label matches none."""
    return exists().where(
        SessionLabelLink.session_id == ChatSession.id,
        SessionLabelLink.label_id == label_id,
        SessionLabel.id == SessionLabelLink.label_id,
        SessionLabel.user_id == user_id,
    )


def pinned_by(user_id: uuid.UUID) -> ColumnElement[bool]:
    return exists().where(SessionPin.session_id == ChatSession.id, SessionPin.user_id == user_id)


async def of_sessions(
    db: AsyncSession, user_id: uuid.UUID, session_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, Mine]:
    if not session_ids:
        return {}
    ids = list(session_ids)
    rows = await db.execute(
        select(SessionLabelLink.session_id, SessionLabel.id, SessionLabel.name)
        .join(SessionLabel, SessionLabel.id == SessionLabelLink.label_id)
        .where(SessionLabel.user_id == user_id, SessionLabelLink.session_id.in_(ids))
        .order_by(func.lower(SessionLabel.name), SessionLabel.id)
    )
    labels: dict[uuid.UUID, list[tuple[uuid.UUID, str]]] = {}
    for session_id, label_id, name in rows.all():
        labels.setdefault(session_id, []).append((label_id, name))
    pins = set(
        (
            await db.execute(
                select(SessionPin.session_id).where(
                    SessionPin.user_id == user_id, SessionPin.session_id.in_(ids)
                )
            )
        ).scalars()
    )
    return {
        session_id: Mine(tuple(labels.get(session_id, ())), session_id in pins)
        for session_id in {*labels, *pins}
    }
