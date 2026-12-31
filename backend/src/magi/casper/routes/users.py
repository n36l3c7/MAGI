"""User administration: ``users.manage``; deleting a user: ``users.delete``.

A deleted account is not listed and answers 404 everywhere: its row is only a tombstone
(``magi.casper.user_deletion``). While its personal material is kept, ``/users/deletions``
shows what it is, restores the account (one person asks, another one approves:
``magi.casper.user_restore``) or purges it: also ``users.manage``."""

import uuid
from dataclasses import asdict
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.exc import IntegrityError

from magi.casper import (
    accounts,
    api_keys,
    audit,
    auth_service,
    instance_settings,
    live,
    permissions,
    recovery,
    security,
    user_deletion,
    user_restore,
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
from magi.casper.models import (
    RestoreRequest,
    RestoreRequestStatus,
    Role,
    User,
    UserDeletion,
)
from magi.casper.routes.common import (
    ListPagination,
    Pagination,
    confirm,
    prove_over_manager,
    raise_service_error,
    refuse,
    require_now,
)
from magi.casper.schemas import (
    ApiKeyOut,
    DeletionPreviewOut,
    IdentityConfirmation,
    Page,
    PasswordResetRequest,
    RestoreApproval,
    RestoreRejection,
    RestoreRejectionOut,
    RestoreRequestedOut,
    RestoreRequestOut,
    RetainedItemOut,
    UserApiKeysOut,
    UserCreate,
    UserDeletionOut,
    UserOut,
    UserRestoredOut,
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


async def _role_now(db: DbSession, role_id: uuid.UUID) -> Role | None:
    """As it is in the database: the session may hold it from before the locks."""
    return await db.get(Role, role_id, populate_existing=True)


async def _kept_role(db: DbSession, ctx: AuthContext, kept: UserDeletion) -> Role | None:
    """The role a deleted user had, if it still exists: the actor must hold every permission
    of it, as over a user who is there. When it is gone nobody knows what it held: the actor
    must hold every permission there is."""
    role = None if kept.role_id is None else await _role_now(db, kept.role_id)
    _within(ctx, user_deletion.needed_over(role))
    return role


async def _load_target(db: DbSession, ctx: AuthContext, user_id: uuid.UUID) -> tuple[User, Role]:
    """Lock the target user; the actor must hold every permission of its current role."""
    user = await _load_user(db, user_id)
    role = await _role_now(db, user.role_id)
    assert role is not None  # noqa: S101 - a foreign key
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
    # Checking the password took a while: the caller's account may be gone, the role changed.
    await hold_account(db, ctx, alone=True)
    role = await _role_now(db, body.role_id)
    if role is None:
        raise _unknown_role()
    _within(ctx, role.permissions)
    await prove_over_manager(db, ctx, body, role.permissions)
    try:
        async with db.begin_nested():
            db.add(user)
            await db.flush()
    except IntegrityError:
        await refuse(
            db,
            ctx,
            AuthServiceError(status.HTTP_409_CONFLICT, "username_taken", "Username already exists"),
        )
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


async def _restore_state(
    db: DbSession,
    ctx: AuthContext,
    row: user_deletion.Pending,
    last: dict[uuid.UUID, user_restore.Shown],
) -> dict[str, Any]:
    """Where the restore of a deleted user stands, for ``UserDeletionOut``."""
    state: dict[str, Any] = dict.fromkeys(
        ("second_approver_available", "restore_request", "restore_rejection")
    )
    if row.items is None:  # the user held more than the caller does
        return state
    shown = last.get(row.kept.user_id)
    needed, asker = row.needed, ctx.user.id
    if shown is not None and shown.request.status == RestoreRequestStatus.PENDING.value:
        needed = [*needed, *user_deletion.needed_over(shown.role)]
        asker = shown.request.requested_by
        may_decide = asker != ctx.user.id and user_restore.entitled(ctx.permissions, needed)
        state["restore_request"] = _request_out(shown, ctx, may_decide=may_decide)
    elif shown is not None and shown.request.status == RestoreRequestStatus.REJECTED.value:
        state["restore_rejection"] = RestoreRejectionOut(
            rejected_by_name=shown.decided_by_name,
            rejected_at=shown.request.decided_at or shown.request.requested_at,
            reason=shown.request.reason,
        )
    state["second_approver_available"] = await user_restore.other_approver_exists(db, needed, asker)
    return state


@router.get("/deletions")
async def list_deletions(ctx: Manager, db: DbSession, page: Pagination) -> Page[UserDeletionOut]:
    """``item_count`` and ``total_bytes`` are null for a user whose role holds more than the
    caller's: what is kept of them is not the caller's to see, restore or purge. Nor is a
    request to restore them."""
    rows, total = await user_deletion.pending(
        db, ctx.permissions, limit=page.limit, offset=page.offset
    )
    with_code = api_keys.mfa_code_needed(ctx.user, ctx.mfa_required)
    last = await user_restore.latest(db, [r.kept.user_id for r in rows], ctx.now)
    restores = {r.kept.user_id: await _restore_state(db, ctx, r, last) for r in rows}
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
                restore_needs_approval=(instance_settings.effective().user_restore_second_approver),
                **restores[r.kept.user_id],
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
    for good: who approves a restore gets the temporary password, and could sign in with it
    (``approve_restore``)."""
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


async def _restore(
    db: DbSession,
    ctx: AuthContext,
    user: User,
    kept: UserDeletion,
    *,
    role: Role,
    previous_role: Role | None,
    username: str,
    requested_by: str | None = None,
) -> str:
    """Returns the temporary password, made here: nobody knew it before."""
    password = security.new_temporary_password()
    await user_deletion.restore(
        db,
        user,
        kept,
        ctx.user,
        ctx.now,
        role=role,
        previous_role=previous_role,
        username=username,
        password=password,
        requested_by=requested_by,
    )
    return password


def _request_out(
    shown: user_restore.Shown, ctx: AuthContext, *, may_decide: bool
) -> RestoreRequestOut:
    request = shown.request
    return RestoreRequestOut(
        id=request.id,
        user_id=request.user_id,
        username=request.username,
        role_id=request.role_id,
        role_name=None if shown.role is None else shown.role.name,
        requested_by_name=shown.requested_by_name,
        requested_at=request.requested_at,
        expires_at=request.expires_at,
        mine=request.requested_by == ctx.user.id,
        may_decide=may_decide,
    )


@router.post(
    "/deletions/{user_id}/restore",
    responses={202: {"model": RestoreRequestedOut, "description": "Another person decides"}},
)
async def restore_user(
    user_id: uuid.UUID, body: UserRestoreRequest, ctx: Manager, db: DbSession, response: Response
) -> UserRestoredOut | RestoreRequestedOut:
    """Ask to give a deleted account back: 202, and another person decides
    (``magi.casper.user_restore``). Where the instance does not ask for one, the account is
    restored now: 200, with its temporary password. As for a password reset, the caller must
    hold every permission of the role the user had, and of the one they get, and proves who
    they are."""
    await hold_managers(db, ctx, user_id)
    try:
        user, kept = await user_deletion.hold_kept(db, user_id)
        had = await _kept_role(db, ctx, kept)
        role = had if body.role_id is None else await _role_now(db, body.role_id)
        if role is None:
            raise _unknown_role()
        needed = [*user_deletion.needed_over(had), *role.permissions]
        await require_now(db, ctx, needed)
        await confirm(db, ctx, body)
        # Not the cached value: another process may just have changed it.
        await instance_settings.load(db)
        username = body.username or kept.username
        if not instance_settings.effective().user_restore_second_approver:
            await user_restore.drop(db, user_id, ctx.user, ctx.now, user_restore.CAUSE_RESTORED)
            password = await _restore(
                db, ctx, user, kept, role=role, previous_role=had, username=username
            )
            await db.commit()
            await db.refresh(user)
            response.headers["Cache-Control"] = "no-store"
            return UserRestoredOut(user=UserOut.model_validate(user), temporary_password=password)
        await user_deletion.check_restorable(db, kept, username, ctx.now)
        request = await user_restore.ask(
            db, kept, ctx.user, ctx.now, username=username, role=role, needed=needed
        )
        available = await user_restore.other_approver_exists(db, needed, ctx.user.id)
    except AuthServiceError as exc:
        await refuse(db, ctx, exc)
    shown = user_restore.Shown(request, ctx.user.display_name, role, None)
    out = _request_out(shown, ctx, may_decide=False)
    await db.commit()
    response.status_code = status.HTTP_202_ACCEPTED
    return RestoreRequestedOut(request=out, second_approver_available=available)


async def _hold_decision(
    db: DbSession, ctx: AuthContext, user_id: uuid.UUID, body: RestoreApproval
) -> tuple[User, UserDeletion, RestoreRequest, Role | None, Role | None, list[str]]:
    """For who decides on a request: another person than who asked, with the same rights,
    who proves who they are. Returns, locked, the deleted user, what is kept, the request,
    the role they had and the one they get, and the permissions all this takes."""
    # Both people: neither loses a right before this is done.
    asked_by = await user_restore.requester_of(db, body.request_id)
    await hold_managers(db, ctx, *(i for i in (user_id, asked_by) if i is not None))
    user, kept = await user_deletion.hold_kept(db, user_id)
    had = await _kept_role(db, ctx, kept)
    request = await user_restore.hold_open(db, user_id, ctx.now, body.request_id)
    if request.requested_by == ctx.user.id:
        raise AuthServiceError(
            403, "second_person_needed", "Another person has to decide on your request"
        )
    role = None if request.role_id is None else await _role_now(db, request.role_id)
    needed = [*user_deletion.needed_over(had), *user_deletion.needed_over(role)]
    await require_now(db, ctx, needed)
    await confirm(db, ctx, body)
    return user, kept, request, had, role, needed


@router.post("/deletions/{user_id}/restore-request/approve")
async def approve_restore(
    user_id: uuid.UUID, body: RestoreApproval, ctx: Manager, db: DbSession, response: Response
) -> UserRestoredOut:
    """Restore the account somebody else asked for. The temporary password is in this answer
    only. 409 ``restore_request_void`` when who asked could not ask any more."""
    try:
        user, kept, request, had, role, needed = await _hold_decision(db, ctx, user_id, body)
        await user_restore.check_requester(db, request, needed, ctx.user, ctx.now)
        assert role is not None  # noqa: S101 - checked just above
        requester = await db.get(User, request.requested_by)
        await user_restore.approved(db, request, ctx.user, ctx.now)
        password = await _restore(
            db,
            ctx,
            user,
            kept,
            role=role,
            previous_role=had,
            username=request.username,
            requested_by=None if requester is None else requester.username,
        )
    except AuthServiceError as exc:
        await refuse(db, ctx, exc)
    await db.commit()
    await db.refresh(user)
    response.headers["Cache-Control"] = "no-store"
    return UserRestoredOut(user=UserOut.model_validate(user), temporary_password=password)


@router.post("/deletions/{user_id}/restore-request/reject", status_code=status.HTTP_204_NO_CONTENT)
async def reject_restore(
    user_id: uuid.UUID, body: RestoreRejection, ctx: Manager, db: DbSession
) -> Response:
    try:
        _, _, request, *_ = await _hold_decision(db, ctx, user_id, body)
        await user_restore.close(
            db, request, RestoreRequestStatus.REJECTED, ctx.user, ctx.now, reason=body.reason
        )
    except AuthServiceError as exc:
        await refuse(db, ctx, exc)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete("/deletions/{user_id}/restore-request", status_code=status.HTTP_204_NO_CONTENT)
async def withdraw_restore(user_id: uuid.UUID, ctx: Manager, db: DbSession) -> Response:
    """Take one's own request back, also after losing a right over the deleted user. Whoever
    else has none over them is not told whether there is a request."""
    await hold_managers(db, ctx, user_id)
    try:
        _, kept = await user_deletion.hold_kept(db, user_id)
        waiting = await user_restore.hold(db, user_id)
        if waiting is None or waiting.requested_by != ctx.user.id:
            had = None if kept.role_id is None else await _role_now(db, kept.role_id)
            held = await user_restore.held_by(db, ctx.user.id)
            if not user_restore.entitled(held, user_deletion.needed_over(had)):
                raise user_restore.not_found()
        request = await user_restore.hold_open(db, user_id, ctx.now)
        if request.requested_by != ctx.user.id:
            raise AuthServiceError(
                403, "not_your_request", "Only who made the request can withdraw it"
            )
        await user_restore.close(db, request, RestoreRequestStatus.WITHDRAWN, ctx.user, ctx.now)
    except AuthServiceError as exc:
        await refuse(db, ctx, exc)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/deletions/{user_id}/purge", status_code=status.HTTP_204_NO_CONTENT)
async def purge_user(
    user_id: uuid.UUID, body: IdentityConfirmation, ctx: Manager, db: DbSession
) -> Response:
    """Do not wait for the end of the retention. It cannot be undone, so the caller proves
    who they are, as for the deletion. One person is enough: nobody gains access by it."""
    await hold_managers(db, ctx, user_id)
    try:
        user, kept = await user_deletion.hold_kept(db, user_id)
        had = await _kept_role(db, ctx, kept)
        await require_now(db, ctx, user_deletion.needed_over(had))
        await confirm(db, ctx, body)
        done = await user_deletion.purge(db, user, kept, ctx.user, ctx.now)
    except AuthServiceError as exc:
        await refuse(db, ctx, exc)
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
    holders = await hold_managers(db, ctx, user_id)
    user, old_role = await _load_target(db, ctx, user_id)
    fields = body.model_fields_set
    changed: list[str] = []
    is_self = user.id == ctx.user.id
    new_role: Role | None = None
    deactivated = False

    new_email = "email" in fields and body.email != user.email
    if new_email and is_self:  # one's own needs one's password
        raise _use_your_profile()
    if body.role_id is not None and body.role_id != user.role_id:
        if is_self:
            raise_service_error(accounts.forbid_self("You cannot change your own role"))
        new_role = await _role_now(db, body.role_id)
        if new_role is None:
            raise _unknown_role()
        _within(ctx, new_role.permissions)
    # Before any change: a wrong proof of identity is committed. Each of these can put an
    # account that manages users in the hands of whoever asks: the role, giving back a
    # disabled one, and an address its password could be recovered with.
    if (
        (new_role is not None and permissions.USERS_MANAGE not in old_role.permissions)
        or (body.is_active is True and not user.is_active)
        or (new_email and body.email is not None)
    ):
        await prove_over_manager(db, ctx, body, (new_role or old_role).permissions)

    if "display_name" in fields and body.display_name != user.display_name:
        user.display_name = body.display_name  # type: ignore[assignment]
        changed.append("display_name")
    if new_email:
        await recovery.email_changed(db, user, user.email, body.email, ctx.now)
        user.email = body.email
        changed.append("email")
    if new_role is not None:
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
            await refuse(db, ctx, exc)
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
    user, role = await _load_target(db, ctx, user_id)
    if user.id == ctx.user.id:  # one's own needs the current password
        raise _use_your_profile()
    await prove_over_manager(db, ctx, body, role.permissions)
    try:
        await auth_service.set_password(user, body.password, must_change=True)
    except AuthServiceError as exc:
        await refuse(db, ctx, exc)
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
async def reset_mfa(
    user_id: uuid.UUID, ctx: Manager, db: DbSession, body: IdentityConfirmation | None = None
) -> UserOut:
    """The body is for a user who holds ``users.manage`` only."""
    await hold_accounts(db, ctx, user_id)
    user, role = await _load_target(db, ctx, user_id)
    await prove_over_manager(db, ctx, body or IdentityConfirmation(), role.permissions)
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


@router.post("/{user_id}/delete", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user(
    user_id: uuid.UUID, body: IdentityConfirmation, ctx: Deleter, db: DbSession
) -> Response:
    """Close an account for good, and keep what was personal for a while
    (``magi.casper.user_deletion``), after the caller proved who they are. Never one's own,
    nor the last one able to manage users or roles."""
    holders = await hold_managers(db, ctx, user_id)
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
        await refuse(db, ctx, exc)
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
