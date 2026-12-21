"""Roles, permission catalogue and security settings endpoints."""

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import permissions
from tests.conftest import ClientFor, MakeUser
from tests.helpers import audit_events, role_id

pytestmark = pytest.mark.integration

ZERO = "00000000-0000-0000-0000-000000000000"


async def test_requires_authentication(api_client: AsyncClient) -> None:
    for method, url in [
        ("GET", "/api/v1/permissions"),
        ("GET", "/api/v1/roles"),
        ("POST", "/api/v1/roles"),
        ("GET", f"/api/v1/roles/{ZERO}"),
        ("PATCH", f"/api/v1/roles/{ZERO}"),
        ("DELETE", f"/api/v1/roles/{ZERO}"),
        ("GET", "/api/v1/settings/security"),
        ("PUT", "/api/v1/settings/security"),
    ]:
        assert (await api_client.request(method, url)).status_code == 401, (method, url)


async def test_reader_and_editor_denied(make_user: MakeUser, client_for: ClientFor) -> None:
    for role in ("reader", "editor"):
        c = await client_for(await make_user(role=role))
        for method, url in [
            ("GET", "/api/v1/permissions"),
            ("GET", "/api/v1/roles"),
            ("POST", "/api/v1/roles"),
            ("DELETE", f"/api/v1/roles/{ZERO}"),
            ("GET", "/api/v1/settings/security"),
            ("PUT", "/api/v1/settings/security"),
        ]:
            r = await c.request(method, url)
            assert r.status_code == 403, (role, method, url)
            assert r.json()["detail"]["code"] == "permission_denied"


async def test_users_manage_does_not_grant_roles_manage(
    make_user: MakeUser, client_for: ClientFor
) -> None:
    c = await client_for(await make_user(permissions=["users.manage"]))
    # Listing (names only) is allowed so that roles can be assigned; managing is not.
    assert (await c.get("/api/v1/roles")).status_code == 200
    assert (await c.post("/api/v1/roles", json={"name": "x", "permissions": []})).status_code == 403
    assert (await c.get("/api/v1/settings/security")).status_code == 403


async def test_permission_catalogue(make_user: MakeUser, client_for: ClientFor) -> None:
    c = await client_for(await make_user(permissions=["roles.manage"]))
    body = (await c.get("/api/v1/permissions")).json()
    assert {i["name"] for i in body["items"]} == set(permissions.ALL_PERMISSIONS)
    assert all(i["description"] for i in body["items"])
    assert body["total"] == len(permissions.ALL_PERMISSIONS)


async def test_list_roles_includes_system_roles_and_user_counts(
    make_user: MakeUser, client_for: ClientFor
) -> None:
    admin = await make_user(role="admin")
    await make_user(role="reader")
    await make_user(role="reader")
    c = await client_for(admin)
    body = (await c.get("/api/v1/roles")).json()
    assert set(body) == {"items", "total", "limit", "offset"}
    by_name = {r["name"]: r for r in body["items"]}
    assert {"reader", "editor", "admin"} <= set(by_name)
    assert by_name["reader"]["user_count"] == 2
    assert by_name["admin"]["is_system"] is True
    assert set(by_name["admin"]["permissions"]) == set(permissions.ALL_PERMISSIONS)
    page = (await c.get("/api/v1/roles", params={"limit": 1})).json()
    assert len(page["items"]) == 1
    assert page["total"] == body["total"]


