"""Password recovery by e-mail, and the change of one's own address."""

import asyncio
import re
from collections.abc import AsyncIterator
from datetime import timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import mail_outbox, recovery, security
from magi.casper.clock import FakeClock
from magi.casper.mail_models import MailOutbox, PasswordRecovery
from magi.casper.models import ApiKey, LoginSession, User
from magi.config import get_settings
from tests.conftest import DEFAULT_PASSWORD, ClientFor, MakeUser
from tests.helpers import audit_events
from tests.mail_helpers import PUBLIC_URL, Inbox, set_up_mail, smtp_server

pytestmark = pytest.mark.integration

AUTH = "/api/v1/auth"
NEW_PASSWORD = "an entirely new passphrase"  # noqa: S105
LINK = re.compile(re.escape(PUBLIC_URL) + r"/recover#token=([A-Za-z0-9_-]+)")


@pytest.fixture
async def inbox(db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Inbox]:
    monkeypatch.setattr(get_settings(), "public_url", PUBLIC_URL)
    async with smtp_server() as server:
        await set_up_mail(db_session, server.port)
        yield server
        await recovery.drain()


async def person(db: AsyncSession, make_user: MakeUser, name: str = "ada", **kwargs: Any) -> User:
    user = await make_user(name, **kwargs)
    user.email = f"{name}@example.org"
    await db.commit()
    return user


async def ask(c: AsyncClient, clock: FakeClock, username: str) -> Any:
    r = await c.post(f"{AUTH}/recovery", json={"username": username})
    await recovery.drain()
    await mail_outbox.deliver(clock.now())
    return r


async def token_for(c: AsyncClient, clock: FakeClock, inbox: Inbox, username: str) -> str:
    before = len(inbox.mails)
    assert (await ask(c, clock, username)).status_code == 202
    assert len(inbox.mails) == before + 1
    found = LINK.search(inbox.mails[-1].body)
    assert found is not None
    return found.group(1)


async def complete(c: AsyncClient, token: str, password: str = NEW_PASSWORD) -> Any:
    return await c.post(
        f"{AUTH}/recovery/complete", json={"token": token, "new_password": password}
    )


async def check(c: AsyncClient, token: str) -> Any:
    return await c.post(f"{AUTH}/recovery/check", json={"token": token})


async def login(c: AsyncClient, username: str, password: str) -> int:
    body = {"username": username, "password": password}
    return (await c.post(f"{AUTH}/login", json=body)).status_code


def invalid(r: Any) -> bool:
    return bool(r.status_code == 400 and r.json()["detail"]["code"] == "recovery_invalid")


async def test_the_whole_flow(
    api_client: AsyncClient,
    client_for: ClientFor,
    make_user: MakeUser,
    db_session: AsyncSession,
    clock: FakeClock,
    inbox: Inbox,
    caplog: pytest.LogCaptureFixture,
) -> None:
    user = await person(db_session, make_user, mfa=True, must_change_password=True)
    await client_for(user)
    user.failed_logins = 4
    user.locked_until = clock.now() + timedelta(minutes=10)
    db_session.add(
        ApiKey(
            user_id=user.id,
            name="k",
            public_id="abcdefgh",
            secret_hash=security.hash_token("s"),
            scopes=[],
            created_at=clock.now(),
            expires_at=clock.now() + timedelta(days=5),
        )
    )
    await db_session.commit()

    token = await token_for(api_client, clock, inbox, "ADA")
    assert inbox.mails[0].to == ["ada@example.org"]
    stored = (await db_session.execute(select(PasswordRecovery))).scalar_one()
    assert stored.token_hash == security.hash_token(token)
    assert stored.expires_at == clock.now() + timedelta(minutes=30)
    queued = (await db_session.execute(select(MailOutbox))).scalar_one()
    assert queued.body == ""  # the link is gone from the queue once sent
    assert (await check(api_client, token)).json() == {"valid": True}

    # A refused password leaves the link usable.
    r = await complete(api_client, token, "short")
    assert r.status_code == 400 and r.json()["detail"]["code"] == "password_policy"
    r = await complete(api_client, token)
    assert r.status_code == 204 and "set-cookie" not in r.headers
    assert invalid(await complete(api_client, token))
    assert invalid(await check(api_client, token))

    await db_session.refresh(user)
    assert user.failed_logins == 0 and user.locked_until is None
    assert user.must_change_password is False and user.mfa_enabled
    sessions = (await db_session.execute(select(LoginSession))).scalars().all()
    keys = (await db_session.execute(select(ApiKey))).scalars().all()
    assert sessions and all(s.revoked_at for s in sessions)
    assert keys and all(k.revoked_at for k in keys)
    assert await login(api_client, "ada", DEFAULT_PASSWORD) == 401
    assert await login(api_client, "ada", NEW_PASSWORD) == 200

    await mail_outbox.deliver(clock.now())
    assert inbox.mails[-1].subject == "MAGI: the password of your MAGI account was changed"
    assert inbox.mails[-1].to == ["ada@example.org"]

    events = [e for e in await audit_events(db_session) if e.action.startswith("recovery.")]
    # One clock reading for several of them: no order to rely on.
    assert sorted(e.action for e in events) == [
        "recovery.completed",
        "recovery.failed",
        "recovery.failed",
        "recovery.requested",
    ]
    assert all(e.actor_id == user.id for e in events)
    recorded = repr([e.details for e in events]) + caplog.text
    assert token not in recorded and NEW_PASSWORD not in recorded


