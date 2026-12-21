"""The floor of a collaborative session: who may write now.

Stored on the session row (``floor_user_id``, ``floor_expires_at``) and always read and
changed under the session row lock, so the check made when a message is posted is
authoritative. Every function here expects the caller to hold that lock and to commit.

- A draft takes the floor when it is free and renews it when the caller holds it; it
  lapses ``MAGI_FLOOR_IDLE_SECONDS`` after the last draft.
- Posting takes it too, without expiry, for as long as the answer streams; it is
  released when the answer ends. A hold without expiry and without a streaming answer
  is left over from a crash and counts as free.
- A holder who no longer has the ``write`` level does not hold it.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import permissions
from magi.casper.models import ChatSession, Role, User
from magi.casper.session_access import Level, at_least, effective_level, raw_level

CODE_FLOOR_TAKEN = "floor_taken"


@dataclass(frozen=True)
class FloorState:
    holder_id: uuid.UUID | None = None
    holder_display_name: str | None = None
    expires_at: datetime | None = None

    def payload(self) -> dict[str, Any]:
        return {
            "holder_id": str(self.holder_id) if self.holder_id else None,
            "holder_display_name": self.holder_display_name,
            "expires_at": self.expires_at.isoformat() if self.expires_at else None,
        }


FREE = FloorState()


class FloorTaken(Exception):
    def __init__(self, holder: FloorState) -> None:
        super().__init__("floor taken")
        self.holder = holder

    def http(self) -> HTTPException:
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": CODE_FLOOR_TAKEN,
                "message": "Someone else is writing in this session",
                "holder_id": str(self.holder.holder_id),
                "holder_display_name": self.holder.holder_display_name,
            },
        )


async def user_level(db: AsyncSession, session_id: uuid.UUID, user_id: uuid.UUID) -> Level:
    """``user_id``'s level in the session, from a fresh read; inactive users: ``none``."""
    row = (
        await db.execute(
            select(raw_level(user_id), Role.permissions)
            .select_from(ChatSession)
            .join(User, User.id == user_id)
            .join(Role, Role.id == User.role_id)
            .where(ChatSession.id == session_id, User.is_active.is_(True))
        )
    ).one_or_none()
    if row is None:
        return Level.NONE
    return effective_level(row[0], permissions.effective(row[1]))


async def _display_name(db: AsyncSession, user_id: uuid.UUID) -> str | None:
    return (await db.execute(select(User.display_name).where(User.id == user_id))).scalar()


async def current(
    db: AsyncSession, chat: ChatSession, now: datetime, *, streaming: bool
) -> FloorState:
    """The effective floor: lapsed, stale or forfeited holds are reported as free (the
    row is not changed)."""
    holder = chat.floor_user_id
    if holder is None:
        return FREE
    expires = chat.floor_expires_at
    if expires is None and not streaming:
        return FREE
    if expires is not None and expires <= now:
        return FREE
    if not at_least(await user_level(db, chat.id, holder), Level.WRITE):
        return FREE
    return FloorState(holder, await _display_name(db, holder), expires)


async def claim(
    db: AsyncSession,
    chat: ChatSession,
    user_id: uuid.UUID,
    now: datetime,
    *,
    until: datetime | None,
    streaming: bool = False,
    force: bool = False,
) -> tuple[FloorState, uuid.UUID | None]:
    """Give the floor to ``user_id`` until ``until`` (None: until the answer ends).
    Raises ``FloorTaken`` when someone else holds it, unless ``force``. Returns the new
    state and the previous effective holder when it was someone else."""
    held = await current(db, chat, now, streaming=streaming)
    previous = held.holder_id if held.holder_id not in (None, user_id) else None
    if previous is not None and not force:
        raise FloorTaken(held)
    chat.floor_user_id = user_id
    chat.floor_expires_at = until
    return FloorState(user_id, await _display_name(db, user_id), until), previous


def release(chat: ChatSession, user_id: uuid.UUID, *, draft_hold_only: bool = False) -> bool:
    """Free the floor if ``user_id`` holds it (an answer's hold has no expiry; with
    ``draft_hold_only`` it is kept). True when the row changed."""
    if chat.floor_user_id != user_id:
        return False
    if draft_hold_only and chat.floor_expires_at is None:
        return False
    chat.floor_user_id = None
    chat.floor_expires_at = None
    return True


def clear(chat: ChatSession) -> bool:
    if chat.floor_user_id is None and chat.floor_expires_at is None:
        return False
    chat.floor_user_id = None
    chat.floor_expires_at = None
    return True
