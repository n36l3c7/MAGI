"""The queue of outgoing mail.

Rows are added in the transaction of what they report and sent by ``deliver``, a periodic
job that every API process may run: a row is claimed by one of them and is never sent
again once claimed, unless the sending failed. A claim left by a process that stopped is
closed as failed (the mail may have gone out). While mail is switched off rows wait, until
they expire.

An alert (``notification_id``) is composed when it is sent, from its kind, a link and a
time: nothing else of a session or a document ever goes into a mail.
"""

import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, insert, literal, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import instance_settings, mail, notify
from magi.casper.mail_models import MailOutbox, PasswordRecovery
from magi.casper.models import Role, User
from magi.casper.notification_models import Notification, NotificationKind, NotificationPreference
from magi.casper.security import SecretDecryptionError
from magi.casper.shared_limits import SlidingWindow
from magi.db import get_sessionmaker

log = logging.getLogger(__name__)

RECOVERY = "recovery"
PASSWORD_CHANGED = "password_changed"  # noqa: S105
EMAIL_CHANGED = "email_changed"

DELIVER_SECONDS = 5.0
BATCH = 50
BACKOFF = (timedelta(minutes=1), timedelta(minutes=5), timedelta(minutes=30))
# Longer than any sending can take (``mail.attempt`` stops after four timeouts).
STALE_CLAIM = timedelta(minutes=15)
KEEP = timedelta(days=7)
NOTICE_TTL = timedelta(hours=24)

# Recovery mails and security notices have a room of their own: alerts cannot fill it.
SECURITY_PER_HOUR = 30

COALESCE_WINDOW = timedelta(minutes=10)
DAILY_ALERTS = 20

_SUBJECTS: dict[str, str] = {
    NotificationKind.RUN_CONFIRMATION_WANTED.value: "An answer is waiting for a confirmation",
    NotificationKind.RUN_ANSWER_WANTED.value: "An answer is waiting for a reply",
    NotificationKind.SESSION_INVITED.value: "You were invited to a session",
    NotificationKind.API_KEY_EXPIRING.value: "One of your API keys is about to expire",
    NotificationKind.DOCUMENT_REVIEW_DUE.value: "A document is due for review",
    NotificationKind.SHARE_REQUEST_CREATED.value: "A sharing request is waiting for a review",
    NotificationKind.PROVIDER_DOWN.value: "A model provider is not answering",
    NotificationKind.BUDGET_WARNING.value: "A budget is close to its limit",
    NotificationKind.USER_RESTORE_REQUESTED.value: "A request to restore an account is waiting",
    NotificationKind.USER_RESTORE_RULE_CHANGED.value: "The approval of restores was changed",
}


def _when(at: datetime) -> str:
    return at.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def alert_path(kind: str, link: dict[str, str] | None) -> str:
    """The page of the web application a notification link leads to."""
    if link is None:
        return "/notifications"
    target = link["id"]
    match link["type"]:
        case "session":
            message = link.get("message_id")
            return f"/sessions/{target}" + (f"#message-{message}" if message else "")
        case "document":
            return f"/resources/documents/{target}"
        case "share_request":
            return f"/resources/reviews/{target}"
        case "provider":
            return "/models"
        case "api_keys":
            return "/profile/keys"
        case "user_deletion":
            return "/team?tab=deleted"
        case _:
            return "/notifications"


def alert_content(kind: str, url: str, at: datetime, preferences_url: str) -> tuple[str, str]:
    """Subject and body of an alert. Nothing but what is passed in reaches them."""
    words = _SUBJECTS[kind]
    body = (
        f"{words}.\n\n"
        f"Open it in MAGI: {url}\n"
        f"Time: {_when(at)}\n\n"
        f"To switch these e-mails off: {preferences_url}\n"
    )
    return f"MAGI: {words[0].lower()}{words[1:]}", body


def notice_content(kind: str, at: datetime) -> tuple[str, str]:
    what = (
        "the password of your MAGI account was changed"
        if kind == PASSWORD_CHANGED
        else "the e-mail address of your MAGI account was changed"
    )
    body = f"On {_when(at)} {what}.\n\nIf this was not you, tell your administrator now.\n"
    return f"MAGI: {what}", body


def add(
    db: AsyncSession,
    *,
    kind: str,
    to: str,
    user_id: uuid.UUID | None,
    subject: str,
    body: str,
    now: datetime,
    ttl: timedelta = NOTICE_TTL,
) -> None:
    """Queue a mail in the caller's transaction."""
    db.add(
        MailOutbox(
            kind=kind,
            to_address=to,
            user_id=user_id,
            subject=subject,
            body=body,
            created_at=now,
            not_before=now,
            expires_at=now + ttl,
        )
    )


