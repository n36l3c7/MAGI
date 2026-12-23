"""Audit log endpoint and its read-only guarantee."""

from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.audit import AuditAction, AuditTarget, record
from magi.casper.clock import FakeClock
from magi.casper.models import User
from magi.main import create_app
from tests.conftest import ClientFor, MakeUser
from tests.helpers import assert_no_secrets

pytestmark = pytest.mark.integration


async def test_requires_authentication(api_client: AsyncClient) -> None:
    assert (await api_client.get("/api/v1/audit")).status_code == 401


async def test_requires_audit_read(make_user: MakeUser, client_for: ClientFor) -> None:
    for role in ("reader", "editor"):
        c = await client_for(await make_user(role=role))
        r = await c.get("/api/v1/audit")
        assert r.status_code == 403
        assert r.json()["detail"]["code"] == "permission_denied"
    c = await client_for(await make_user(permissions=["users.manage", "roles.manage"]))
    assert (await c.get("/api/v1/audit")).status_code == 403
    ok = await client_for(await make_user(permissions=["audit.read"]))
    assert (await ok.get("/api/v1/audit")).status_code == 200


async def seed(db: AsyncSession, clock: FakeClock, actor: User) -> None:
    events = [
        (AuditAction.USER_CREATED, AuditTarget.USER),
        (AuditAction.ROLE_CREATED, AuditTarget.ROLE),
        (AuditAction.USER_UPDATED, AuditTarget.USER),
    ]
    for i, (action, target) in enumerate(events):
        at = clock.now() + timedelta(minutes=i)
        record(db, actor, action, target, f"t{i}", {"n": i}, at=at)
    record(
        db,
        None,
        AuditAction.LOGIN_FAILED,
        AuditTarget.USER,
        None,
        actor_username="ghost",
        at=clock.now() + timedelta(minutes=10),
    )
    await db.commit()


async def test_newest_first_paginated_and_filtered(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, clock: FakeClock
) -> None:
    admin = await make_user("auditor", role="admin")
    await seed(db_session, clock, admin)
    c = await client_for(admin)
    body = (await c.get("/api/v1/audit")).json()
    assert set(body) == {"items", "total", "limit", "offset"}
    assert body["total"] == 4
    assert [e["action"] for e in body["items"]] == [
        "login.failed",
        "user.updated",
        "role.created",
        "user.created",
    ]
    page = (await c.get("/api/v1/audit", params={"limit": 2, "offset": 2})).json()
    assert [e["action"] for e in page["items"]] == ["role.created", "user.created"]
    assert page["total"] == 4

    async def count(**params: str) -> int:
        return int((await c.get("/api/v1/audit", params=params)).json()["total"])

    assert await count(action="user.created") == 1
    assert await count(target_type="user") == 3
    assert await count(target_id="t1") == 1
    assert await count(actor_id=str(admin.id)) == 3
    assert await count(actor="AUDITOR") == 3
    assert await count(actor="ghost") == 1
    start = (clock.now() + timedelta(minutes=1)).isoformat()
    end = (clock.now() + timedelta(minutes=2)).isoformat()
    assert await count(**{"from": start}) == 3
    assert await count(to=end) == 3
    assert await count(**{"from": start, "to": end}) == 2
    assert (await c.get("/api/v1/audit", params={"actor_id": "nope"})).status_code == 422
    for bound in ("from", "to"):
        for wrong in ("yesterday-ish", "2026-02-30", "1700000000"):
            r = await c.get("/api/v1/audit", params={bound: wrong})
            assert (r.status_code, r.json()["detail"]["code"]) == (422, "invalid_date"), wrong
    # A date is the whole day, at both ends.
    first, last = (datetime.fromisoformat(v).astimezone(UTC).date() for v in (start, end))
    assert await count(**{"from": str(first), "to": str(last)}) >= 2
    assert await count(to=str(first - timedelta(days=2))) == 0
    assert await count(**{"from": str(last + timedelta(days=2))}) == 0
    assert (await c.get("/api/v1/audit", params={"limit": 500})).status_code == 422


async def test_endpoint_output_has_no_secrets(make_user: MakeUser, client_for: ClientFor) -> None:
    c = await client_for(await make_user(role="admin"))
    roles = (await c.get("/api/v1/roles")).json()["items"]
    await c.post(
        "/api/v1/users",
        json={
            "username": "newbie",
            "display_name": "N",
            "role_id": roles[0]["id"],
            "password": "a very secret temp phrase",
        },
    )
    response = await c.get("/api/v1/audit")
    assert "a very secret temp phrase" not in response.text
    assert_no_secrets(response.json())


def test_audit_log_has_only_read_routes() -> None:
    paths = create_app().openapi()["paths"]
    audit_paths = {p: ops for p, ops in paths.items() if p.startswith("/api/v1/audit")}
    assert audit_paths
    for ops in audit_paths.values():
        assert set(ops) == {"get"}


async def test_audit_write_methods_not_allowed(make_user: MakeUser, client_for: ClientFor) -> None:
    c = await client_for(await make_user(role="admin"))
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        assert (await c.request(method, "/api/v1/audit")).status_code == 405


async def test_filter_catalogue_lists_every_action_and_target(
    make_user: MakeUser, client_for: ClientFor
) -> None:
    anonymous = AsyncClient(
        transport=__import__("httpx").ASGITransport(app=create_app()), base_url="http://t"
    )
    async with anonymous:
        assert (await anonymous.get("/api/v1/audit/actions")).status_code == 401
    denied = await client_for(await make_user(permissions=["users.manage"]))
    assert (await denied.get("/api/v1/audit/actions")).status_code == 403
    c = await client_for(await make_user(permissions=["audit.read"]))
    body = (await c.get("/api/v1/audit/actions")).json()
    assert body["actions"] == sorted(a.value for a in AuditAction)
    assert body["target_types"] == sorted(t.value for t in AuditTarget)
    assert "provider.tested" in body["actions"] and "provider" in body["target_types"]
