"""Guards for account and role changes: no privilege escalation, no lock-out."""

import uuid
from collections.abc import Iterable, Mapping

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import permissions
from magi.casper.auth_service import AuthServiceError
from magi.casper.models import Role, User

# Permissions at least one active user must always hold, with the error raised otherwise.
GUARDED_PERMISSIONS: tuple[tuple[str, str, str], ...] = (
    (
        permissions.USERS_MANAGE,
        "last_user_manager",
        "At least one active user must keep the permission to manage users",
    ),
    (
        permissions.ROLES_MANAGE,
        "last_role_manager",
        "At least one active user must keep the permission to manage roles",
    ),
)


def _holders_filter(permission: str) -> tuple[object, ...]:
    return (User.is_active.is_(True), Role.permissions.contains([permission]))


INSUFFICIENT_PRIVILEGE = "insufficient_privilege"


def ensure_within(actor_permissions: Iterable[str], required: Iterable[str]) -> None:
    """Raise 403 ``insufficient_privilege`` unless ``required`` is a subset of the actor's.

    Used for every grant: nobody can create, assign or edit a role, or act on a user,
    carrying a permission the actor does not hold. Strings outside the catalogue
    grant nothing and are ignored.
    """
    missing = permissions.effective(required) - permissions.effective(actor_permissions)
    if missing:
        raise AuthServiceError(
            403,
            INSUFFICIENT_PRIVILEGE,
            "This needs permissions you do not have: " + ", ".join(sorted(missing)),
        )


def forbid_self(message: str) -> AuthServiceError:
    return AuthServiceError(403, INSUFFICIENT_PRIVILEGE, message)


async def lock_managers(db: AsyncSession, *also: uuid.UUID) -> dict[str, int]:
    """Lock the active users who can manage users or roles, serializing changes that
    affect them. Returns how many hold each guarded permission before the change. The
    accounts ``also`` are locked too, in the same order."""
    manages = or_(*(Role.permissions.contains([p]) for p, _, _ in GUARDED_PERMISSIONS))
    stmt = (
        select(User.id, User.is_active, Role.permissions)
        .join(Role, Role.id == User.role_id)
        .where(or_(and_(User.is_active.is_(True), manages), User.id.in_(also)))
        .order_by(User.id)  # a stable lock order avoids deadlocks between managers
        # Not against foreign keys: an audit event of a manager waits for nobody.
        .with_for_update(of=User, key_share=True)
    )
    rows = (await db.execute(stmt)).all()
    return {
        permission: sum(1 for _, active, held in rows if active and permission in (held or ()))
        for permission, _, _ in GUARDED_PERMISSIONS
    }


async def ensure_manager_remains(db: AsyncSession, before: Mapping[str, int] | None = None) -> None:
    """Raise unless at least one active user holds ``users.manage`` and one holds
    ``roles.manage`` (pending changes included). With ``before`` (from
    ``lock_managers``), a permission nobody held before the change is not enforced:
    the change did not take it away."""
    for permission, code, message in GUARDED_PERMISSIONS:
        if before is not None and before.get(permission, 0) < 1:
            continue
        stmt = (
            select(func.count())
            .select_from(User)
            .join(Role, Role.id == User.role_id)
            .where(*_holders_filter(permission))  # type: ignore[arg-type]
        )
        if int((await db.execute(stmt)).scalar_one()) < 1:
            raise AuthServiceError(409, code, message)
