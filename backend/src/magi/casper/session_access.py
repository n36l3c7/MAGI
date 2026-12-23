"""Who may read a chat session and who may ask in it.

The rules, applied inside the SQL like the document predicates:

- a session is readable by its owner, by everybody when ``team_access`` is not
  ``none``, and by its named members (``session_members``);
- the level of a user is ``owner`` for the owner, otherwise the higher of their member
  level and the team level. ``write`` counts only for a holder of the
  ``sessions.collaborate`` permission (checked on the permission, never on a role
  name); without it the level is ``read``;
- a user who cannot read a session gets 404, the same answer as for a missing one.

Nothing here grants access to documents: whoever reads or asks in a session still sees
only the documents they may read themselves.
"""

import enum
import uuid
from dataclasses import dataclass
from typing import Any

from fastapi import status
from sqlalchemy import ColumnElement, and_, case, exists, literal, not_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import permissions
from magi.casper.deps import AuthContext, api_error, hold_account
from magi.casper.models import (
    ChatSession,
    MemberLevel,
    SessionMember,
    SessionVisibility,
    TeamAccess,
    User,
    UserDeletion,
)


class Level(enum.StrEnum):
    """Effective level of a user in a session (``none``: the session is not readable)."""

    NONE = "none"
    READ = "read"
    WRITE = "write"
    OWNER = "owner"


_RANK = {Level.NONE: 0, Level.READ: 1, Level.WRITE: 2, Level.OWNER: 3}

CODE_NOT_FOUND = "session_not_found"
CODE_NOT_OWNER = "not_session_owner"
CODE_READ_ONLY = "session_read_only"


def _member(user_id: uuid.UUID, *levels: str) -> ColumnElement[bool]:
    conditions = [SessionMember.session_id == ChatSession.id, SessionMember.user_id == user_id]
    if levels:
        conditions.append(SessionMember.level.in_(levels))
    return exists().where(*conditions)


def owned_by(user_id: uuid.UUID) -> ColumnElement[bool]:
    return ChatSession.owner_id == user_id


def readable_by(user_id: uuid.UUID) -> ColumnElement[bool]:
    """Sessions ``user_id`` may read: own, open to the team, or shared with them."""
    return or_(
        owned_by(user_id),
        ChatSession.team_access != TeamAccess.NONE.value,
        _member(user_id),
    )


def retained() -> ColumnElement[bool]:
    """Private sessions of a deleted user while their material is kept: nobody's to read,
    list or delete one by one (``magi.casper.user_deletion``)."""
    return and_(
        ChatSession.visibility == SessionVisibility.PRIVATE.value,
        ChatSession.owner_id.in_(select(UserDeletion.user_id)),
    )


def of_deleted_owner() -> ColumnElement[bool]:
    """Shared sessions whose owner was deleted and that nobody took over. It says nothing
    about reading them: a holder of ``users.delete`` may only delete them."""
    return and_(
        ChatSession.owner_id.in_(select(User.id).where(User.deleted_at.is_not(None))),
        not_(retained()),
    )


def shared_with(user_id: uuid.UUID) -> ColumnElement[bool]:
    """Sessions of someone else that ``user_id`` may read."""
    return and_(ChatSession.owner_id != user_id, readable_by(user_id))


def raw_level(user_id: uuid.UUID) -> ColumnElement[Any]:
    """The level before the permission check, as a SQL expression (``Level`` values)."""
    return case(
        (owned_by(user_id), literal(Level.OWNER.value)),
        (
            or_(
                ChatSession.team_access == TeamAccess.WRITE.value,
                _member(user_id, MemberLevel.WRITE.value),
            ),
            literal(Level.WRITE.value),
        ),
        (
            or_(ChatSession.team_access == TeamAccess.READ.value, _member(user_id)),
            literal(Level.READ.value),
        ),
        else_=literal(Level.NONE.value),
    )


def effective_level(raw: str, granted: frozenset[str]) -> Level:
    """``write`` needs ``sessions.collaborate``; without it the participant reads."""
    level = Level(raw)
    if level is Level.WRITE and permissions.SESSIONS_COLLABORATE not in granted:
        return Level.READ
    return level


def at_least(level: Level, wanted: Level) -> bool:
    return _RANK[level] >= _RANK[wanted]


@dataclass(frozen=True)
class SessionAccess:
    chat: ChatSession
    owner_name: str
    level: Level
    owner_deleted: bool = False

    @property
    def owned(self) -> bool:
        return self.level is Level.OWNER


def not_found() -> Exception:
    return api_error(status.HTTP_404_NOT_FOUND, CODE_NOT_FOUND, "Session not found")


async def load(
    db: AsyncSession, ctx: AuthContext, session_id: uuid.UUID, *, lock: bool = False
) -> SessionAccess:
    """The session with the caller's level, in one query filtered by ``readable_by``.
    404 when the caller may not read it. ``lock`` takes the session row lock, after
    holding the caller's account (``deps.hold_account``)."""
    if lock:
        await hold_account(db, ctx)
    stmt = (
        select(ChatSession, User.display_name, raw_level(ctx.user.id), User.deleted_at)
        .join(User, User.id == ChatSession.owner_id)
        .where(ChatSession.id == session_id, readable_by(ctx.user.id))
    )
    if lock:
        stmt = stmt.with_for_update(of=ChatSession)
    row = (await db.execute(stmt)).one_or_none()
    if row is None:
        raise not_found()
    level = effective_level(row[2], ctx.permissions)
    if level is Level.NONE:  # pragma: no cover - excluded by the WHERE above
        raise not_found()
    return SessionAccess(row[0], row[1], level, row[3] is not None)


async def has_members(db: AsyncSession, session_id: uuid.UUID) -> bool:
    """Whether the session has at least one named member (for the derived visibility)."""
    found = await db.execute(
        select(SessionMember.user_id).where(SessionMember.session_id == session_id).limit(1)
    )
    return found.first() is not None


def require_owner(chat: ChatSession, ctx: AuthContext) -> None:
    if chat.owner_id != ctx.user.id:
        raise api_error(
            status.HTTP_403_FORBIDDEN, CODE_NOT_OWNER, "Only the owner can change this session"
        )


def require_write(found: SessionAccess) -> None:
    if not at_least(found.level, Level.WRITE):
        raise api_error(
            status.HTTP_403_FORBIDDEN,
            CODE_READ_ONLY,
            "You can read this session but not ask questions in it",
        )
