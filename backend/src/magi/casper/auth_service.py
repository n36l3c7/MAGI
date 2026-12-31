"""Authentication service: login, lockout, login sessions, passwords and MFA.

Functions take ``now`` explicitly so time rules can be tested with a fake clock.
They add changes to the given database session; the caller commits.
"""

import hashlib
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import audit, security
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.mail_models import PasswordRecovery
from magi.casper.models import (
    ApiKey,
    InstanceSetting,
    LoginSession,
    LoginState,
    RecoveryCode,
    Role,
    User,
)

SESSION_ABSOLUTE_LIFETIME = timedelta(hours=12)
SESSION_IDLE_TIMEOUT = timedelta(hours=2)
MFA_PENDING_LIFETIME = timedelta(minutes=5)
LAST_SEEN_RESOLUTION = timedelta(minutes=1)

LOCKOUT_THRESHOLD = 5
LOCKOUT_DURATION = timedelta(minutes=15)

SETTING_MFA_REQUIRED_FOR_ALL = "mfa_required_for_all"

# Machine-readable reasons a login session is restricted.
RESTRICTION_PASSWORD_CHANGE = "password_change_required"  # noqa: S105
RESTRICTION_MFA_ENROLLMENT = "mfa_enrollment_required"


class AuthServiceError(Exception):
    """An expected failure with a machine-readable code and a safe message."""

    def __init__(self, status_code: int, code: str, message: str, *, persist: bool = False) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        # When true the caller must commit before answering: the failure itself
        # changed state (failure counter, lockout, revoked sessions, audit events).
        self.persist = persist


# --- settings and policy -------------------------------------------------------------


async def get_setting(db: AsyncSession, key: str, default: Any = None) -> Any:
    row = await db.get(InstanceSetting, key)
    return default if row is None else row.value


async def mfa_required_for_all(db: AsyncSession) -> bool:
    return bool(await get_setting(db, SETTING_MFA_REQUIRED_FOR_ALL, False))


async def mfa_required_for(db: AsyncSession, role: Role) -> bool:
    """Effective MFA policy for a user with ``role``: global setting OR role flag."""
    return role.mfa_required or await mfa_required_for_all(db)


def restriction_reason(user: User, mfa_required: bool) -> str | None:
    if user.must_change_password:
        return RESTRICTION_PASSWORD_CHANGE
    if mfa_required and not user.mfa_enabled:
        return RESTRICTION_MFA_ENROLLMENT
    return None


def compute_state(user: User, mfa_required: bool) -> LoginState:
    """State of an authenticated (past MFA) login session."""
    if restriction_reason(user, mfa_required) is not None:
        return LoginState.RESTRICTED
    return LoginState.FULL


# --- lookups -------------------------------------------------------------------------


async def get_user_by_username(
    db: AsyncSession, username: str, *, for_update: bool = False
) -> User | None:
    """The account with that name; a deleted one has none."""
    stmt = select(User).where(
        func.lower(User.username) == username.strip().lower(), User.deleted_at.is_(None)
    )
    if for_update:
        stmt = stmt.with_for_update()
    return (await db.execute(stmt)).scalar_one_or_none()


async def get_role(db: AsyncSession, role_id: uuid.UUID) -> Role:
    role = await db.get(Role, role_id)
    if role is None:  # pragma: no cover - guarded by the foreign key
        raise LookupError("role not found")
    return role


async def lock_user_row(db: AsyncSession, user: User) -> None:
    """Reload ``user`` under a row lock, serializing concurrent auth updates."""
    await db.refresh(user, with_for_update=True)


def _still_open(user: User) -> None:
    """401 when the account was closed while the request waited for its (locked) row:
    nothing is written on it, and its login sessions may be gone."""
    if not user.is_active or user.deleted_at is not None:
        raise AuthServiceError(401, "not_authenticated", "Not authenticated")


