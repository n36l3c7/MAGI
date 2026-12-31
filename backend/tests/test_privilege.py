"""No privilege escalation, permission coverage of every route, last-manager race."""

import asyncio
import time
from typing import Any

import pytest
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from magi.casper.deps import current_user, required_permission
from magi.casper.models import LoginState, User
from magi.main import create_app
from tests.conftest import DEFAULT_PASSWORD, TEST_DATABASE_URL, ClientFor, MakeUser
from tests.helpers import audit_events, role_id

pytestmark = pytest.mark.integration

READER = [
    "sessions.use",
    "sessions.collaborate",
    "documents.read_shared",
    "documents.write_own",
    "api_keys.use",
    "comments.write",
]
TEMP_PASSWORD = "temporary passphrase 1"  # noqa: S105


def denied(r: Any) -> bool:
    return bool(r.status_code == 403 and r.json()["detail"]["code"] == "insufficient_privilege")


async def new_user_body(db: AsyncSession, role: str, username: str = "newbie") -> dict[str, Any]:
    return {
        "username": username,
        "display_name": "New",
        "role_id": await role_id(db, role),
        "password": TEMP_PASSWORD,
    }


# --- users ---------------------------------------------------------------------------


async def test_helpdesk_cannot_escalate_through_users(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    helpdesk = await make_user("helpdesk", permissions=["users.manage", *READER])
    admin = await make_user("root", role="admin")
    reader = await make_user("reader")
    c = await client_for(helpdesk)
    admin_role = await role_id(db_session, "admin")

    # Assign admin to self or to others.
    assert denied(await c.patch(f"/api/v1/users/{helpdesk.id}", json={"role_id": admin_role}))
    assert denied(await c.patch(f"/api/v1/users/{reader.id}", json={"role_id": admin_role}))
    # Create an admin.
    assert denied(await c.post("/api/v1/users", json=await new_user_body(db_session, "admin")))
    # Act on an admin in any way.
    for method, path, body in [
        ("PATCH", f"/api/v1/users/{admin.id}", {"is_active": False}),
        ("PATCH", f"/api/v1/users/{admin.id}", {"display_name": "Hacked"}),
        ("POST", f"/api/v1/users/{admin.id}/reset-password", {"password": TEMP_PASSWORD}),
        ("POST", f"/api/v1/users/{admin.id}/reset-mfa", None),
    ]:
        assert denied(await c.request(method, path, json=body)), (method, path, body)
    # Change own role, even to a lesser one.
    reader_role = await role_id(db_session, "reader")
    assert denied(await c.patch(f"/api/v1/users/{helpdesk.id}", json={"role_id": reader_role}))
    assert denied(await c.patch(f"/api/v1/users/{helpdesk.id}", json={"is_active": False}))

    await db_session.refresh(admin)
    await db_session.refresh(reader)
    assert admin.is_active and admin.display_name == "Test User"
    assert str(reader.role_id) == reader_role
    assert await audit_events(db_session, "role.assigned") == []
    assert await audit_events(db_session, "password.reset") == []


async def test_helpdesk_can_manage_users_within_its_permissions(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    helpdesk = await make_user("helpdesk", permissions=["users.manage", *READER])
    c = await client_for(helpdesk)
    r = await c.post("/api/v1/users", json=await new_user_body(db_session, "reader"))
    assert r.status_code == 201, r.text
    uid = r.json()["id"]
    assert (
        await c.patch(f"/api/v1/users/{uid}", json={"display_name": "Renamed"})
    ).status_code == 200
    r = await c.post(
        f"/api/v1/users/{uid}/reset-password", json={"password": "another temp phrase"}
    )
    assert r.status_code == 200
    assert (await c.post(f"/api/v1/users/{uid}/reset-mfa")).status_code == 200
    assert (await c.patch(f"/api/v1/users/{uid}", json={"is_active": False})).status_code == 200
    assert (await c.patch(f"/api/v1/users/{uid}", json={"is_active": True})).status_code == 200
    # Editing oneself without touching role or activation is fine.
    r = await c.patch(f"/api/v1/users/{helpdesk.id}", json={"display_name": "Desk"})
    assert r.status_code == 200


async def test_full_admin_can_do_everything(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    admin = await make_user("root", role="admin")
    other = await make_user("other", role="admin")
    reader = await make_user("reader")
    c = await client_for(admin)
    admin_role = await role_id(db_session, "admin")
    proof = {"current_password": DEFAULT_PASSWORD}
    assert (
        await c.patch(f"/api/v1/users/{reader.id}", json={"role_id": admin_role} | proof)
    ).status_code == 200
    assert (
        await c.post("/api/v1/users", json=await new_user_body(db_session, "admin") | proof)
    ).status_code == 201
    assert (await c.post(f"/api/v1/users/{other.id}/reset-mfa", json=proof)).status_code == 200
    assert (
        await c.patch(f"/api/v1/users/{other.id}", json={"is_active": False})
    ).status_code == 200
    r = await c.post("/api/v1/roles", json={"name": "auditors", "permissions": ["audit.read"]})
    assert r.status_code == 201
    rid = r.json()["id"]
    r = await c.patch(
        f"/api/v1/roles/{rid}", json=proof | {"permissions": ["audit.read", "users.manage"]}
    )
    assert r.status_code == 200
    assert (await c.delete(f"/api/v1/roles/{rid}")).status_code == 204


# --- roles ---------------------------------------------------------------------------


async def test_role_manager_cannot_grant_what_it_lacks(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    manager = await make_user("roles-only", permissions=["roles.manage"])
    c = await client_for(manager)

    # Create with more than it has.
    r = await c.post("/api/v1/roles", json={"name": "auditors", "permissions": ["audit.read"]})
    assert denied(r)
    # Add to its own role.
    r = await c.patch(
        f"/api/v1/roles/{manager.role_id}", json={"permissions": ["roles.manage", "audit.read"]}
    )
    assert denied(r)
    # Edit or delete a role holding more than it has, even harmlessly.
    reader_role = await role_id(db_session, "reader")
    assert denied(await c.patch(f"/api/v1/roles/{reader_role}", json={"description": "x"}))
    assert denied(await c.patch(f"/api/v1/roles/{reader_role}", json={"permissions": []}))
    admin = await make_user("root", role="admin")
    ac = await client_for(admin)
    big = await ac.post("/api/v1/roles", json={"name": "big", "permissions": ["audit.read"]})
    assert denied(await c.delete(f"/api/v1/roles/{big.json()['id']}"))

    # Within its own permissions everything works.
    r = await c.post("/api/v1/roles", json={"name": "small", "permissions": ["roles.manage"]})
    assert r.status_code == 201, r.text
    rid = r.json()["id"]
    assert (await c.patch(f"/api/v1/roles/{rid}", json={"permissions": []})).status_code == 200
    assert (await c.delete(f"/api/v1/roles/{rid}")).status_code == 204
    assert len(await audit_events(db_session, "role.created")) == 2


# --- every protected route checks a permission ---------------------------------------


def _calls(dependant: Dependant) -> list[Any]:
    found = [dependant.call]
    for sub in dependant.dependencies:
        found.extend(_calls(sub))
    return found


def _api_routes(router: Any) -> list[tuple[Any, APIRoute]]:
    """All APIRoutes reachable from ``router``, with the router that declares each."""
    found: list[tuple[Any, APIRoute]] = []
    for route in router.routes:
        if isinstance(route, APIRoute):
            found.append((router, route))
            continue
        sub = getattr(route, "original_router", None)
        if sub is not None:
            found.extend(_api_routes(sub))
    return found


# Routes that need a full login session and no permission: the caller's own API keys are
# listed and revoked even by an owner whose role lost ``api_keys.use``. The description of
# the API says the same to everybody, so it asks for a signed-in caller only.
OWN_ONLY = {
    ("GET", "list_own_keys"),
    ("DELETE", "revoke_own_key"),
    ("GET", "get_openapi_document"),
}


def test_every_management_route_requires_a_permission() -> None:
    from magi.casper.routes import api_router
    from magi.casper.routes import auth as auth_routes

    checked = 0
    own_only = set()
    for owner, route in _api_routes(api_router):
        if owner is auth_routes.router:
            continue
        perms = [p for p in map(required_permission, _calls(route.dependant)) if p]
        if not perms and {(m, route.name) for m in route.methods or ()} <= OWN_ONLY:
            assert current_user in _calls(route.dependant)
            own_only |= {(m, route.name) for m in route.methods or ()}
            checked += 1
            continue
        assert perms, (
            f"{sorted(route.methods or [])} {owner.prefix}{route.path} has no require(...)"
        )
        checked += 1

    assert own_only == OWN_ONLY

    # Cross-check against what the application actually serves.
    paths = create_app().openapi()["paths"]
    served = sum(
        len(ops)
        for path, ops in paths.items()
        if path.startswith("/api/v1") and not path.startswith("/api/v1/auth")
    )
    assert checked == served > 0


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/users",
        "/api/v1/roles",
        "/api/v1/permissions",
        "/api/v1/settings/security",
        "/api/v1/sessions",
        "/api/v1/audit",
    ],
)
async def test_restricted_session_is_refused_everywhere(
    path: str, make_user: MakeUser, client_for: ClientFor
) -> None:
    admin = await make_user(role="admin", must_change_password=True)
    c = await client_for(admin, LoginState.RESTRICTED)
    r = await c.get(path)
    assert r.status_code == 403
    assert r.json()["detail"]["code"] == "password_change_required"


# --- last-manager guard under concurrency --------------------------------------------


async def test_concurrent_mutual_demotion_leaves_one_manager(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    a = await make_user("admin-a", role="admin")
    b = await make_user("admin-b", role="admin")
    ca, cb = await client_for(a), await client_for(b)
    reader_role = await role_id(db_session, "reader")

    engine = create_async_engine(TEST_DATABASE_URL, poolclass=NullPool)
    try:
        async with engine.connect() as blocker, engine.connect() as monitor:
            tx = await blocker.begin()
            # Hold the user rows so both requests authenticate, then queue on the lock.
            await blocker.execute(select(User.id).with_for_update())
            ta = asyncio.create_task(
                ca.patch(f"/api/v1/users/{b.id}", json={"role_id": reader_role})
            )
            tb = asyncio.create_task(
                cb.patch(f"/api/v1/users/{a.id}", json={"role_id": reader_role})
            )
            deadline = time.monotonic() + 15
            while True:
                # A separate connection: activity statistics are frozen within a
                # transaction.
                waiting = (
                    await monitor.execute(
                        text(
                            "SELECT count(*) FROM pg_stat_activity "
                            "WHERE datname = current_database() AND wait_event_type = 'Lock'"
                        )
                    )
                ).scalar_one()
                await monitor.rollback()
                if waiting >= 2:
                    break
                if time.monotonic() > deadline:
                    info = [t.result().text if t.done() else "pending" for t in (ta, tb)]
                    raise AssertionError(f"requests never queued on the lock: {info}")
                await asyncio.sleep(0.02)
            await tx.rollback()
            ra, rb = await asyncio.gather(ta, tb)
    finally:
        await engine.dispose()

    statuses = sorted([ra.status_code, rb.status_code])
    assert statuses == [200, 409], (ra.text, rb.text)
    loser = ra if ra.status_code == 409 else rb
    assert loser.json()["detail"]["code"] == "last_user_manager"
    managers = (
        await db_session.execute(
            text(
                "SELECT count(*) FROM users u JOIN roles r ON r.id = u.role_id "
                "WHERE u.is_active AND 'users.manage' = ANY(r.permissions)"
            )
        )
    ).scalar_one()
    assert managers == 1
