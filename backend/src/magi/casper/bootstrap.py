"""The first administrator, and the one way an administrator is created outside the
users API: shared by ``create-admin`` of the command line and the first-run setup.

Functions add changes to the given database session; the caller commits.
"""

import ipaddress
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import exists, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import audit, auth_service, permissions
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.auth_service import AuthServiceError
from magi.casper.models import Role, User


async def lock(db: AsyncSession) -> None:
    """Held until the transaction ends: whoever counts the users after taking it sees
    every administrator created through here."""
    await db.execute(select(func.pg_advisory_xact_lock(func.hashtext("magi-bootstrap"))))


async def users_exist(db: AsyncSession) -> bool:
    """Any row counts, disabled and deleted accounts included."""
    return bool((await db.execute(select(exists().select_from(User)))).scalar_one())


def _host_name(url: str) -> str | None:
    try:
        return urlsplit(url).hostname
    except ValueError:
        return None


def host_allowed(host_header: str, public_url: str) -> bool:
    """Whether the first run may be done under this ``Host``: ``localhost``, an IP
    address or the host of the public URL. Any other name could be one that an outside
    page made resolve to this server (DNS rebinding)."""
    name = _host_name("//" + host_header)
    if not name:
        return False
    if name == "localhost" or (public_url and name == _host_name(public_url)):
        return True
    try:
        ipaddress.ip_address(name)
    except ValueError:
        return False
    return True


def _exists(username: str) -> AuthServiceError:
    return AuthServiceError(409, "username_taken", f"User {username!r} already exists")


async def create_admin(
    db: AsyncSession,
    username: str,
    password: str,
    *,
    display_name: str | None = None,
    actor: str,
    details: Mapping[str, Any] | None = None,
) -> User:
    """Add an active administrator, with the system admin role, and its audit event."""
    username = username.strip()
    if not username:
        raise AuthServiceError(400, "invalid_username", "Username must not be empty")
    await lock(db)
    if await auth_service.get_user_by_username(db, username) is not None:
        raise _exists(username)
    role = (await db.execute(select(Role).where(Role.is_admin_role))).scalar_one_or_none()
    if role is None:
        raise AuthServiceError(
            500,
            "admin_role_missing",
            "System admin role not found; run the database migrations first",
        )
    missing = permissions.ADMIN_LOCKED_PERMISSIONS - set(role.permissions)
    if missing:
        raise AuthServiceError(
            500,
            "admin_role_incomplete",
            "System admin role lacks required permissions: " + ", ".join(missing),
        )

    user = User(
        username=username,
        display_name=display_name or username,
        role_id=role.id,
        is_active=True,
        must_change_password=False,
    )
    await auth_service.set_password(user, password, must_change=False)
    db.add(user)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise _exists(username) from exc
    audit.record(
        db,
        None,
        AuditAction.USER_CREATED,
        AuditTarget.USER,
        user.id,
        {"username": user.username, "role": role.name, **(details or {})},
        actor_username=actor,
        at=datetime.now(UTC),
    )
    return user
