"""Restoring a deleted user takes two people.

Who restores an account could sign in as it and read what was kept, so one person asks and
another one approves: both hold ``users.manage`` and every permission of the role the user
had, and of the one they get. The temporary password is made at the approval and shown to
the approver only: who asked never sees it, who knows it could not start the restore alone.
A purge only destroys, and stays with one person.

A request waits for ``WAIT`` at most and there is one per deleted user. It ends once, under
the lock of the ``UserDeletion`` (``user_deletion.hold_kept``): approved (gone with what was
kept), rejected, withdrawn, expired, or void when it cannot stand any more. Every step is in
the activity log with who asked and who acted, and the requester is told how it ended.

With the setting ``user_restore_second_approver`` off, one person restores at once.
"""

import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from magi.casper import audit, notify, permissions
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.auth_service import AuthServiceError
from magi.casper.models import RestoreRequest, RestoreRequestStatus, Role, User, UserDeletion

WAIT = timedelta(hours=72)

# Why a request is void.
CAUSE_REQUESTER = "requester_not_entitled"
CAUSE_ROLE = "role_deleted"
CAUSE_PURGED = "purged"
CAUSE_RESTORED = "restored_without_approval"

_ENDINGS = {
    RestoreRequestStatus.WITHDRAWN: AuditAction.USER_RESTORE_WITHDRAWN,
    RestoreRequestStatus.REJECTED: AuditAction.USER_RESTORE_REJECTED,
    RestoreRequestStatus.EXPIRED: AuditAction.USER_RESTORE_EXPIRED,
    RestoreRequestStatus.VOID: AuditAction.USER_RESTORE_VOIDED,
}


async def held_by(db: AsyncSession, user_id: uuid.UUID) -> frozenset[str]:
    """What an account may do now, read again: nothing when it is closed."""
    stmt = (
        select(Role.permissions)
        .join(User, User.role_id == Role.id)
        .where(User.id == user_id, User.is_active.is_(True), User.deleted_at.is_(None))
    )
    return permissions.effective((await db.execute(stmt)).scalar_one_or_none() or ())


def entitled(held: Collection[str], needed: Collection[str]) -> bool:
    return permissions.effective((permissions.USERS_MANAGE, *needed)) <= set(held)


async def other_approver_exists(
    db: AsyncSession, needed: Collection[str], besides: uuid.UUID
) -> bool:
    stmt = notify.restore_approvers(needed).where(User.id != besides).limit(1)
    return (await db.execute(stmt)).first() is not None


# --- one request ---------------------------------------------------------------------


async def _record(
    db: AsyncSession,
    request: RestoreRequest,
    action: AuditAction,
    actor: User | None,
    now: datetime,
    *,
    cause: str | None = None,
) -> None:
    requester = await db.get(User, request.requested_by)
    details = {
        "request_id": str(request.id),
        "requested_by": None if requester is None else requester.username,
        "requested_by_id": str(request.requested_by),
    }
    if cause is not None:
        details["reason"] = cause
    audit.record(
        db,
        actor,
        action,
        AuditTarget.USER,
        request.user_id,
        details,
        actor_username="system" if actor is None else None,
        at=now,
    )


async def _tell_requester(
    db: AsyncSession, request: RestoreRequest, status: str, actor: User | None
) -> None:
    await notify.user_restore_decided(
        db,
        deleted_user_id=request.user_id,
        requester_id=request.requested_by,
        actor_id=None if actor is None else actor.id,
        status=status,
    )


async def close(
    db: AsyncSession,
    request: RestoreRequest,
    status: RestoreRequestStatus,
    actor: User | None,
    now: datetime,
    *,
    reason: str = "",
    cause: str | None = None,
) -> None:
    """End a locked pending request. The caller commits."""
    request.status = status.value
    request.decided_by = None if actor is None else actor.id
    request.decided_at = now
    request.reason = reason
    # Before what is kept is deleted, and the request with it.
    await db.flush()
    await _record(db, request, _ENDINGS[status], actor, now, cause=cause)
    await _tell_requester(db, request, status.value, actor)