# --- login sessions ------------------------------------------------------------------


@dataclass
class IssuedSession:
    login_session: LoginSession
    token: str  # plaintext, returned to the client once and never stored


async def create_login_session(
    db: AsyncSession,
    user: User,
    state: LoginState,
    now: datetime,
    *,
    user_agent: str | None = None,
    ip: str | None = None,
) -> IssuedSession:
    token = security.new_token()
    lifetime = (
        MFA_PENDING_LIFETIME if state is LoginState.MFA_PENDING else SESSION_ABSOLUTE_LIFETIME
    )
    login_session = LoginSession(
        user_id=user.id,
        token_hash=security.hash_token(token),
        state=state.value,
        created_at=now,
        last_seen_at=now,
        expires_at=now + lifetime,
        user_agent=user_agent[:512] if user_agent else None,
        ip=ip[:45] if ip else None,
    )
    db.add(login_session)
    await db.flush()
    return IssuedSession(login_session=login_session, token=token)


async def get_login_session_by_token(db: AsyncSession, token: str) -> LoginSession | None:
    stmt = select(LoginSession).where(LoginSession.token_hash == security.hash_token(token))
    return (await db.execute(stmt)).scalar_one_or_none()


def session_is_valid(login_session: LoginSession, now: datetime) -> bool:
    if login_session.revoked_at is not None or now >= login_session.expires_at:
        return False
    if login_session.state != LoginState.MFA_PENDING:
        return now - login_session.last_seen_at < SESSION_IDLE_TIMEOUT
    return True


async def revoke_session(db: AsyncSession, login_session: LoginSession, now: datetime) -> None:
    if login_session.revoked_at is None:
        login_session.revoked_at = now


async def revoke_user_sessions(
    db: AsyncSession,
    user_id: uuid.UUID,
    now: datetime,
    *,
    except_session_id: uuid.UUID | None = None,
) -> int:
    """Revoke a user's active login sessions, optionally keeping one. Returns the count."""
    stmt = (
        update(LoginSession)
        .where(LoginSession.user_id == user_id, LoginSession.revoked_at.is_(None))
        .values(revoked_at=now)
        .returning(LoginSession.id)
        .execution_options(synchronize_session="fetch")
    )
    if except_session_id is not None:
        stmt = stmt.where(LoginSession.id != except_session_id)
    return len((await db.execute(stmt)).scalars().all())


def mark_key_revoked(
    db: AsyncSession,
    key: ApiKey,
    actor: User | None,
    now: datetime,
    *,
    reason: str,
    actor_username: str | None = None,
) -> None:
    key.revoked_at = now
    key.revoked_by = actor.id if actor is not None else None
    audit.record(
        db,
        actor,
        AuditAction.API_KEY_REVOKED,
        AuditTarget.API_KEY,
        key.id,
        {
            "name": key.name,
            "public_id": key.public_id,
            "owner_id": str(key.user_id),
            "by": "owner" if actor is not None and actor.id == key.user_id else "administrator",
            "reason": reason,
        },
        actor_username=actor_username,
        at=now,
    )


async def revoke_user_keys(
    db: AsyncSession,
    user_id: uuid.UUID,
    actor: User | None,
    now: datetime,
    *,
    reason: str,
    actor_username: str | None = None,
) -> int:
    """Revoke every API key of the user: their credentials changed or the account was
    closed, and a key made by whoever had them must not survive. The user row must be
    locked by the caller, so a key being created is either seen here or refused."""
    keys = (
        await db.execute(
            select(ApiKey)
            .where(ApiKey.user_id == user_id, ApiKey.revoked_at.is_(None))
            .order_by(ApiKey.id)
            .with_for_update()
        )
    ).scalars()
    count = 0
    for key in keys:
        mark_key_revoked(db, key, actor, now, reason=reason, actor_username=actor_username)
        count += 1
    return count


