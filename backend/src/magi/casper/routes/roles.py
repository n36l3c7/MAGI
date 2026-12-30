"""Roles and the permission catalogue: ``roles.manage``."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from magi.casper import accounts, audit, live, permissions
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.auth_service import AuthServiceError
from magi.casper.deps import (
    AuthContext,
    DbSession,
    api_error,
    hold_account,
    hold_managers,
    require,
    require_any,
)
from magi.casper.models import Role, User
from magi.casper.routes.common import (
    Pagination,
    prove_over_manager,
    raise_service_error,
    refuse,
)
from magi.casper.schemas import Page, PermissionOut, RoleBriefOut, RoleCreate, RoleOut, RoleUpdate
from magi.orchestrator import runs
from magi.orchestrator.models import SessionToolApproval

router = APIRouter(tags=["roles"])

Manager = Annotated[AuthContext, Depends(require(permissions.ROLES_MANAGE))]
# Whoever assigns roles to users must be able to see which roles exist.
RoleReader = Annotated[
    AuthContext, Depends(require_any(permissions.ROLES_MANAGE, permissions.USERS_MANAGE))
]


def _not_found() -> Exception:
    return api_error(status.HTTP_404_NOT_FOUND, "role_not_found", "Role not found")


def _in_use() -> Exception:
    return api_error(status.HTTP_409_CONFLICT, "role_in_use", "The role is assigned to users")


def _name_taken() -> AuthServiceError:
    return AuthServiceError(status.HTTP_409_CONFLICT, "role_name_taken", "Role name already exists")


async def _user_count(db: DbSession, role_id: uuid.UUID) -> int:
    stmt = (
        select(func.count())
        .select_from(User)
        .where(User.role_id == role_id, User.deleted_at.is_(None))
    )
    return int((await db.execute(stmt)).scalar_one())


def _out(role: Role, user_count: int) -> RoleOut:
    return RoleOut(
        id=role.id,
        name=role.name,
        description=role.description,
        is_system=role.is_system,
        mfa_required=role.mfa_required,
        permissions=sorted(role.permissions),
        user_count=user_count,
        created_at=role.created_at,
        updated_at=role.updated_at,
    )


def _within(ctx: AuthContext, required: list[str]) -> None:
    try:
        accounts.ensure_within(ctx.permissions, required)
    except AuthServiceError as exc:
        raise_service_error(exc)


def _check_deleters(wanted: list[str]) -> None:
    """Deleting starts from the user list, which only holders of ``users.manage`` see."""
    if permissions.USERS_DELETE in wanted and permissions.USERS_MANAGE not in wanted:
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "delete_requires_manage",
            "A role with users.delete also needs users.manage",
        )


def _check_admin_locked(role: Role, new_permissions: list[str]) -> None:
    if role.is_admin_role:
        missing = permissions.ADMIN_LOCKED_PERMISSIONS - set(new_permissions)
        if missing:
            raise api_error(
                422,
                "admin_permissions_locked",
                f"The admin role must keep: {', '.join(sorted(missing))}",
            )


@router.get("/permissions")
async def list_permissions(_: Manager) -> Page[PermissionOut]:
    items = [
        PermissionOut(name=n, description=d) for n, d in sorted(permissions.PERMISSIONS.items())
    ]
    return Page(items=items, total=len(items), limit=len(items), offset=0)


@router.get("/roles")
async def list_roles(
    ctx: RoleReader, db: DbSession, page: Pagination
) -> Page[RoleOut] | Page[RoleBriefOut]:
    """Full roles (permissions, member counts) for ``roles.manage``; id, name, description
    and ``is_system`` only for holders of ``users.manage`` alone."""
    total = int((await db.execute(select(func.count()).select_from(Role))).scalar_one())
    counts = (
        select(User.role_id, func.count().label("n"))
        .where(User.deleted_at.is_(None))  # as in ``_user_count``
        .group_by(User.role_id)
        .subquery()
    )
    rows = (
        await db.execute(
            select(Role, func.coalesce(counts.c.n, 0))
            .outerjoin(counts, counts.c.role_id == Role.id)
            .order_by(Role.is_system.desc(), func.lower(Role.name), Role.id)
            .limit(page.limit)
            .offset(page.offset)
        )
    ).all()
    if not ctx.has(permissions.ROLES_MANAGE):
        return Page[RoleBriefOut](
            items=[
                RoleBriefOut(
                    id=role.id,
                    name=role.name,
                    description=role.description,
                    is_system=role.is_system,
                )
                for role, _ in rows
            ],
            total=total,
            limit=page.limit,
            offset=page.offset,
        )
    return Page[RoleOut](
        items=[_out(role, int(n)) for role, n in rows],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


@router.post("/roles", status_code=status.HTTP_201_CREATED)
async def create_role(body: RoleCreate, ctx: Manager, db: DbSession) -> RoleOut:
    _check_deleters(body.permissions)
    _within(ctx, body.permissions)
    await hold_account(db, ctx, alone=True)
    await prove_over_manager(db, ctx, body, body.permissions)
    role = Role(
        name=body.name,
        description=body.description,
        mfa_required=body.mfa_required,
        permissions=body.permissions,
        is_system=False,
    )
    try:
        async with db.begin_nested():
            db.add(role)
    except IntegrityError:
        await refuse(db, ctx, _name_taken())
    audit.record(
        db, ctx.user, AuditAction.ROLE_CREATED, AuditTarget.ROLE, role.id,
        {"name": role.name, "permissions": role.permissions, "mfa_required": role.mfa_required},
        at=ctx.now,
    )  # fmt: skip
    await db.commit()
    await db.refresh(role)
    return _out(role, 0)


@router.get("/roles/{role_id}")
async def get_role(role_id: uuid.UUID, _: Manager, db: DbSession) -> RoleOut:
    role = await db.get(Role, role_id)
    if role is None:
        raise _not_found()
    return _out(role, await _user_count(db, role.id))


@router.patch("/roles/{role_id}")
async def update_role(role_id: uuid.UUID, body: RoleUpdate, ctx: Manager, db: DbSession) -> RoleOut:
    if body.permissions is not None:
        _check_deleters(body.permissions)
    holders = await hold_managers(db, ctx)
    role = (
        await db.execute(
            select(Role)
            .where(Role.id == role_id)
            .with_for_update()
            .execution_options(populate_existing=True)  # it may be the caller's own
        )
    ).scalar_one_or_none()
    if role is None:
        raise _not_found()
    _within(ctx, role.permissions)
    fields = body.model_fields_set
    renamed = "name" in fields and body.name != role.name  # role-name: rename, not authorization
    if renamed and role.is_system:
        raise api_error(
            status.HTTP_409_CONFLICT, "system_role_protected", "System roles cannot be renamed"
        )
    if body.permissions is not None:
        _within(ctx, body.permissions)
        _check_admin_locked(role, body.permissions)
        if permissions.USERS_MANAGE not in role.permissions:
            # Before any change: a wrong proof of identity is committed.
            await prove_over_manager(db, ctx, body, body.permissions)
    details: dict[str, object] = {"role": role.name}
    changed: list[str] = []

    if renamed:
        details["old_name"], details["new_name"] = role.name, body.name
        try:
            async with db.begin_nested():
                role.name = body.name  # type: ignore[assignment]
        except IntegrityError:
            await refuse(db, ctx, _name_taken())
        changed.append("name")
    if "description" in fields and body.description != role.description:
        role.description = body.description  # type: ignore[assignment]
        changed.append("description")
    if "mfa_required" in fields and body.mfa_required != role.mfa_required:
        details["mfa_required"] = body.mfa_required
        role.mfa_required = body.mfa_required  # type: ignore[assignment]
        changed.append("mfa_required")
    if body.permissions is not None:
        old, new = set(role.permissions), set(body.permissions)
        if old != new:
            details["permissions_added"] = sorted(new - old)
            details["permissions_removed"] = sorted(old - new)
            role.permissions = body.permissions
            changed.append("permissions")

    if changed:
        details["changed"] = changed
        try:
            await db.flush()
            await accounts.ensure_manager_remains(db, holders)
        except AuthServiceError as exc:
            await refuse(db, ctx, exc)
        audit.record(
            db, ctx.user, AuditAction.ROLE_UPDATED, AuditTarget.ROLE, role.id, details, at=ctx.now
        )
        if "permissions" in changed:
            held = select(User.id).where(User.role_id == role.id)
            await runs.drop_lost_approvals(
                db, SessionToolApproval.approved_by.in_(held), actor=ctx.user, now=ctx.now
            )
        await db.commit()
        # Who may read or ask where may have changed for every holder of the role.
        live.hub.recheck_all()
        await db.refresh(role)
    return _out(role, await _user_count(db, role.id))


@router.delete("/roles/{role_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_role(role_id: uuid.UUID, ctx: Manager, db: DbSession) -> Response:
    holders = await hold_managers(db, ctx)
    role = (
        await db.execute(select(Role).where(Role.id == role_id).with_for_update())
    ).scalar_one_or_none()
    if role is None:
        raise _not_found()
    _within(ctx, role.permissions)
    if role.is_system:
        raise api_error(
            status.HTTP_409_CONFLICT, "system_role_protected", "System roles cannot be deleted"
        )
    if await _user_count(db, role.id) > 0:
        raise _in_use()
    audit.record(
        db, ctx.user, AuditAction.ROLE_DELETED, AuditTarget.ROLE, role.id,
        {"name": role.name}, at=ctx.now,
    )  # fmt: skip
    await db.delete(role)
    try:
        await db.flush()
        await accounts.ensure_manager_remains(db, holders)
    except IntegrityError as exc:
        # A user was assigned the role after the count above.
        await db.rollback()
        raise _in_use() from exc
    except AuthServiceError as exc:
        raise_service_error(exc)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
