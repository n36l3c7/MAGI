"""Outgoing e-mail over SMTP: the stored settings, the message and the sending.

Text only, UTF-8, no attachments and nothing remote. TLS certificates are always verified.
Every value that reaches a header is refused when it holds a control character. The reply
text of a server is untrusted: cleaned and cut before it is returned or shown.
"""

import asyncio
import contextlib
import ipaddress
import re
import ssl
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from email import policy
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid
from typing import Literal

import aiosmtplib
from cryptography.fernet import InvalidToken
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import security
from magi.casper.mail_models import MailSettings
from magi.casper.security import SecretDecryptionError
from magi.config import get_settings

_PASSWORD_INFO = b"magi/smtp-password/v1"
_BODY_INFO = b"magi/mail-body/v1"
MAX_REPLY_CHARS = 200

# Plain ASCII addresses only: no quoting, no display names, no lists.
ADDRESS = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@[A-Za-z0-9.-]{1,253}")

Stage = Literal["connect", "tls", "auth", "send"]


@dataclass(frozen=True)
class SmtpConfig:
    host: str
    port: int
    security: str
    username: str | None
    password: str | None
    from_address: str
    from_name: str
    timeout_seconds: int


@dataclass(frozen=True)
class Check:
    name: Stage
    ok: bool
    error: str | None = None
    reply: str | None = None


class MailError(Exception):
    """A mail that was not sent. ``code`` is stable; ``permanent``: a retry cannot help."""

    def __init__(self, code: str, *, permanent: bool = False) -> None:
        super().__init__(code)
        self.code = code
        self.permanent = permanent


# --- the settings --------------------------------------------------------------------


def encrypt_password(password: str) -> str:
    return security.fernet_for(_PASSWORD_INFO).encrypt(password.encode()).decode("ascii")


def decrypt_password(stored: str) -> str:
    try:
        return security.fernet_for(_PASSWORD_INFO).decrypt(stored.encode("ascii")).decode()
    except InvalidToken as exc:
        raise SecretDecryptionError("Stored SMTP password cannot be decrypted") from exc


def encrypt_body(body: str) -> str:
    return security.fernet_for(_BODY_INFO).encrypt(body.encode()).decode("ascii")


def decrypt_body(stored: str) -> str:
    try:
        return security.fernet_for(_BODY_INFO).decrypt(stored.encode("ascii")).decode()
    except InvalidToken as exc:
        raise SecretDecryptionError("Stored mail body cannot be decrypted") from exc


async def load(db: AsyncSession, *, lock: bool = False) -> MailSettings | None:
    stmt = select(MailSettings).where(MailSettings.id == 1)
    if lock:
        stmt = stmt.with_for_update()
    return (await db.execute(stmt.execution_options(populate_existing=True))).scalar_one_or_none()


def config_of(row: MailSettings) -> SmtpConfig:
    """Raises ``SecretDecryptionError``."""
    return SmtpConfig(
        host=row.host,
        port=row.port,
        security=row.security,
        username=row.username or None,
        password=(
            None if row.password_encrypted is None else decrypt_password(row.password_encrypted)
        ),
        from_address=row.from_address,
        from_name=row.from_name,
        timeout_seconds=row.timeout_seconds,
    )


def usable(row: MailSettings | None) -> bool:
    """Whether mail is switched on and can be sent."""
    return row is not None and row.enabled and bool(row.host) and bool(row.from_address)


def public_url() -> str:
    return get_settings().public_url


def recovery_available(row: MailSettings | None) -> bool:
    return usable(row) and bool(public_url())


def is_loopback(host: str) -> bool:
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


# --- the message ---------------------------------------------------------------------


def has_control(value: str) -> bool:
    return any(unicodedata.category(ch)[0] == "C" or ch in "\u2028\u2029" for ch in value)


def clean_text(value: str, limit: int) -> str:
    """Untrusted text on one line, without control characters, cut at ``limit``."""
    kept = "".join(" " if has_control(ch) else ch for ch in value)
    return " ".join(kept.split())[:limit]


def valid_address(value: str) -> bool:
    return ADDRESS.fullmatch(value) is not None


def build_message(config: SmtpConfig, to: str, subject: str, body: str) -> EmailMessage:
    """Raises ``MailError`` (permanent) for a value no header may hold."""
    if not valid_address(to) or not valid_address(config.from_address):
        raise MailError("invalid_address", permanent=True)
    if has_control(subject) or has_control(config.from_name):
        raise MailError("invalid_header", permanent=True)
    local, _, domain = config.from_address.rpartition("@")
    message = EmailMessage(policy=policy.SMTP)
    message["From"] = Address(display_name=config.from_name, username=local, domain=domain)
    name, _, host = to.rpartition("@")
    message["To"] = Address(username=name, domain=host)
    message["Subject"] = subject
    message["Date"] = format_datetime(datetime.now(UTC))
    message["Message-ID"] = make_msgid(domain=domain)
    message["Auto-Submitted"] = "auto-generated"
    message.set_content(body, subtype="plain", charset="utf-8")
    return message