async def hold(db: AsyncSession, user_id: uuid.UUID) -> RestoreRequest | None:
    """The pending request, locked. The caller holds the ``UserDeletion``."""
    stmt = (
        select(RestoreRequest)
        .where(
            RestoreRequest.user_id == user_id,
            RestoreRequest.status == RestoreRequestStatus.PENDING.value,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def expire(db: AsyncSession, user_id: uuid.UUID, now: datetime) -> bool:
    """End the pending request if its time is over. The caller holds the ``UserDeletion``."""
    request = await hold(db, user_id)
    if request is None or now < request.expires_at:
        return False
    await close(db, request, RestoreRequestStatus.EXPIRED, None, now)
    return True


def not_found() -> AuthServiceError:
    return AuthServiceError(404, "restore_request_not_found", "No request is waiting")


async def hold_open(
    db: AsyncSession, user_id: uuid.UUID, now: datetime, request_id: uuid.UUID | None = None
) -> RestoreRequest:
    """The pending request somebody acts on. ``request_id``: the one they were shown; a
    later one may ask for something else."""
    if await expire(db, user_id, now):
        raise AuthServiceError(
            409, "restore_request_expired", "The request has expired", persist=True
        )
    request = await hold(db, user_id)
    if request is None:
        raise not_found()
    if request_id is not None and request.id != request_id:
        raise AuthServiceError(
            409, "restore_request_changed", "Another request took the place of this one"
        )
    return request


async def requester_of(db: AsyncSession, request_id: uuid.UUID) -> uuid.UUID | None:
    stmt = select(RestoreRequest.requested_by).where(RestoreRequest.id == request_id)
    return (await db.execute(stmt)).scalar_one_or_none()


async def ask(
    db: AsyncSession,
    kept: UserDeletion,
    requester: User,
    now: datetime,
    *,
    username: str,
    role: Role,
    needed: Collection[str],
) -> RestoreRequest:
    """A new request (``kept`` is locked). The caller checked the requester, and commits."""
    await expire(db, kept.user_id, now)
    if await hold(db, kept.user_id) is not None:
        raise AuthServiceError(
            409, "restore_request_pending", "A request to restore this user is already waiting"
        )
    request = RestoreRequest(
        user_id=kept.user_id,
        status=RestoreRequestStatus.PENDING.value,
        username=username,
        role_id=role.id,
        requested_by=requester.id,
        requested_at=now,
        expires_at=min(now + WAIT, kept.purge_at),
    )
    db.add(request)
    await db.flush()
    await _record(db, request, AuditAction.USER_RESTORE_REQUESTED, requester, now)
    await notify.user_restore_requested(
        db, request_id=request.id, actor_id=requester.id, needed=needed
    )
    return request


async def check_requester(
    db: AsyncSession,
    request: RestoreRequest,
    needed: Collection[str],
    actor: User,
    now: datetime,
) -> None:
    """At the approval: 409, and the request is void, unless who asked could still ask."""
    cause = None
    if request.role_id is None:
        cause = CAUSE_ROLE
    elif not entitled(await held_by(db, request.requested_by), needed):
        cause = CAUSE_REQUESTER
    if cause is None:
        return
    await close(db, request, RestoreRequestStatus.VOID, actor, now, cause=cause)
    raise AuthServiceError(
        409,
        "restore_request_void",
        "The request cannot be approved any more; a new one is needed",
        persist=True,
    )


async def approved(db: AsyncSession, request: RestoreRequest, actor: User, now: datetime) -> None:
    """Before the account is restored, which deletes the request."""
    await _record(db, request, AuditAction.USER_RESTORE_APPROVED, actor, now)
    await _tell_requester(db, request, "approved", actor)


async def drop(
    db: AsyncSession, user_id: uuid.UUID, actor: User | None, now: datetime, cause: str
) -> None:
    """What is kept is about to go: end the pending request, if there is one."""
    if await expire(db, user_id, now):
        return
    request = await hold(db, user_id)
    if request is not None:
        await close(db, request, RestoreRequestStatus.VOID, actor, now, cause=cause)


# --- lists ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Shown:
    request: RestoreRequest
    requested_by_name: str
    role: Role | None
    decided_by_name: str | None


async def latest(
    db: AsyncSession, user_ids: Sequence[uuid.UUID], now: datetime
) -> dict[uuid.UUID, Shown]:
    """The last request of each deleted user, unless it is pending and its time is over."""
    decider = aliased(User)
    rows = await db.execute(
        select(RestoreRequest, User.display_name, Role, decider.display_name)
        .join(User, User.id == RestoreRequest.requested_by)
        .outerjoin(Role, Role.id == RestoreRequest.role_id)
        .outerjoin(decider, decider.id == RestoreRequest.decided_by)
        .where(RestoreRequest.user_id.in_(list(user_ids)))
        .ext(distinct_on(RestoreRequest.user_id))
        # The pending one is always the last.
        .order_by(
            RestoreRequest.user_id,
            (RestoreRequest.status == RestoreRequestStatus.PENDING.value).desc(),
            RestoreRequest.requested_at.desc(),
            RestoreRequest.decided_at.desc(),
        )
    )
    found = {row[0].user_id: Shown(*row) for row in rows.all()}
    return {
        user_id: shown
        for user_id, shown in found.items()
        if shown.request.status != RestoreRequestStatus.PENDING.value
        or now < shown.request.expires_at
    }
