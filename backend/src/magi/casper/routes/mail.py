"""The SMTP server of the instance: ``settings.manage``."""

from datetime import timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import AfterValidator, BaseModel, Field, StringConstraints

from magi.casper import audit, mail, permissions
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.deps import AuthContext, DbSession, api_error, hold_account, require
from magi.casper.mail_models import MailSettings
from magi.casper.schemas import Email, StrictModel
from magi.casper.security import SecretDecryptionError
from magi.casper.shared_limits import SlidingWindow

router = APIRouter(prefix="/settings/mail", tags=["settings"])

Manager = Annotated[AuthContext, Depends(require(permissions.SETTINGS_MANAGE))]

TARGET_ID = "mail"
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


class MailSettingsIn(StrictModel):
    """A partial set: only the fields sent change. ``username: null`` removes it."""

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


class TestIn(StrictModel):
    to: Email


class CheckOut(BaseModel):
    name: str
    ok: bool
    error: str | None
    reply: str | None


class TestOut(BaseModel):
    ok: bool
    checks: list[CheckOut]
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


@router.get("")
async def get_mail_settings(_: Manager, db: DbSession) -> MailSettingsOut:
    return _out(await mail.load(db) or _defaults())


@router.put("")
async def put_mail_settings(body: MailSettingsIn, ctx: Manager, db: DbSession) -> MailSettingsOut:
    await hold_account(db, ctx)
    row = await mail.load(db, lock=True)
    if row is None:
        row = _defaults()
        db.add(row)
    sent = body.model_fields_set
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
            {"changed": changed}, at=ctx.now,
        )  # fmt: skip
    await db.commit()
    return _out(row)


@router.delete("/password", status_code=status.HTTP_204_NO_CONTENT)
async def delete_mail_password(ctx: Manager, db: DbSession) -> Response:
    await hold_account(db, ctx)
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
async def test_mail(body: TestIn, ctx: Manager, db: DbSession) -> TestOut:
    """Send a fixed message now, with the stored settings, switched on or not."""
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
    return TestOut(
        ok=ok,
        checks=[CheckOut(name=c.name, ok=c.ok, error=c.error, reply=c.reply) for c in checks],
        recovery_available=available,
    )
