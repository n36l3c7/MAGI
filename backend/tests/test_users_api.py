"""User administration endpoints."""

from datetime import timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.clock import FakeClock
from tests.conftest import DEFAULT_PASSWORD, ClientFor, MakeUser
from tests.helpers import assert_no_secrets, audit_events, role_id

pytestmark = pytest.mark.integration

TEMP_PASSWORD = "temporary passphrase 1"  # noqa: S105
NEW_TEMP = "another temporary phrase"  # noqa: S105
READER = [
    "sessions.use",
    "sessions.collaborate",
    "documents.read_shared",
    "documents.write_own",
    "api_keys.use",
    "comments.write",
]


async def new_user_body(db: AsyncSession, **extra: object) -> dict[str, object]:
    return {
        "username": "alice",
        "display_name": "Alice",
        "role_id": await role_id(db, "reader"),
        "password": TEMP_PASSWORD,
        **extra,
    }


async def test_requires_authentication(api_client: AsyncClient) -> None:
    for method, url in [
        ("GET", "/api/v1/users"),
        ("POST", "/api/v1/users"),
        ("GET", "/api/v1/users/00000000-0000-0000-0000-000000000000"),
        ("PATCH", "/api/v1/users/00000000-0000-0000-0000-000000000000"),
        ("POST", "/api/v1/users/00000000-0000-0000-0000-000000000000/reset-password"),
        ("POST", "/api/v1/users/00000000-0000-0000-0000-000000000000/reset-mfa"),
    ]:
        r = await api_client.request(method, url)
        assert r.status_code == 401, (method, url)


async def test_reader_and_editor_cannot_manage_users(
    make_user: MakeUser, client_for: ClientFor
) -> None:
    for role in ("reader", "editor"):
        c = await client_for(await make_user(role=role))
        r = await c.get("/api/v1/users")
        assert r.status_code == 403
        assert r.json()["detail"]["code"] == "permission_denied"
        assert (await c.post("/api/v1/users", json={})).status_code == 403


