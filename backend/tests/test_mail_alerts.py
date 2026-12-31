"""Alerts by e-mail: who gets one, and that nothing of the content leaves."""

from collections.abc import AsyncIterator

import pytest
from httpx import AsyncClient
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import mail_outbox, notify, recovery
from magi.casper.mail_models import MailOutbox
from magi.casper.models import SessionMember, User
from magi.casper.notification_models import Notification
from magi.config import get_settings
from tests.conftest import ClientFor, MakeUser
from tests.mail_helpers import PUBLIC_URL, Inbox, set_up_mail, smtp_server

pytestmark = pytest.mark.integration

PREFS = "/api/v1/notifications/preferences/email"
TITLE = "CANARY-TITLE payroll breach 10.9.8.7"


@pytest.fixture
async def inbox(db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Inbox]:
    monkeypatch.setattr(get_settings(), "public_url", PUBLIC_URL)
    async with smtp_server() as server:
        await set_up_mail(db_session, server.port)
        yield server


async def reader(
    db: AsyncSession, make_user: MakeUser, client_for: ClientFor, *, on: bool = True
) -> tuple[User, AsyncClient]:
    user = await make_user("reader-ada", role="editor")
    user.email = "ada@example.org"
    await db.commit()
    c = await client_for(user)
    if on:
        r = await c.patch(PREFS, json={"kinds": {"session.invited": True, "provider.down": True}})
        assert r.status_code == 200, r.text
    return user, c


async def invite(owner: AsyncClient, user: User) -> str:
    body = {"title": TITLE, "provider": "local", "model": "llama3"}
    r = await owner.post("/api/v1/sessions", json=body)
    assert r.status_code == 201, r.text
    session_id = str(r.json()["id"])
    r = await owner.put(f"/api/v1/sessions/{session_id}/members/{user.id}", json={"level": "read"})
    assert r.status_code < 300, r.text
    return session_id


@pytest.fixture
async def owner(make_user: MakeUser, client_for: ClientFor, fake_provider: object) -> AsyncClient:
    return await client_for(await make_user("canary-owner", role="editor"))


async def queued(db: AsyncSession) -> list[MailOutbox]:
    return list((await db.execute(select(MailOutbox))).scalars())


async def test_off_unless_switched_on_and_only_the_listed_kinds(
    db_session: AsyncSession, make_user: MakeUser, client_for: ClientFor, owner: AsyncClient
) -> None:
    user, c = await reader(db_session, make_user, client_for, on=False)
    switches = (await c.get(PREFS)).json()
    assert switches.pop("mail_enabled") is False  # no server set up
    assert set(switches) == {"kinds"} and not any(switches["kinds"].values())
    assert set(switches["kinds"]) <= set(notify.KINDS)
    # Only the kinds that can be mailed are listed.
    assert set(switches["kinds"]) == {
        "run.confirmation_wanted",
        "run.answer_wanted",
        "session.invited",
        "api_key.expiring",
        "document.review_due",
        "share_request.created",
        "provider.down",
        "budget.warning",
        "user_restore.requested",
        "user_restore.rule_changed",
    }
    await invite(owner, user)
    assert await queued(db_session) == []
    r = await c.patch(PREFS, json={"kinds": {"comment.reply": True}})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "email_not_available"
    assert (await c.patch(PREFS, json={"kinds": {"nothing": True}})).status_code == 422
    r = await c.patch(PREFS, json={"kinds": {"session.invited": True}})
    assert r.json()["kinds"]["session.invited"] is True
    # The in-app switch is a separate one.
    assert (await c.get("/api/v1/notifications/preferences")).json()["session.invited"] is True


@pytest.mark.parametrize(("url", "expected"), [(PUBLIC_URL, True), ("", False)])
async def test_the_switches_say_whether_mail_can_go_out(
    db_session: AsyncSession,
    make_user: MakeUser,
    client_for: ClientFor,
    inbox: Inbox,
    monkeypatch: pytest.MonkeyPatch,
    url: str,
    expected: bool,
) -> None:
    monkeypatch.setattr(get_settings(), "public_url", url)
    _, c = await reader(db_session, make_user, client_for, on=False)
    assert (await c.get(PREFS)).json()["mail_enabled"] is expected


