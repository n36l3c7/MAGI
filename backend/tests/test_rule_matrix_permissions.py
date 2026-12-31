"""Rule 4 matrix: every protected route is enumerated from the application's route table.

- A role holding everything except the route's permission gets 403 ``permission_denied``.
- A role holding exactly one permission passes the permission gate of the routes that
  accept it and is denied on all the others (so no permission implies another).
- Anonymous callers get 401, and so does a deactivated user's existing token.
- With an API key of an admin, unscoped: the excluded routes refuse the key, the routes
  behind a permission a key may never carry deny it, all the others let it through.
- Nobody can grant a permission they lack, through roles or through users.
"""

import uuid
from dataclasses import dataclass
from typing import Any

import pytest
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.deps import (
    current_login,
    current_self_service,
    current_user,
    required_permission,
)
from magi.casper.models import Role
from magi.casper.permissions import ALL_PERMISSIONS, KEY_ALLOWED_PERMISSIONS
from magi.config import get_settings
from magi.main import create_app
from tests.conftest import DEFAULT_PASSWORD, ClientFor, MakeUser

pytestmark = pytest.mark.integration

API = "/api/v1"
READER = ["sessions.use", "documents.read_shared", "documents.write_own"]
BODY_METHODS = {"POST", "PUT", "PATCH"}


@dataclass(frozen=True)
class RouteInfo:
    method: str
    path: str  # with {placeholders}
    names: tuple[str, ...]  # path parameter names
    # One entry per permission dependency; the caller must satisfy every entry, and an
    # entry is satisfied by holding any one of its permissions.
    clauses: tuple[frozenset[str], ...]
    authenticated: bool

    @property
    def wanted(self) -> frozenset[str]:
        return frozenset().union(*self.clauses)

    def opened_by(self, permission: str) -> bool:
        return all(permission in clause for clause in self.clauses)

    @property
    def label(self) -> str:
        return f"{self.method} {self.path}"

    def url(self) -> str:
        values = {
            n: "nope" if n == "provider_id" else "1" if n == "number" else str(uuid.uuid4())
            for n in self.names
        }
        return self.path.format(**values)


def _calls(dependant: Dependant) -> list[Any]:
    found = [dependant.call]
    for sub in dependant.dependencies:
        found.extend(_calls(sub))
    return found


def _routes(router: Any, base: str = "") -> list[tuple[str, APIRoute]]:
    found: list[tuple[str, APIRoute]] = []
    for route in router.routes:
        if isinstance(route, APIRoute):
            found.append((base + route.path_format, route))
        elif (inner := getattr(route, "original_router", None)) is not None:
            found.extend(_routes(inner, base + route.include_context.prefix))
    return found


def build_table() -> list[RouteInfo]:
    table: list[RouteInfo] = []
    for path, route in _routes(create_app().router):
        calls = _calls(route.dependant)
        clauses = tuple(
            dict.fromkeys(
                frozenset(perm.split("|")) for call in calls if (perm := required_permission(call))
            )
        )
        authed = bool(clauses) or any(
            c in (current_login, current_self_service, current_user) for c in calls
        )
        names = tuple(p.name for p in route.dependant.path_params)
        for method in sorted((route.methods or set()) - {"HEAD", "OPTIONS"}):
            table.append(RouteInfo(method, path, names, clauses, authed))
    return table


TABLE = build_table()
PROTECTED = [r for r in TABLE if r.clauses]
AUTHENTICATED = [r for r in TABLE if r.authenticated]
GROUPS = sorted({c for r in PROTECTED for c in r.clauses}, key=sorted)


async def call(c: AsyncClient, r: RouteInfo) -> Any:
    return await c.request(r.method, r.url(), json={} if r.method in BODY_METHODS else None)


@pytest.fixture(autouse=True)
def no_open_notification_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    """The notification stream never ends: with no stream allowed it answers 429 right
    after its access checks, which is all this file is about."""
    monkeypatch.setattr(get_settings(), "live_max_streams_per_user", 0)


def code_of(response: Any) -> str | None:
    try:
        detail = response.json()["detail"]
    except Exception:
        return None
    return str(detail.get("code")) if isinstance(detail, dict) else None


def denied(response: Any) -> bool:
    return bool(response.status_code == 403 and code_of(response) == "permission_denied")