async def test_custom_role_with_only_users_manage_is_enough(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    c = await client_for(await make_user(permissions=["users.manage"]))
    assert (await c.get("/api/v1/users")).status_code == 200
    # Creating a reader needs the reader's permissions too (no escalation).
    r = await c.post("/api/v1/users", json=await new_user_body(db_session))
    assert r.status_code == 403
    c = await client_for(await make_user(permissions=["users.manage", *READER]))
    r = await c.post("/api/v1/users", json=await new_user_body(db_session))
    assert r.status_code == 201


async def test_admin_role_name_without_permission_grants_nothing(
    make_user: MakeUser, client_for: ClientFor
) -> None:
    c = await client_for(await make_user(permissions=["sessions.use"]))
    assert (await c.get("/api/v1/users")).status_code == 403


async def test_create_user_happy_path_and_login(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, api_client: AsyncClient
) -> None:
    admin = await make_user(role="admin")
    c = await client_for(admin)
    r = await c.post("/api/v1/users", json=await new_user_body(db_session, email="a@example.org"))
    assert r.status_code == 201
    body = r.json()
    assert body["username"] == "alice"
    assert body["must_change_password"] is True
    assert body["mfa_enabled"] is False
    assert body["is_active"] is True
    assert_no_secrets(body, TEMP_PASSWORD)

    login = await api_client.post(
        "/api/v1/auth/login", json={"username": "ALICE", "password": TEMP_PASSWORD}
    )
    assert login.status_code == 200
    assert login.json()["state"] == "restricted"

    events = await audit_events(db_session, "user.created")
    assert len(events) == 1
    assert events[0].actor_id == admin.id
    assert events[0].target_id == body["id"]
    assert events[0].details == {"username": "alice", "role": "reader"}
    assert_no_secrets(events[0].details, TEMP_PASSWORD)


async def test_create_user_validation(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    c = await client_for(await make_user(role="admin"))
    base = await new_user_body(db_session)
    assert (await c.post("/api/v1/users", json={**base, "password": "short"})).status_code == 400
    assert (await c.post("/api/v1/users", json={**base, "password": "short"})).json()["detail"][
        "code"
    ] == "password_policy"
    for bad in (
        {"username": ""},
        {"username": "has space"},
        {"email": "not-an-email"},
        {"display_name": ""},
        {"role_id": "not-a-uuid"},
        {"unexpected": 1},
    ):
        r = await c.post("/api/v1/users", json={**base, **bad})
        assert r.status_code == 422, bad
    r = await c.post(
        "/api/v1/users", json={**base, "role_id": "00000000-0000-0000-0000-000000000000"}
    )
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "unknown_role"


async def test_duplicate_username_is_case_insensitive(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    await make_user("Bob")
    c = await client_for(await make_user(role="admin"))
    r = await c.post("/api/v1/users", json=await new_user_body(db_session, username="bob"))
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "username_taken"


async def test_list_users_paginated_and_filtered(
    make_user: MakeUser, client_for: ClientFor
) -> None:
    admin = await make_user("zed-admin", role="admin")
    for name in ("u1", "u2", "u3"):
        await make_user(name)
    await make_user("gone", is_active=False)
    c = await client_for(admin)
    r = await c.get("/api/v1/users", params={"limit": 2})
    body = r.json()
    assert set(body) == {"items", "total", "limit", "offset"}
    assert body["total"] == 5
    assert len(body["items"]) == 2
    assert body["limit"] == 2
    assert_no_secrets(body)
    r2 = await c.get("/api/v1/users", params={"limit": 2, "offset": 4})
    assert len(r2.json()["items"]) == 1
    assert (await c.get("/api/v1/users", params={"is_active": "false"})).json()["total"] == 1
    assert (await c.get("/api/v1/users", params={"q": "U2"})).json()["total"] == 1
    assert (await c.get("/api/v1/users", params={"limit": 0})).status_code == 422
    assert (await c.get("/api/v1/users", params={"limit": 1000})).status_code == 422


async def test_get_user_and_not_found(make_user: MakeUser, client_for: ClientFor) -> None:
    target = await make_user("target")
    c = await client_for(await make_user(role="admin"))
    r = await c.get(f"/api/v1/users/{target.id}")
    assert r.status_code == 200
    assert r.json()["username"] == "target"
    missing = await c.get("/api/v1/users/00000000-0000-0000-0000-000000000000")
    assert missing.status_code == 404
    assert (await c.get("/api/v1/users/not-a-uuid")).status_code == 422


async def test_patch_profile_fields_audited_without_values(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    target = await make_user("target")
    admin = await make_user(role="admin")
    c = await client_for(admin)
    r = await c.patch(
        f"/api/v1/users/{target.id}", json={"display_name": "New Name", "email": "n@example.org"}
    )
    assert r.status_code == 200
    assert r.json()["display_name"] == "New Name"
    assert r.json()["email"] == "n@example.org"
    r = await c.patch(f"/api/v1/users/{target.id}", json={"email": None})
    assert r.json()["email"] is None
    events = await audit_events(db_session, "user.updated")
    # Same fake-clock instant, so compare without relying on order.
    assert sorted(e.details["changed"] for e in events) == [["display_name", "email"], ["email"]]
    assert "n@example.org" not in str([e.details for e in events])
    # No change, no event.
    await c.patch(f"/api/v1/users/{target.id}", json={"display_name": "New Name"})
    assert len(await audit_events(db_session, "user.updated")) == 2


async def test_patch_validation(make_user: MakeUser, client_for: ClientFor) -> None:
    target = await make_user("target")
    c = await client_for(await make_user(role="admin"))
    url = f"/api/v1/users/{target.id}"
    for bad in (
        {"display_name": None},
        {"is_active": None},
        {"role_id": None},
        {"role_id": "bad"},
        {"username": "other"},
        {"password": "x" * 20},
    ):
        assert (await c.patch(url, json=bad)).status_code == 422, bad
    r = await c.patch(url, json={"role_id": "00000000-0000-0000-0000-000000000000"})
    assert r.status_code == 422
    assert (
        await c.patch("/api/v1/users/00000000-0000-0000-0000-000000000000", json={})
    ).status_code == 404


async def test_role_change_revokes_sessions_and_is_audited(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    target = await make_user("target")
    old = await client_for(target)
    assert (await old.get("/api/v1/auth/me")).status_code == 200
    admin = await make_user(role="admin")
    c = await client_for(admin)
    r = await c.patch(
        f"/api/v1/users/{target.id}", json={"role_id": await role_id(db_session, "editor")}
    )
    assert r.status_code == 200
    assert (await old.get("/api/v1/auth/me")).status_code == 401
    events = await audit_events(db_session, "role.assigned")
    assert len(events) == 1
    assert events[0].details == {"from": "reader", "to": "editor"}
    assert events[0].actor_id == admin.id
    assert events[0].target_id == str(target.id)


async def test_deactivation_revokes_sessions_blocks_login_and_is_audited(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, api_client: AsyncClient
) -> None:
    target = await make_user("target")
    old = await client_for(target)
    c = await client_for(await make_user(role="admin"))
    r = await c.patch(f"/api/v1/users/{target.id}", json={"is_active": False})
    assert r.status_code == 200
    assert r.json()["is_active"] is False
    assert (await old.get("/api/v1/auth/me")).status_code == 401
    login = await api_client.post(
        "/api/v1/auth/login", json={"username": "target", "password": DEFAULT_PASSWORD}
    )
    assert login.status_code == 401
    assert len(await audit_events(db_session, "user.deactivated")) == 1
    # Reactivation is recorded as an update.
    r = await c.patch(f"/api/v1/users/{target.id}", json={"is_active": True})
    assert r.json()["is_active"] is True
    updated = await audit_events(db_session, "user.updated")
    assert updated[-1].details == {"changed": ["is_active"]}


async def test_cannot_deactivate_last_user_manager(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    # Through /users the last manager can only be removed by acting on oneself,
    # which is refused outright (the guard itself is covered by the concurrency test).
    admin = await make_user(role="admin")
    c = await client_for(admin)
    r = await c.patch(f"/api/v1/users/{admin.id}", json={"is_active": False})
    assert r.status_code == 403
    assert r.json()["detail"]["code"] == "insufficient_privilege"
    r = await c.patch(
        f"/api/v1/users/{admin.id}", json={"role_id": await role_id(db_session, "reader")}
    )
    assert r.status_code == 403
    # Still active, still admin, nothing audited.
    assert (await c.get(f"/api/v1/users/{admin.id}")).json()["is_active"] is True
    assert await audit_events(db_session, "role.assigned") == []
    assert await audit_events(db_session, "user.deactivated") == []


async def test_last_manager_guard_ignores_inactive_and_non_manager_users(
    make_user: MakeUser, client_for: ClientFor
) -> None:
    admin = await make_user(role="admin")
    await make_user("inactive-admin", role="admin", is_active=False)
    await make_user("editor", role="editor")
    c = await client_for(admin)
    r = await c.patch(f"/api/v1/users/{admin.id}", json={"is_active": False})
    assert r.status_code == 403


async def test_admin_cannot_demote_self_even_when_another_manager_exists(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    first = await make_user("first", role="admin")
    await make_user("second", permissions=["users.manage"])
    c = await client_for(first)
    r = await c.patch(
        f"/api/v1/users/{first.id}", json={"role_id": await role_id(db_session, "reader")}
    )
    assert r.status_code == 403
    assert r.json()["detail"]["code"] == "insufficient_privilege"
    # Unchanged role id and other fields are still allowed on oneself.
    r = await c.patch(f"/api/v1/users/{first.id}", json={"display_name": "First"})
    assert r.status_code == 200
    assert (await c.get("/api/v1/auth/me")).status_code == 200


async def test_reset_password_revokes_sessions_and_forces_change(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, api_client: AsyncClient
) -> None:
    target = await make_user("target")
    old = await client_for(target)
    admin = await make_user(role="admin")
    c = await client_for(admin)
    r = await c.post(f"/api/v1/users/{target.id}/reset-password", json={"password": NEW_TEMP})
    assert r.status_code == 200
    assert r.json()["must_change_password"] is True
    assert_no_secrets(r.json(), NEW_TEMP)
    assert (await old.get("/api/v1/auth/me")).status_code == 401
    ok = await api_client.post(
        "/api/v1/auth/login", json={"username": "target", "password": NEW_TEMP}
    )
    assert ok.status_code == 200
    assert ok.json()["state"] == "restricted"
    events = await audit_events(db_session, "password.reset")
    assert len(events) == 1
    assert events[0].actor_id == admin.id
    assert events[0].details == {}
    assert_no_secrets(events[0].details, NEW_TEMP)


async def test_reset_password_validation(make_user: MakeUser, client_for: ClientFor) -> None:
    target = await make_user("target")
    c = await client_for(await make_user(role="admin"))
    url = f"/api/v1/users/{target.id}/reset-password"
    assert (await c.post(url, json={"password": "short"})).status_code == 400
    assert (await c.post(url, json={})).status_code == 422
    missing = "/api/v1/users/00000000-0000-0000-0000-000000000000/reset-password"
    assert (await c.post(missing, json={"password": NEW_TEMP})).status_code == 404


async def test_reset_password_clears_lockout(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, clock: FakeClock
) -> None:
    target = await make_user("target")
    target.failed_logins = 5
    target.locked_until = clock.now() + timedelta(minutes=10)
    await db_session.commit()
    c = await client_for(await make_user(role="admin"))
    r = await c.post(f"/api/v1/users/{target.id}/reset-password", json={"password": NEW_TEMP})
    assert r.status_code == 200
    await db_session.refresh(target)
    assert target.failed_logins == 0
    assert target.locked_until is None


async def test_reset_mfa(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    target = await make_user("target", mfa=True)
    old = await client_for(target)
    admin = await make_user(role="admin")
    c = await client_for(admin)
    r = await c.post(f"/api/v1/users/{target.id}/reset-mfa")
    assert r.status_code == 200
    assert r.json()["mfa_enabled"] is False
    assert (await old.get("/api/v1/auth/me")).status_code == 401
    await db_session.refresh(target)
    assert target.totp_secret_encrypted is None
    events = await audit_events(db_session, "mfa.reset")
    assert len(events) == 1
    assert events[0].actor_id == admin.id
    assert events[0].target_id == str(target.id)
    missing = "/api/v1/users/00000000-0000-0000-0000-000000000000/reset-mfa"
    assert (await c.post(missing)).status_code == 404


async def test_responses_never_expose_secrets(make_user: MakeUser, client_for: ClientFor) -> None:
    target = await make_user("target", mfa=True)
    c = await client_for(await make_user(role="admin"))
    one = (await c.get(f"/api/v1/users/{target.id}")).json()
    assert one["mfa_enabled"] is True
    assert_no_secrets(one)
    assert_no_secrets((await c.get("/api/v1/users")).json())


async def test_event_time_comes_from_the_clock(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, clock: FakeClock
) -> None:
    c = await client_for(await make_user(role="admin"))
    await c.post("/api/v1/users", json=await new_user_body(db_session))
    event = (await audit_events(db_session, "user.created"))[0]
    assert event.at == clock.now()


async def test_a_nul_in_a_display_name_is_refused(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    c = await client_for(await make_user(role="admin"))
    body = await new_user_body(db_session, display_name="a\x00b")
    assert (await c.post("/api/v1/users", json=body)).status_code == 422
    created = await c.post("/api/v1/users", json=await new_user_body(db_session))
    assert created.status_code == 201, created.text
    r = await c.patch(f"/api/v1/users/{created.json()['id']}", json={"display_name": "a\x00b"})
    assert r.status_code == 422, r.text
