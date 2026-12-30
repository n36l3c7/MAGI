"""FastAPI dependencies for authentication and permission checks.

Hierarchy (each builds on the previous one):

- ``current_login``: any valid login session, including ``mfa_pending``.
- ``current_self_service``: past MFA (``restricted`` or ``full``); for ``/auth/*``.
- ``current_user``: ``full`` sessions only.
- ``require(permission)``: ``full`` session holding ``permission``.

A personal API key (``Authorization: Bearer magi_...``) is accepted where a ``full``
session is, with the permissions of ``permissions.through_key``; the routes a key may
never call are refused for the whole API by ``guard_api_key_routes``.

All return an ``AuthContext``. Failures: 401 ``not_authenticated`` for a missing,
invalid, expired or revoked token or key; 403 with a machine-readable ``code`` otherwise.
"""

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import accounts, api_keys, auth_service, permissions, security
from magi.casper.audit import API_KEY_INFO
from magi.casper.client_address import limit_subject, request_address
from magi.casper.clock import Clock, get_clock
from magi.casper.models import ApiKey, LoginSession, LoginState, Role, User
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
    # Exactly one of the two: how the caller authenticated.
    login: LoginSession | None
    api_key: ApiKey | None
    user: User
    role: Role
    permissions: frozenset[str]
    mfa_required: bool
    via_cookie: bool
    now: datetime
    # The scope through which a key acts with its owner's rights (``KeyRef.acting``).
    acting: str | None = None

    @property
    def login_session(self) -> LoginSession:
        """For the routes a key cannot reach (``guard_api_key_routes``)."""
        if self.login is None:
            raise RuntimeError("This request was made with an API key")
        return self.login

    @property
    def key_ref(self) -> api_keys.KeyRef | None:
        if self.api_key is None:
            return None
        return api_keys.KeyRef(self.api_key.id, self.api_key.public_id, self.acting)

    @property
    def narrowed(self) -> bool:
        """The caller is a key that may not read shared documents: they do not get the
        owner's own answers, which may hold what the owner read there."""
        return self.api_key is not None and not self.has(permissions.DOCUMENTS_READ_SHARED)

    @property
    def state(self) -> LoginState:
        # A key is accepted only while its owner's sessions would be ``full``.
        return LoginState.FULL if self.login is None else LoginState(self.login.state)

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


def _bearer(request: Request) -> str | None:
    """The bearer token; None without an ``Authorization`` header."""
    header = request.headers.get("Authorization")
    if header is None:
        return None
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        raise _unauthenticated()
    return value.strip()


async def guard_api_key_routes(request: Request) -> None:
    """On every API route: 403 when a key, valid or not, is sent to a route a key may
    never call. Nothing is looked up, so the answer says nothing about the key."""
    scheme, _, value = request.headers.get("Authorization", "").partition(" ")
    if (
        scheme.lower() == "bearer"
        and api_keys.looks_like_key(value.strip())
        and api_keys.is_excluded(request.method, request.scope["path"])
    ):
        raise api_error(
            status.HTTP_403_FORBIDDEN,
            api_keys.CODE_NOT_ALLOWED,
            "This action is not available with an API key",
        )


def _extract_token(request: Request) -> tuple[str, bool]:
    """Return (token, via_cookie). Bearer takes precedence over the cookie."""
    token = _bearer(request)
    if token is not None:
        return token, False
    cookie = request.cookies.get(SESSION_COOKIE)
    if not cookie:
        raise _unauthenticated()
    if request.method.upper() not in SAFE_METHODS and request.headers.get(CSRF_HEADER) != "1":
        raise api_error(
            status.HTTP_403_FORBIDDEN, CODE_CSRF, f"Header {CSRF_HEADER}: 1 is required"
        )
    return cookie, True


async def _key_context(
    request: Request, db: AsyncSession, token: str, now: datetime
) -> AuthContext:
    """The caller behind an API key. Every refusal is the 401 of a bad token, or 429 once
    the address has too many failed attempts; an accepted key is never held back by the
    failures of others."""
    address = request_address(request)
    caller = await api_keys.authenticate(db, token, now)
    if caller is None:
        wait = await api_keys.failures.take(db, limit_subject(address), now)
        if wait is not None:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail={"code": "too_many_requests", "message": "Too many failed attempts"},
                headers={"Retry-After": str(wait)},
            )
        raise _unauthenticated()
    if await api_keys.touch(db, caller.key, address, now):
        await db.commit()
    db.info[API_KEY_INFO] = caller.key.public_id
    return AuthContext(
        login=None,
        api_key=caller.key,
        user=caller.user,
        role=caller.role,
        permissions=caller.permissions,
        mfa_required=caller.mfa_required,
        via_cookie=False,
        now=now,
    )


async def current_login(request: Request, db: DbSession, clock: ClockDep) -> AuthContext:
    token, via_cookie = _extract_token(request)
    now = clock.now()
    if not via_cookie and api_keys.looks_like_key(token):
        return await _key_context(request, db, token, now)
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
        login=login_session,
        api_key=None,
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


async def hold_account(db: AsyncSession, ctx: AuthContext, *, alone: bool = False) -> None:
    """Hold the caller's account until the transaction ends: 401 if it was closed since the
    request was let in, and nobody deletes it before the commit. For every transaction that
    writes something of the caller's, so that a deletion finds all of it.

    Before any other lock: everybody locks accounts first, then sessions, then documents
    and collections (``magi.casper.user_deletion``). ``alone`` also keeps other requests of
    the same user waiting."""
    stmt = select(User.is_active, User.deleted_at).where(User.id == ctx.user.id)
    # Neither waits for the foreign keys of other rows (KEY SHARE).
    stmt = stmt.with_for_update(key_share=True) if alone else stmt.with_for_update(read=True)
    row = (await db.execute(stmt)).one_or_none()
    if row is None or not row.is_active or row.deleted_at is not None:
        raise _unauthenticated()


async def hold_managers(db: AsyncSession, ctx: AuthContext, *also: uuid.UUID) -> dict[str, int]:
    """``accounts.lock_managers`` for a caller who is one of them, in place of
    ``hold_account``: their row is locked in its turn, so two managers never wait for each
    other. 401 if the account was closed meanwhile. ``also``: other accounts to lock."""
    holders = await accounts.lock_managers(db, ctx.user.id, *also)
    stmt = select(User.is_active, User.deleted_at).where(User.id == ctx.user.id)
    row = (await db.execute(stmt)).one_or_none()
    if row is None or not row.is_active or row.deleted_at is not None:
        raise _unauthenticated()
    return holders


async def hold_accounts(db: AsyncSession, ctx: AuthContext, user_id: uuid.UUID) -> None:
    """``hold_account`` for a request that also changes the account of ``user_id``: both are
    locked, in the order everybody locks accounts."""
    await db.execute(
        select(User.id)
        .where(User.id.in_({ctx.user.id, user_id}))
        .order_by(User.id)
        .with_for_update(key_share=True)
    )
    await hold_account(db, ctx)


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
    """Dependency factory: a ``full`` session (or a key) granting ``permission``."""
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
