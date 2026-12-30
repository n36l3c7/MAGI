"""User administration: ``users.manage``; deleting a user: ``users.delete``.

A deleted account is not listed and answers 404 everywhere: its row is only a tombstone
(``magi.casper.user_deletion``). While its personal material is kept, ``/users/deletions``
shows what it is, restores the account or purges it: also ``users.manage``."""

import uuid
from dataclasses import asdict
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.exc import IntegrityError

from magi.casper import (
    accounts,
    api_keys,
    audit,
    auth_service,
    live,
    permissions,
    recovery,
    user_deletion,
)
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.auth_service import AuthServiceError
from magi.casper.deps import (
    AuthContext,
    DbSession,
    api_error,
    hold_account,
    hold_accounts,
    hold_managers,
    require,
)
from magi.casper.models import Role, User, UserDeletion
from magi.casper.routes.common import ListPagination, Pagination, raise_service_error
from magi.casper.schemas import (
    ApiKeyOut,
    DeletionPreviewOut,
    IdentityConfirmation,
    Page,
    PasswordResetRequest,
    RetainedItemOut,
    UserApiKeysOut,
    UserCreate,
    UserDeletionOut,
    UserOut,
    UserRestoreRequest,
    UserUpdate,
)
from magi.config import get_settings
from magi.orchestrator import runs
from magi.orchestrator.models import SessionToolApproval

router = APIRouter(prefix="/users", tags=["users"])

Manager = Annotated[AuthContext, Depends(require(permissions.USERS_MANAGE))]


Deleter = Annotated[AuthContext, Depends(require(permissions.USERS_DELETE))]


def _not_found() -> Exception:
    return api_error(status.HTTP_404_NOT_FOUND, "user_not_found", "User not found")


def _unknown_role() -> Exception:
    return api_error(422, "unknown_role", "Role does not exist")


def _within(ctx: AuthContext, required: list[str]) -> None:
    try:
        accounts.ensure_within(ctx.permissions, required)
    except AuthServiceError as exc:
        raise_service_error(exc)


def _use_your_profile() -> Exception:
    return api_error(
        status.HTTP_403_FORBIDDEN,
        "use_your_profile",
        "Change your own password or e-mail address from your profile",
    )


async def _kept_role(db: DbSession, ctx: AuthContext, kept: UserDeletion) -> Role | None:
    """The role a deleted user had, if it still exists: the actor must hold every permission
    of it, as over a user who is there. When it is gone nobody knows what it held: the actor
    must hold every permission there is."""
    role = None if kept.role_id is None else await db.get(Role, kept.role_id)
    _within(ctx, user_deletion.needed_over(role))
    return role


async def _confirm(db: DbSession, ctx: AuthContext, body: IdentityConfirmation) -> None:
    await auth_service.confirm_identity(
        db,
        ctx.user,
        ctx.login_session,
        mfa_required=ctx.mfa_required,
        mfa_code=body.mfa_code,
        current_password=body.current_password,
        now=ctx.now,
    )


async def _load_target(db: DbSession, ctx: AuthContext, user_id: uuid.UUID) -> tuple[User, Role]:
    """Lock the target user; the actor must hold every permission of its current role."""
    user = await _load_user(db, user_id)
    role = await auth_service.get_role(db, user.role_id)
    _within(ctx, role.permissions)
    return user, role


async def _load_user(db: DbSession, user_id: uuid.UUID) -> User:
    stmt = select(User).where(User.id == user_id, User.deleted_at.is_(None))
    stmt = stmt.with_for_update(key_share=True)
    user = (await db.execute(stmt)).scalar_one_or_none()
    if user is None:
        raise _not_found()
    return user


