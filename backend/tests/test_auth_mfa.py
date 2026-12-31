"""TOTP enrolment, verification, recovery codes, MFA policy and audit."""

import json
from datetime import timedelta
from typing import Any

import pytest
from fastapi import APIRouter, Depends
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import auth_service, security
from magi.casper.clock import FakeClock
from magi.casper.deps import CSRF_HEADER, SESSION_COOKIE, AuthContext, current_user
from magi.casper.models import AuditEvent, InstanceSetting, RecoveryCode, User
from tests.conftest import DEFAULT_PASSWORD, AuthHeaders, MakeUser

pytestmark = pytest.mark.integration

probe_router = APIRouter()


@probe_router.get("/api/v1/_probe/user")
async def probe_user(ctx: AuthContext = Depends(current_user)) -> dict[str, str]:  # noqa: B008
    return {"user": ctx.user.username}


@pytest.fixture(autouse=True)
def _mount_probe(request: pytest.FixtureRequest) -> None:
    if "app" in request.fixturenames:
        request.getfixturevalue("app").include_router(probe_router)


def code_for(secret: str, clock: FakeClock) -> str:
    return security.totp_code_at_step(secret, security.totp_step(clock.now()))


def secret_of(user: User) -> str:
    assert user.totp_secret_encrypted is not None
    return security.decrypt_totp_secret(user.totp_secret_encrypted)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def login(c: AsyncClient, username: str, password: str = DEFAULT_PASSWORD) -> dict[str, Any]:
    r = await c.post("/api/v1/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return dict(r.json())


async def verify(c: AsyncClient, token: str, **body: str) -> Any:
    return await c.post("/api/v1/auth/mfa/verify", headers=bearer(token), json=body)


async def enroll_and_confirm(
    c: AsyncClient, headers: dict[str, str], clock: FakeClock, password: str = DEFAULT_PASSWORD
) -> tuple[str, list[str]]:
    r = await c.post("/api/v1/auth/mfa/enroll", headers=headers, json={"password": password})
    assert r.status_code == 200, r.text
    secret = r.json()["secret"]
    assert r.json()["otpauth_uri"].startswith("otpauth://totp/")
    r = await c.post(
        "/api/v1/auth/mfa/confirm", headers=headers, json={"code": code_for(secret, clock)}
    )
    assert r.status_code == 200, r.text
    return secret, r.json()["recovery_codes"]


async def all_audit(db: AsyncSession) -> list[AuditEvent]:
    stmt = select(AuditEvent).execution_options(populate_existing=True)
    return list((await db.execute(stmt)).scalars())


# --- enrolment and verification ------------------------------------------------------


async def test_enrol_confirm_and_login_with_totp(
    api_client: AsyncClient,
    make_user: MakeUser,
    auth_headers: AuthHeaders,
    clock: FakeClock,
    db_session: AsyncSession,
) -> None:
    user = await make_user("alice")
    headers = await auth_headers(user)

    r = await api_client.post("/api/v1/auth/mfa/confirm", headers=headers, json={"code": "123456"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "mfa_not_enrolling"

    r = await api_client.post(
        "/api/v1/auth/mfa/enroll", headers=headers, json={"password": DEFAULT_PASSWORD}
    )
    secret = r.json()["secret"]
    assert r.headers["cache-control"] == "no-store"
    await db_session.refresh(user)
    assert user.totp_secret_encrypted and secret not in user.totp_secret_encrypted
    assert user.totp_enabled_at is None  # pending until confirmed

    wrong = "000000" if code_for(secret, clock) != "000000" else "111111"
    r = await api_client.post("/api/v1/auth/mfa/confirm", headers=headers, json={"code": wrong})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "invalid_code"

    r = await api_client.post(
        "/api/v1/auth/mfa/confirm", headers=headers, json={"code": code_for(secret, clock)}
    )
    assert r.status_code == 200
    codes = r.json()["recovery_codes"]
    assert len(codes) == 10
    stored = (await db_session.execute(select(RecoveryCode.code_hash))).scalars().all()
    assert len(stored) == 10 and not set(codes) & set(stored)

    r = await api_client.post(
        "/api/v1/auth/mfa/enroll", headers=headers, json={"password": DEFAULT_PASSWORD}
    )
    assert r.status_code == 409 and r.json()["detail"]["code"] == "mfa_already_enabled"

    # A new login now needs the second factor.
    clock.advance(timedelta(seconds=30))
    pending = await login(api_client, "alice")
    assert pending["state"] == "mfa_pending"
    r = await verify(api_client, pending["token"], code=code_for(secret, clock))
    assert r.status_code == 200, r.text
    full = r.json()
    assert full["state"] == "full" and full["token"] != pending["token"]
    assert (
        await api_client.get("/api/v1/_probe/user", headers=bearer(full["token"]))
    ).status_code == 200
    # The pending token was replaced.
    assert (
        await api_client.get("/api/v1/auth/me", headers=bearer(pending["token"]))
    ).status_code == 401


async def test_mfa_pending_session_can_only_verify(
    api_client: AsyncClient, make_user: MakeUser, clock: FakeClock
) -> None:
    await make_user("alice", mfa=True)
    token = (await login(api_client, "alice"))["token"]
    headers = bearer(token)
    for method, path, body in [
        ("GET", "/api/v1/auth/me", None),
        ("GET", "/api/v1/_probe/user", None),
        (
            "POST",
            "/api/v1/auth/password",
            {"current_password": DEFAULT_PASSWORD, "new_password": "x" * 20},
        ),
        ("POST", "/api/v1/auth/mfa/enroll", {"password": DEFAULT_PASSWORD}),
        ("POST", "/api/v1/auth/mfa/disable", {"password": DEFAULT_PASSWORD, "code": "123456"}),
    ]:
        r = await api_client.request(method, path, headers=headers, json=body)
        assert r.status_code == 403, (path, r.text)
        assert r.json()["detail"]["code"] == "mfa_verification_required"


async def test_mfa_pending_expires_after_five_minutes(
    api_client: AsyncClient, make_user: MakeUser, clock: FakeClock
) -> None:
    user = await make_user("alice", mfa=True)
    token = (await login(api_client, "alice"))["token"]
    clock.advance(timedelta(minutes=5, seconds=1))
    r = await verify(api_client, token, code=code_for(secret_of(user), clock))
    assert r.status_code == 401 and r.json()["detail"]["code"] == "not_authenticated"


async def test_verify_requires_pending_state(
    api_client: AsyncClient, make_user: MakeUser, auth_headers: AuthHeaders
) -> None:
    headers = await auth_headers(await make_user())
    r = await api_client.post("/api/v1/auth/mfa/verify", headers=headers, json={"code": "123456"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "mfa_not_pending"


@pytest.mark.parametrize("body", [{}, {"code": "123456", "recovery_code": "abcd-efgh-jkmn"}])
async def test_verify_requires_exactly_one_factor(
    api_client: AsyncClient, make_user: MakeUser, body: dict[str, str]
) -> None:
    await make_user("alice", mfa=True)
    token = (await login(api_client, "alice"))["token"]
    assert (await verify(api_client, token, **body)).status_code == 422


async def test_wrong_code_and_replay_rejected(
    api_client: AsyncClient, make_user: MakeUser, clock: FakeClock, db_session: AsyncSession
) -> None:
    user = await make_user("alice", mfa=True)
    secret = secret_of(user)
    code = code_for(secret, clock)

    token = (await login(api_client, "alice"))["token"]
    wrong = "000000" if code != "000000" else "111111"
    r = await verify(api_client, token, code=wrong)
    assert r.status_code == 401 and r.json()["detail"]["code"] == "invalid_code"
    assert (await verify(api_client, token, code=code)).status_code == 200

    # The same code cannot be used again, even within its validity window.
    clock.advance(timedelta(seconds=10))
    token = (await login(api_client, "alice"))["token"]
    assert (await verify(api_client, token, code=code)).status_code == 401
    clock.advance(timedelta(seconds=30))
    assert (await verify(api_client, token, code=code_for(secret, clock))).status_code == 200

    failed = [e for e in await all_audit(db_session) if e.action == "login.failed"]
    assert {e.details["reason"] for e in failed} == {"invalid_mfa_code"}


async def test_recovery_code_is_single_use(
    api_client: AsyncClient, make_user: MakeUser, auth_headers: AuthHeaders, clock: FakeClock
) -> None:
    await make_user("alice")
    _, codes = await enroll_and_confirm(
        api_client, await auth_headers_for(api_client, "alice"), clock
    )

    token = (await login(api_client, "alice"))["token"]
    r = await verify(api_client, token, recovery_code=codes[0].upper())
    assert r.status_code == 200 and r.json()["state"] == "full"

    token = (await login(api_client, "alice"))["token"]
    assert (await verify(api_client, token, recovery_code=codes[0])).status_code == 401
    assert (await verify(api_client, token, recovery_code=codes[1])).status_code == 200


async def auth_headers_for(c: AsyncClient, username: str) -> dict[str, str]:
    return bearer((await login(c, username))["token"])


async def test_mfa_failures_lock_the_account(
    api_client: AsyncClient, make_user: MakeUser, clock: FakeClock, db_session: AsyncSession
) -> None:
    user = await make_user("alice", mfa=True)
    secret = secret_of(user)
    wrong = "000000" if code_for(secret, clock) != "000000" else "111111"

    # A fresh password login does not reset the second-factor failure count.
    token = (await login(api_client, "alice"))["token"]
    for _ in range(4):
        assert (await verify(api_client, token, code=wrong)).status_code == 401
    token = (await login(api_client, "alice"))["token"]
    assert (await verify(api_client, token, code=wrong)).status_code == 401

    # Locked: the pending session is gone and the password no longer works.
    r = await verify(api_client, token, code=code_for(secret, clock))
    assert r.status_code == 401
    r = await api_client.post(
        "/api/v1/auth/login", json={"username": "alice", "password": DEFAULT_PASSWORD}
    )
    assert r.status_code == 401
    assert any(e.action == "login.locked" for e in await all_audit(db_session))


async def test_cookie_mfa_flow(app: Any, make_user: MakeUser, clock: FakeClock) -> None:
    user = await make_user("alice", mfa=True)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            "/api/v1/auth/login",
            json={"username": "alice", "password": DEFAULT_PASSWORD, "transport": "cookie"},
        )
        assert r.json() == {**r.json(), "state": "mfa_pending", "token": None}
        pending_cookie = c.cookies.get(SESSION_COOKIE)
        body = {"code": code_for(secret_of(user), clock)}
        assert (await c.post("/api/v1/auth/mfa/verify", json=body)).status_code == 403  # no CSRF
        r = await c.post("/api/v1/auth/mfa/verify", json=body, headers={CSRF_HEADER: "1"})
        assert r.status_code == 200 and r.json()["token"] is None
        assert c.cookies.get(SESSION_COOKIE) not in (None, pending_cookie)
        assert (await c.get("/api/v1/_probe/user")).status_code == 200


# --- policy --------------------------------------------------------------------------


async def test_role_policy_forces_enrolment(
    api_client: AsyncClient, make_user: MakeUser, clock: FakeClock
) -> None:
    await make_user("alice", role_mfa_required=True)
    body = await login(api_client, "alice")
    assert body["state"] == "restricted"
    headers = bearer(body["token"])
    r = await api_client.get("/api/v1/_probe/user", headers=headers)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "mfa_enrollment_required"
    me = (await api_client.get("/api/v1/auth/me", headers=headers)).json()
    assert me["mfa_required"] is True and me["session"]["restriction"] == "mfa_enrollment_required"

    await enroll_and_confirm(api_client, headers, clock)
    assert (await api_client.get("/api/v1/_probe/user", headers=headers)).status_code == 200


async def test_global_policy_forces_enrolment_on_existing_sessions(
    api_client: AsyncClient,
    make_user: MakeUser,
    auth_headers: AuthHeaders,
    clock: FakeClock,
    db_session: AsyncSession,
) -> None:
    headers = await auth_headers(await make_user("alice"))
    assert (await api_client.get("/api/v1/_probe/user", headers=headers)).status_code == 200

    db_session.add(InstanceSetting(key=auth_service.SETTING_MFA_REQUIRED_FOR_ALL, value=True))
    await db_session.commit()
    r = await api_client.get("/api/v1/_probe/user", headers=headers)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "mfa_enrollment_required"

    await enroll_and_confirm(api_client, headers, clock)
    assert (await api_client.get("/api/v1/_probe/user", headers=headers)).status_code == 200


async def test_must_change_password_and_mfa_policy_both_apply(
    api_client: AsyncClient, make_user: MakeUser, clock: FakeClock
) -> None:
    await make_user("alice", role_mfa_required=True, must_change_password=True)
    headers = bearer((await login(api_client, "alice"))["token"])
    r = await api_client.post(
        "/api/v1/auth/password",
        headers=headers,
        json={"current_password": DEFAULT_PASSWORD, "new_password": "another long passphrase"},
    )
    assert r.json() == {"state": "restricted", "restriction": "mfa_enrollment_required"}
    await enroll_and_confirm(api_client, headers, clock, "another long passphrase")
    assert (await api_client.get("/api/v1/_probe/user", headers=headers)).status_code == 200


# --- disable, recovery codes, admin reset --------------------------------------------


async def test_disable_mfa_rules(
    api_client: AsyncClient, make_user: MakeUser, clock: FakeClock, db_session: AsyncSession
) -> None:
    user = await make_user("alice", mfa=True)
    secret = secret_of(user)
    token = (await login(api_client, "alice"))["token"]
    clock.advance(timedelta(seconds=30))
    r = await verify(api_client, token, code=code_for(secret, clock))
    headers = bearer(r.json()["token"])
    clock.advance(timedelta(seconds=30))

    url = "/api/v1/auth/mfa/disable"
    r = await api_client.post(
        url, headers=headers, json={"password": "wrong password!!", "code": code_for(secret, clock)}
    )
    assert r.status_code == 403 and r.json()["detail"]["code"] == "invalid_password"
    wrong = "000000" if code_for(secret, clock) != "000000" else "111111"
    r = await api_client.post(
        url, headers=headers, json={"password": DEFAULT_PASSWORD, "code": wrong}
    )
    assert r.status_code == 403

    # Forbidden while policy requires MFA.
    setting = InstanceSetting(key=auth_service.SETTING_MFA_REQUIRED_FOR_ALL, value=True)
    db_session.add(setting)
    await db_session.commit()
    r = await api_client.post(
        url, headers=headers, json={"password": DEFAULT_PASSWORD, "code": code_for(secret, clock)}
    )
    assert r.status_code == 403 and r.json()["detail"]["code"] == "mfa_required_by_policy"
    await db_session.delete(setting)
    await db_session.commit()

    r = await api_client.post(
        url, headers=headers, json={"password": DEFAULT_PASSWORD, "code": code_for(secret, clock)}
    )
    assert r.status_code == 200, r.text
    await db_session.refresh(user)
    assert user.totp_enabled_at is None and user.totp_secret_encrypted is None
    assert (await db_session.execute(select(RecoveryCode))).first() is None
    assert any(e.action == "mfa.disabled" for e in await all_audit(db_session))

    r = await api_client.post(
        url, headers=headers, json={"password": DEFAULT_PASSWORD, "code": "123456"}
    )
    assert r.status_code == 409 and r.json()["detail"]["code"] == "mfa_not_enabled"
    # Login no longer asks for a code.
    assert (await login(api_client, "alice"))["state"] == "full"


async def test_disable_with_recovery_code(
    api_client: AsyncClient, make_user: MakeUser, clock: FakeClock
) -> None:
    await make_user("alice")
    headers = await auth_headers_for(api_client, "alice")
    _, codes = await enroll_and_confirm(api_client, headers, clock)
    r = await api_client.post(
        "/api/v1/auth/mfa/disable",
        headers=headers,
        json={"password": DEFAULT_PASSWORD, "recovery_code": codes[3]},
    )
    assert r.status_code == 200


@pytest.mark.parametrize("route", ["disable", "recovery-codes"])
async def test_wrong_codes_given_as_proof_lock_the_account(
    route: str,
    api_client: AsyncClient,
    make_user: MakeUser,
    clock: FakeClock,
    db_session: AsyncSession,
) -> None:
    user = await make_user("alice")
    headers = await auth_headers_for(api_client, "alice")
    secret, _ = await enroll_and_confirm(api_client, headers, clock)
    url = f"/api/v1/auth/mfa/{route}"
    clock.advance(timedelta(seconds=30))
    wrong = "000000" if code_for(secret, clock) != "000000" else "111111"
    body = {"password": DEFAULT_PASSWORD, "code": wrong}
    for _ in range(auth_service.LOCKOUT_THRESHOLD):
        r = await api_client.post(url, headers=headers, json=body)
        assert r.status_code == 403 and r.json()["detail"]["code"] == "invalid_mfa_code"
    await db_session.refresh(user)
    assert user.locked_until is not None and user.totp_enabled_at is not None
    # The session is gone, and the right code opens nothing: not even a new login.
    r = await api_client.post(
        url, headers=headers, json={"password": DEFAULT_PASSWORD, "code": code_for(secret, clock)}
    )
    assert r.status_code == 401
    r = await api_client.post(
        "/api/v1/auth/login", json={"username": "alice", "password": DEFAULT_PASSWORD}
    )
    assert r.status_code == 401
    actions = [e.action for e in await all_audit(db_session)]
    assert actions.count("login.locked") == 1


async def test_regenerate_recovery_codes(
    api_client: AsyncClient, make_user: MakeUser, clock: FakeClock
) -> None:
    await make_user("alice")
    headers = await auth_headers_for(api_client, "alice")
    secret, old_codes = await enroll_and_confirm(api_client, headers, clock)
    url = "/api/v1/auth/mfa/recovery-codes"

    clock.advance(timedelta(seconds=30))
    r = await api_client.post(
        url, headers=headers, json={"password": "wrong password!!", "code": code_for(secret, clock)}
    )
    assert r.status_code == 403
    r = await api_client.post(
        url, headers=headers, json={"password": DEFAULT_PASSWORD, "code": code_for(secret, clock)}
    )
    assert r.status_code == 200
    new_codes = r.json()["recovery_codes"]
    assert len(new_codes) == 10 and not set(new_codes) & set(old_codes)

    token = (await login(api_client, "alice"))["token"]
    assert (await verify(api_client, token, recovery_code=old_codes[0])).status_code == 401
    assert (await verify(api_client, token, recovery_code=new_codes[0])).status_code == 200


async def test_admin_reset_mfa_helper(
    api_client: AsyncClient,
    make_user: MakeUser,
    auth_headers: AuthHeaders,
    clock: FakeClock,
    db_session: AsyncSession,
) -> None:
    admin = await make_user("root", role="admin")
    user = await make_user("alice", mfa=True)
    headers = await auth_headers(user)
    await auth_service.reset_mfa(db_session, user, admin, clock.now())
    await db_session.commit()
    assert user.totp_enabled_at is None
    assert (await api_client.get("/api/v1/auth/me", headers=headers)).status_code == 401
    events = [e for e in await all_audit(db_session) if e.action == "mfa.reset"]
    assert (
        len(events) == 1 and events[0].actor_id == admin.id and events[0].target_id == str(user.id)
    )
    assert (await login(api_client, "alice"))["state"] == "full"


# --- audit ---------------------------------------------------------------------------


async def test_audit_never_contains_secrets(
    api_client: AsyncClient, make_user: MakeUser, clock: FakeClock, db_session: AsyncSession
) -> None:
    await make_user("alice")
    await api_client.post(
        "/api/v1/auth/login", json={"username": "alice", "password": "wrong password!!"}
    )
    headers = await auth_headers_for(api_client, "alice")
    secret, codes = await enroll_and_confirm(api_client, headers, clock)
    clock.advance(timedelta(seconds=30))
    code = code_for(secret, clock)
    await api_client.post(
        "/api/v1/auth/mfa/disable",
        headers=headers,
        json={"password": DEFAULT_PASSWORD, "code": code},
    )

    events = await all_audit(db_session)
    actions = {e.action for e in events}
    assert {"login.failed", "login.succeeded", "mfa.enrolled", "mfa.disabled"} <= actions
    dump = json.dumps([e.details for e in events]) + " ".join(str(e.actor_username) for e in events)
    for needle in [DEFAULT_PASSWORD, "wrong password!!", secret, code, *codes]:
        assert needle not in dump
    tokens = (await db_session.execute(select(AuditEvent.details))).scalars().all()
    assert all("token" not in json.dumps(t) for t in tokens)
