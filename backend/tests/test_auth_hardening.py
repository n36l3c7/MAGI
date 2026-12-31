"""Self-service lockout, enrolment password, validation echo, Argon2 threads, audit immutability."""

import threading
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import audit, security
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.clock import FakeClock
from magi.casper.models import AuditEvent, User
from magi.config import get_settings
from tests.conftest import DEFAULT_PASSWORD, AuthHeaders, MakeUser
from tests.helpers import audit_events

WRONG = "definitely not it"  # noqa: S105


def code_for(user: User, clock: FakeClock) -> str:
    assert user.totp_secret_encrypted is not None
    secret = security.decrypt_totp_secret(user.totp_secret_encrypted)
    return security.totp_code_at_step(secret, security.totp_step(clock.now()))


# --- wrong current password counts toward the lockout --------------------------------


def _wrong_password_request(path: str, user: User, clock: FakeClock) -> dict[str, Any]:
    if path.endswith("/password"):
        return {"current_password": WRONG, "new_password": "a brand new passphrase"}
    if path.endswith("/enroll"):
        return {"password": WRONG}
    return {"password": WRONG, "code": code_for(user, clock)}


@pytest.mark.integration
@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/auth/password",
        "/api/v1/auth/mfa/enroll",
        "/api/v1/auth/mfa/disable",
        "/api/v1/auth/mfa/recovery-codes",
    ],
)
async def test_wrong_current_password_locks_and_revokes(
    path: str,
    api_client: AsyncClient,
    make_user: MakeUser,
    auth_headers: AuthHeaders,
    clock: FakeClock,
    db_session: AsyncSession,
) -> None:
    user = await make_user("alice", mfa=not path.endswith("/enroll"))
    headers = await auth_headers(user)
    other = await auth_headers(user)
    body = _wrong_password_request(path, user, clock)

    r = await api_client.post(path, headers=headers, json=body)
    assert r.status_code == 403
    await db_session.refresh(user)
    assert user.failed_logins == 1

    for _ in range(4):
        r = await api_client.post(path, headers=headers, json=body)
        assert r.status_code == 403
    await db_session.refresh(user)
    assert user.locked_until is not None

    # Every session of the user is gone, and the password no longer logs in.
    assert (await api_client.get("/api/v1/auth/me", headers=headers)).status_code == 401
    assert (await api_client.get("/api/v1/auth/me", headers=other)).status_code == 401
    r = await api_client.post(
        "/api/v1/auth/login", json={"username": "alice", "password": DEFAULT_PASSWORD}
    )
    assert r.status_code == 401
    locked = await audit_events(db_session, "login.locked")
    assert len(locked) == 1
    failed = await audit_events(db_session, "login.failed")
    reasons = [e.details["reason"] for e in failed]
    assert reasons.count("invalid_current_password") == 5
    assert set(reasons) == {"invalid_current_password", "locked"}


@pytest.mark.integration
async def test_wrong_code_alone_counts_toward_the_lockout(
    api_client: AsyncClient,
    make_user: MakeUser,
    auth_headers: AuthHeaders,
    clock: FakeClock,
    db_session: AsyncSession,
) -> None:
    user = await make_user("alice", mfa=True)
    headers = await auth_headers(user)
    wrong = "000000" if code_for(user, clock) != "000000" else "111111"
    r = await api_client.post(
        "/api/v1/auth/mfa/disable",
        headers=headers,
        json={"password": DEFAULT_PASSWORD, "code": wrong},
    )
    assert r.status_code == 403
    await db_session.refresh(user)
    assert user.failed_logins == 1


# --- enrolment needs the password -----------------------------------------------------


@pytest.mark.integration
async def test_enroll_requires_current_password(
    api_client: AsyncClient,
    make_user: MakeUser,
    auth_headers: AuthHeaders,
    db_session: AsyncSession,
) -> None:
    user = await make_user("alice")
    headers = await auth_headers(user)
    assert (await api_client.post("/api/v1/auth/mfa/enroll", headers=headers)).status_code == 422
    r = await api_client.post("/api/v1/auth/mfa/enroll", headers=headers, json={"password": WRONG})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "invalid_password"
    await db_session.refresh(user)
    assert user.totp_secret_encrypted is None
    r = await api_client.post(
        "/api/v1/auth/mfa/enroll", headers=headers, json={"password": DEFAULT_PASSWORD}
    )
    assert r.status_code == 200