async def test_create_role_and_audit(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    admin = await make_user(role="admin")
    c = await client_for(admin)
    r = await c.post(
        "/api/v1/roles",
        json={
            "name": "analyst",
            "description": "Reads and shares",
            "mfa_required": True,
            "permissions": ["sessions.use", "documents.read_shared", "sessions.use"],
        },
    )
    assert r.status_code == 201
    body = r.json()
    assert body["is_system"] is False
    assert body["mfa_required"] is True
    assert body["permissions"] == ["documents.read_shared", "sessions.use"]
    assert body["user_count"] == 0
    got = await c.get(f"/api/v1/roles/{body['id']}")
    assert got.json() == body
    events = await audit_events(db_session, "role.created")
    assert len(events) == 1
    assert events[0].actor_id == admin.id
    assert events[0].details["name"] == "analyst"
    assert events[0].details["permissions"] == ["documents.read_shared", "sessions.use"]


async def test_create_role_validation(make_user: MakeUser, client_for: ClientFor) -> None:
    c = await client_for(await make_user(role="admin"))
    r = await c.post("/api/v1/roles", json={"name": "x", "permissions": ["nope.nothing"]})
    assert r.status_code == 422
    assert "nope.nothing" in r.text
    assert (await c.post("/api/v1/roles", json={"name": ""})).status_code == 422
    assert (await c.post("/api/v1/roles", json={})).status_code == 422
    assert (await c.post("/api/v1/roles", json={"name": "x", "is_system": True})).status_code == 422
    assert (await c.post("/api/v1/roles", json={"name": "reader"})).status_code == 409
    assert (await c.post("/api/v1/roles", json={"name": "ok"})).status_code == 201
    dup = await c.post("/api/v1/roles", json={"name": "ok"})
    assert dup.status_code == 409
    assert dup.json()["detail"]["code"] == "role_name_taken"


async def test_custom_role_with_only_roles_manage_can_manage_roles(
    make_user: MakeUser, client_for: ClientFor
) -> None:
    c = await client_for(await make_user(permissions=["roles.manage"]))
    assert (await c.post("/api/v1/roles", json={"name": "made"})).status_code == 201


async def test_update_custom_role_audited_with_diff(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    c = await client_for(await make_user(role="admin"))
    created = (
        await c.post("/api/v1/roles", json={"name": "analyst", "permissions": ["sessions.use"]})
    ).json()
    r = await c.patch(
        f"/api/v1/roles/{created['id']}",
        json={
            "name": "senior",
            "description": "d",
            "mfa_required": True,
            "permissions": ["sessions.use", "audit.read"],
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert (body["name"], body["description"], body["mfa_required"]) == ("senior", "d", True)
    assert body["permissions"] == ["audit.read", "sessions.use"]
    event = (await audit_events(db_session, "role.updated"))[0]
    assert event.details["old_name"] == "analyst"
    assert event.details["new_name"] == "senior"
    assert event.details["permissions_added"] == ["audit.read"]
    assert event.details["permissions_removed"] == []
    assert set(event.details["changed"]) == {"name", "description", "mfa_required", "permissions"}
    # No-op does not audit.
    await c.patch(f"/api/v1/roles/{created['id']}", json={"description": "d"})
    assert len(await audit_events(db_session, "role.updated")) == 1


async def test_update_role_validation(make_user: MakeUser, client_for: ClientFor) -> None:
    c = await client_for(await make_user(role="admin"))
    created = (await c.post("/api/v1/roles", json={"name": "analyst"})).json()
    url = f"/api/v1/roles/{created['id']}"
    assert (await c.patch(url, json={"permissions": ["bogus"]})).status_code == 422
    assert (await c.patch(url, json={"name": None})).status_code == 422
    assert (await c.patch(url, json={"permissions": None})).status_code == 422
    assert (await c.patch(url, json={"name": "reader"})).status_code == 409
    assert (await c.patch(f"/api/v1/roles/{ZERO}", json={})).status_code == 404


async def test_system_roles_cannot_be_renamed_or_deleted(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    c = await client_for(await make_user(role="admin"))
    for name in ("reader", "editor", "admin"):
        rid = await role_id(db_session, name)
        r = await c.patch(f"/api/v1/roles/{rid}", json={"name": "renamed"})
        assert r.status_code == 409
        assert r.json()["detail"]["code"] == "system_role_protected"
        r = await c.delete(f"/api/v1/roles/{rid}")
        assert r.status_code == 409
        assert r.json()["detail"]["code"] == "system_role_protected"


async def test_system_role_permissions_can_be_edited_and_mfa_flag_set(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    c = await client_for(await make_user(role="admin"))
    rid = await role_id(db_session, "reader")
    r = await c.patch(
        f"/api/v1/roles/{rid}", json={"permissions": ["sessions.use"], "mfa_required": True}
    )
    assert r.status_code == 200
    assert r.json()["permissions"] == ["sessions.use"]
    assert r.json()["mfa_required"] is True


async def test_admin_role_keeps_locked_permissions(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    c = await client_for(await make_user(role="admin"))
    rid = await role_id(db_session, "admin")
    r = await c.patch(f"/api/v1/roles/{rid}", json={"permissions": ["sessions.use"]})
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "admin_permissions_locked"
    r = await c.patch(
        f"/api/v1/roles/{rid}",
        json={"permissions": sorted(permissions.ALL_PERMISSIONS - {"audit.read"})},
    )
    assert r.status_code == 200
    assert "audit.read" not in r.json()["permissions"]
    for locked in permissions.ADMIN_LOCKED_PERMISSIONS:
        assert locked in r.json()["permissions"]


async def test_delete_unused_role_audited(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    admin = await make_user(role="admin")
    c = await client_for(admin)
    created = (await c.post("/api/v1/roles", json={"name": "temp"})).json()
    assert (await c.delete(f"/api/v1/roles/{created['id']}")).status_code == 204
    assert (await c.get(f"/api/v1/roles/{created['id']}")).status_code == 404
    events = await audit_events(db_session, "role.deleted")
    assert len(events) == 1
    assert events[0].actor_id == admin.id
    assert events[0].details == {"name": "temp"}
    assert (await c.delete(f"/api/v1/roles/{created['id']}")).status_code == 404


async def test_role_in_use_cannot_be_deleted(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    holder = await make_user(permissions=["sessions.use"])
    c = await client_for(await make_user(role="admin"))
    r = await c.delete(f"/api/v1/roles/{holder.role_id}")
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "role_in_use"
    assert await audit_events(db_session, "role.deleted") == []


async def test_cannot_remove_users_manage_from_last_custom_manager_role(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    manager = await make_user(permissions=["users.manage", "roles.manage"])
    c = await client_for(manager)
    r = await c.patch(f"/api/v1/roles/{manager.role_id}", json={"permissions": ["roles.manage"]})
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "last_user_manager"
    assert await audit_events(db_session, "role.updated") == []
    ok = await c.patch(
        f"/api/v1/roles/{manager.role_id}",
        json={"permissions": ["users.manage", "roles.manage"], "description": "managers"},
    )
    assert ok.status_code == 200


async def test_removing_users_manage_allowed_when_another_manager_remains(
    make_user: MakeUser, client_for: ClientFor
) -> None:
    await make_user("root", role="admin")
    manager = await make_user(permissions=["users.manage", "roles.manage"])
    c = await client_for(manager)
    r = await c.patch(f"/api/v1/roles/{manager.role_id}", json={"permissions": ["roles.manage"]})
    assert r.status_code == 200


async def test_security_settings_roundtrip_and_audit(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    admin = await make_user(role="admin", mfa=True)
    c = await client_for(admin)
    assert (await c.get("/api/v1/settings/security")).json() == {"mfa_required_for_all": False}
    r = await c.put("/api/v1/settings/security", json={"mfa_required_for_all": True})
    assert r.status_code == 200
    assert r.json() == {"mfa_required_for_all": True}
    assert (await c.get("/api/v1/settings/security")).json() == {"mfa_required_for_all": True}
    events = await audit_events(db_session, "settings.security_changed")
    assert len(events) == 1
    assert events[0].actor_id == admin.id
    assert events[0].details == {"mfa_required_for_all": {"from": False, "to": True}}
    await c.put("/api/v1/settings/security", json={"mfa_required_for_all": True})
    assert len(await audit_events(db_session, "settings.security_changed")) == 1
    await c.put("/api/v1/settings/security", json={"mfa_required_for_all": False})
    assert len(await audit_events(db_session, "settings.security_changed")) == 2


async def test_security_settings_validation_and_permission(
    make_user: MakeUser, client_for: ClientFor
) -> None:
    c = await client_for(await make_user(permissions=["settings.manage"]))
    assert (await c.put("/api/v1/settings/security", json={})).status_code == 422
    assert (
        await c.put("/api/v1/settings/security", json={"mfa_required_for_all": "maybe"})
    ).status_code == 422
    assert (
        await c.put("/api/v1/settings/security", json={"mfa_required_for_all": True, "x": 1})
    ).status_code == 422
    assert (
        await c.put("/api/v1/settings/security", json={"mfa_required_for_all": True})
    ).status_code == 200


async def test_enabling_global_mfa_restricts_users_without_mfa(
    make_user: MakeUser, client_for: ClientFor
) -> None:
    user_client = await client_for(await make_user("plain"))
    assert (await user_client.get("/api/v1/sessions")).status_code == 200
    admin = await client_for(await make_user(role="admin", mfa=True))
    await admin.put("/api/v1/settings/security", json={"mfa_required_for_all": True})
    r = await user_client.get("/api/v1/sessions")
    assert r.status_code == 403
    assert r.json()["detail"]["code"] == "mfa_enrollment_required"
