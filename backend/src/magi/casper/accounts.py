"""Guards for account and role changes: no privilege escalation, no lock-out."""

from collections.abc import Iterable

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import permissions
from magi.casper.auth_service import AuthServiceError
from magi.casper.models import Role, User


def _manager_filter() -> tuple[object, ...]:
    return (User.is_active.is_(True), Role.permissions.contains([permissions.USERS_MANAGE]))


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


async def lock_managers(db: AsyncSession) -> None:
    """Lock the active users who can manage users, serializing changes that affect them."""
    stmt = (
        select(User.id)
        .join(Role, Role.id == User.role_id)
        .where(*_manager_filter())  # type: ignore[arg-type]
        .order_by(User.id)  # a stable lock order avoids deadlocks between managers
        .with_for_update(of=User)
    )
    await db.execute(stmt)


async def ensure_manager_remains(db: AsyncSession) -> None:
    """Raise unless at least one active user holds ``users.manage`` (pending changes included)."""
    stmt = (
        select(func.count())
        .select_from(User)
        .join(Role, Role.id == User.role_id)
        .where(*_manager_filter())  # type: ignore[arg-type]
    )
    if int((await db.execute(stmt)).scalar_one()) < 1:
        raise AuthServiceError(
            409,
            "last_user_manager",
            "At least one active user must keep the permission to manage users",
        )