async def refresh_login_state(
    db: AsyncSession, login_session: LoginSession, user: User, role: Role
) -> LoginState:
    """Re-evaluate a past-MFA session against the current user and policy."""
    if login_session.state == LoginState.MFA_PENDING:
        return LoginState.MFA_PENDING
    desired = compute_state(user, await mfa_required_for(db, role))
    if login_session.state != desired:
        login_session.state = desired.value
    return desired


# --- login ---------------------------------------------------------------------------


@dataclass
class LoginOutcome:
    issued: IssuedSession
    user: User
    state: LoginState


def _register_failure(
    db: AsyncSession, user: User, now: datetime, reason: str, *, ip: str | None
) -> None:
    user.failed_logins += 1
    audit.record(
        db,
        user,
        AuditAction.LOGIN_FAILED,
        AuditTarget.USER,
        user.id,
        {"reason": reason, "ip": ip},
        at=now,
    )
    if user.failed_logins >= LOCKOUT_THRESHOLD:
        user.locked_until = now + LOCKOUT_DURATION
        user.failed_logins = 0
        audit.record(
            db,
            user,
            AuditAction.LOGIN_LOCKED,
            AuditTarget.USER,
            user.id,
            {"until": user.locked_until.isoformat(), "ip": ip},
            at=now,
        )


def username_fingerprint(username: str) -> str:
    """Short non-reversible tag of a typed username, for correlating failed logins."""
    return hashlib.sha256(username.strip().lower().encode("utf-8")).hexdigest()[:12]


async def register_wrong_current_password(db: AsyncSession, user: User, now: datetime) -> None:
    """A wrong current password on a self-service endpoint counts toward the lockout.

    If the account locks, all of the user's login sessions are revoked. The user row
    must be locked by the caller.
    """
    _register_failure(db, user, now, "invalid_current_password", ip=None)
    if is_locked(user, now):
        await revoke_user_sessions(db, user.id, now)


async def verify_current_password(
    db: AsyncSession,
    user: User,
    password: str,
    now: datetime,
    *,
    code: str,
    message: str,
    status_code: int = 400,
    login_session: LoginSession | None = None,
) -> None:
    """Verify ``password`` off the event loop, then lock the user row.

    On failure the attempt is recorded and an AuthServiceError with ``persist=True``
    is raised. A password changed while this one was checked refuses, uncounted. With
    ``login_session``, 401 if it was revoked meanwhile.
    """
    checked = user.password_hash
    ok = await security.verify_password_async(checked, password)
    await lock_user_row(db, user)
    _still_open(user)
    if login_session is not None:
        await db.refresh(login_session)
        if not session_is_valid(login_session, now):
            raise AuthServiceError(401, "not_authenticated", "Not authenticated")
    if not ok:
        await register_wrong_current_password(db, user, now)
        raise AuthServiceError(status_code, code, message, persist=True)
    if user.password_hash != checked:
        raise AuthServiceError(status_code, code, message)


def is_locked(user: User, now: datetime) -> bool:
    return user.locked_until is not None and user.locked_until > now


async def _complete_login(
    db: AsyncSession,
    user: User,
    now: datetime,
    *,
    method: str,
    user_agent: str | None,
    ip: str | None,
) -> LoginOutcome:
    role = await get_role(db, user.role_id)
    state = compute_state(user, await mfa_required_for(db, role))
    user.failed_logins = 0
    user.locked_until = None
    user.last_login_at = now
    issued = await create_login_session(db, user, state, now, user_agent=user_agent, ip=ip)
    audit.record(
        db,
        user,
        AuditAction.LOGIN_SUCCEEDED,
        AuditTarget.USER,
        user.id,
        {"method": method, "state": state.value, "ip": ip},
        at=now,
    )
    return LoginOutcome(issued=issued, user=user, state=state)


