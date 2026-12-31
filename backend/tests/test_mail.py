"""SMTP settings, the test message and the outbox."""

import asyncio
import json
import ssl
from collections.abc import AsyncIterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import key_rotation, mail, mail_outbox, security
from magi.casper.clock import FakeClock
from magi.casper.mail_models import MailOutbox, MailSettings
from magi.config import get_settings
from tests.conftest import DEFAULT_PASSWORD, ClientFor, MakeUser
from tests.helpers import audit_events
from tests.mail_helpers import (
    SENDER,
    SMTP_PASSWORD,
    SMTP_USER,
    Inbox,
    certificate,
    set_up_mail,
    smtp_server,
)
from tests.test_auth_mfa import code_for

pytestmark = pytest.mark.integration

URL = "/api/v1/settings/mail"
CONFIRM = {"current_password": DEFAULT_PASSWORD}


@pytest.fixture
async def inbox() -> AsyncIterator[Inbox]:
    async with smtp_server() as server:
        yield server


@pytest.fixture
async def admin(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    return await client_for(await make_user("boss", role="admin"))


def settings_body(port: int, **extra: Any) -> dict[str, Any]:
    body = {
        "enabled": True,
        "host": "127.0.0.1",
        "port": port,
        "security": "none",
        "from_address": SENDER,
        "timeout_seconds": 5,
    }
    return body | CONFIRM | extra


async def forget_password(c: AsyncClient) -> Any:
    return await c.post(f"{URL}/password/clear", json=CONFIRM)


async def run_test(c: AsyncClient, to: str = "someone@example.org") -> Any:
    r = await c.post(f"{URL}/test", json={"to": to} | CONFIRM)
    assert r.status_code == 200, r.text
    return r.json()


def outcome(result: Any) -> list[tuple[str, bool, str | None]]:
    return [(c["name"], c["ok"], c["error"]) for c in result["checks"]]


def queue(db: AsyncSession, clock: FakeClock, to: str, **extra: Any) -> None:
    mail_outbox.add(
        db,
        kind="password_changed",
        to=to,
        user_id=None,
        subject=extra.pop("subject", "Subject"),
        body="Body\n",
        now=clock.now(),
        **extra,
    )


async def rows(db: AsyncSession) -> list[MailOutbox]:
    stmt = select(MailOutbox).execution_options(populate_existing=True)
    return list((await db.execute(stmt)).scalars())


# --- settings ------------------------------------------------------------------------


async def test_the_password_is_stored_encrypted_and_never_shown(
    admin: AsyncClient, db_session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    empty = (await admin.get(URL)).json()
    assert empty["enabled"] is False and empty["has_password"] is False
    assert empty["recovery_available"] is False
    r = await admin.patch(URL, json=settings_body(25, username=SMTP_USER, password=SMTP_PASSWORD))
    assert r.status_code == 200, r.text
    assert r.json()["has_password"] is True and "password" not in r.json()
    stored = (await db_session.execute(select(MailSettings))).scalar_one()
    assert stored.password_encrypted and SMTP_PASSWORD not in stored.password_encrypted
    assert mail.decrypt_password(stored.password_encrypted) == SMTP_PASSWORD
    events = await audit_events(db_session, "settings.mail_changed")
    seen = [r.text, (await admin.get(URL)).text, json.dumps([e.details for e in events])]
    assert all(SMTP_PASSWORD not in text for text in [*seen, caplog.text])
    assert "password" in events[0].details["changed"]

    # Another server does not receive the stored password.
    r = await admin.patch(URL, json={"host": "other.example.org", "allow_insecure": True} | CONFIRM)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "password_required"
    assert (await admin.patch(URL, json={"from_name": "Team"})).status_code == 200
    assert (await forget_password(admin)).status_code == 204
    assert (await admin.get(URL)).json()["has_password"] is False


async def test_security_none_needs_loopback_or_the_explicit_flag(admin: AsyncClient) -> None:
    body = settings_body(25, host="mail.example.org")
    r = await admin.patch(URL, json=body)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "insecure_not_allowed"
    assert (await admin.patch(URL, json=body | {"allow_insecure": True})).status_code == 200
    for mode in ("starttls", "tls"):
        r = await admin.patch(URL, json={"security": mode, "allow_insecure": False} | CONFIRM)
        assert r.status_code == 200, r.text
    assert (await admin.patch(URL, json={"security": "none"} | CONFIRM)).status_code == 422
    assert (
        await admin.patch(URL, json={"host": "localhost", "security": "none"} | CONFIRM)
    ).status_code == 200
    r = await admin.patch(URL, json={"from_address": ""} | CONFIRM)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "mail_incomplete"


@pytest.mark.parametrize(
    "body",
    [
        {"from_name": "MAGI\r\nBcc: evil@example.org"},
        {"from_address": "a@example.org\r\nBcc: evil@example.org"},
        {"from_address": "Name <a@example.org>"},
        {"host": "mail.example.org\r\nRSET"},
        {"username": "a\r\nb"},
        {"verify": False},
    ],
)
async def test_header_injection_is_refused_by_the_settings(
    admin: AsyncClient, body: dict[str, Any]
) -> None:
    assert (await admin.patch(URL, json=body | CONFIRM)).status_code == 422


@pytest.mark.parametrize(
    ("column", "value", "to", "subject"),
    [
        ("from_name", "MAGI\r\nBcc: evil@example.org", "a@example.org", "Subject"),
        ("from_name", "MAGI", "a@example.org\r\nBcc: evil@example.org", "Subject"),
        ("from_name", "MAGI", "a@example.org", "Subject\r\nBcc: evil@example.org"),
    ],
)
async def test_an_injected_value_sends_nothing(
    inbox: Inbox,
    db_session: AsyncSession,
    clock: FakeClock,
    column: str,
    value: str,
    to: str,
    subject: str,
) -> None:
    await set_up_mail(db_session, inbox.port, **{column: value})
    queue(db_session, clock, to, subject=subject)
    await db_session.commit()
    assert await mail_outbox.deliver(clock.now()) == 0
    assert inbox.mails == []
    (row,) = await rows(db_session)
    assert row.failed_at is not None and row.last_error in {"invalid_header", "invalid_address"}


async def test_only_who_manages_the_settings(make_user: MakeUser, client_for: ClientFor) -> None:
    c = await client_for(await make_user(role="editor"))
    for method, path in (("GET", URL), ("PATCH", URL), ("POST", f"{URL}/test")):
        assert (await c.request(method, path, json={})).status_code == 403


# --- the test message ----------------------------------------------------------------


async def test_the_test_message(admin: AsyncClient, inbox: Inbox, db_session: AsyncSession) -> None:
    r = await admin.post(f"{URL}/test", json={"to": "a@example.org"} | CONFIRM)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "mail_not_configured"
    await set_up_mail(db_session, inbox.port, username=SMTP_USER)
    assert (await admin.patch(URL, json={"password": SMTP_PASSWORD} | CONFIRM)).status_code == 200
    result = await run_test(admin)
    assert result["ok"] is True and result["recovery_available"] is False  # no public URL
    assert outcome(result) == [("connect", True, None), ("auth", True, None), ("send", True, None)]
    (got,) = inbox.mails
    assert got.to == ["someone@example.org"] and got.subject == "MAGI: test message"
    assert got.message.get_content_type() == "text/plain" and not got.message.is_multipart()
    assert str(got.message["From"]) == f"MAGI <{SENDER}>"
    (event,) = await audit_events(db_session, "settings.mail_tested")
    assert event.details == {"to": "someone@example.org", "ok": True, "error": None}


async def test_the_test_outcomes(
    admin: AsyncClient, inbox: Inbox, db_session: AsyncSession
) -> None:
    await set_up_mail(db_session, inbox.port, username=SMTP_USER)
    await admin.patch(URL, json={"password": "not the right one"} | CONFIRM)
    assert outcome(await run_test(admin))[-1] == ("auth", False, "auth_failed")

    await admin.patch(URL, json={"username": None} | CONFIRM)
    inbox.rcpt_reply = "550 no such\x07 mailbox " + "x" * 500
    result = await run_test(admin)
    assert outcome(result)[-1] == ("send", False, "recipient_refused")
    reply = result["checks"][-1]["reply"]
    assert reply.startswith("550 no such mailbox") and len(reply) <= mail.MAX_REPLY_CHARS

    inbox.rcpt_reply = None
    await admin.patch(URL, json={"security": "starttls", "password": "x"} | CONFIRM)
    assert outcome(await run_test(admin))[-1] == ("tls", False, "starttls_unsupported")

    await admin.patch(URL, json={"port": 1, "security": "none", "password": "x"} | CONFIRM)
    assert outcome(await run_test(admin))[-1] == ("connect", False, "connect_failed")

    # Five in ten minutes for one administrator.
    assert (await run_test(admin))["ok"] is False
    r = await admin.post(f"{URL}/test", json={"to": "a@example.org"} | CONFIRM)
    assert r.status_code == 429 and int(r.headers["Retry-After"]) > 0


@pytest.mark.parametrize("security", ["starttls", "tls"])
async def test_tls_is_verified(
    admin: AsyncClient,
    db_session: AsyncSession,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    security: str,
) -> None:
    context, cert_file = certificate(tmp_path)
    async with smtp_server(**{security: context}) as inbox:
        await set_up_mail(db_session, inbox.port, security=security)
        result = await run_test(admin)
        assert outcome(result)[-1] == ("tls", False, "tls_certificate")
        assert inbox.mails == []
        monkeypatch.setattr(
            mail, "tls_context", lambda: ssl.create_default_context(cafile=str(cert_file))
        )
        result = await run_test(admin)
        assert result["ok"] is True, result
        assert [name for name, _, _ in outcome(result)] == ["connect", "tls", "send"]
        assert len(inbox.mails) == 1


# --- the outbox ----------------------------------------------------------------------


async def test_retries_with_backoff_then_fails_and_is_purged(
    inbox: Inbox, db_session: AsyncSession, clock: FakeClock
) -> None:
    await set_up_mail(db_session, inbox.port)
    inbox.data_reply = "451 try later"
    queue(db_session, clock, "a@example.org")
    await db_session.commit()
    for attempt, wait in enumerate((1, 5, 30), start=1):
        assert await mail_outbox.deliver(clock.now()) == 0
        (row,) = await rows(db_session)
        assert row.attempts == attempt and row.failed_at is None
        assert row.not_before == clock.now() + timedelta(minutes=wait)
        clock.advance(timedelta(minutes=wait, seconds=-1))
        await mail_outbox.deliver(clock.now())
        assert (await rows(db_session))[0].attempts == attempt  # not yet due
        clock.advance(timedelta(seconds=1))
    await mail_outbox.deliver(clock.now())
    (row,) = await rows(db_session)
    assert row.attempts == 4 and row.failed_at is not None and row.body == ""
    clock.advance(timedelta(days=8))
    await mail_outbox.deliver(clock.now())
    assert await rows(db_session) == []


async def test_disabled_mail_waits_until_it_expires(
    inbox: Inbox, db_session: AsyncSession, clock: FakeClock
) -> None:
    await set_up_mail(db_session, inbox.port, enabled=False)
    queue(db_session, clock, "a@example.org", ttl=timedelta(hours=1))
    await db_session.commit()
    assert await mail_outbox.deliver(clock.now()) == 0
    assert inbox.mails == [] and len(await rows(db_session)) == 1
    clock.advance(timedelta(hours=2))
    await mail_outbox.deliver(clock.now())
    assert await rows(db_session) == []


async def test_concurrent_workers_send_each_row_once(
    inbox: Inbox, db_session: AsyncSession, clock: FakeClock
) -> None:
    await set_up_mail(db_session, inbox.port)
    inbox.delay = 0.05
    addresses = [f"u{n}@example.org" for n in range(8)]
    for address in addresses:
        queue(db_session, clock, address)
    await db_session.commit()
    sent = await asyncio.gather(*(mail_outbox.deliver(clock.now()) for _ in range(3)))
    assert sum(sent) == len(addresses)
    assert sorted(m.to[0] for m in inbox.mails) == addresses


async def test_an_interrupted_claim_is_not_sent_again(
    inbox: Inbox, db_session: AsyncSession, clock: FakeClock
) -> None:
    await set_up_mail(db_session, inbox.port)
    queue(db_session, clock, "a@example.org")
    await db_session.commit()
    (row,) = await rows(db_session)
    row.claimed_at = clock.now()
    await db_session.commit()
    clock.advance(timedelta(hours=1))
    assert await mail_outbox.deliver(clock.now()) == 0
    (row,) = await rows(db_session)
    assert row.last_error == "interrupted" and row.failed_at is not None and inbox.mails == []


async def test_the_hourly_cap_of_notices_makes_rows_wait(
    inbox: Inbox,
    db_session: AsyncSession,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(mail_outbox, "SECURITY_PER_HOUR", 2)
    await set_up_mail(db_session, inbox.port)
    for n in range(3):
        queue(db_session, clock, f"u{n}@example.org")
    await db_session.commit()
    assert await mail_outbox.deliver(clock.now()) == 2
    waiting = [r for r in await rows(db_session) if r.sent_at is None]
    assert len(waiting) == 1 and waiting[0].attempts == 0 and waiting[0].claimed_at is None
    clock.advance(timedelta(hours=1, seconds=1))
    assert await mail_outbox.deliver(clock.now()) == 1


# --- who may say where mail goes -----------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"host": "evil.example.org", "allow_insecure": True},
        {"port": 2525},
        {"security": "tls"},
        {"username": "evil"},
        {"password": "dummy"},
        {"from_address": "evil@example.org"},
        {"enabled": True},
    ],
)
async def test_settings_manage_alone_cannot_redirect_mail(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, change: dict[str, Any]
) -> None:
    await set_up_mail(db_session, 25, enabled=False)
    c = await client_for(await make_user(permissions=["settings.manage"]))
    for r in (
        await c.patch(URL, json=change | CONFIRM),
        await c.post(f"{URL}/test", json={"to": "a@example.org"} | CONFIRM),
        await forget_password(c),
    ):
        assert r.status_code == 403, r.text
        assert r.json()["detail"]["code"] == "insufficient_privilege"
    # What does not decide where mail goes stays theirs.
    assert (await c.patch(URL, json={"from_name": "Team", "port": 25})).status_code == 200
    stored = (await db_session.execute(select(MailSettings))).scalar_one()
    await db_session.refresh(stored)
    assert (stored.host, stored.port, stored.enabled) == ("127.0.0.1", 25, False)


async def test_an_admin_proves_who_they_are(
    admin: AsyncClient, inbox: Inbox, db_session: AsyncSession
) -> None:
    await set_up_mail(db_session, inbox.port)
    for extra in ({}, {"current_password": "wrong"}):
        for r in (
            await admin.patch(URL, json={"host": "localhost"} | extra),
            await admin.post(f"{URL}/test", json={"to": "a@example.org"} | extra),
            await admin.post(f"{URL}/password/clear", json=extra),
        ):
            assert r.status_code == 403, r.text
            assert r.json()["detail"]["code"] == "invalid_password"
    assert inbox.mails == []
    r = await admin.patch(URL, json={"host": "localhost"} | CONFIRM)
    assert r.status_code == 200, r.text
    (event,) = await audit_events(db_session, "settings.mail_changed")
    assert event.details == {
        "changed": ["host"],
        "host": "localhost",
        "port": inbox.port,
        "security": "none",
        "from_address": SENDER,
    }


async def test_with_mfa_the_code_is_asked(
    make_user: MakeUser, client_for: ClientFor, clock: FakeClock
) -> None:
    user = await make_user(role="admin", mfa=True)
    c = await client_for(user)
    body = {"host": "localhost"} | CONFIRM
    r = await c.patch(URL, json=body)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "mfa_code_required"
    assert user.totp_secret_encrypted is not None
    secret = security.decrypt_totp_secret(user.totp_secret_encrypted)
    r = await c.patch(URL, json=body | {"mfa_code": code_for(secret, clock)})
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("security_mode", ["none", "starttls"])
async def test_what_is_not_smtp_says_nothing(
    admin: AsyncClient, db_session: AsyncSession, security_mode: str
) -> None:
    async def banner(_: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.write(b"SSH-2.0-CANARY_SSL\r\n")
        await writer.drain()
        writer.close()

    async def silent(_: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await asyncio.sleep(3)
        writer.close()

    answers = []
    for handler in (banner, silent):
        server = await asyncio.start_server(handler, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        row = await mail.load(db_session)
        if row is None:
            await set_up_mail(db_session, port, security=security_mode, timeout_seconds=1)
        else:
            row.port = port
            await db_session.commit()
        result = await run_test(admin)
        assert "CANARY" not in json.dumps(result)
        answers.append([(c["name"], c["error"], c["reply"]) for c in result["checks"]])
        server.close()
    assert answers == [[("connect", "connect_failed", None)]] * 2


async def test_key_rotation_encrypts_the_password_again(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = get_settings().secret_key
    await set_up_mail(db_session, 25, password_encrypted=mail.encrypt_password(SMTP_PASSWORD))
    monkeypatch.setattr(get_settings(), "secret_key", SecretStr("n" * 40))
    monkeypatch.setattr(get_settings(), "secret_key_previous", old)
    assert (await key_rotation.rotate(db_session)).mail == 1
    await db_session.commit()
    monkeypatch.setattr(get_settings(), "secret_key_previous", None)
    row = await mail.load(db_session)
    assert row is not None and row.password_encrypted is not None
    assert mail.decrypt_password(row.password_encrypted) == SMTP_PASSWORD
