"""FastAPI dependencies for authentication and permission checks.

Hierarchy (each builds on the previous one):

- ``current_login``: any valid login session, including ``mfa_pending``.
- ``current_self_service``: past MFA (``restricted`` or ``full``); for ``/auth/*``.
- ``current_user``: ``full`` sessions only.
- ``require(permission)``: ``full`` session holding ``permission``.

All return an ``AuthContext``. Failures: 401 ``not_authenticated`` for a missing,
invalid, expired or revoked token; 403 with a machine-readable ``code`` otherwise.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import auth_service, permissions, security
from magi.casper.clock import Clock, get_clock
from magi.casper.models import LoginSession, LoginState, Role, User
from magi.db import get_session

SESSION_COOKIE = "magi_session"
CSRF_HEADER = "X-MAGI-CSRF"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

# 403 codes
CODE_CSRF = "csrf_header_required"
CODE_MFA_PENDING = "mfa_verification_required"
CODE_PERMISSION_DENIED = "permission_denied"

DbSession = Annotated[AsyncSession, Depends(get_session)]
ClockDep = Annotated[Clock, Depends(get_clock)]


@dataclass
class AuthContext:
    login_session: LoginSession
    user: User
    role: Role
    permissions: frozenset[str]
    mfa_required: bool
    via_cookie: bool
    now: datetime

    @property
    def state(self) -> LoginState:
        return LoginState(self.login_session.state)

    @property
    def restriction(self) -> str | None:
        if self.state is LoginState.MFA_PENDING:
            return None
        return auth_service.restriction_reason(self.user, self.mfa_required)

    def has(self, permission: str) -> bool:
        return permission in self.permissions


def api_error(status_code: int, code: str, message: str) -> HTTPException:
    headers = {"WWW-Authenticate": "Bearer"} if status_code == 401 else None
    return HTTPException(
        status_code=status_code, detail={"code": code, "message": message}, headers=headers
    )


def _unauthenticated() -> HTTPException:
    return api_error(status.HTTP_401_UNAUTHORIZED, "not_authenticated", "Not authenticated")


def _extract_token(request: Request) -> tuple[str, bool]:
    """Return (token, via_cookie). Bearer takes precedence over the cookie."""
    header = request.headers.get("Authorization")
    if header is not None:
        scheme, _, value = header.partition(" ")
        if scheme.lower() != "bearer" or not value.strip():
            raise _unauthenticated()
        return value.strip(), False
    cookie = request.cookies.get(SESSION_COOKIE)
    if not cookie:
        raise _unauthenticated()
    if request.method.upper() not in SAFE_METHODS and request.headers.get(CSRF_HEADER) != "1":
        raise api_error(
            status.HTTP_403_FORBIDDEN, CODE_CSRF, f"Header {CSRF_HEADER}: 1 is required"
        )
    return cookie, True


async def current_login(request: Request, db: DbSession, clock: ClockDep) -> AuthContext:
    token, via_cookie = _extract_token(request)
    now = clock.now()
    stmt = (
        select(LoginSession, User, Role)
        .join(User, User.id == LoginSession.user_id)
        .join(Role, Role.id == User.role_id)
        .where(LoginSession.token_hash == security.hash_token(token))
    )
    row = (await db.execute(stmt)).one_or_none()
    if row is None:
        raise _unauthenticated()
    login_session, user, role = row
    if not auth_service.session_is_valid(login_session, now) or not user.is_active:
        raise _unauthenticated()

    mfa_required = await auth_service.mfa_required_for(db, role)
    changed = False
    if login_session.state != LoginState.MFA_PENDING:
        desired = auth_service.compute_state(user, mfa_required)
        if login_session.state != desired:
            login_session.state = desired.value
            changed = True
        if now - login_session.last_seen_at >= auth_service.LAST_SEEN_RESOLUTION:
            login_session.last_seen_at = now
            changed = True
    if changed:
        await db.commit()

    return AuthContext(
        login_session=login_session,
        user=user,
        role=role,
        permissions=permissions.effective(role.permissions),
        mfa_required=mfa_required,
        via_cookie=via_cookie,
        now=now,
    )


async def current_self_service(
    ctx: Annotated[AuthContext, Depends(current_login)],
) -> AuthContext:
    if ctx.state is LoginState.MFA_PENDING:
        raise api_error(
            status.HTTP_403_FORBIDDEN, CODE_MFA_PENDING, "Complete the MFA verification first"
        )
    return ctx


_RESTRICTION_MESSAGES = {
    auth_service.RESTRICTION_PASSWORD_CHANGE: "Change your password first",
    auth_service.RESTRICTION_MFA_ENROLLMENT: "Enable MFA first",
}


async def current_user(
    ctx: Annotated[AuthContext, Depends(current_self_service)],
) -> AuthContext:
    if ctx.state is not LoginState.FULL:
        reason = ctx.restriction or auth_service.RESTRICTION_PASSWORD_CHANGE
        raise api_error(
            status.HTTP_403_FORBIDDEN,
            reason,
            _RESTRICTION_MESSAGES.get(reason, "Session is restricted"),
        )
    return ctx


_PERMISSION_DEPENDENCIES: dict[Callable[..., object], str] = {}


def require(permission: str) -> Callable[..., Awaitable[AuthContext]]:
    """Dependency factory: a ``full`` session whose role grants ``permission``."""
    if not permissions.is_known(permission):
        raise ValueError(f"Unknown permission: {permission}")

    async def dependency(
        ctx: Annotated[AuthContext, Depends(current_user)],
    ) -> AuthContext:
        if not ctx.has(permission):
            raise api_error(status.HTTP_403_FORBIDDEN, CODE_PERMISSION_DENIED, "Permission denied")
        return ctx

    dependency.__name__ = f"require_{permission.replace('.', '_')}"
    _PERMISSION_DEPENDENCIES[dependency] = permission
    return dependency


def require_any(*wanted: str) -> Callable[..., Awaitable[AuthContext]]:
    """Dependency factory: a ``full`` session whose role grants at least one of ``wanted``.

    For routes whose finer rules depend on the data; those are checked in the handler.
    """
    if not wanted or not all(permissions.is_known(p) for p in wanted):
        raise ValueError(f"Unknown permission in: {wanted}")

    async def dependency(
        ctx: Annotated[AuthContext, Depends(current_user)],
    ) -> AuthContext:
        if not any(ctx.has(p) for p in wanted):
            raise api_error(status.HTTP_403_FORBIDDEN, CODE_PERMISSION_DENIED, "Permission denied")
        return ctx

    dependency.__name__ = "require_any_" + "_".join(p.replace(".", "_") for p in wanted)
    _PERMISSION_DEPENDENCIES[dependency] = "|".join(wanted)
    return dependency


def required_permission(call: Callable[..., object]) -> str | None:
    """The permission a dependency built by ``require`` checks, else None."""
    return _PERMISSION_DEPENDENCIES.get(call)


CurrentLogin = Annotated[AuthContext, Depends(current_login)]
SelfService = Annotated[AuthContext, Depends(current_self_service)]
CurrentUser = Annotated[AuthContext, Depends(current_user)]