async def authenticate(
    db: AsyncSession,
    username: str,
    password: str,
    now: datetime,
    *,
    user_agent: str | None = None,
    ip: str | None = None,
) -> LoginOutcome | None:
    """Check username and password. Returns None on any failure.

    Failures are indistinguishable to the caller: unknown user, wrong password,
    locked or inactive account all return None after a password verification.
    The caller must commit in both cases so counters and audit events persist.
    """
    user = await get_user_by_username(db, username)
    if user is None:
        await security.burn_password_check_async(password)
        # The typed name is not stored: it may be a password typed in the wrong field.
        audit.record(
            db,
            None,
            AuditAction.LOGIN_FAILED,
            AuditTarget.USER,
            None,
            {"reason": "unknown_user", "username_fingerprint": username_fingerprint(username)},
            at=now,
        )
        return None

    # The expensive check runs without holding the row lock; the counter and lock
    # state are then read and updated under the lock, so concurrent attempts are
    # all counted.
    checked_hash = user.password_hash
    password_ok = await security.verify_password_async(checked_hash, password)
    new_hash: str | None = None
    if (
        password_ok
        and user.password_hash is not None
        and security.password_needs_rehash(user.password_hash)
    ):
        new_hash = await security.hash_password_async(password)
    await lock_user_row(db, user)

    if is_locked(user, now):
        audit.record(
            db,
            user,
            AuditAction.LOGIN_FAILED,
            AuditTarget.USER,
            user.id,
            {"reason": "locked", "ip": ip},
            at=now,
        )
        return None
    if not password_ok:
        _register_failure(db, user, now, "invalid_password", ip=ip)
        return None
    if user.password_hash != checked_hash:
        # Reset or recovered while the old one was checked: it opens nothing.
        audit.record(
            db,
            user,
            AuditAction.LOGIN_FAILED,
            AuditTarget.USER,
            user.id,
            {"reason": "changed_meanwhile", "ip": ip},
            at=now,
        )
        return None
    if not user.is_active:
        audit.record(
            db,
            user,
            AuditAction.LOGIN_FAILED,
            AuditTarget.USER,
            user.id,
            {"reason": "inactive", "ip": ip},
            at=now,
        )
        return None

    if new_hash is not None:
        user.password_hash = new_hash

    if user.mfa_enabled:
        # Counters are reset only after the second factor, so a known password
        # does not buy unlimited code guesses.
        issued = await create_login_session(
            db, user, LoginState.MFA_PENDING, now, user_agent=user_agent, ip=ip
        )
        return LoginOutcome(issued=issued, user=user, state=LoginState.MFA_PENDING)

    return await _complete_login(db, user, now, method="password", user_agent=user_agent, ip=ip)


async def verify_second_factor(
    db: AsyncSession,
    user: User,
    now: datetime,
    *,
    code: str | None = None,
    recovery_code: str | None = None,
) -> str | None:
    """Check a TOTP code or a recovery code. Returns the method used, or None.

    The user row must be locked by the caller (see ``lock_user_row``). An accepted
    TOTP step is remembered and a recovery code is consumed.
    """
    if not user.mfa_enabled or user.totp_secret_encrypted is None:
        return None
    if code:
        secret = security.decrypt_totp_secret(user.totp_secret_encrypted)
        step = security.match_totp(secret, code, now, user.totp_last_step)
        if step is None:
            return None
        user.totp_last_step = step
        return "totp"
    if recovery_code:
        stmt = (
            update(RecoveryCode)
            .where(
                RecoveryCode.user_id == user.id,
                RecoveryCode.code_hash == security.hash_recovery_code(recovery_code),
                RecoveryCode.used_at.is_(None),
            )
            .values(used_at=now)
            .returning(RecoveryCode.id)
        )
        used = (await db.execute(stmt)).scalar_one_or_none()
        return "recovery_code" if used is not None else None
    return None


