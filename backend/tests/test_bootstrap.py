"""First run: the first administrator is created over the API while there is no user."""

import asyncio
from datetime import UTC, datetime
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import bootstrap, permissions
from magi.casper.models import AuditEvent, LoginSession, User
from magi.config import get_settings
from tests.conftest import MakeUser

pytestmark = pytest.mark.integration

URL = "/api/v1/auth/bootstrap"
PASSWORD = "a long first passphrase"  # noqa: S105


def body(username: str = "root", password: str = PASSWORD) -> dict[str, Any]:
    return {"username": username, "display_name": "First Admin", "password": password}


async def users(db: AsyncSession) -> int:
    return (await db.execute(select(func.count()).select_from(User))).scalar_one()


@pytest.fixture(autouse=True)
def _local_host(api_client: AsyncClient) -> None:
    api_client.headers["host"] = "localhost"


def no_cookie(*responses: Response) -> None:
    assert all("set-cookie" not in r.headers for r in responses)


async def test_first_run_creates_an_administrator_who_can_sign_in(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    before = await api_client.get(URL)
    assert (before.status_code, before.json()) == (200, {"needed": True})

    created = await api_client.post(URL, json=body("  Root "))
    assert (created.status_code, created.json()) == (201, {"username": "Root"})
    assert (await db_session.execute(select(func.count()).select_from(LoginSession))).scalar() == 0

    user = (await db_session.execute(select(User))).scalar_one()
    assert user.is_active and not user.must_change_password
    assert user.display_name == "First Admin"

    login = await api_client.post(
        "/api/v1/auth/login", json={"username": "root", "password": PASSWORD}
    )
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['token']}"}
    me = (await api_client.get("/api/v1/auth/me", headers=headers)).json()
    assert set(me["permissions"]) >= permissions.ADMIN_LOCKED_PERMISSIONS

    after = await api_client.get(URL)
    assert after.json() == {"needed": False}

    event = (
        await db_session.execute(select(AuditEvent).where(AuditEvent.action == "user.created"))
    ).scalar_one()
    assert event.actor_username == "bootstrap" and event.actor_id is None
    assert event.target_id == str(user.id)
    assert event.details["username"] == "Root" and "ip" in event.details
    assert PASSWORD not in str(event.details)
    no_cookie(before, created, after)


@pytest.mark.parametrize("state", ["active", "disabled", "deleted"])
async def test_refused_once_any_user_row_exists(
    state: str, api_client: AsyncClient, make_user: MakeUser, db_session: AsyncSession
) -> None:
    user = await make_user("alice", is_active=state == "active")
    if state == "deleted":
        user.deleted_at = datetime.now(UTC)
        await db_session.commit()

    assert (await api_client.get(URL)).json() == {"needed": False}
    # Taken name, free name, weak password, unusable body: one answer for all.
    answers = [
        await api_client.post(URL, json=payload)
        for payload in (body("alice"), body("nobody"), body("alice", "short"), {"junk": 1})
    ]
    assert {r.status_code for r in answers} == {409}
    assert len({r.text for r in answers}) == 1
    assert answers[0].json()["detail"]["code"] == "already_set_up"
    assert await users(db_session) == 1
    no_cookie(*answers)


@pytest.mark.parametrize(
    ("payload", "status"),
    [
        (body(password="short"), 400),
        (body("a-long-username", "a-long-username"), 400),
        (body(username=""), 422),
        (body(username="   "), 422),
        (body(password=""), 422),
    ],
)
async def test_an_unusable_request_creates_nobody(
    payload: dict[str, Any], status: int, api_client: AsyncClient, db_session: AsyncSession
) -> None:
    response = await api_client.post(URL, json=payload)
    assert response.status_code == status, response.text
    if status == 400:
        assert response.json()["detail"]["code"] == "password_policy"
    assert payload["password"] not in response.text or not payload["password"]
    assert await users(db_session) == 0
    assert (await api_client.get(URL)).json() == {"needed": True}
    no_cookie(response)


async def test_a_second_setup_is_refused(api_client: AsyncClient, db_session: AsyncSession) -> None:
    assert (await api_client.post(URL, json=body())).status_code == 201
    second = await api_client.post(URL, json=body("other"))
    assert second.status_code == 409
    assert await users(db_session) == 1
    no_cookie(second)


async def test_two_requests_at_once_create_one_administrator(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    answers = await asyncio.gather(
        api_client.post(URL, json=body("first")), api_client.post(URL, json=body("second"))
    )
    assert sorted(r.status_code for r in answers) == [201, 409]
    assert await users(db_session) == 1
    no_cookie(*answers)


@pytest.mark.parametrize(
    "host",
    [
        "localhost",
        "LocalHost:8080",
        "127.0.0.1:8000",
        "192.168.1.20",
        "[::1]",
        "[fe80::1]:8443",
        "magi.example.org",
        "MAGI.example.org:8443",
    ],
)
async def test_setup_is_accepted_under_a_known_host(
    host: str, api_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "public_url", "https://magi.example.org")
    response = await api_client.post(URL, json=body(), headers={"host": host})
    assert response.status_code == 201, response.text


@pytest.mark.parametrize(
    ("host", "public_url"),
    [
        ("attacker.example", ""),
        ("attacker.example:8080", "https://magi.example.org"),
        ("localhost.attacker.example", ""),
        ("127.0.0.1.attacker.example", ""),
        ("magi.example.org", ""),
    ],
)
async def test_setup_is_refused_under_a_foreign_host(
    host: str,
    public_url: str,
    api_client: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "public_url", public_url)
    response = await api_client.post(
        URL, json=body(), headers={"host": host, "x-forwarded-host": "localhost"}
    )
    assert response.status_code == 403, response.text
    assert response.json()["detail"]["code"] == "host_not_allowed"
    assert await users(db_session) == 0
    no_cookie(response)


async def test_already_set_up_is_answered_before_the_host(
    api_client: AsyncClient, make_user: MakeUser
) -> None:
    await make_user("alice")
    response = await api_client.post(URL, json=body(), headers={"host": "attacker.example"})
    assert response.status_code == 409


def test_an_empty_or_malformed_host_is_not_allowed() -> None:
    assert not bootstrap.host_allowed("", "")
    assert not bootstrap.host_allowed("[::1", "")


async def test_a_nul_in_the_display_name_is_refused(
    api_client: AsyncClient, db_session: AsyncSession
) -> None:
    response = await api_client.post(URL, json={**body(), "display_name": "a\x00b"})
    assert response.status_code == 422, response.text
    assert await users(db_session) == 0