@router.get("")
async def list_users(
    _: Manager,
    db: DbSession,
    page: Pagination,
    q: Annotated[str | None, Query(max_length=150)] = None,
    is_active: bool | None = None,
    role_id: uuid.UUID | None = None,
) -> Page[UserOut]:
    conditions: list[ColumnElement[bool]] = [User.deleted_at.is_(None)]
    if q:
        pattern = f"%{q.strip().lower().replace('%', '').replace('_', '')}%"
        conditions.append(
            or_(
                func.lower(User.username).like(pattern), func.lower(User.display_name).like(pattern)
            )
        )
    if is_active is not None:
        conditions.append(User.is_active.is_(is_active))
    if role_id is not None:
        conditions.append(User.role_id == role_id)
    total = (
        await db.execute(select(func.count()).select_from(User).where(*conditions))
    ).scalar_one()
    rows = (
        await db.execute(
            select(User)
            .where(*conditions)
            .order_by(func.lower(User.username), User.id)
            .limit(page.limit)
            .offset(page.offset)
        )
    ).scalars()
    return Page(
        items=[UserOut.model_validate(u) for u in rows],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_user(body: UserCreate, ctx: Manager, db: DbSession) -> UserOut:
    role = await db.get(Role, body.role_id)
    if role is None:
        raise _unknown_role()
    _within(ctx, role.permissions)
    if await auth_service.get_user_by_username(db, body.username) is not None:
        raise api_error(status.HTTP_409_CONFLICT, "username_taken", "Username already exists")
    user = User(
        username=body.username,
        display_name=body.display_name,
        email=body.email,
        role_id=role.id,
        is_active=True,
    )
    try:
        await auth_service.set_password(user, body.password, must_change=True)
    except AuthServiceError as exc:
        raise_service_error(exc)
    # Checking the password took a while: the caller's account may be gone.
    await hold_account(db, ctx)
    db.add(user)
    try:
        await db.flush()
    except IntegrityError as exc:
        await db.rollback()
        raise api_error(
            status.HTTP_409_CONFLICT, "username_taken", "Username already exists"
        ) from exc
    audit.record(
        db,
        ctx.user,
        AuditAction.USER_CREATED,
        AuditTarget.USER,
        user.id,
        {"username": user.username, "role": role.name},
        at=ctx.now,
    )
    await db.commit()
    await db.refresh(user)
    return UserOut.model_validate(user)


# --- deleted users whose material is kept --------------------------------------------
# Declared before ``/{user_id}``: "deletions" must not be taken for a user id.


@router.get("/deletions")
async def list_deletions(ctx: Manager, db: DbSession, page: Pagination) -> Page[UserDeletionOut]:
    """``item_count`` and ``total_bytes`` are null for a user whose role holds more than the
    caller's: what is kept of them is not the caller's to see, restore or purge."""
    rows, total = await user_deletion.pending(
        db, ctx.permissions, limit=page.limit, offset=page.offset
    )
    with_code = api_keys.mfa_code_needed(ctx.user, ctx.mfa_required)
    return Page(
        items=[
            UserDeletionOut(
                user_id=r.kept.user_id,
                username=r.kept.username,
                display_name=r.kept.display_name,
                role_id=r.kept.role_id,
                role_name=r.role_name,
                deleted_at=r.kept.deleted_at,
                deleted_by_name=r.deleted_by_name,
                purge_at=r.kept.purge_at,
                item_count=r.items,
                total_bytes=r.bytes,
                mfa_required=with_code,
                password_required=not with_code,
            )
            for r in rows
        ],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


@router.get("/deletions/{user_id}/items")
async def list_retained_items(
    user_id: uuid.UUID, ctx: Manager, db: DbSession, page: Pagination
) -> Page[RetainedItemOut]:
    """What is kept of a deleted user: titles, kinds, sizes and dates, for a caller who holds
    every permission of the role they had. No route gives the content. It is not out of reach
    for good: who restores the account sets its temporary password, and could sign in with it
    (``restore_user``)."""
    try:
        await _kept_role(db, ctx, await user_deletion.load_kept(db, user_id))
        rows, total = await user_deletion.items(
            db, user_id, ctx.user, ctx.now, limit=page.limit, offset=page.offset
        )
    except AuthServiceError as exc:
        raise_service_error(exc)
    await db.commit()
    return Page(
        items=[RetainedItemOut(**asdict(r)) for r in rows],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


@router.post("/deletions/{user_id}/restore")
async def restore_user(
    user_id: uuid.UUID, body: UserRestoreRequest, ctx: Manager, db: DbSession
) -> UserOut:
    """Give a deleted account back, with a temporary password. As for a password reset, the
    caller must hold every permission of the role the user had, and of the one they get.
    Whoever knows the temporary password can sign in and read what was kept: so the caller
    proves who they are, and the restore is in the activity log."""
    await hold_accounts(db, ctx, user_id)
    try:
        user, kept = await user_deletion.hold_kept(db, user_id)
        had = await _kept_role(db, ctx, kept)
        role = had if body.role_id is None else await db.get(Role, body.role_id)
        if role is None:
            raise _unknown_role()
        _within(ctx, role.permissions)
        await _confirm(db, ctx, body)
        await user_deletion.restore(
            db,
            user,
            kept,
            ctx.user,
            ctx.now,
            role=role,
            previous_role=had,
            username=body.username,
            password=body.password,
        )
    except AuthServiceError as exc:
        if exc.persist:
            await db.commit()
        raise_service_error(exc)
    await db.commit()
    await db.refresh(user)
    return UserOut.model_validate(user)


@router.delete("/deletions/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def purge_user(
    user_id: uuid.UUID, body: IdentityConfirmation, ctx: Manager, db: DbSession
) -> Response:
    """Do not wait for the end of the retention. It cannot be undone, so the caller proves
    who they are, as for the deletion."""
    await hold_accounts(db, ctx, user_id)
    try:
        user, kept = await user_deletion.hold_kept(db, user_id)
        await _kept_role(db, ctx, kept)
        await _confirm(db, ctx, body)
        done = await user_deletion.purge(db, user, kept, ctx.user, ctx.now)
    except AuthServiceError as exc:
        if exc.persist:
            await db.commit()
        raise_service_error(exc)
    await db.commit()
    await db.close()  # no pooled connection held while the sweep takes its own
    await user_deletion.finish(user_id, done, ctx.now)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- one user ------------------------------------------------------------------------


@router.get("/{user_id}")
async def get_user(user_id: uuid.UUID, _: Manager, db: DbSession) -> UserOut:
    user = await db.get(User, user_id)
    if user is None or user.deleted_at is not None:
        raise _not_found()
    return UserOut.model_validate(user)


@router.patch("/{user_id}")
async def update_user(user_id: uuid.UUID, body: UserUpdate, ctx: Manager, db: DbSession) -> UserOut:
    holders = await hold_managers(db, ctx)
    user, old_role = await _load_target(db, ctx, user_id)
    fields = body.model_fields_set
    changed: list[str] = []
    is_self = user.id == ctx.user.id
    new_role: Role | None = None
    deactivated = False

    if "display_name" in fields and body.display_name != user.display_name:
        user.display_name = body.display_name  # type: ignore[assignment]
        changed.append("display_name")
    if "email" in fields and body.email != user.email:
        if is_self:  # one's own needs one's password
            raise _use_your_profile()
        await recovery.email_changed(db, user, user.email, body.email, ctx.now)
        user.email = body.email
        changed.append("email")
    if "role_id" in fields and body.role_id != user.role_id:
        if is_self:
            raise_service_error(accounts.forbid_self("You cannot change your own role"))
        new_role = await db.get(Role, body.role_id)
        if new_role is None:
            raise _unknown_role()
        _within(ctx, new_role.permissions)
        user.role_id = new_role.id
    if "is_active" in fields and body.is_active is not None and body.is_active != user.is_active:
        deactivated = not body.is_active
        if deactivated and is_self:
            raise_service_error(accounts.forbid_self("You cannot deactivate yourself"))
        user.is_active = body.is_active
        if not deactivated:
            changed.append("is_active")

    if new_role is not None or deactivated:
        await db.flush()
        try:
            await accounts.ensure_manager_remains(db, holders)
        except AuthServiceError as exc:
            raise_service_error(exc)
        await auth_service.revoke_user_sessions(db, user.id, ctx.now)
    if deactivated:
        await auth_service.revoke_user_keys(
            db, user.id, ctx.user, ctx.now, reason="account_deactivated"
        )
        # Dead for good: reactivating the account does not bring them back.
        await auth_service.invalidate_recovery(db, user.id, ctx.now)

    if changed:
        audit.record(
            db, ctx.user, AuditAction.USER_UPDATED, AuditTarget.USER, user.id,
            {"changed": changed}, at=ctx.now,
        )  # fmt: skip
    if new_role is not None:
        audit.record(
            db, ctx.user, AuditAction.ROLE_ASSIGNED, AuditTarget.USER, user.id,
            {"from": old_role.name, "to": new_role.name}, at=ctx.now,
        )  # fmt: skip
    if deactivated:
        audit.record(
            db, ctx.user, AuditAction.USER_DEACTIVATED, AuditTarget.USER, user.id, at=ctx.now
        )
    if new_role is not None or deactivated:
        await runs.drop_lost_approvals(
            db, SessionToolApproval.approved_by == user.id, actor=ctx.user, now=ctx.now
        )
    await db.commit()
    if new_role is not None or deactivated:
        # Live streams of the user end now, not at the next heartbeat.
        live.hub.recheck_user(user.id)
    await db.refresh(user)
    return UserOut.model_validate(user)


@router.post("/{user_id}/reset-password")
async def reset_password(
    user_id: uuid.UUID, body: PasswordResetRequest, ctx: Manager, db: DbSession
) -> UserOut:
    await hold_accounts(db, ctx, user_id)
    user, _role = await _load_target(db, ctx, user_id)
    if user.id == ctx.user.id:  # one's own needs the current password
        raise _use_your_profile()
    try:
        await auth_service.set_password(user, body.password, must_change=True)
    except AuthServiceError as exc:
        raise_service_error(exc)
    user.failed_logins = 0
    user.locked_until = None
    await auth_service.invalidate_recovery(db, user.id, ctx.now)
    await auth_service.revoke_user_sessions(db, user.id, ctx.now)
    await auth_service.revoke_user_keys(db, user.id, ctx.user, ctx.now, reason="password_reset")
    audit.record(db, ctx.user, AuditAction.PASSWORD_RESET, AuditTarget.USER, user.id, at=ctx.now)
    await db.commit()
    live.hub.recheck_user(user.id)
    await db.refresh(user)
    return UserOut.model_validate(user)


@router.post("/{user_id}/reset-mfa")
async def reset_mfa(user_id: uuid.UUID, ctx: Manager, db: DbSession) -> UserOut:
    await hold_accounts(db, ctx, user_id)
    user, _role = await _load_target(db, ctx, user_id)
    await auth_service.reset_mfa(db, user, ctx.user, ctx.now)
    await db.commit()
    live.hub.recheck_user(user.id)
    await db.refresh(user)
    return UserOut.model_validate(user)


@router.get("/{user_id}/api-keys")
async def list_user_keys(
    user_id: uuid.UUID, _: Manager, db: DbSession, page: ListPagination
) -> UserApiKeysOut:
    owner = await db.get(User, user_id)
    if owner is None or owner.deleted_at is not None:
        raise _not_found()
    keys, total = await api_keys.list_keys(db, user_id, limit=page.limit, offset=page.offset)
    return UserApiKeysOut(items=[ApiKeyOut.model_validate(k) for k in keys], total=total)


@router.delete("/{user_id}/api-keys/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
async def revoke_user_key(
    user_id: uuid.UUID, key_id: uuid.UUID, ctx: Manager, db: DbSession
) -> Response:
    """Only removes access: allowed over a user holding more than the caller."""
    await hold_accounts(db, ctx, user_id)
    await _load_user(db, user_id)
    try:
        await api_keys.revoke(db, owner_id=user_id, key_id=key_id, actor=ctx.user, now=ctx.now)
    except AuthServiceError as exc:
        raise_service_error(exc)
    await db.commit()
    live.hub.recheck_user(user_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/{user_id}/deletion-preview")
async def deletion_preview(user_id: uuid.UUID, ctx: Deleter, db: DbSession) -> DeletionPreviewOut:
    user = await db.get(User, user_id)
    if user is None or user.deleted_at is not None:
        raise _not_found()
    found = await user_deletion.preview(db, user.id, ctx.now)
    with_code = api_keys.mfa_code_needed(ctx.user, ctx.mfa_required)
    return DeletionPreviewOut(
        user_id=user.id,
        username=user.username,
        display_name=user.display_name,
        **asdict(found),
        mfa_required=with_code,
        password_required=not with_code,
        retention_days=get_settings().deleted_user_days,
    )


@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user(
    user_id: uuid.UUID, body: IdentityConfirmation, ctx: Deleter, db: DbSession
) -> Response:
    """Close an account for good, and keep what was personal for a while
    (``magi.casper.user_deletion``), after the caller proved who they are. Never one's own,
    nor the last one able to manage users or roles."""
    holders = await hold_managers(db, ctx)
    user, _role = await _load_target(db, ctx, user_id)
    try:
        if user.id == ctx.user.id:
            raise accounts.forbid_self("You cannot delete yourself")
        await auth_service.confirm_identity(
            db,
            ctx.user,
            ctx.login_session,
            mfa_required=ctx.mfa_required,
            mfa_code=body.mfa_code,
            current_password=body.current_password,
            now=ctx.now,
        )
        await user_deletion.close_account(db, user, ctx.user, ctx.now)
        await db.flush()
        await accounts.ensure_manager_remains(db, holders)
    except AuthServiceError as exc:
        if exc.persist:
            await db.commit()
        raise_service_error(exc)
    await db.commit()
    # The account is closed: its streams end and nothing of it goes on being written.
    live.hub.recheck_user(user_id)
    await live.stop_answers_of(user_id, ctx.now)
    try:
        done = await user_deletion.retire(db, user, ctx.user, ctx.now)
    except AuthServiceError as exc:
        raise_service_error(exc)
    await db.commit()
    await db.close()  # no pooled connection held while the sweep takes its own
    await user_deletion.finish(user_id, done, ctx.now)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