async def require_fresh_totp(db: AsyncSession, user: User, code: str | None, now: datetime) -> None:
    """A valid, never used TOTP code for a sensitive action of a signed-in user (recovery
    codes are not accepted). A wrong code counts toward the lockout, like at login; if the
    account locks, its login sessions are revoked. The user row must be locked by the
    caller, who commits when the error says ``persist``."""
    if code is None or not code.strip():
        raise AuthServiceError(403, "mfa_code_required", "Enter a code of your authenticator app")
    if await verify_second_factor(db, user, now, code=code) is None:
        _register_failure(db, user, now, "invalid_mfa_code", ip=None)
        if is_locked(user, now):
            await revoke_user_sessions(db, user.id, now)
        raise AuthServiceError(403, "invalid_mfa_code", "The code is not valid", persist=True)


async def confirm_identity(
    db: AsyncSession,
    user: User,
    login_session: LoginSession,
    *,
    mfa_required: bool,
    mfa_code: str | None,
    current_password: str | None,
    now: datetime,
) -> None:
    """The signed-in ``user`` proves who they are again before a sensitive action: a fresh
    TOTP code when MFA applies to them, the current password otherwise. Leaves the user row
    locked. Raises ``AuthServiceError``; the caller commits when it says ``persist``."""
    with_code = user.mfa_enabled or mfa_required
    if with_code:
        await lock_user_row(db, user)
    else:
        if not current_password:
            raise AuthServiceError(403, "invalid_password", "Enter your current password")
        await verify_current_password(
            db,
            user,
            current_password,
            now,
            code="invalid_password",
            message="Current password is not correct",
            status_code=403,
        )
    # A password reset (or the like) may have been committed while this request waited: its
    # sessions are revoked, and it must not act any more.
    _still_open(user)
    await db.refresh(login_session)
    if user.must_change_password or not session_is_valid(login_session, now):
        raise AuthServiceError(401, "not_authenticated", "Not authenticated")
    if with_code or user.mfa_enabled:
        await require_fresh_totp(db, user, mfa_code, now)


async def settle(db: AsyncSession, user: User, exc: AuthServiceError) -> None:
    """End the transaction of a request that failed after ``confirm_identity``: nothing is
    kept unless the error says so, but a code the signed-in ``user`` gave stays used."""
    if exc.persist:
        await db.commit()
        return
    user_id, step = user.id, user.totp_last_step
    await db.rollback()
    if step is None:
        return
    await db.execute(
        update(User)
        .where(
            User.id == user_id,
            User.totp_secret_encrypted.is_not(None),
            or_(User.totp_last_step.is_(None), User.totp_last_step < step),
        )
        .values(totp_last_step=step)
        .execution_options(synchronize_session=False)
    )
    await db.commit()


async def complete_mfa_login(
    db: AsyncSession,
    pending: LoginSession,
    user: User,
    now: datetime,
    *,
    code: str | None,
    recovery_code: str | None,
    user_agent: str | None = None,
    ip: str | None = None,
) -> LoginOutcome | None:
    """Finish an ``mfa_pending`` login. Returns None on failure; the caller commits.

    On success the pending session is revoked and a new session (new token) is
    issued. Failures count toward the lockout; locking revokes the pending session.
    """
    await lock_user_row(db, user)
    if not user.is_active or is_locked(user, now):
        await revoke_session(db, pending, now)
        return None
    await db.refresh(pending)
    if not session_is_valid(pending, now):  # revoked while waiting for the row
        return None
    method = await verify_second_factor(db, user, now, code=code, recovery_code=recovery_code)
    if method is None:
        _register_failure(db, user, now, "invalid_mfa_code", ip=ip)
        if is_locked(user, now):
            await revoke_session(db, pending, now)
        return None
    await revoke_session(db, pending, now)
    return await _complete_login(db, user, now, method=method, user_agent=user_agent, ip=ip)


# --- passwords -----------------------------------------------------------------------


