"""Personal API keys: ``Authorization: Bearer magi_<public id>_<secret>``.

- The secret is 256 random bits: only its SHA-256 is stored, and the plaintext is
  returned once, by ``create``.
- A key never holds more than its owner: the permissions of a request are the key's
  scopes, the owner's current permissions and ``KEY_ALLOWED_PERMISSIONS`` intersected at
  every check (``permissions.through_key``). The scopes are fixed at creation: a
  permission the owner gains later never reaches an existing key. A key stops working as
  soon as the owner's role loses ``api_keys.use`` or the owner could not use a login
  session: disabled, password to change, MFA to enrol.
- Every key is revoked when the owner's password changes or is reset, their MFA is reset
  or the account is deactivated (``auth_service.revoke_user_keys``).
- A key cannot call the routes in ``_EXCLUDED_PATHS`` (accounts, passwords, MFA, keys,
  drafts and the floor of a session, decisions on tool calls, the set-up of integrations)
  nor change notifications, tools, or the tools approved for a session and its verdict:
  ``deps.guard_api_key_routes`` refuses them for the whole API. Reading the live stream of
  a session (``GET /sessions/{id}/events``) and asking a question are allowed: those
  streams check the key again like a login.
- Failed attempts are counted per client address, in the memory of the process.
"""

import hmac
import re
import secrets
import string
import uuid
from collections import deque
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import audit, auth_service, instance_settings, permissions, security
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.auth_service import AuthServiceError
from magi.casper.models import ApiKey, LoginSession, LoginState, Role, User
from magi.integrations.models import Integration

KEY_PREFIX = "magi_"
PUBLIC_ID_LENGTH = 8
MAX_ACTIVE_KEYS = 10
LAST_USED_RESOLUTION = timedelta(minutes=1)

CODE_NOT_ALLOWED = "not_allowed_with_api_key"
CODE_NOT_FOUND = "api_key_not_found"

_ALPHABET = string.ascii_lowercase + string.digits
# ``security.new_token`` gives 43 URL-safe characters.
_KEY = re.compile(r"magi_([a-z0-9]{8})_([A-Za-z0-9_-]{43})")
_DUMMY_HASH = security.hash_token("no such key")

# Matched on the request path, which is what routing uses too.
_EXCLUDED_PATHS = re.compile(
    r"/api/v1/(?:"
    r"auth|api-keys"
    r"|users/deletions"
    # Of the integrations, only what the other system calls.
    r"|integrations(?!/nik/(?:ping|sessions|runs)(?:/|$))"
    r"|users/[^/]+/(?:api-keys|reset-password|reset-mfa|deletion-preview)"
    r"|sessions/[^/]+/(?:draft|floor)"
    r"|sessions/[^/]+/tool-calls/[^/]+/decision"
    r")(?:/|$)"
)


# ``DELETE /users/{id}``.
_USER_PATH = re.compile(r"/api/v1/users/[^/]+/?")
# Notifications are the owner's own state: a key reads them and changes nothing.
# What a session or a tool may do without asking is changed by people, and so is a verdict.
_READ_ONLY_PATHS = re.compile(
    r"/api/v1/(?:notifications|tools|sessions/[^/]+/(?:tool-approvals|verdict))(?:/|$)"
)


def looks_like_key(token: str) -> bool:
    return token.startswith(KEY_PREFIX)


def is_excluded(method: str, path: str) -> bool:
    if _EXCLUDED_PATHS.search(path) is not None:
        return True
    if method.upper() == "DELETE" and _USER_PATH.fullmatch(path) is not None:
        return True
    return method.upper() not in ("GET", "HEAD") and _READ_ONLY_PATHS.search(path) is not None


# --- failed attempts -----------------------------------------------------------------


class FailureLimiter:
    """Failed attempts per client address in a sliding window. Bounded memory."""

    def __init__(self, limit: int, window: timedelta, max_addresses: int = 10_000) -> None:
        self.limit = limit
        self.window = window
        self.max_addresses = max_addresses
        self._failures: dict[str, deque[datetime]] = {}

    def reset(self) -> None:
        self._failures.clear()

    def retry_after(self, address: str | None, now: datetime) -> int | None:
        """Seconds to wait when the address is over the limit, else None."""
        found = self._failures.get(address or "")
        if found is None:
            return None
        while found and now - found[0] >= self.window:
            found.popleft()
        if not found:
            del self._failures[address or ""]
            return None
        if len(found) < self.limit:
            return None
        return max(1, int((found[0] + self.window - now).total_seconds()))

    def record(self, address: str | None, now: datetime) -> None:
        key = address or ""
        # Re-inserted last: the first entry is the one that failed least recently.
        found = self._failures.pop(key, None) or deque(maxlen=self.limit)
        found.append(now)
        self._failures[key] = found
        if len(self._failures) > self.max_addresses:
            del self._failures[next(iter(self._failures))]