def test_the_table_is_complete() -> None:
    paths = create_app().openapi()["paths"]
    served = {(m.upper(), p) for p, ops in paths.items() for m in ops}
    assert {(r.method, r.path) for r in TABLE} == served
    # Everything that is not behind a login is known by name.
    public = {r.label for r in TABLE if not r.authenticated}
    assert public == {
        "GET /health",
        "GET /health/ready",
        "GET /api/v1/auth/bootstrap",
        "POST /api/v1/auth/bootstrap",
        "POST /api/v1/auth/login",
        "POST /api/v1/auth/recovery",
        "POST /api/v1/auth/recovery/check",
        "POST /api/v1/auth/recovery/complete",
    }
    assert len(PROTECTED) >= 40
    # Every permission gates a route through a dependency, except sharing, which is
    # checked inside the document handlers (and tested with the documents).
    gated = {p for r in PROTECTED for p in r.wanted}
    assert ALL_PERMISSIONS - gated <= {"documents.share_own"}
    assert {"feedback.read", "evaluation.read", "evaluation.manage"} <= gated


# --- necessary: without it, 403 -------------------------------------------------------


async def test_every_protected_route_is_denied_without_its_permission(
    make_user: MakeUser, client_for: ClientFor
) -> None:
    failures: list[str] = []
    checked = 0
    for group in GROUPS:
        user = await make_user(permissions=sorted(ALL_PERMISSIONS - group))
        c = await client_for(user)
        for r in (x for x in PROTECTED if group in x.clauses):
            checked += 1
            response = await call(c, r)
            if not denied(response):
                failures.append(f"{r.label} without {sorted(group)}: {response.status_code}")
    assert checked >= len(PROTECTED)
    assert not failures, failures


# --- exactly one permission -----------------------------------------------------------


# The gate lets it in and the route then looks at the source of the tool: the permission is only
# for those of Nik, and the name asked for here is not one (both ways round:
# ``test_who_manages_only_the_settings_does_not_reach_the_tools_of_nik``).
ONLY_FOR_NIK = {("integrations.manage", "PATCH /api/v1/tools/{name}")}


async def test_a_role_with_exactly_one_permission_passes_only_its_own_gates(
    make_user: MakeUser, client_for: ClientFor
) -> None:
    failures: list[str] = []
    checked = 0
    for permission in sorted(ALL_PERMISSIONS):
        c = await client_for(await make_user(permissions=[permission]))
        for r in PROTECTED:
            checked += 1
            response = await call(c, r)
            opens = r.opened_by(permission) and (permission, r.label) not in ONLY_FOR_NIK
            if opens and (denied(response) or response.status_code == 401):
                failures.append(f"{permission} should open {r.label}: {response.status_code}")
            if not opens and not denied(response):
                failures.append(f"{permission} must not open {r.label}: {response.status_code}")
    assert checked == len(ALL_PERMISSIONS) * len(PROTECTED)
    assert not failures, failures


async def test_a_role_with_exactly_one_permission_can_do_that_action(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, general_id: str
) -> None:
    empty = Role(name="empty-role", permissions=[])
    db_session.add(empty)
    await db_session.commit()
    actions: dict[str, tuple[str, str, Any, int]] = {
        "sessions.use": ("GET", "/sessions", None, 200),
        "documents.read_shared": ("GET", "/documents", None, 200),
        "documents.write_own": (
            "POST",
            "/documents",
            {"title": "Mine", "collection_id": general_id, "content": "x"},
            201,
        ),
        "collections.manage": (
            "POST",
            "/collections",
            {"name": "Extra", "allowed_providers": ["local"]},
            201,
        ),
        "providers.manage": ("PATCH", "/providers/local", {"display_name": "Local"}, 200),
        "users.manage": (
            "POST",
            "/users",
            {
                "username": "created-user",
                "display_name": "Created",
                "role_id": str(empty.id),
                "password": "temporary passphrase 1",
            },
            201,
        ),
        "roles.manage": ("POST", "/roles", {"name": "no-powers", "permissions": []}, 201),
        "audit.read": ("GET", "/audit", None, 200),
        "settings.manage": ("GET", "/settings/security", None, 200),
        "feedback.read": ("GET", "/feedback", None, 200),
        "usage.read": ("GET", "/usage", None, 200),
        "api_keys.use": (
            "POST",
            "/api-keys",
            {"name": "k", "expires_in_days": 5, "current_password": DEFAULT_PASSWORD},
            201,
        ),
        "documents.review": ("GET", "/share-requests", None, 200),
        "templates.manage": (
            "POST",
            "/session-templates",
            {"name": "Shared", "visibility": "shared"},
            201,
        ),
    }
    for permission, (method, path, body, expected) in actions.items():
        c = await client_for(await make_user(permissions=[permission]))
        r = await c.request(method, API + path, json=body)
        assert r.status_code == expected, (permission, r.text)
        # ...and one request of another permission is refused for the same user.
        other = "/audit" if permission != "audit.read" else "/settings/security"
        assert denied(await c.get(API + other))


# --- no login, no valid login ---------------------------------------------------------