async def set_password(user: User, new_password: str, *, must_change: bool = False) -> None:
    """Validate and store a new password. Raises AuthServiceError on policy failure."""
    try:
        security.check_password_policy(new_password, username=user.username)
    except security.PasswordPolicyError as exc:
        raise AuthServiceError(400, "password_policy", str(exc)) from exc
    user.password_hash = await security.hash_password_async(new_password)
    user.must_change_password = must_change


async def change_own_password(
    db: AsyncSession,
    user: User,
    login_session: LoginSession,
    current_password: str,
    new_password: str,
    now: datetime,
) -> None:
    """Self-service password change. Revokes the user's other login sessions and every
    API key."""
    if current_password == new_password:
        raise AuthServiceError(
            400, "password_policy", "New password must differ from the current one"
        )
    await verify_current_password(
        db,
        user,
        current_password,
        now,
        code="invalid_password",
        message="Current password is not correct",
        status_code=403,
        login_session=login_session,
    )
    await set_password(user, new_password, must_change=False)
    await invalidate_recovery(db, user.id, now)
    await revoke_user_sessions(db, user.id, now, except_session_id=login_session.id)
    await revoke_user_keys(db, user.id, user, now, reason="password_changed")
    audit.record(db, user, AuditAction.PASSWORD_CHANGED, AuditTarget.USER, user.id, at=now)


async def invalidate_recovery(db: AsyncSession, user_id: uuid.UUID, now: datetime) -> None:
    """The user's unused password recovery links stop working."""
    await db.execute(
        update(PasswordRecovery)
        .where(PasswordRecovery.user_id == user_id, PasswordRecovery.used_at.is_(None))
        .values(used_at=now)
    )


# --- MFA -----------------------------------------------------------------------------


@dataclass
class Enrollment:
    secret: str
    otpauth_uri: str


async def start_mfa_enrollment(
    db: AsyncSession,
    user: User,
    password: str,
    now: datetime,
    *,
    login_session: LoginSession | None = None,
) -> Enrollment:
    """Create a pending TOTP secret; needs the current password.

    Re-enrolling before confirmation replaces the pending secret.
    """
    if user.mfa_enabled:
        raise AuthServiceError(409, "mfa_already_enabled", "MFA is already enabled")
    await verify_current_password(
        db,
        user,
        password,
        now,
        code="invalid_password",
        message="Password is not correct",
        status_code=403,
        login_session=login_session,
    )
    if user.mfa_enabled:
        raise AuthServiceError(409, "mfa_already_enabled", "MFA is already enabled")
    secret = security.new_totp_secret()
    user.totp_secret_encrypted = security.encrypt_totp_secret(secret)
    user.totp_last_step = None
    return Enrollment(
        secret=secret, otpauth_uri=security.totp_provisioning_uri(secret, user.username)
    )


async def _replace_recovery_codes(db: AsyncSession, user: User) -> list[str]:
    await db.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user.id))
    codes = security.new_recovery_codes()
    db.add_all(RecoveryCode(user_id=user.id, code_hash=h) for h in codes.hashes)
    return codes.codes


async def confirm_mfa_enrollment(
    db: AsyncSession, user: User, code: str, now: datetime
) -> list[str]:
    """Enable MFA with the first valid code. Returns the plaintext recovery codes once."""
    await lock_user_row(db, user)
    _still_open(user)
    if user.mfa_enabled:
        raise AuthServiceError(409, "mfa_already_enabled", "MFA is already enabled")
    if user.totp_secret_encrypted is None:
        raise AuthServiceError(409, "mfa_not_enrolling", "Start the enrolment first")
    secret = security.decrypt_totp_secret(user.totp_secret_encrypted)
    step = security.match_totp(secret, code, now, user.totp_last_step)
    if step is None:
        raise AuthServiceError(400, "invalid_code", "The code is not valid")
    user.totp_last_step = step
    user.totp_enabled_at = now
    codes = await _replace_recovery_codes(db, user)
    audit.record(db, user, AuditAction.MFA_ENROLLED, AuditTarget.USER, user.id, at=now)
    return codes


