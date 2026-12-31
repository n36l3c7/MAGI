"""Password recovery by e-mail, and the notices about a changed password or address.

A request is answered before the account is looked up: the work runs in a task of its own,
so the answer and its timing are the same for every name. Only the hash of a token is kept;
the link itself is only in the queued mail, encrypted.

Recovery sets a password and nothing else: it signs nobody in and leaves MFA as it is.
"""

import asyncio
import logging
import uuid
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import audit, auth_service, mail, mail_outbox, security
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.auth_service import AuthServiceError
from magi.casper.mail_models import PasswordRecovery
from magi.casper.models import User
from magi.casper.shared_limits import SlidingWindow
from magi.db import get_sessionmaker

log = logging.getLogger(__name__)

TOKEN_TTL = timedelta(minutes=30)
# Requests worked on at once in this process; more are dropped.
MAX_PENDING = 100
CODE_INVALID = "recovery_invalid"
MAILS_BY_USER = SlidingWindow("recovery_mail_user", 10, timedelta(days=1))

_tasks: set[asyncio.Task[None]] = set()


def _invalid() -> AuthServiceError:
    return AuthServiceError(400, CODE_INVALID, "This link is not valid any more", persist=True)


def _can_recover(user: User) -> bool:
    return user.is_active and user.deleted_at is None and user.password_hash is not None


async def email_changed(
    db: AsyncSession, user: User, old: str | None, new: str | None, now: datetime
) -> None:
    """A notice to the old address and to the new one; earlier links stop working."""
    await auth_service.invalidate_recovery(db, user.id, now)
    for address in dict.fromkeys(a for a in (old, new) if a):
        mail_outbox.add_notice(
            db, kind=mail_outbox.EMAIL_CHANGED, to=address, user_id=user.id, now=now
        )


# --- the request ---------------------------------------------------------------------


async def _queue(db: AsyncSession, username: str, ip: str | None, now: datetime) -> bool:
    user = await auth_service.get_user_by_username(db, username)
    settings = await mail.load(db)
    if user is None or not mail.recovery_available(settings):
        return False
    if not _can_recover(user) or user.email is None:
        return False
    # Commits, so before any change and any lock.
    if await MAILS_BY_USER.take(db, str(user.id), now) is not None:
        return False
    await auth_service.lock_user_row(db, user)
    address = user.email
    if not _can_recover(user) or address is None or not mail.valid_address(address):
        return False
    # Earlier links stay: asking again for somebody must not break the one they hold.
    token = security.new_token()
    db.add(
        PasswordRecovery(
            user_id=user.id,
            token_hash=security.hash_token(token),
            created_at=now,
            expires_at=now + TOKEN_TTL,
            requested_ip=ip,
        )
    )
    body = (
        "Someone asked to reset the password of your MAGI account.\n\n"
        f"Choose a new password: {mail.public_url()}/recover#token={token}\n\n"
        "The link works once, for 30 minutes. If it was not you, ignore this message: "
        "your password is unchanged.\n"
    )
    mail_outbox.add(
        db,
        kind=mail_outbox.RECOVERY,
        to=address,
        user_id=user.id,
        subject="MAGI: reset your password",
        body=mail.encrypt_body(body),
        now=now,
        ttl=TOKEN_TTL,
    )
    audit.record(
        db, user, AuditAction.RECOVERY_REQUESTED, AuditTarget.USER, user.id, {"ip": ip}, at=now
    )
    return True


async def process_request(username: str, ip: str | None, now: datetime, *, limited: bool) -> None:
    """``limited``: the name was asked for too often; nothing is looked up."""
    async with get_sessionmaker()() as db:
        queued = False if limited else await _queue(db, username, ip, now)
        if not queued:
            audit.record(
                db,
                None,
                AuditAction.RECOVERY_NOT_SENT,
                AuditTarget.USER,
                None,
                {
                    # Not the name: it may be a password typed in the wrong field.
                    "username_fingerprint": auth_service.username_fingerprint(username),
                    "outcome": "rate_limited" if limited else "not_sent",
                    "ip": ip,
                },
                at=now,
            )
        await db.commit()


