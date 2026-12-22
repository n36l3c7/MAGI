"""User administration: ``users.manage``; deleting a user: ``users.delete``.

A deleted account is not listed and answers 404 everywhere: its row is only a tombstone
(``magi.casper.user_deletion``)."""

import uuid
from dataclasses import asdict
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.exc import IntegrityError

from magi.casper import accounts, api_keys, audit, auth_service, live, permissions, user_deletion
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
from magi.casper.models import Role, User
from magi.casper.routes.common import Pagination, raise_service_error
from magi.casper.schemas import (
    ApiKeyOut,
    DeletionPreviewOut,
    IdentityConfirmation,
    Page,
    PasswordResetRequest,
    UserApiKeysOut,
    UserCreate,
    UserOut,
    UserUpdate,
)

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
    try:
        await auth_service.set_password(user, body.password, must_change=True)
    except AuthServiceError as exc:
        raise_service_error(exc)
    user.failed_logins = 0
    user.locked_until = None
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
async def list_user_keys(user_id: uuid.UUID, _: Manager, db: DbSession) -> UserApiKeysOut:
    owner = await db.get(User, user_id)
    if owner is None or owner.deleted_at is not None:
        raise _not_found()
    keys = await api_keys.list_keys(db, user_id)
    return UserApiKeysOut(items=[ApiKeyOut.model_validate(k) for k in keys])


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
    )


@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user(
    user_id: uuid.UUID, body: IdentityConfirmation, ctx: Deleter, db: DbSession
) -> Response:
    """Delete an account for good (``magi.casper.user_deletion``), after the caller proved
    who they are. Never one's own, nor the last one able to manage users or roles."""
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
        done = await user_deletion.purge(db, user, ctx.user, ctx.now)
    except AuthServiceError as exc:
        raise_service_error(exc)
    await db.commit()
    await db.close()  # no pooled connection held while the sweep takes its own
    await user_deletion.finish(user_id, done)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
