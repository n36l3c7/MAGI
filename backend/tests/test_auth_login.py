"""Login, lockout, login sessions, cookies and CSRF, password change, permission checks."""

from datetime import timedelta
from typing import Any

import pytest
from fastapi import APIRouter, Depends
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import auth_service, security
from magi.casper.clock import FakeClock
from magi.casper.deps import CSRF_HEADER, SESSION_COOKIE, AuthContext, current_user, require
from magi.casper.models import AuditEvent, LoginSession, LoginState
from tests.conftest import DEFAULT_PASSWORD, AuthHeaders, ClientFor, MakeUser

pytestmark = pytest.mark.integration

NEW_PASSWORD = "a brand new passphrase"  # noqa: S105

probe_router = APIRouter()


@probe_router.get("/api/v1/_probe/audit")
async def probe_audit(ctx: AuthContext = Depends(require("audit.read"))) -> dict[str, str]:  # noqa: B008
    return {"user": ctx.user.username}


@probe_router.get("/api/v1/_probe/user")
async def probe_user(ctx: AuthContext = Depends(current_user)) -> dict[str, str]:  # noqa: B008
    return {"user": ctx.user.username}


@probe_router.post("/api/v1/_probe/user")
async def probe_user_post(ctx: AuthContext = Depends(current_user)) -> dict[str, str]:  # noqa: B008
    return {"user": ctx.user.username}


@pytest.fixture(autouse=True)
def _mount_probe(request: pytest.FixtureRequest) -> None:
    if "app" in request.fixturenames:
        request.getfixturevalue("app").include_router(probe_router)


async def login(c: AsyncClient, username: str, password: str, **extra: Any) -> Response:
    return await c.post(
        "/api/v1/auth/login", json={"username": username, "password": password, **extra}
    )


async def audit_events(db: AsyncSession, action: str | None = None) -> list[AuditEvent]:
    stmt = (
        select(AuditEvent)
        .order_by(AuditEvent.at, AuditEvent.id)
        .execution_options(populate_existing=True)
    )
    if action:
        stmt = stmt.where(AuditEvent.action == action)
    return list((await db.execute(stmt)).scalars())


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# --- login ---------------------------------------------------------------------------


async def test_login_success_returns_full_session(
    api_client: AsyncClient, make_user: MakeUser, db_session: AsyncSession
) -> None:
    user = await make_user("alice")
    r = await login(api_client, "ALICE", DEFAULT_PASSWORD)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["state"] == "full" and body["token"]
    assert r.headers["cache-control"] == "no-store"
    assert SESSION_COOKIE not in r.cookies

    me = await api_client.get("/api/v1/auth/me", headers=bearer(body["token"]))
    assert me.status_code == 200
    data = me.json()
    assert data["user"]["username"] == "alice"
    assert data["role"]["name"] == "reader"
    assert data["permissions"] == sorted(
        [
            "sessions.use",
            "sessions.collaborate",
            "documents.read_shared",
            "documents.write_own",
            "api_keys.use",
            "comments.write",
        ]
    )
    assert data["session"]["state"] == "full"
    assert "password_hash" not in me.text and "totp" not in me.text

    events = await audit_events(db_session, "login.succeeded")
    assert len(events) == 1 and events[0].actor_id == user.id


async def test_token_stored_only_as_hash(
    api_client: AsyncClient, make_user: MakeUser, db_session: AsyncSession
) -> None:
    await make_user("alice")
    token = (await login(api_client, "alice", DEFAULT_PASSWORD)).json()["token"]
    rows = (await db_session.execute(select(LoginSession))).scalars().all()
    assert len(rows) == 1
    assert rows[0].token_hash == security.hash_token(token)
    for column in LoginSession.__table__.columns:
        assert getattr(rows[0], column.key) != token


async def test_wrong_password_and_unknown_user_look_the_same(
    api_client: AsyncClient, make_user: MakeUser, db_session: AsyncSession
) -> None:
    await make_user("alice")
    wrong = await login(api_client, "alice", "not the right password")
    unknown = await login(api_client, "nobody", "not the right password")
    assert wrong.status_code == unknown.status_code == 401
    assert (
        wrong.json()
        == unknown.json()
        == {"detail": {"code": "invalid_credentials", "message": "Invalid credentials"}}
    )
    failed = await audit_events(db_session, "login.failed")
    by_reason = {e.details["reason"]: e for e in failed}
    assert set(by_reason) == {"invalid_password", "unknown_user"}
    assert by_reason["unknown_user"].actor_id is None
    # The typed name is never stored for unknown users, only a short fingerprint.
    unknown_event = by_reason["unknown_user"]
    assert unknown_event.actor_username is None
    assert "nobody" not in str(unknown_event.details)
    assert unknown_event.details["username_fingerprint"] == auth_service.username_fingerprint(
        "NoBody "
    )
    assert len(unknown_event.details["username_fingerprint"]) == 12
    assert by_reason["invalid_password"].actor_username == "alice"
    for e in failed:
        assert "not the right password" not in str(e.details)