async def _guarded(username: str, ip: str | None, now: datetime, limited: bool) -> None:
    try:
        await process_request(username, ip, now, limited=limited)
    except Exception as exc:  # never the name or the link in a log
        log.warning("A recovery request failed: %s", type(exc).__name__)


def schedule(username: str, ip: str | None, now: datetime, *, limited: bool) -> None:
    if len(_tasks) >= MAX_PENDING:
        log.warning("Too many recovery requests at once: one dropped")
        return
    task = asyncio.create_task(_guarded(username, ip, now, limited))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def drain() -> None:
    """Wait for the requests being worked on (shutdown, tests)."""
    while _tasks:
        await asyncio.gather(*list(_tasks), return_exceptions=True)


# --- the link ------------------------------------------------------------------------


def _failed(db: AsyncSession, user: User | None, ip: str | None, now: datetime) -> None:
    audit.record(
        db,
        user,
        AuditAction.RECOVERY_FAILED,
        AuditTarget.USER,
        None if user is None else user.id,
        {"ip": ip},
        at=now,
    )


async def invalidate_all(db: AsyncSession, now: datetime) -> int:
    """No link made so far works any more, whoever it is of. Returns how many; the caller
    commits."""
    done = await db.execute(
        update(PasswordRecovery)
        .where(PasswordRecovery.used_at.is_(None))
        .values(used_at=now)
        .returning(PasswordRecovery.id)
    )
    return len(done.all())


async def lookup(db: AsyncSession, token: str, ip: str | None, now: datetime) -> User:
    """The account a link that still works belongs to. Raises ``recovery_invalid``, the
    same for an unknown, used or expired link; the caller commits."""
    found = (
        await db.execute(
            select(PasswordRecovery, User)
            .join(User, User.id == PasswordRecovery.user_id)
            .where(PasswordRecovery.token_hash == security.hash_token(token))
        )
    ).one_or_none()
    if found is None:
        _failed(db, None, ip, now)
        raise _invalid()
    link, user = found
    if link.used_at is not None or link.expires_at <= now or not _can_recover(user):
        _failed(db, user, ip, now)
        raise _invalid()
    return user


async def complete(
    db: AsyncSession, token: str, new_password: str, ip: str | None, now: datetime
) -> uuid.UUID:
    """Set the password with a link. The link is used only when the password is accepted.
    Returns the user id; the caller commits."""
    user = await lookup(db, token, ip, now)
    # One at a time for a user: of two completions, the second finds the link used.
    await auth_service.lock_user_row(db, user)
    used = (
        await db.execute(
            update(PasswordRecovery)
            .where(
                PasswordRecovery.token_hash == security.hash_token(token),
                PasswordRecovery.used_at.is_(None),
                PasswordRecovery.expires_at > now,
            )
            .values(used_at=now)
            .returning(PasswordRecovery.id)
        )
    ).scalar_one_or_none()
    if used is None or not _can_recover(user):
        _failed(db, user, ip, now)
        raise _invalid()
    await auth_service.set_password(user, new_password, must_change=False)
    user.failed_logins = 0
    user.locked_until = None
    await auth_service.invalidate_recovery(db, user.id, now)
    await auth_service.revoke_user_sessions(db, user.id, now)
    await auth_service.revoke_user_keys(db, user.id, user, now, reason="password_recovery")
    if user.email:
        mail_outbox.add_notice(
            db, kind=mail_outbox.PASSWORD_CHANGED, to=user.email, user_id=user.id, now=now
        )
    audit.record(
        db, user, AuditAction.RECOVERY_COMPLETED, AuditTarget.USER, user.id, {"ip": ip}, at=now
    )
    return user.id