async def test_a_mail_holds_the_kind_a_link_and_the_time_and_nothing_else(
    db_session: AsyncSession,
    make_user: MakeUser,
    client_for: ClientFor,
    owner: AsyncClient,
    inbox: Inbox,
) -> None:
    user, _ = await reader(db_session, make_user, client_for)
    session_id = await invite(owner, user)
    assert await mail_outbox.deliver() == 1
    notification = (await db_session.execute(select(Notification))).scalar_one()
    (got,) = inbox.mails
    subject, body = mail_outbox.alert_content(
        "session.invited",
        f"{PUBLIC_URL}/sessions/{session_id}",
        notification.created_at,
        f"{PUBLIC_URL}/notifications",
    )
    # Exactly what kind, link and time give: no other field of the notification.
    assert (got.subject, got.body) == (subject, body)
    everything = got.message.as_string()
    for secret in (TITLE, "CANARY", "canary-owner", "Test User", "payroll", "read"):
        assert secret.lower() not in f"{got.subject}\n{got.body}".lower(), secret
    assert "CANARY" not in everything
    assert got.body.rstrip().endswith(f"To switch these e-mails off: {PUBLIC_URL}/notifications")


async def test_a_provider_is_not_named(
    db_session: AsyncSession,
    make_user: MakeUser,
    client_for: ClientFor,
    inbox: Inbox,
    fake_provider: object,
) -> None:
    user, c = await reader(db_session, make_user, client_for, on=False)
    admin = await make_user("boss", role="admin")
    admin.email = "boss@example.org"
    await db_session.commit()
    await (await client_for(admin)).patch(PREFS, json={"kinds": {"provider.down": True}})
    await notify.provider_down(db_session, provider_id="claude")
    await db_session.commit()
    assert await mail_outbox.deliver() == 1
    (got,) = inbox.mails
    assert got.to == ["boss@example.org"] and f"{PUBLIC_URL}/models" in got.body
    assert "claude" not in f"{got.subject}{got.body}".lower()


@pytest.mark.parametrize("lost", ["membership", "account", "address", "switch", "public_url"])
async def test_nothing_for_who_may_not_see_it_when_it_is_sent(
    db_session: AsyncSession,
    make_user: MakeUser,
    client_for: ClientFor,
    owner: AsyncClient,
    inbox: Inbox,
    monkeypatch: pytest.MonkeyPatch,
    lost: str,
) -> None:
    user, c = await reader(db_session, make_user, client_for)
    await invite(owner, user)
    assert len(await queued(db_session)) == 1
    if lost == "membership":
        await db_session.execute(delete(SessionMember).where(SessionMember.user_id == user.id))
    elif lost == "account":
        user.is_active = False
    elif lost == "address":
        user.email = None
    elif lost == "switch":
        await c.patch(PREFS, json={"kinds": {"session.invited": False}})
    else:
        monkeypatch.setattr(get_settings(), "public_url", "")
    await db_session.commit()
    assert await mail_outbox.deliver() == 0
    assert inbox.mails == [] and await queued(db_session) == []


async def test_one_of_a_kind_in_ten_minutes_and_a_daily_cap(
    db_session: AsyncSession,
    make_user: MakeUser,
    client_for: ClientFor,
    owner: AsyncClient,
    inbox: Inbox,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user, c = await reader(db_session, make_user, client_for)
    await invite(owner, user)
    await invite(owner, user)
    assert await mail_outbox.deliver() == 1
    assert len(inbox.mails) == 1
    assert (await c.get("/api/v1/notifications")).json()["total"] == 2
    monkeypatch.setattr(mail_outbox, "DAILY_ALERTS", 1)
    monkeypatch.setattr(mail_outbox, "COALESCE_WINDOW", mail_outbox.COALESCE_WINDOW * 0)
    await invite(owner, user)
    assert await mail_outbox.deliver() == 0


async def test_capped_alerts_do_not_hold_back_a_recovery_mail(
    api_client: AsyncClient,
    db_session: AsyncSession,
    make_user: MakeUser,
    client_for: ClientFor,
    owner: AsyncClient,
    inbox: Inbox,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "mail_max_per_hour", 1)
    user, _ = await reader(db_session, make_user, client_for)
    await invite(owner, user)
    await notify.budget_warning(db_session, provider_id="claude", percent=90, month="2026-12")
    admin = await make_user("boss", role="admin")
    admin.email = "boss@example.org"
    await db_session.commit()
    await (await client_for(admin)).patch(PREFS, json={"kinds": {"provider.down": True}})
    await notify.provider_down(db_session, provider_id="claude")
    await db_session.commit()
    assert await mail_outbox.deliver() == 1  # the other alert waits
    r = await api_client.post("/api/v1/auth/recovery", json={"username": "reader-ada"})
    assert r.status_code == 202
    await recovery.drain()
    assert await mail_outbox.deliver() == 1
    assert inbox.mails[-1].subject == "MAGI: reset your password"
    assert len(await queued(db_session)) == 3