def add_notice(db: AsyncSession, *, kind: str, to: str, user_id: uuid.UUID, now: datetime) -> None:
    subject, body = notice_content(kind, now)
    add(db, kind=kind, to=to, user_id=user_id, subject=subject, body=body, now=now)


async def add_alerts(
    db: AsyncSession, kind: str, created: list[tuple[uuid.UUID, uuid.UUID]]
) -> None:
    """For ``notify``: queue a mail for each new notification whose reader switched the
    e-mail of the kind on and has an address. ``created``: (user id, notification id)."""
    ids = [notification_id for _, notification_id in created]
    chosen = (
        select(
            literal(kind),
            User.email,
            User.id,
            Notification.id,
            func.now() + NOTICE_TTL,
        )
        .select_from(Notification)
        .join(User, User.id == Notification.user_id)
        .join(
            NotificationPreference,
            (NotificationPreference.user_id == User.id)
            & (NotificationPreference.kind == Notification.kind),
        )
        .where(
            Notification.id.in_(ids),
            NotificationPreference.email.is_(True),
            User.email.is_not(None),
        )
    )
    await db.execute(
        insert(MailOutbox).from_select(
            ["kind", "to_address", "user_id", "notification_id", "expires_at"], chosen
        )
    )


# --- sending -------------------------------------------------------------------------


async def _tidy(db: AsyncSession, now: datetime) -> None:
    open_rows = (MailOutbox.sent_at.is_(None), MailOutbox.failed_at.is_(None))
    await db.execute(
        update(MailOutbox)
        .where(*open_rows, MailOutbox.claimed_at < now - STALE_CLAIM)
        .values(failed_at=now, last_error="interrupted", body="")
    )
    await db.execute(
        delete(MailOutbox).where(
            *open_rows, MailOutbox.claimed_at.is_(None), MailOutbox.expires_at <= now
        )
    )
    await db.execute(
        delete(MailOutbox).where(
            (MailOutbox.sent_at < now - KEEP) | (MailOutbox.failed_at < now - KEEP)
        )
    )
    await db.execute(delete(PasswordRecovery).where(PasswordRecovery.expires_at < now - KEEP))
    await db.commit()


async def discard_unsent(db: AsyncSession, now: datetime, reason: str) -> int:
    """No mail queued so far is sent, one being sent included. Returns how many; the caller
    commits."""
    done = await db.execute(
        update(MailOutbox)
        .where(MailOutbox.sent_at.is_(None), MailOutbox.failed_at.is_(None))
        .values(failed_at=now, last_error=reason, body="")
        .returning(MailOutbox.id)
    )
    return len(done.all())


async def _claim(db: AsyncSession, now: datetime) -> MailOutbox | None:
    due = (
        select(MailOutbox.id)
        .where(
            MailOutbox.sent_at.is_(None),
            MailOutbox.failed_at.is_(None),
            MailOutbox.claimed_at.is_(None),
            MailOutbox.not_before <= now,
            MailOutbox.expires_at > now,
        )
        # Recovery mails and notices first.
        .order_by(
            MailOutbox.notification_id.is_not(None),
            MailOutbox.not_before,
            MailOutbox.created_at,
            MailOutbox.id,
        )
        .limit(1)
        .with_for_update(skip_locked=True)
        .scalar_subquery()
    )
    row = (
        await db.execute(
            update(MailOutbox)
            .where(MailOutbox.id == due, MailOutbox.claimed_at.is_(None))
            .values(claimed_at=now)
            .returning(MailOutbox)
        )
    ).scalar_one_or_none()
    await db.commit()
    return row