failures = FailureLimiter(limit=20, window=timedelta(minutes=1))


# --- authentication ------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class KeyRef:
    """Which key a detached piece of work acts for."""

    id: uuid.UUID
    public_id: str
    # The work was started through a scope that stands for its owner's own rights
    # (``acting_permissions``). None: the key's permissions, as everywhere else.
    acting: str | None = None


@dataclass(frozen=True, slots=True)
class KeyCaller:
    """A usable key with its owner, read now."""

    key: ApiKey
    user: User
    role: Role
    permissions: frozenset[str]
    mfa_required: bool


async def _caller(
    db: AsyncSession, key: ApiKey, user: User, role: Role, now: datetime
) -> KeyCaller | None:
    """The caller, or None when the key or its owner may not be used now."""
    if key.revoked_at is not None or now >= key.expires_at or not user.is_active:
        return None
    if permissions.API_KEYS_USE not in permissions.effective(role.permissions):
        return None
    mfa_required = await auth_service.mfa_required_for(db, role)
    if auth_service.compute_state(user, mfa_required) is not LoginState.FULL:
        return None
    granted = permissions.through_key(role.permissions, key.scopes)
    return KeyCaller(key, user, role, granted, mfa_required)


async def authenticate(db: AsyncSession, token: str, now: datetime) -> KeyCaller | None:
    """The caller of a presented key; None for every reason it is not accepted."""
    match = _KEY.fullmatch(token)
    if match is None:
        return None
    public_id, secret = match.groups()
    row = (
        await db.execute(select(ApiKey.id, ApiKey.secret_hash).where(ApiKey.public_id == public_id))
    ).one_or_none()
    stored = _DUMMY_HASH if row is None else row.secret_hash
    matches = hmac.compare_digest(security.hash_token(secret), stored)
    if row is None or not matches:
        return None
    # The key and its owner are read only for who holds the secret.
    return await current(db, row.id, now)


async def current(db: AsyncSession, key_id: uuid.UUID, now: datetime) -> KeyCaller | None:
    """The caller of an already authenticated key, read again (streams, running answers)."""
    row = (
        await db.execute(
            select(ApiKey, User, Role)
            .join(User, User.id == ApiKey.user_id)
            .join(Role, Role.id == User.role_id)
            .where(ApiKey.id == key_id)
        )
    ).one_or_none()
    return None if row is None else await _caller(db, *row, now)


async def acting_permissions(
    db: AsyncSession, caller: KeyCaller, scope: str
) -> frozenset[str] | None:
    """The permissions of what a key starts with ``scope`` and then goes on by itself: of those
    its owner has now, the ones the runs of playbooks need (``permissions.for_playbooks``), for as
    long as the key carries the scope and its owner is the service user of an integration that is
    on; None when not. Only for those runs (``magi.casper.routes.nik``)."""
    if scope not in caller.permissions:
        return None
    serves = await db.execute(
        select(Integration.id).where(
            Integration.service_user_id == caller.user.id, Integration.enabled
        )
    )
    if serves.first() is None:
        return None
    return permissions.for_playbooks(caller.role.permissions)


async def touch(db: AsyncSession, key: ApiKey, ip: str | None, now: datetime) -> bool:
    """Record the use, at most once per ``LAST_USED_RESOLUTION``. The caller commits
    when it returns true."""
    limit = now - LAST_USED_RESOLUTION
    if key.last_used_at is not None and key.last_used_at > limit:
        return False
    await db.execute(
        update(ApiKey)
        .where(
            ApiKey.id == key.id,
            or_(ApiKey.last_used_at.is_(None), ApiKey.last_used_at <= limit),
        )
        .values(last_used_at=now, last_used_ip=ip[:45] if ip else None)
        .execution_options(synchronize_session=False)
    )
    return True


# --- management ----------------------------------------------------------------------