async def test_the_answer_is_the_same_for_every_name(
    api_client: AsyncClient,
    make_user: MakeUser,
    db_session: AsyncSession,
    clock: FakeClock,
    inbox: Inbox,
) -> None:
    await person(db_session, make_user)
    await person(db_session, make_user, "off", is_active=False)
    await make_user("mute")
    answers = []
    for name in ("ada", "nobody", "mute", "off"):
        r = await ask(api_client, clock, name)
        answers.append((r.status_code, r.json()))
    assert answers == [(202, {"accepted": True})] * 4
    assert [m.to for m in inbox.mails] == [["ada@example.org"]]
    missed = await audit_events(db_session, "recovery.not_sent")
    assert sorted(e.details["username"] for e in missed) == ["mute", "nobody", "off"]
    assert {e.details["outcome"] for e in missed} == {"not_sent"}
    assert all(e.actor_id is None for e in missed)


async def test_the_answer_does_not_wait_for_the_account(
    api_client: AsyncClient, inbox: Inbox, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The lookup is outside the request: held back, the answer still comes."""
    release = asyncio.Event()

    async def held(*_: Any, **__: Any) -> None:
        await release.wait()

    monkeypatch.setattr(recovery, "process_request", held)
    r = await api_client.post(f"{AUTH}/recovery", json={"username": "ada"})
    assert r.status_code == 202 and not release.is_set()
    release.set()


async def test_without_a_public_url_or_with_mail_off_nothing_is_queued(
    api_client: AsyncClient,
    make_user: MakeUser,
    db_session: AsyncSession,
    clock: FakeClock,
    inbox: Inbox,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await person(db_session, make_user)
    monkeypatch.setattr(get_settings(), "public_url", "")
    assert (await ask(api_client, clock, "ada")).status_code == 202
    assert inbox.mails == []
    assert (await db_session.execute(select(MailOutbox))).all() == []
    assert (await db_session.execute(select(PasswordRecovery))).all() == []


async def test_earlier_links_and_old_links_do_not_work(
    api_client: AsyncClient,
    make_user: MakeUser,
    db_session: AsyncSession,
    clock: FakeClock,
    inbox: Inbox,
) -> None:
    user = await person(db_session, make_user)
    first = await token_for(api_client, clock, inbox, "ada")
    second = await token_for(api_client, clock, inbox, "ada")
    assert invalid(await check(api_client, first))
    assert (await check(api_client, second)).status_code == 200
    assert invalid(await check(api_client, "unknown"))
    clock.advance(timedelta(minutes=30))
    assert invalid(await check(api_client, second))
    assert invalid(await complete(api_client, second))
    clock.advance(timedelta(minutes=31))
    third = await token_for(api_client, clock, inbox, "ada")
    user.is_active = False
    await db_session.commit()
    assert invalid(await complete(api_client, third))


async def test_of_two_completions_one_wins(
    api_client: AsyncClient,
    make_user: MakeUser,
    db_session: AsyncSession,
    clock: FakeClock,
    inbox: Inbox,
) -> None:
    await person(db_session, make_user)
    token = await token_for(api_client, clock, inbox, "ada")
    answers = await asyncio.gather(
        complete(api_client, token, NEW_PASSWORD),
        complete(api_client, token, "another long passphrase"),
    )
    assert sorted(a.status_code for a in answers) == [204, 400]


async def test_rate_limits(
    api_client: AsyncClient,
    make_user: MakeUser,
    db_session: AsyncSession,
    clock: FakeClock,
    inbox: Inbox,
) -> None:
    await person(db_session, make_user)
    # Three an hour for a name: the fourth answers the same and sends nothing.
    answers = [await ask(api_client, clock, "ada") for _ in range(4)]
    assert [a.status_code for a in answers] == [202] * 4
    assert len(inbox.mails) == 3
    (limited,) = await audit_events(db_session, "recovery.not_sent")
    assert limited.details["outcome"] == "rate_limited"
    # Five in a quarter of an hour for an address.
    assert (await ask(api_client, clock, "nobody")).status_code == 202
    r = await ask(api_client, clock, "nobody")
    assert r.status_code == 429 and int(r.headers["Retry-After"]) > 0
    for _ in range(20):
        assert invalid(await check(api_client, "unknown"))
    assert (await check(api_client, "unknown")).status_code == 429


async def test_a_password_change_ends_the_pending_link(
    api_client: AsyncClient,
    client_for: ClientFor,
    make_user: MakeUser,
    db_session: AsyncSession,
    clock: FakeClock,
    inbox: Inbox,
) -> None:
    user = await person(db_session, make_user)
    token = await token_for(api_client, clock, inbox, "ada")
    c = await client_for(user)
    body = {"current_password": DEFAULT_PASSWORD, "new_password": NEW_PASSWORD}
    assert (await c.post(f"{AUTH}/password", json=body)).status_code == 200
    assert invalid(await check(api_client, token))
    admin = await client_for(await make_user("boss", role="admin"))
    token = await token_for(api_client, clock, inbox, "ada")
    r = await admin.post(
        f"/api/v1/users/{user.id}/reset-password", json={"password": "temporary passphrase"}
    )
    assert r.status_code == 200
    assert invalid(await check(api_client, token))


async def test_changing_ones_address(
    api_client: AsyncClient,
    client_for: ClientFor,
    make_user: MakeUser,
    db_session: AsyncSession,
    clock: FakeClock,
    inbox: Inbox,
) -> None:
    user = await person(db_session, make_user)
    token = await token_for(api_client, clock, inbox, "ada")
    c = await client_for(user)
    body = {"email": "new@example.org", "current_password": "wrong"}
    r = await c.patch(f"{AUTH}/me", json=body)
    assert r.status_code == 400 and r.json()["detail"]["code"] == "invalid_password"
    assert (await c.patch(f"{AUTH}/me", json={"email": "x@example.org"})).status_code == 422
    r = await c.patch(f"{AUTH}/me", json=body | {"current_password": DEFAULT_PASSWORD})
    assert r.status_code == 200 and r.json()["email"] == "new@example.org"
    assert invalid(await check(api_client, token))
    await mail_outbox.deliver(clock.now())
    notices = inbox.mails[1:]
    assert sorted(m.to[0] for m in notices) == ["ada@example.org", "new@example.org"]
    assert all("example.org" not in m.body for m in notices)

    admin = await client_for(await make_user("boss", role="admin"))
    r = await admin.patch(f"/api/v1/users/{user.id}", json={"email": "third@example.org"})
    assert r.status_code == 200
    await mail_outbox.deliver(clock.now())
    assert sorted(m.to[0] for m in inbox.mails[3:]) == ["new@example.org", "third@example.org"]