async def test_unknown_user_still_verifies_a_password(
    api_client: AsyncClient, monkeypatch: pytest.MonkeyPatch, clean_db: None
) -> None:
    calls: list[str] = []
    original = security.burn_password_check

    def spy(password: str) -> None:
        calls.append("burn")
        original(password)

    monkeypatch.setattr(security, "burn_password_check", spy)
    await login(api_client, "nobody", "whatever password")
    assert calls == ["burn"]


async def test_inactive_user_cannot_login(
    api_client: AsyncClient, make_user: MakeUser, db_session: AsyncSession
) -> None:
    await make_user("bob", is_active=False)
    r = await login(api_client, "bob", DEFAULT_PASSWORD)
    assert r.status_code == 401 and r.json()["detail"]["code"] == "invalid_credentials"
    assert (await audit_events(db_session, "login.failed"))[0].details["reason"] == "inactive"


async def test_lockout_after_five_failures_and_unlock_after_window(
    api_client: AsyncClient, make_user: MakeUser, db_session: AsyncSession, clock: FakeClock
) -> None:
    user = await make_user("alice")
    for _ in range(5):
        assert (await login(api_client, "alice", "wrong password!!")).status_code == 401

    locked = await audit_events(db_session, "login.locked")
    assert len(locked) == 1 and locked[0].actor_id == user.id

    # Correct password is refused while locked, with the same error.
    r = await login(api_client, "alice", DEFAULT_PASSWORD)
    assert r.status_code == 401 and r.json()["detail"]["code"] == "invalid_credentials"

    clock.advance(timedelta(minutes=14, seconds=59))
    assert (await login(api_client, "alice", DEFAULT_PASSWORD)).status_code == 401

    clock.advance(timedelta(seconds=2))
    r = await login(api_client, "alice", DEFAULT_PASSWORD)
    assert r.status_code == 200
    await db_session.refresh(user)
    assert user.failed_logins == 0 and user.locked_until is None


async def test_success_resets_failure_counter(
    api_client: AsyncClient, make_user: MakeUser, db_session: AsyncSession
) -> None:
    await make_user("alice")
    for _ in range(4):
        await login(api_client, "alice", "wrong password!!")
    assert (await login(api_client, "alice", DEFAULT_PASSWORD)).status_code == 200
    for _ in range(4):
        await login(api_client, "alice", "wrong password!!")
    assert (await login(api_client, "alice", DEFAULT_PASSWORD)).status_code == 200
    assert await audit_events(db_session, "login.locked") == []


async def test_rehash_on_login_when_parameters_change(
    api_client: AsyncClient, make_user: MakeUser, db_session: AsyncSession
) -> None:
    from argon2 import PasswordHasher

    user = await make_user("alice")
    user.password_hash = PasswordHasher(time_cost=2, memory_cost=512, parallelism=1).hash(
        DEFAULT_PASSWORD
    )
    old_hash = user.password_hash
    await db_session.commit()
    assert (await login(api_client, "alice", DEFAULT_PASSWORD)).status_code == 200
    await db_session.refresh(user)
    assert user.password_hash != old_hash
    assert security.verify_password(user.password_hash, DEFAULT_PASSWORD)


# --- token validity ------------------------------------------------------------------


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Authorization": "Bearer"},
        {"Authorization": "Basic abc"},
        {"Authorization": "Bearer not-a-real-token"},
    ],
)
async def test_missing_or_invalid_token_is_401(
    api_client: AsyncClient, headers: dict[str, str]
) -> None:
    r = await api_client.get("/api/v1/auth/me", headers=headers)
    assert r.status_code == 401
    assert r.json()["detail"]["code"] == "not_authenticated"
    assert r.headers["www-authenticate"] == "Bearer"


