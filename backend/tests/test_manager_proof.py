"""Whoever gets a password to an account that manages users could act as a second person, so
making, giving back or taking over one takes a proof of identity. Negative cases: no proof, a
wrong one (counted, and nothing else kept), a password where a code is due, lost permissions,
a role that gains ``users.manage`` meanwhile. Over anybody else nothing more is asked."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import auth_service, deps
from magi.casper.clock import FakeClock
from magi.casper.models import User
from magi.casper.routes import roles as roles_routes
from magi.casper.routes import users as users_routes
from tests.conftest import ClientFor, MakeUser
from tests.helpers import audit_events, role_id
from tests.live_helpers import API
from tests.test_auth_mfa import code_for, secret_of
from tests.test_user_deletion import PASSWORD, code, one

pytestmark = pytest.mark.integration

TEMPORARY = {"password": "a temporary phrase"}
USERS = f"{API}/users"
ROLES = f"{API}/roles"


@dataclass
class Desk:
    db: AsyncSession
    boss: User
    c: AsyncClient
    manager: User  # holds ``users.manage``
    reader: User
    manages: str  # the role of ``manager``
    disabled: User  # as ``manager``
    plain: str  # a role that does not


@pytest.fixture
async def desk(make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession) -> Desk:
    boss = await make_user("boss", role="admin")
    manager = await make_user("manager", permissions=["users.manage"])
    reader = await make_user("reader", role="reader")
    disabled = await make_user("disabled", permissions=["users.manage"], is_active=False)
    plain = str((await make_user("plain", permissions=["sessions.use"])).role_id)
    c = await client_for(boss)
    return Desk(db_session, boss, c, manager, reader, str(manager.role_id), disabled, plain)


Act = Callable[[Desk, AsyncClient, dict[str, Any]], Awaitable[Response]]


async def _create(d: Desk, c: AsyncClient, proof: dict[str, Any]) -> Response:
    body = {"username": "second", "display_name": "S", "role_id": d.manages}
    return await c.post(USERS, json=body | TEMPORARY | proof)


async def _assign(d: Desk, c: AsyncClient, proof: dict[str, Any]) -> Response:
    body = {"display_name": "Renamed", "role_id": d.manages}
    return await c.patch(f"{USERS}/{d.reader.id}", json=body | proof)


async def _password(d: Desk, c: AsyncClient, proof: dict[str, Any]) -> Response:
    return await c.post(f"{USERS}/{d.manager.id}/reset-password", json=TEMPORARY | proof)


async def _mfa(d: Desk, c: AsyncClient, proof: dict[str, Any]) -> Response:
    return await c.post(f"{USERS}/{d.manager.id}/reset-mfa", json=proof or None)


async def _reactivate(d: Desk, c: AsyncClient, proof: dict[str, Any]) -> Response:
    body = {"display_name": "Back", "is_active": True}
    return await c.patch(f"{USERS}/{d.disabled.id}", json=body | proof)


async def _email(d: Desk, c: AsyncClient, proof: dict[str, Any]) -> Response:
    body = {"display_name": "Renamed", "email": "mine@example.org"}
    return await c.patch(f"{USERS}/{d.manager.id}", json=body | proof)


async def _new_role(d: Desk, c: AsyncClient, proof: dict[str, Any]) -> Response:
    body = {"name": "deputies", "permissions": ["users.manage"]}
    return await c.post(ROLES, json=body | proof)


async def _role_gains(d: Desk, c: AsyncClient, proof: dict[str, Any]) -> Response:
    body = {"name": "renamed", "permissions": ["sessions.use", "users.manage"]}
    return await c.patch(f"{ROLES}/{d.plain}", json=body | proof)


ACTS = pytest.mark.parametrize(
    "act", [_create, _assign, _password, _mfa, _reactivate, _email, _new_role, _role_gains]
)


async def _state(d: Desk) -> tuple[Any, ...]:
    """Everything the four could change."""
    rows = await d.db.execute(
        text(
            "SELECT username, display_name, role_id, password_hash, must_change_password, "
            "is_active, email FROM users ORDER BY username"
        )
    )
    found = tuple(tuple(r) for r in rows)
    rows = await d.db.execute(text("SELECT id, name, permissions FROM roles ORDER BY id"))
    found += tuple(tuple(map(str, r)) for r in rows)
    await d.db.commit()
    return found


@ACTS
async def test_a_proof_is_needed(desk: Desk, act: Act) -> None:
    before = await _state(desk)
    failures = "SELECT failed_logins FROM users WHERE username = 'boss'"
    r = await act(desk, desk.c, {})
    assert (r.status_code, code(r)) == (403, "invalid_password")
    assert await one(desk.db, failures) == 0
    r = await act(desk, desk.c, {"current_password": "wrong"})
    assert (r.status_code, code(r)) == (403, "invalid_password")
    # Counted toward the lockout, and nothing else was kept.
    assert await one(desk.db, failures) == 1
    assert await _state(desk) == before
    for action in (
        *("user.created", "user.updated", "role.assigned", "password.reset", "mfa.reset"),
        *("role.created", "role.updated"),
    ):
        assert await audit_events(desk.db, action) == []
    r = await act(desk, desk.c, PASSWORD)
    assert r.status_code in (200, 201), r.text


@ACTS
async def test_a_code_where_mfa_applies(
    desk: Desk, make_user: MakeUser, client_for: ClientFor, clock: FakeClock, act: Act
) -> None:
    user = await make_user("mfa", role="admin", mfa=True)
    c = await client_for(user)
    before = await _state(desk)
    r = await act(desk, c, PASSWORD)
    assert (r.status_code, code(r)) == (403, "mfa_code_required")
    r = await act(desk, c, {"mfa_code": "000000"})
    assert (r.status_code, code(r)) == (403, "invalid_mfa_code")
    assert await _state(desk) == before
    r = await act(desk, c, {"mfa_code": code_for(secret_of(user), clock)})
    assert r.status_code in (200, 201), r.text


@ACTS
async def test_not_with_permissions_lost_meanwhile(
    desk: Desk, make_user: MakeUser, monkeypatch: pytest.MonkeyPatch, act: Act
) -> None:
    role = (await make_user(permissions=["sessions.use"])).role_id
    await desk.db.commit()

    def demoting(original: Any) -> Any:
        async def hold(*args: Any, **kwargs: Any) -> Any:
            await desk.db.execute(
                text("UPDATE users SET role_id = :r WHERE id = :u"), {"r": role, "u": desk.boss.id}
            )
            await desk.db.commit()
            return await original(*args, **kwargs)

        return hold

    for name in ("hold_account", "hold_accounts", "hold_managers"):
        held = demoting(getattr(deps, name))
        monkeypatch.setattr(users_routes, name, held)
        monkeypatch.setattr(roles_routes, name, held, raising=False)
    r = await act(desk, desk.c, PASSWORD)
    assert (r.status_code, code(r)) == (403, "insufficient_privilege")


async def test_the_role_gains_the_permission_while_the_password_is_checked(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    reader = await role_id(desk.db, "reader")
    original = auth_service.set_password

    async def set_password(*args: Any, **kwargs: Any) -> None:
        await original(*args, **kwargs)
        await desk.db.execute(
            text("UPDATE roles SET permissions = permissions || '{users.manage}' WHERE id = :r"),
            {"r": reader},
        )
        await desk.db.commit()

    monkeypatch.setattr(auth_service, "set_password", set_password)
    body = {"username": "second", "display_name": "S", "role_id": reader} | TEMPORARY
    r = await desk.c.post(USERS, json=body)
    assert (r.status_code, code(r)) == (403, "invalid_password")
    assert await one(desk.db, "SELECT count(*) FROM users WHERE username = 'second'") == 0


async def test_nothing_more_is_asked_over_anybody_else(desk: Desk) -> None:
    reader = await role_id(desk.db, "reader")
    body = {"username": "new", "display_name": "N", "role_id": reader} | TEMPORARY
    assert (await desk.c.post(USERS, json=body)).status_code == 201
    url = f"{USERS}/{desk.reader.id}"
    assert (await desk.c.post(f"{url}/reset-password", json=TEMPORARY)).status_code == 200
    assert (await desk.c.post(f"{url}/reset-mfa")).status_code == 200
    editor = await role_id(desk.db, "editor")
    assert (await desk.c.patch(url, json={"role_id": editor})).status_code == 200
    # Nor for another change of who manages users already, or to end it.
    url = f"{USERS}/{desk.manager.id}"
    assert (await desk.c.patch(url, json={"display_name": "M"})).status_code == 200
    admin = await role_id(desk.db, "admin")
    assert (await desk.c.patch(url, json={"role_id": admin})).status_code == 200
    # Taking the address away, or the role: neither gives anybody anything.
    assert (await _email(desk, desk.c, PASSWORD)).status_code == 200
    assert (await desk.c.patch(url, json={"email": "mine@example.org"})).status_code == 200
    assert (await desk.c.patch(url, json={"email": None})).status_code == 200
    assert (await desk.c.patch(url, json={"role_id": reader})).status_code == 200
    # Nobody who manages users is given back, or readdressed, here.
    url = f"{USERS}/{desk.reader.id}"
    for change in ({"is_active": False}, {"is_active": True}, {"email": "r@example.org"}):
        assert (await desk.c.patch(url, json=change)).status_code == 200


async def test_nothing_more_is_asked_for_a_role_that_does_not_gain_it(desk: Desk) -> None:
    r = await desk.c.post(ROLES, json={"name": "analysts", "permissions": ["sessions.use"]})
    assert r.status_code == 201, r.text
    url = f"{ROLES}/{desk.plain}"
    both = {"permissions": ["sessions.use", "audit.read"]}
    assert (await desk.c.patch(url, json=both)).status_code == 200
    # It holds it already; and then it does not any more.
    url = f"{ROLES}/{desk.manages}"
    for change in (
        {"description": "d", "permissions": ["users.manage"]},
        {"permissions": ["users.manage", "audit.read"]},
        {"permissions": ["audit.read"]},
    ):
        r = await desk.c.patch(url, json=change)
        assert r.status_code == 200, r.text
    r = await desk.c.patch(url, json={"permissions": ["users.manage"]})
    assert (r.status_code, code(r)) == (403, "invalid_password")


async def test_a_code_stays_used_when_the_role_is_refused(
    desk: Desk, make_user: MakeUser, client_for: ClientFor, clock: FakeClock
) -> None:
    user = await make_user("mfa", role="admin", mfa=True)
    c = await client_for(user)
    gain = {"permissions": ["sessions.use", "users.manage"]}
    before = await _state(desk)
    for method, url in (("POST", ROLES), ("PATCH", f"{ROLES}/{desk.plain}")):
        clock.advance(timedelta(minutes=1))
        proof = {"mfa_code": code_for(secret_of(user), clock)}
        r = await c.request(method, url, json=gain | {"name": "reader"} | proof)
        assert (r.status_code, code(r)) == (409, "role_name_taken")
        r = await c.request(method, url, json=gain | {"name": "free"} | proof)
        assert (r.status_code, code(r)) == (403, "invalid_mfa_code")
    assert await _state(desk) == before