async def _alert(db: AsyncSession, row: MailOutbox) -> tuple[str, str, str] | None:
    """Address, subject and body of an alert as it may be sent now; None: not any more."""
    base = mail.public_url()
    if not base:
        return None
    found = (
        await db.execute(
            select(Notification, User, Role)
            .join(User, User.id == Notification.user_id)
            .join(Role, Role.id == User.role_id)
            .join(
                NotificationPreference,
                (NotificationPreference.user_id == User.id)
                & (NotificationPreference.kind == Notification.kind),
            )
            .where(
                Notification.id == row.notification_id,
                NotificationPreference.email.is_(True),
                User.is_active.is_(True),
                User.deleted_at.is_(None),
                User.email.is_not(None),
            )
        )
    ).one_or_none()
    if found is None:
        return None
    notification, user, role = found
    # The check of the in-app list: no link, the reader may not see the thing.
    shown = await notify.render(db, user.id, frozenset(role.permissions), [notification])
    link = shown[notification.id].link
    # That one is about no page: what it says is shown to who may know it.
    about_the_rule = notification.kind == NotificationKind.USER_RESTORE_RULE_CHANGED.value
    if link is None and not (about_the_rule and shown[notification.id].params):
        return None
    subject, body = alert_content(
        notification.kind,
        base + alert_path(notification.kind, link),
        notification.created_at,
        base + "/notifications",
    )
    return str(user.email), subject, body


async def _admit(row: MailOutbox, now: datetime) -> bool:
    """The per-user limits of an alert: one of a kind in ten minutes, twenty a day."""
    async with get_sessionmaker()() as db:
        coalesce = SlidingWindow("mail_alert", 1, COALESCE_WINDOW)
        if await coalesce.take(db, f"{row.user_id}:{row.kind}", now) is not None:
            return False
        daily = SlidingWindow("mail_alert_day", DAILY_ALERTS, timedelta(days=1))
        return await daily.take(db, str(row.user_id), now) is None


async def _finish(row_id: uuid.UUID, **values: Any) -> None:
    async with get_sessionmaker()() as db:
        await db.execute(update(MailOutbox).where(MailOutbox.id == row_id).values(**values))
        await db.commit()


async def _drop(row_id: uuid.UUID) -> None:
    async with get_sessionmaker()() as db:
        await db.execute(delete(MailOutbox).where(MailOutbox.id == row_id))
        await db.commit()


async def _handle(row: MailOutbox, config: mail.SmtpConfig, now: datetime) -> bool:
    """Send one claimed row. True when it went out."""
    to, subject, body = row.to_address, row.subject, row.body
    if row.notification_id is not None:
        async with get_sessionmaker()() as db:
            alert = await _alert(db, row)
        if alert is None or (not row.admitted and not await _admit(row, now)):
            await _drop(row.id)
            return False
        to, subject, body = alert
        if not row.admitted:
            await _finish(row.id, admitted=True)
    if row.notification_id is None:
        cap = SlidingWindow("mail_security", SECURITY_PER_HOUR, timedelta(hours=1))
    else:
        limit = instance_settings.effective().mail_max_per_hour
        cap = SlidingWindow("mail_all", limit, timedelta(hours=1))
    async with get_sessionmaker()() as db:
        wait = await cap.take(db, "instance", now)
    if wait is not None:
        await _finish(row.id, claimed_at=None, not_before=now + timedelta(seconds=wait))
        return False
    attempts = row.attempts + 1
    try:
        if row.kind == RECOVERY:
            body = mail.decrypt_body(body)
        await mail.send(config, to, subject, body)
    except (mail.MailError, SecretDecryptionError) as exc:
        code = exc.code if isinstance(exc, mail.MailError) else "body_unreadable"
        permanent = not isinstance(exc, mail.MailError) or exc.permanent
        log.warning("A %s mail was not sent: %s", row.kind, code)
        if permanent or attempts > len(BACKOFF):
            await _finish(row.id, attempts=attempts, last_error=code, failed_at=now, body="")
        else:
            await _finish(
                row.id,
                attempts=attempts,
                last_error=code,
                claimed_at=None,
                not_before=now + BACKOFF[attempts - 1],
            )
        return False
    await _finish(row.id, attempts=attempts, last_error=None, sent_at=now, body="")
    return True


async def deliver(now: datetime | None = None) -> int:
    """Send what is due. Returns how many mails went out."""
    at = now or datetime.now(UTC)
    async with get_sessionmaker()() as db:
        await _tidy(db, at)
        row_settings = await mail.load(db)
        if row_settings is None or not mail.usable(row_settings):
            return 0
        try:
            config = mail.config_of(row_settings)
        except SecretDecryptionError:
            log.error("The SMTP password cannot be decrypted: no mail is sent")
            return 0
    await instance_settings.refresh_if_stale()
    sent = 0
    for _ in range(BATCH):
        at = now or datetime.now(UTC)
        async with get_sessionmaker()() as db:
            row = await _claim(db, at)
        if row is None:
            break
        try:
            sent += await _handle(row, config, at)
        except Exception as exc:  # the claim expires and the row is closed
            log.warning("A mail could not be handled: %s", type(exc).__name__)
    return sent