# --- validation errors never echo the input ------------------------------------------


@pytest.mark.integration
async def test_validation_error_does_not_echo_input(api_client: AsyncClient) -> None:
    secret = "S3cret-" + "x" * (security.PASSWORD_MAX_LENGTH + 10)
    r = await api_client.post(
        "/api/v1/auth/login",
        json={"username": "alice", "password": secret, "transport": "carrier-pigeon"},
    )
    assert r.status_code == 422
    assert "S3cret" not in r.text and "carrier-pigeon" not in r.text
    errors = r.json()["detail"]
    assert {tuple(e["loc"]) for e in errors} == {("body", "password"), ("body", "transport")}
    for e in errors:
        assert set(e) == {"type", "loc", "msg"}


async def test_validation_error_on_malformed_json(client: AsyncClient) -> None:
    r = await client.post(
        "/api/v1/auth/login",
        content=b'{"password": "S3cret-leak',
        headers={"Content-Type": "application/json"},
    )
    assert r.status_code == 422
    assert "S3cret" not in r.text


# --- Argon2 runs in worker threads ----------------------------------------------------


async def test_argon2_runs_off_the_event_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    loop_thread = threading.get_ident()
    seen: list[int] = []
    original = security.verify_password

    def spy(password_hash: str | None, password: str) -> bool:
        seen.append(threading.get_ident())
        return original(password_hash, password)

    monkeypatch.setattr(security, "verify_password", spy)
    h = await security.hash_password_async("a strong passphrase")
    assert await security.verify_password_async(h, "a strong passphrase")
    await security.burn_password_check_async("whatever")
    assert seen and all(t != loop_thread for t in seen)
    assert security._limiter().total_tokens == get_settings().argon2_max_threads


# --- audit log is immutable in the database ------------------------------------------


@pytest.mark.integration
async def test_audit_events_cannot_be_updated_or_deleted(db_session: AsyncSession) -> None:
    audit.record(db_session, None, AuditAction.USER_CREATED, AuditTarget.USER, None, {"n": 1})
    await db_session.commit()

    with pytest.raises(DBAPIError, match="append-only"):
        await db_session.execute(text("UPDATE audit_events SET action = 'tampered'"))
    await db_session.rollback()
    with pytest.raises(DBAPIError, match="append-only"):
        await db_session.execute(text("DELETE FROM audit_events"))
    await db_session.rollback()

    count = (await db_session.execute(text("SELECT count(*) FROM audit_events"))).scalar_one()
    assert count == 1


@pytest.mark.integration
async def test_user_with_audit_events_cannot_be_deleted(
    make_user: MakeUser, db_session: AsyncSession
) -> None:
    user = await make_user("alice")
    uid = user.id
    audit.record(db_session, user, AuditAction.USER_UPDATED, AuditTarget.USER, uid)
    await db_session.commit()
    with pytest.raises(IntegrityError):
        await db_session.execute(text("DELETE FROM users WHERE id = :id"), {"id": uid})
    await db_session.rollback()
    event = (await db_session.execute(text("SELECT actor_id FROM audit_events"))).scalar_one()
    assert event == uid
    assert AuditEvent.__table__.c.actor_id.foreign_keys


# --- role deletion race ----------------------------------------------------------------


@pytest.mark.integration
async def test_role_delete_race_returns_role_in_use(
    make_user: MakeUser,
    client_for: Any,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from magi.casper.routes import roles as roles_routes

    admin = await make_user("root", role="admin")
    holder = await make_user("holder", permissions=["audit.read"])
    c = await client_for(admin)

    async def no_users(_db: Any, _role_id: Any) -> int:
        return 0  # the count saw no user; one was assigned right after

    monkeypatch.setattr(roles_routes, "_user_count", no_users)
    r = await c.delete(f"/api/v1/roles/{holder.role_id}")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "role_in_use"
    assert await audit_events(db_session, "role.deleted") == []