async def test_anonymous_callers_get_401_everywhere(api_client: AsyncClient) -> None:
    failures = []
    for r in AUTHENTICATED:
        response = await call(api_client, r)
        if response.status_code != 401 or code_of(response) != "not_authenticated":
            failures.append(f"{r.label}: {response.status_code}")
    assert len(AUTHENTICATED) >= 45
    assert not failures, failures


async def test_a_deactivated_users_token_is_dead_on_every_route(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    user = await make_user("leaver", permissions=sorted(ALL_PERMISSIONS))
    c = await client_for(user)
    assert (await c.get(f"{API}/auth/me")).status_code == 200
    await db_session.execute(
        text("UPDATE users SET is_active = false WHERE id = :u"), {"u": user.id}
    )
    await db_session.commit()
    failures = []
    for r in AUTHENTICATED:
        response = await call(c, r)
        if response.status_code != 401:
            failures.append(f"{r.label}: {response.status_code}")
    assert not failures, failures


# --- through an API key ---------------------------------------------------------------

NOT_WITH_A_KEY = {
    "POST /api/v1/users/{user_id}/reset-password",
    "POST /api/v1/users/{user_id}/reset-mfa",
    "GET /api/v1/users/{user_id}/deletion-preview",
    "POST /api/v1/users/{user_id}/delete",
    "GET /api/v1/users/deletions",
    "GET /api/v1/users/deletions/{user_id}/items",
    "POST /api/v1/users/deletions/{user_id}/restore",
    "POST /api/v1/users/deletions/{user_id}/purge",
    "DELETE /api/v1/users/deletions/{user_id}/restore-request",
    "POST /api/v1/users/deletions/{user_id}/restore-request/approve",
    "POST /api/v1/users/deletions/{user_id}/restore-request/reject",
    "PUT /api/v1/sessions/{session_id}/draft",
    "DELETE /api/v1/sessions/{session_id}/draft",
    "POST /api/v1/sessions/{session_id}/floor/take",
    "POST /api/v1/sessions/{session_id}/tool-calls/{call_id}/decision",
    "DELETE /api/v1/sessions/{session_id}/tool-approvals/{tool}",
    "PATCH /api/v1/tools/{name}",
    "PATCH /api/v1/tools/sources/{source}",
    "PUT /api/v1/sessions/{session_id}/verdict",
    "PATCH /api/v1/notifications/preferences",
    "PATCH /api/v1/notifications/preferences/email",
    "POST /api/v1/notifications/read-all",
    "POST /api/v1/notifications/{notification_id}/read",
    "DELETE /api/v1/notifications/{notification_id}",
}


def refuses_keys(r: RouteInfo) -> bool:
    return (
        r.label in NOT_WITH_A_KEY
        or r.path.startswith((f"{API}/auth/", f"{API}/api-keys"))
        or "/api-keys" in r.path
        # Of the integration, only what its playbooks call.
        or (
            r.path.startswith(f"{API}/integrations/nik")
            and frozenset({"integrations.manage"}) in {frozenset(c) for c in r.clauses}
        )
    )


async def test_every_route_through_a_full_scope_admin_key(
    make_user: MakeUser, client_for: ClientFor, api_client: AsyncClient
) -> None:
    session = await client_for(await make_user(role="admin"))
    r = await session.post(
        f"{API}/api-keys",
        json={"name": "all", "expires_in_days": 5, "current_password": DEFAULT_PASSWORD},
    )
    assert r.status_code == 201, r.text
    api_client.headers["Authorization"] = f"Bearer {r.json()['key']}"
    failures: list[str] = []
    seen = {"refused": 0, "denied": 0, "passed": 0}
    for route in TABLE:
        response = await call(api_client, route)
        got = f"{route.label}: {response.status_code} {code_of(response)}"
        if refuses_keys(route):
            seen["refused"] += 1
            ok = response.status_code == 403 and code_of(response) == "not_allowed_with_api_key"
        elif any(not clause & KEY_ALLOWED_PERMISSIONS for clause in route.clauses):
            seen["denied"] += 1
            ok = denied(response)
        else:
            seen["passed"] += 1
            ok = response.status_code != 401 and not denied(response)
            ok = ok and code_of(response) != "not_allowed_with_api_key"
        if not ok:
            failures.append(got)
    assert not failures, failures
    assert seen["refused"] >= 21 and seen["denied"] >= 20 and seen["passed"] >= 40, seen


def test_what_a_key_may_carry_of_the_team_permissions() -> None:
    assert {"comments.write", "templates.manage"} <= KEY_ALLOWED_PERMISSIONS
    assert not {"comments.moderate", "documents.review"} & KEY_ALLOWED_PERMISSIONS


async def test_excluded_routes_say_nothing_about_the_key(api_client: AsyncClient) -> None:
    for key in ("magi_", "magi_zzzzzzzz_" + "A" * 43):
        for scheme in ("Bearer", "bearer"):
            r = await api_client.get(f"{API}/auth/me", headers={"Authorization": f"{scheme} {key}"})
            assert r.status_code == 403 and code_of(r) == "not_allowed_with_api_key"


# --- privilege escalation -------------------------------------------------------------


def insufficient(response: Any) -> bool:
    return bool(response.status_code == 403 and code_of(response) == "insufficient_privilege")


@pytest.mark.parametrize("holder", ["roles.manage", "users.manage"])
async def test_nobody_can_grant_what_they_lack(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, holder: str
) -> None:
    mine = [holder, "sessions.use"]
    actor = await make_user(permissions=mine)
    c = await client_for(actor)
    other = await make_user("victim", permissions=["sessions.use"])
    lacking = sorted(ALL_PERMISSIONS - set(mine))
    roles: dict[str, Role] = {}
    for permission in lacking:
        role = Role(name=f"holds-{permission}", permissions=[permission])
        db_session.add(role)
        roles[permission] = role
    await db_session.commit()
    own_role = (await db_session.execute(select(Role).where(Role.id == actor.role_id))).scalar_one()
    failures: list[str] = []
    checked = 0

    def expect(label: str, response: Any) -> None:
        nonlocal checked
        checked += 1
        if not insufficient(response):
            failures.append(f"{label}: {response.status_code} {response.text[:80]}")

    if holder == "roles.manage":
        for permission in lacking:
            # ``users.delete`` alone is not a valid role (422): asked for with what it needs,
            # it is refused like the others.
            asked = [permission]
            if permission == "users.delete":
                asked.append("users.manage")
            expect(
                f"create role with {permission}",
                await c.post(
                    f"{API}/roles", json={"name": f"new-{permission}", "permissions": asked}
                ),
            )
            expect(
                f"grant {permission} to own role",
                await c.patch(f"{API}/roles/{own_role.id}", json={"permissions": [*mine, *asked]}),
            )
            expect(
                f"edit a role holding {permission}",
                await c.patch(f"{API}/roles/{roles[permission].id}", json={"description": "x"}),
            )
            expect(
                f"delete a role holding {permission}",
                await c.delete(f"{API}/roles/{roles[permission].id}"),
            )
        control = await c.post(
            f"{API}/roles", json={"name": "within", "permissions": ["sessions.use"]}
        )
        assert control.status_code == 201, control.text
    else:
        for permission in lacking:
            rid = str(roles[permission].id)
            body = {
                "username": f"new-{permission.replace('.', '-')}",
                "display_name": "N",
                "role_id": rid,
                "password": "temporary passphrase 1",
            }
            expect(f"create user with {permission}", await c.post(f"{API}/users", json=body))
            expect(
                f"assign {permission} to a user",
                await c.patch(f"{API}/users/{other.id}", json={"role_id": rid}),
            )
            expect(
                f"assign {permission} to self",
                await c.patch(f"{API}/users/{actor.id}", json={"role_id": rid}),
            )
        holder_of = await make_user("powerful", permissions=["audit.read"])
        extra: tuple[tuple[str, dict[str, str] | None], ...] = (
            (f"/users/{holder_of.id}/reset-password", {"password": "another passphrase 22"}),
            (f"/users/{holder_of.id}/reset-mfa", None),
        )
        for path, payload in extra:
            expect(
                f"act on a user holding audit.read: {path}", await c.post(API + path, json=payload)
            )
        expect(
            "deactivate a user holding audit.read",
            await c.patch(f"{API}/users/{holder_of.id}", json={"is_active": False}),
        )
        control = await c.post(
            f"{API}/users",
            json={
                "username": "within",
                "display_name": "W",
                "role_id": str(other.role_id),
                "password": "temporary passphrase 1",
            },
        )
        assert control.status_code == 201, control.text
    assert checked >= len(lacking)
    assert not failures, failures


async def test_sharing_needs_its_own_permission(
    make_user: MakeUser, client_for: ClientFor, general_id: str
) -> None:
    c = await client_for(await make_user(permissions=READER))
    body = {"title": "Mine", "collection_id": general_id, "content": "x"}
    r = await c.post(f"{API}/documents", json={**body, "visibility": "shared"})
    assert denied(r)
    created = await c.post(f"{API}/documents", json=body)
    assert created.status_code == 201 and created.json()["visibility"] == "personal"
    r = await c.patch(f"{API}/documents/{created.json()['id']}", json={"visibility": "shared"})
    assert denied(r)
    allowed = await client_for(await make_user(permissions=[*READER, "documents.share_own"]))
    r = await allowed.post(f"{API}/documents", json={**body, "visibility": "shared"})
    assert r.status_code == 201 and r.json()["visibility"] == "shared"