async def test_absolute_expiry(
    api_client: AsyncClient, make_user: MakeUser, auth_headers: AuthHeaders, clock: FakeClock
) -> None:
    headers = await auth_headers(await make_user())
    for _ in range(11):  # stay active so the idle timeout never triggers: 11h elapsed
        clock.advance(timedelta(hours=1))
        assert (await api_client.get("/api/v1/auth/me", headers=headers)).status_code == 200
    clock.advance(timedelta(minutes=59))
    assert (await api_client.get("/api/v1/auth/me", headers=headers)).status_code == 200
    clock.advance(timedelta(minutes=2))  # 12h01m after creation
    assert (await api_client.get("/api/v1/auth/me", headers=headers)).status_code == 401


async def test_idle_expiry(
    api_client: AsyncClient, make_user: MakeUser, auth_headers: AuthHeaders, clock: FakeClock
) -> None:
    headers = await auth_headers(await make_user())
    clock.advance(timedelta(hours=1, minutes=59))
    assert (await api_client.get("/api/v1/auth/me", headers=headers)).status_code == 200
    clock.advance(timedelta(hours=1, minutes=59))  # activity above reset the idle timer
    assert (await api_client.get("/api/v1/auth/me", headers=headers)).status_code == 200
    clock.advance(timedelta(hours=2))
    assert (await api_client.get("/api/v1/auth/me", headers=headers)).status_code == 401


async def test_logout_revokes_token(
    api_client: AsyncClient, make_user: MakeUser, auth_headers: AuthHeaders
) -> None:
    headers = await auth_headers(await make_user())
    assert (await api_client.post("/api/v1/auth/logout", headers=headers)).status_code == 204
    assert (await api_client.get("/api/v1/auth/me", headers=headers)).status_code == 401


async def test_deactivated_user_token_stops_working(
    api_client: AsyncClient,
    make_user: MakeUser,
    auth_headers: AuthHeaders,
    db_session: AsyncSession,
) -> None:
    user = await make_user()
    headers = await auth_headers(user)
    user.is_active = False
    await db_session.commit()
    assert (await api_client.get("/api/v1/auth/me", headers=headers)).status_code == 401


async def test_revoke_user_sessions_helper(
    api_client: AsyncClient, make_user: MakeUser, db_session: AsyncSession, clock: FakeClock
) -> None:
    user = await make_user()
    keep = await auth_service.create_login_session(db_session, user, LoginState.FULL, clock.now())
    drop = await auth_service.create_login_session(db_session, user, LoginState.FULL, clock.now())
    await db_session.commit()
    count = await auth_service.revoke_user_sessions(
        db_session, user.id, clock.now(), except_session_id=keep.login_session.id
    )
    await db_session.commit()
    assert count == 1
    assert (await api_client.get("/api/v1/auth/me", headers=bearer(keep.token))).status_code == 200
    assert (await api_client.get("/api/v1/auth/me", headers=bearer(drop.token))).status_code == 401
    assert await auth_service.revoke_user_sessions(db_session, user.id, clock.now()) == 1
    await db_session.commit()
    assert (await api_client.get("/api/v1/auth/me", headers=bearer(keep.token))).status_code == 401


# --- cookies and CSRF ----------------------------------------------------------------


async def test_cookie_login_and_csrf(app: Any, make_user: MakeUser) -> None:
    await make_user("alice")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await login(c, "alice", DEFAULT_PASSWORD, transport="cookie")
        assert r.status_code == 200
        assert r.json()["token"] is None
        set_cookie = r.headers["set-cookie"]
        assert f"{SESSION_COOKIE}=" in set_cookie
        assert "HttpOnly" in set_cookie and "SameSite=strict" in set_cookie
        assert "Secure" not in set_cookie  # development environment

        assert (await c.get("/api/v1/_probe/user")).status_code == 200  # safe method
        r = await c.post("/api/v1/_probe/user")
        assert r.status_code == 403 and r.json()["detail"]["code"] == "csrf_header_required"
        r = await c.post("/api/v1/_probe/user", headers={CSRF_HEADER: "0"})
        assert r.status_code == 403
        assert (await c.post("/api/v1/_probe/user", headers={CSRF_HEADER: "1"})).status_code == 200

        r = await c.post("/api/v1/auth/logout", headers={CSRF_HEADER: "1"})
        assert r.status_code == 204
        assert (await c.get("/api/v1/_probe/user")).status_code == 401


async def test_cookie_secure_outside_development(
    app: Any, make_user: MakeUser, monkeypatch: pytest.MonkeyPatch
) -> None:
    from magi.casper.routes import auth as auth_routes
    from magi.config import get_settings

    production = get_settings().model_copy(update={"environment": "production"})
    monkeypatch.setattr(auth_routes, "get_settings", lambda: production)
    await make_user("alice")
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await login(c, "alice", DEFAULT_PASSWORD, transport="cookie")
        assert "Secure" in r.headers["set-cookie"]