# --- the sending ---------------------------------------------------------------------


def tls_context() -> ssl.SSLContext:
    """The trust of the system; verification cannot be switched off."""
    return ssl.create_default_context()


def _certificate_error(exc: BaseException) -> bool:
    seen: BaseException | None = exc
    while seen is not None:
        if isinstance(seen, ssl.SSLCertVerificationError):
            return True
        seen = seen.__cause__ or seen.__context__
    return "CERTIFICATE_VERIFY_FAILED" in str(exc)


def _tls_error(exc: BaseException) -> bool:
    seen: BaseException | None = exc
    while seen is not None:
        if isinstance(seen, ssl.SSLError):
            return True
        seen = seen.__cause__ or seen.__context__
    # Not the text of a reply: that is whatever the other side chose to say.
    return not isinstance(exc, aiosmtplib.SMTPResponseException) and "SSL" in str(exc)


def _failure(stage: Stage, exc: Exception) -> Check:
    reply = None
    refused: Exception = exc
    if isinstance(exc, aiosmtplib.SMTPRecipientsRefused) and exc.recipients:
        refused = exc.recipients[0]
    # Only a real SMTP reply is shown: nothing of what some other service says.
    smtp_reply = isinstance(refused, aiosmtplib.SMTPResponseException) and (
        100 <= refused.code <= 599
    )
    if isinstance(refused, aiosmtplib.SMTPResponseException) and smtp_reply:
        reply = clean_text(f"{refused.code} {refused.message}", MAX_REPLY_CHARS)
    if _certificate_error(exc):
        return Check("tls", False, "tls_certificate")
    if isinstance(exc, TimeoutError):
        # Refused or silent: the same answer, so that a test does not map open ports.
        return Check(stage, False, "connect_failed" if stage == "connect" else "timeout")
    if stage == "connect" and not smtp_reply and not _tls_error(exc):
        return Check(stage, False, "connect_failed")
    if isinstance(exc, aiosmtplib.SMTPAuthenticationError):
        code = "auth_failed"
    elif isinstance(exc, aiosmtplib.SMTPSenderRefused):
        code = "sender_refused"
    elif isinstance(exc, aiosmtplib.SMTPRecipientsRefused | aiosmtplib.SMTPRecipientRefused):
        code = "recipient_refused"
    elif _tls_error(exc):
        return Check("tls", False, "tls_failed", reply)
    elif stage == "connect":
        code = "connect_failed"
    elif stage == "tls":
        code = "starttls_unsupported" if reply is None else "tls_failed"
    elif stage == "auth":
        code = "auth_unsupported" if reply is None else "auth_failed"
    else:
        code = "message_refused" if reply is not None else "send_failed"
    return Check(stage, False, code, reply)


async def attempt(config: SmtpConfig, message: EmailMessage) -> list[Check]:
    """Send ``message``. The checks of the stages tried, the failed one last."""
    domain = config.from_address.rpartition("@")[2]
    checks: list[Check] = []
    stage: Stage = "connect"
    smtp = None
    try:
        context = tls_context()
        smtp = aiosmtplib.SMTP(
            hostname=config.host,
            port=config.port,
            use_tls=config.security == "tls",
            start_tls=False,
            tls_context=context,
            timeout=config.timeout_seconds,
            # Never the name of this machine.
            local_hostname=domain or "magi",
        )
        async with asyncio.timeout(config.timeout_seconds * 4):
            await smtp.connect()
            checks.append(Check("connect", True))
            if config.security == "tls":
                checks.append(Check("tls", True))
            elif config.security == "starttls":
                stage = "tls"
                await smtp.starttls()
                checks.append(Check("tls", True))
            if config.username:
                stage = "auth"
                await smtp.login(config.username, config.password or "")
                checks.append(Check("auth", True))
            stage = "send"
            await smtp.send_message(message)
            checks.append(Check("send", True))
    except Exception as exc:  # whatever a server or the network does: a failed check
        checks.append(_failure(stage, exc))
    finally:
        if smtp is not None and smtp.is_connected:
            with contextlib.suppress(Exception):
                async with asyncio.timeout(config.timeout_seconds):
                    await smtp.quit()
            smtp.close()
    return checks


async def send(config: SmtpConfig, to: str, subject: str, body: str) -> None:
    """Raises ``MailError``."""
    last = (await attempt(config, build_message(config, to, subject, body)))[-1]
    if not last.ok:
        raise MailError(last.error or "send_failed")