def _clear_mfa(user: User) -> None:
    user.totp_secret_encrypted = None
    user.totp_enabled_at = None
    user.totp_last_step = None


async def _check_password_and_factor(
    db: AsyncSession,
    user: User,
    password: str,
    now: datetime,
    *,
    code: str | None,
    recovery_code: str | None,
    login_session: LoginSession | None = None,
) -> None:
    """A wrong password or a wrong code counts toward the lockout (as in
    ``require_fresh_totp``); if the account locks, its login sessions are revoked."""
    await verify_current_password(
        db,
        user,
        password,
        now,
        code="invalid_password",
        message="Password is not correct",
        status_code=403,
        login_session=login_session,
    )
    if not user.mfa_enabled:
        raise AuthServiceError(409, "mfa_not_enabled", "MFA is not enabled")
    method = await verify_second_factor(db, user, now, code=code, recovery_code=recovery_code)
    if method is None:
        _register_failure(db, user, now, "invalid_mfa_code", ip=None)
        if is_locked(user, now):
            await revoke_user_sessions(db, user.id, now)
        raise AuthServiceError(403, "invalid_mfa_code", "The code is not valid", persist=True)


async def disable_mfa(
    db: AsyncSession,
    user: User,
    role: Role,
    password: str,
    now: datetime,
    *,
    code: str | None,
    recovery_code: str | None,
    login_session: LoginSession | None = None,
) -> None:
    """Self-service MFA disable: needs the password and a valid code; not under policy."""
    if not user.mfa_enabled:
        raise AuthServiceError(409, "mfa_not_enabled", "MFA is not enabled")
    if await mfa_required_for(db, role):
        raise AuthServiceError(403, "mfa_required_by_policy", "MFA is required by policy")
    await _check_password_and_factor(
        db,
        user,
        password,
        now,
        code=code,
        recovery_code=recovery_code,
        login_session=login_session,
    )
    _clear_mfa(user)
    await db.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user.id))
    audit.record(db, user, AuditAction.MFA_DISABLED, AuditTarget.USER, user.id, at=now)


async def regenerate_recovery_codes(
    db: AsyncSession,
    user: User,
    password: str,
    code: str,
    now: datetime,
    *,
    login_session: LoginSession | None = None,
) -> list[str]:
    """Replace all recovery codes; needs the password and a current TOTP code."""
    if not user.mfa_enabled:
        raise AuthServiceError(409, "mfa_not_enabled", "MFA is not enabled")
    await _check_password_and_factor(
        db,
        user,
        password,
        now,
        code=code,
        recovery_code=None,
        login_session=login_session,
    )
    codes = await _replace_recovery_codes(db, user)
    audit.record(
        db, user, AuditAction.MFA_RECOVERY_CODES_REGENERATED, AuditTarget.USER, user.id, at=now
    )
    return codes


async def reset_mfa(db: AsyncSession, user: User, actor: User, now: datetime) -> None:
    """Administrative MFA reset: clears TOTP and recovery codes, revokes all sessions and
    API keys."""
    await lock_user_row(db, user)
    _clear_mfa(user)
    await db.execute(delete(RecoveryCode).where(RecoveryCode.user_id == user.id))
    await revoke_user_sessions(db, user.id, now)
    await revoke_user_keys(db, user.id, actor, now, reason="mfa_reset")
    audit.record(db, actor, AuditAction.MFA_RESET, AuditTarget.USER, user.id, at=now)


async def remaining_recovery_codes(db: AsyncSession, user_id: uuid.UUID) -> int:
    stmt = select(func.count()).where(
        RecoveryCode.user_id == user_id, RecoveryCode.used_at.is_(None)
    )
    return int((await db.execute(stmt)).scalar_one())
