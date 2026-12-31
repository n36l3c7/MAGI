"""The SMTP server of the instance: ``settings.manage``.

Whoever says where mail goes can read a recovery link, and so take over an account. What
changes that, and the test message, need what resetting anybody's password needs: every
permission, and a fresh proof of identity (``current_password`` or ``mfa_code``).
"""

from datetime import timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import AfterValidator, BaseModel, Field, StringConstraints

from magi.casper import accounts, audit, auth_service, mail, permissions
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.auth_service import AuthServiceError
from magi.casper.deps import AuthContext, DbSession, api_error, hold_account, require
from magi.casper.mail_models import MailSettings
from magi.casper.routes.common import raise_service_error
from magi.casper.schemas import Email, IdentityConfirmation
from magi.casper.security import SecretDecryptionError
from magi.casper.shared_limits import SlidingWindow

router = APIRouter(prefix="/settings/mail", tags=["settings"])

Manager = Annotated[AuthContext, Depends(require(permissions.SETTINGS_MANAGE))]

TARGET_ID = "mail"
# The fields that decide where mail goes, or whether it goes.
GUARDED = ("enabled", "host", "port", "security", "allow_insecure", "username", "from_address")
AUDITED_IN_CLEAR = ("host", "port", "security", "from_address")
TESTS = SlidingWindow("mail_test", limit=5, window=timedelta(minutes=10))


def _plain(value: str) -> str:
    if mail.has_control(value):
        raise ValueError("Control characters are not allowed")
    return value


def _address(value: str) -> str:
    value = value.strip()
    if value and not mail.valid_address(value):
        raise ValueError("Not an e-mail address")
    return value


def _host(value: str) -> str:
    value = value.strip()
    if value and not all(ch.isalnum() or ch in ".-:[]_" for ch in value):
        raise ValueError("Not a host name or address")
    return value


class MailSettingsIn(IdentityConfirmation):
    """A partial set: only the fields sent change. ``username: null`` removes it.
    ``current_password`` and ``mfa_code`` are the caller's own, not of the server."""

    enabled: bool | None = None
    host: Annotated[str, Field(max_length=253), AfterValidator(_host)] | None = None
    port: Annotated[int, Field(ge=1, le=65535)] | None = None
    security: Literal["starttls", "tls", "none"] | None = None
    allow_insecure: bool | None = None
    username: Annotated[str, Field(max_length=320), AfterValidator(_plain)] | None = None
    password: (
        Annotated[str, Field(min_length=1, max_length=1024), AfterValidator(_plain)] | None
    ) = None
    from_address: Annotated[str, Field(max_length=320), AfterValidator(_address)] | None = None
    from_name: (
        Annotated[
            str,
            StringConstraints(max_length=100),
            AfterValidator(_plain),
        ]
        | None
    ) = None
    timeout_seconds: Annotated[int, Field(ge=1, le=120)] | None = None


class MailSettingsOut(BaseModel):
    enabled: bool
    host: str
    port: int
    security: str
    allow_insecure: bool
    username: str | None
    has_password: bool
    from_address: str
    from_name: str
    timeout_seconds: int
    # ``MAGI_PUBLIC_URL`` is set: without it no link can be mailed.
    public_url_set: bool
    recovery_available: bool


class TestIn(IdentityConfirmation):
    to: Email


class MailCheckOut(BaseModel):
    name: str
    ok: bool
    error: str | None
    reply: str | None


class MailTestOut(BaseModel):
    ok: bool
    checks: list[MailCheckOut]
    recovery_available: bool


def _defaults() -> MailSettings:
    return MailSettings(
        id=1,
        enabled=False,
        host="",
        port=587,
        security="starttls",
        allow_insecure=False,
        username=None,
        password_encrypted=None,
        from_address="",
        from_name="MAGI",
        timeout_seconds=15,
    )


def _out(row: MailSettings) -> MailSettingsOut:
    return MailSettingsOut(
        enabled=row.enabled,
        host=row.host,
        port=row.port,
        security=row.security,
        allow_insecure=row.allow_insecure,
        username=row.username,
        has_password=row.password_encrypted is not None,
        from_address=row.from_address,
        from_name=row.from_name,
        timeout_seconds=row.timeout_seconds,
        public_url_set=bool(mail.public_url()),
        recovery_available=mail.recovery_available(row),
    )


def _unprocessable(code: str, message: str) -> HTTPException:
    return api_error(status.HTTP_422_UNPROCESSABLE_CONTENT, code, message)


def _may_redirect_mail(ctx: AuthContext) -> None:
    """403 unless the caller could reset anybody's password anyway."""
    try:
        accounts.ensure_within(ctx.permissions, permissions.ALL_PERMISSIONS)
    except AuthServiceError as exc:
        raise_service_error(exc)


async def _confirm(db: DbSession, ctx: AuthContext, body: IdentityConfirmation) -> None:
    """Leaves the caller's account row locked."""
    try:
        await auth_service.confirm_identity(
            db,
            ctx.user,
            ctx.login_session,
            mfa_required=ctx.mfa_required,
            mfa_code=body.mfa_code,
            current_password=body.current_password,
            now=ctx.now,
        )
    except AuthServiceError as exc:
        if exc.persist:
            await db.commit()
        raise_service_error(exc)


