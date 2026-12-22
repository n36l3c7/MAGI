"""Whether the login or key a live stream was opened with is still good."""

import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import api_keys, auth_service, permissions
from magi.casper.models import LoginSession, LoginState, Role, User


async def current_permissions(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    login_session_id: uuid.UUID | None,
    api_key_id: uuid.UUID | None,
    now: datetime,
) -> frozenset[str] | None:
    """The caller's permissions, read again by the rules of the auth dependency (a valid
    unrestricted login of an active user, or a usable key); None when not valid any more."""
    if api_key_id is not None:
        caller = await api_keys.current(db, api_key_id, now)
        if caller is None or caller.user.id != user_id:
            return None
        return caller.permissions
    row = (
        await db.execute(
            select(LoginSession, User, Role)
            .join(User, User.id == LoginSession.user_id)
            .join(Role, Role.id == User.role_id)
            .where(LoginSession.id == login_session_id)
        )
    ).one_or_none()
    if row is None:
        return None
    login, user, role = row
    if user.id != user_id or not user.is_active:
        return None
    if not auth_service.session_is_valid(login, now):
        return None
    if login.state == LoginState.MFA_PENDING.value:
        return None
    mfa_required = await auth_service.mfa_required_for(db, role)
    if auth_service.compute_state(user, mfa_required) is not LoginState.FULL:
        return None
    return permissions.effective(role.permissions)