async def test_bearer_needs_no_csrf_header(
    api_client: AsyncClient, make_user: MakeUser, auth_headers: AuthHeaders
) -> None:
    headers = await auth_headers(await make_user())
    assert (await api_client.post("/api/v1/_probe/user", headers=headers)).status_code == 200


# --- forced password change ----------------------------------------------------------


async def test_must_change_password_restricts_until_changed(
    api_client: AsyncClient, make_user: MakeUser, db_session: AsyncSession
) -> None:
    await make_user("alice", role="admin", must_change_password=True)
    body = (await login(api_client, "alice", DEFAULT_PASSWORD)).json()
    assert body["state"] == "restricted"
    headers = bearer(body["token"])

    r = await api_client.get("/api/v1/_probe/audit", headers=headers)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "password_change_required"
    me = (await api_client.get("/api/v1/auth/me", headers=headers)).json()
    assert me["session"]["restriction"] == "password_change_required"

    r = await api_client.post(
        "/api/v1/auth/password",
        headers=headers,
        json={"current_password": DEFAULT_PASSWORD, "new_password": NEW_PASSWORD},
    )
    assert r.status_code == 200, r.text
    assert r.json() == {"state": "full", "restriction": None}
    assert (await api_client.get("/api/v1/_probe/audit", headers=headers)).status_code == 200
    assert len(await audit_events(db_session, "password.changed")) == 1


@pytest.mark.parametrize(
    ("current", "new", "code"),
    [
        ("wrong current password", NEW_PASSWORD, "invalid_password"),
        (DEFAULT_PASSWORD, "too short", "password_policy"),
        (DEFAULT_PASSWORD, DEFAULT_PASSWORD, "password_policy"),
    ],
)
async def test_password_change_rejections(
    api_client: AsyncClient,
    make_user: MakeUser,
    auth_headers: AuthHeaders,
    current: str,
    new: str,
    code: str,
) -> None:
    headers = await auth_headers(await make_user())
    r = await api_client.post(
        "/api/v1/auth/password",
        headers=headers,
        json={"current_password": current, "new_password": new},
    )
    expected = 403 if code == "invalid_password" else 400
    assert r.status_code == expected and r.json()["detail"]["code"] == code


async def test_password_change_revokes_other_sessions(
    api_client: AsyncClient, make_user: MakeUser, auth_headers: AuthHeaders
) -> None:
    user = await make_user("alice")
    current = await auth_headers(user)
    other = await auth_headers(user)
    r = await api_client.post(
        "/api/v1/auth/password",
        headers=current,
        json={"current_password": DEFAULT_PASSWORD, "new_password": NEW_PASSWORD},
    )
    assert r.status_code == 200
    assert (await api_client.get("/api/v1/auth/me", headers=current)).status_code == 200
    assert (await api_client.get("/api/v1/auth/me", headers=other)).status_code == 401
    assert (await login(api_client, "alice", DEFAULT_PASSWORD)).status_code == 401
    assert (await login(api_client, "alice", NEW_PASSWORD)).status_code == 200


# --- permissions ---------------------------------------------------------------------


async def test_require_checks_permission_not_role_name(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    # A role named "admin"-like but without the permission is denied...
    reader = await client_for(await make_user(role="reader"))
    r = await reader.get("/api/v1/_probe/audit")
    assert r.status_code == 403 and r.json()["detail"]["code"] == "permission_denied"

    # ...a custom role holding just the permission is allowed.
    auditor = await client_for(await make_user(permissions=["audit.read"]))
    assert (await auditor.get("/api/v1/_probe/audit")).status_code == 200

    # The system admin role loses access as soon as the permission is removed.
    admin_user = await make_user(role="admin")
    admin = await client_for(admin_user)
    assert (await admin.get("/api/v1/_probe/audit")).status_code == 200
    from magi.casper.models import Role

    role = await db_session.get(Role, admin_user.role_id)
    assert role is not None
    role.permissions = [p for p in role.permissions if p != "audit.read"]
    await db_session.commit()
    assert (await admin.get("/api/v1/_probe/audit")).status_code == 403


async def test_unknown_permission_strings_grant_nothing(
    make_user: MakeUser, client_for: ClientFor
) -> None:
    c = await client_for(await make_user(permissions=["audit.*", "AUDIT.READ", "everything"]))
    assert (await c.get("/api/v1/_probe/audit")).status_code == 403