def _guarded_change(body: MailSettingsIn, row: MailSettings) -> bool:
    if body.password is not None:
        return True
    for name in GUARDED:
        if name in body.model_fields_set:
            value = getattr(body, name)
            if name == "username":
                value = value or None
            if value is not None or name == "username":
                if value != getattr(row, name):
                    return True
    return False


@router.get("")
async def get_mail_settings(_: Manager, db: DbSession) -> MailSettingsOut:
    return _out(await mail.load(db) or _defaults())


@router.patch("")
async def update_mail_settings(
    body: MailSettingsIn, ctx: Manager, db: DbSession
) -> MailSettingsOut:
    # The account first (locks are taken in that order), so look at the settings unlocked.
    confirmed = _guarded_change(body, await mail.load(db) or _defaults())
    if confirmed:
        _may_redirect_mail(ctx)
        await _confirm(db, ctx, body)
    else:
        await hold_account(db, ctx)
    row = await mail.load(db, lock=True)
    if not confirmed and _guarded_change(body, row or _defaults()):  # changed meanwhile
        _may_redirect_mail(ctx)
        await _confirm(db, ctx, body)
    if row is None:
        row = _defaults()
        db.add(row)
    sent = body.model_fields_set - {"mfa_code", "current_password"}
    for name in sent - {"username"}:
        if getattr(body, name) is None:
            raise _unprocessable("null_not_allowed", f"{name} cannot be null")
    # Where the stored password would go, or how it would travel.
    moved = any(
        name in sent and getattr(body, name) != getattr(row, name)
        for name in ("host", "port", "security")
    )
    if moved and row.password_encrypted is not None and "password" not in sent:
        raise _unprocessable("password_required", "Another server needs the password again")
    changed: list[str] = []
    for name in (
        "enabled",
        "host",
        "port",
        "security",
        "allow_insecure",
        "from_address",
        "from_name",
        "timeout_seconds",
        "username",
    ):
        if name not in sent:
            continue
        value: Any = getattr(body, name)
        if name == "username":
            value = value or None
        if getattr(row, name) != value:
            setattr(row, name, value)
            changed.append(name)
    if body.password is not None:
        row.password_encrypted = mail.encrypt_password(body.password)
        changed.append("password")
    if (
        row.security == "none"
        and row.host
        and not row.allow_insecure
        and not mail.is_loopback(row.host)
    ):
        raise _unprocessable(
            "insecure_not_allowed",
            "Without TLS only a server on this machine is accepted, unless allow_insecure",
        )
    if row.enabled and not (row.host and row.from_address):
        raise _unprocessable("mail_incomplete", "A host and a sender address are needed")
    if changed:
        audit.record(
            db, ctx.user, AuditAction.MAIL_SETTINGS_CHANGED, AuditTarget.SETTINGS, TARGET_ID,
            {"changed": changed} | {name: getattr(row, name) for name in AUDITED_IN_CLEAR},
            at=ctx.now,
        )  # fmt: skip
    await db.commit()
    return _out(row)


@router.post("/password/clear", status_code=status.HTTP_204_NO_CONTENT)
async def clear_mail_password(body: IdentityConfirmation, ctx: Manager, db: DbSession) -> Response:
    _may_redirect_mail(ctx)
    await _confirm(db, ctx, body)
    row = await mail.load(db, lock=True)
    if row is not None and row.password_encrypted is not None:
        row.password_encrypted = None
        audit.record(
            db, ctx.user, AuditAction.MAIL_SETTINGS_CHANGED, AuditTarget.SETTINGS, TARGET_ID,
            {"changed": ["password"]}, at=ctx.now,
        )  # fmt: skip
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/test")
async def test_mail(body: TestIn, ctx: Manager, db: DbSession) -> MailTestOut:
    """Send a fixed message now, with the stored settings, switched on or not."""
    _may_redirect_mail(ctx)
    row = await mail.load(db)
    if row is None or not (row.host and row.from_address):
        raise api_error(status.HTTP_409_CONFLICT, "mail_not_configured", "Set up the server first")
    try:
        config = mail.config_of(row)
    except SecretDecryptionError:
        raise api_error(
            status.HTTP_409_CONFLICT, "password_unreadable", "Enter the password again"
        ) from None
    available = mail.recovery_available(row)
    await _confirm(db, ctx, body)
    await db.commit()  # the used code is kept; no lock is held while sending
    wait = await TESTS.take(db, str(ctx.user.id), ctx.now)
    if wait is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": "too_many_requests", "message": "Too many test messages"},
            headers={"Retry-After": str(wait)},
        )
    try:
        message = mail.build_message(
            config,
            body.to,
            "MAGI: test message",
            "This is a test message of MAGI. The mail settings work.\n",
        )
    except mail.MailError as exc:
        raise _unprocessable(exc.code, "The address cannot be written to") from None
    checks = await mail.attempt(config, message)
    ok = checks[-1].ok
    await hold_account(db, ctx)
    audit.record(
        db, ctx.user, AuditAction.MAIL_TEST_SENT, AuditTarget.SETTINGS, TARGET_ID,
        {"to": body.to, "ok": ok, "error": checks[-1].error}, at=ctx.now,
    )  # fmt: skip
    await db.commit()
    return MailTestOut(
        ok=ok,
        checks=[MailCheckOut(name=c.name, ok=c.ok, error=c.error, reply=c.reply) for c in checks],
        recovery_available=available,
    )