def mfa_code_needed(user: User, mfa_required: bool) -> bool:
    return user.mfa_enabled or mfa_required


async def list_keys(
    db: AsyncSession, user_id: uuid.UUID, *, limit: int, offset: int
) -> tuple[Sequence[ApiKey], int]:
    """The keys of the user, revoked and expired ones included, newest first, and how many
    there are in all."""
    total = await db.execute(
        select(func.count()).select_from(ApiKey).where(ApiKey.user_id == user_id)
    )
    stmt = (
        select(ApiKey)
        .where(ApiKey.user_id == user_id)
        .order_by(ApiKey.created_at.desc(), ApiKey.id)
        .limit(limit)
        .offset(offset)
    )
    return (await db.execute(stmt)).scalars().all(), total.scalar_one()


async def _new_public_id(db: AsyncSession) -> str:
    while True:
        candidate = "".join(secrets.choice(_ALPHABET) for _ in range(PUBLIC_ID_LENGTH))
        taken = await db.execute(select(ApiKey.id).where(ApiKey.public_id == candidate))
        if taken.first() is None:
            return candidate


async def create(
    db: AsyncSession,
    user: User,
    login_session: LoginSession,
    granted: frozenset[str],
    *,
    mfa_required: bool,
    name: str,
    expires_in_days: int,
    scopes: Sequence[str] | None,
    mfa_code: str | None,
    current_password: str | None,
    now: datetime,
) -> tuple[ApiKey, str]:
    """Create a key of ``user`` (who holds ``granted``). Returns it with the plaintext,
    which is not kept anywhere. Needs a fresh TOTP code when MFA applies to the user, the
    current password otherwise. Raises ``AuthServiceError``."""
    max_days = instance_settings.effective().api_key_max_days
    if not 1 <= expires_in_days <= max_days:
        raise AuthServiceError(
            422, "invalid_expiry", f"A key may last between 1 and {max_days} days"
        )
    carriable = permissions.for_keys(granted)
    wanted = sorted(carriable if scopes is None else set(scopes))
    if not wanted or not carriable.issuperset(wanted):
        raise AuthServiceError(
            422, "invalid_scope", "A scope is unknown, not yours or not available to keys"
        )
    # The user row is locked and the account checked again: it serializes the user's
    # creations (the count), the use of a TOTP code, the changes that revoke every key and
    # the deletion of the account.
    await auth_service.confirm_identity(
        db,
        user,
        login_session,
        mfa_required=mfa_required,
        mfa_code=mfa_code,
        current_password=current_password,
        now=now,
    )
    active = (
        await db.execute(
            select(func.count())
            .select_from(ApiKey)
            .where(ApiKey.user_id == user.id, ApiKey.revoked_at.is_(None), ApiKey.expires_at > now)
        )
    ).scalar_one()
    if active >= MAX_ACTIVE_KEYS:
        raise AuthServiceError(
            409, "too_many_keys", f"You already have {MAX_ACTIVE_KEYS} active keys"
        )
    secret = security.new_token()
    key = ApiKey(
        user_id=user.id,
        public_id=await _new_public_id(db),
        secret_hash=security.hash_token(secret),
        name=name,
        scopes=wanted,
        created_at=now,
        expires_at=now + timedelta(days=expires_in_days),
    )
    db.add(key)
    await db.flush()
    audit.record(
        db,
        user,
        AuditAction.API_KEY_CREATED,
        AuditTarget.API_KEY,
        key.id,
        {
            "name": key.name,
            "public_id": key.public_id,
            "scopes": key.scopes,
            "expires_at": key.expires_at.isoformat(),
        },
        at=now,
    )
    return key, f"{KEY_PREFIX}{key.public_id}_{secret}"


async def revoke(
    db: AsyncSession, *, owner_id: uuid.UUID, key_id: uuid.UUID, actor: User, now: datetime
) -> None:
    """Revoke a key of ``owner_id``; nothing happens if it already is. 404 when the key
    does not exist or belongs to someone else."""
    key = (
        await db.execute(
            select(ApiKey).where(ApiKey.id == key_id, ApiKey.user_id == owner_id).with_for_update()
        )
    ).scalar_one_or_none()
    if key is None:
        raise AuthServiceError(404, CODE_NOT_FOUND, "API key not found")
    if key.revoked_at is not None:
        return
    auth_service.mark_key_revoked(db, key, actor, now, reason="requested")
