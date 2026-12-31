"""Restoring a deleted user takes two people. Negative cases: who asked does not decide,
nor does who holds less than the deleted user, who does not prove who they are, or an API
key; a request that expired, was withdrawn, replaced, or whose author lost the right to it
restores nobody; of two things that end a request at once only one does; the rule itself is
switched off only by who holds everything, and the others are told."""

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from magi.casper import deps, instance_settings, mail_outbox, user_deletion
from magi.casper.clock import FakeClock
from magi.casper.models import Role, User
from magi.casper.permissions import ALL_PERMISSIONS
from magi.casper.routes import settings as settings_routes
from magi.casper.routes import users as users_routes
from magi.config import get_settings
from tests.conftest import DEFAULT_PASSWORD, TEST_DATABASE_URL, ClientFor, MakeUser
from tests.helpers import audit_events, role_id, settings_patch
from tests.live_helpers import API
from tests.mail_helpers import PUBLIC_URL, set_up_mail, smtp_server
from tests.test_api_keys import KeyClient, with_key  # noqa: F401  (a fixture)
from tests.test_auth_mfa import code_for, secret_of
from tests.test_user_deletion import PASSWORD, code, delete, one

pytestmark = pytest.mark.integration

DELETIONS = f"{API}/users/deletions"
SETTINGS = f"{API}/settings"
RULE = "user_restore_second_approver"
ENDINGS = (
    "user.restore_approved",
    "user.restore_rejected",
    "user.restore_withdrawn",
    "user.restore_expired",
    "user.restore_voided",
)


@dataclass
class Scene:
    db: AsyncSession
    clock: FakeClock
    make_user: MakeUser
    client_for: ClientFor
    ann: User
    asker_user: User
    asker: AsyncClient
    other_user: User
    other: AsyncClient

    @property
    def url(self) -> str:
        return f"{DELETIONS}/{self.ann.id}"

    async def ask(self, c: AsyncClient | None = None, **body: Any) -> Any:
        return await (c or self.asker).post(f"{self.url}/restore", json=PASSWORD | body)

    async def asked(self, **body: Any) -> str:
        r = await self.ask(**body)
        assert r.status_code == 202, r.text
        return str(r.json()["request"]["id"])

    async def approve(self, request: str, c: AsyncClient | None = None, **body: Any) -> Any:
        body = PASSWORD | {"request_id": request} | body
        return await (c or self.other).post(f"{self.url}/restore-request/approve", json=body)

    async def reject(self, request: str, c: AsyncClient | None = None, **body: Any) -> Any:
        body = PASSWORD | {"request_id": request} | body
        return await (c or self.other).post(f"{self.url}/restore-request/reject", json=body)

    async def withdraw(self, c: AsyncClient | None = None) -> Any:
        return await (c or self.asker).delete(f"{self.url}/restore-request")

    async def listed(self, c: AsyncClient) -> dict[str, Any]:
        (found,) = (await c.get(DELETIONS)).json()["items"]
        return dict(found)

    async def is_back(self) -> bool:
        return bool(await one(self.db, "SELECT is_active FROM users WHERE id = :u", u=self.ann.id))

    async def sql(self, statement: str, **values: Any) -> None:
        await self.db.execute(text(statement), values)
        await self.db.commit()

    async def ended(self) -> list[tuple[str, str | None, dict[str, Any]]]:
        """How requests ended: (action, who did it, details)."""
        found = [e for e in await audit_events(self.db) if e.action in ENDINGS]
        await self.db.commit()
        return [(e.action, e.actor_username, dict(e.details)) for e in found]

    async def told(self, c: AsyncClient) -> list[dict[str, Any]]:
        items = (await c.get(f"{API}/notifications")).json()["items"]
        return [i for i in items if i["kind"].startswith("user_restore.")]


@pytest.fixture
async def scene(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, clock: FakeClock
) -> Scene:
    """``ann``, an editor, was deleted; ``asker`` and ``other`` are administrators."""
    asker_user = await make_user("asker", role="admin")
    other_user = await make_user("other", role="admin")
    ann = await make_user("ann", role="editor")
    asker = await client_for(asker_user)
    assert (await delete(asker, ann)).status_code == 204
    return Scene(
        db_session,
        clock,
        make_user,
        client_for,
        ann,
        asker_user,
        asker,
        other_user,
        await client_for(other_user),
    )


async def test_one_asks_and_another_restores(scene: Scene, api_client: AsyncClient) -> None:
    state = await scene.listed(scene.asker)
    assert state["restore_needs_approval"] and state["second_approver_available"]
    assert (state["restore_request"], state["restore_rejection"]) == (None, None)

    r = await scene.ask()
    assert r.status_code == 202, r.text
    assert r.json()["second_approver_available"] is True
    assert "password" not in r.text
    asked = r.json()["request"]
    assert (asked["username"], asked["role_name"], asked["mine"]) == ("ann", "editor", True)
    assert not asked["may_decide"] and not await scene.is_back()
    assert (await scene.asker.get(DELETIONS)).json()["total"] == 1

    mine = (await scene.listed(scene.asker))["restore_request"]
    theirs = (await scene.listed(scene.other))["restore_request"]
    assert mine == asked
    assert theirs == asked | {"mine": False, "may_decide": True}
    (note,) = await scene.told(scene.other)
    assert note["kind"] == "user_restore.requested"
    assert note["params"] == {"user_name": "Test User", "actor_name": "Test User"}
    assert note["link"] == {"type": "user_deletion", "id": str(scene.ann.id)}
    assert await scene.told(scene.asker) == []

    r = await scene.approve(asked["id"])
    assert r.status_code == 200, r.text
    assert r.headers["Cache-Control"] == "no-store"
    assert r.json()["user"]["must_change_password"] and await scene.is_back()
    password = r.json()["temporary_password"]
    assert len(password) >= 20
    login = {"username": "ann", "password": password}
    r = await api_client.post(f"{API}/auth/login", json=login)
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "restricted"  # until she changes it

    # Who asked learns that it was done, and never the password.
    (note,) = await scene.told(scene.asker)
    assert note["kind"] == "user_restore.decided" and note["link"] is None
    assert note["params"]["status"] == "approved"
    assert password not in str(await scene.told(scene.asker))
    assert password not in (await scene.asker.get(f"{API}/audit")).text
    # A request that is over opens nothing.
    assert (await scene.told(scene.other))[0]["params"] == {}

    both = {
        "request_id": asked["id"],
        "requested_by": "asker",
        "requested_by_id": str(scene.asker_user.id),
    }
    (event,) = await audit_events(scene.db, "user.restore_requested")
    assert (event.actor_username, event.target_id) == ("asker", str(scene.ann.id))
    assert event.details == both
    assert await scene.ended() == [("user.restore_approved", "other", both)]
    (event,) = await audit_events(scene.db, "user.restored")
    assert event.actor_username == "other"
    assert event.details == {"username": "ann", "role": "editor", "requested_by": "asker"}
    assert await one(scene.db, "SELECT count(*) FROM user_restore_requests") == 0


async def test_who_asked_does_not_decide(scene: Scene) -> None:
    request = await scene.asked()
    for r in (
        await scene.approve(request, scene.asker),
        await scene.reject(request, scene.asker),
    ):
        assert (r.status_code, code(r)) == (403, "second_person_needed")
    # Nor does a second request, by anybody, take the place of the first.
    for c in (scene.asker, scene.other):
        r = await scene.ask(c)
        assert (r.status_code, code(r)) == (409, "restore_request_pending")
    r = await scene.withdraw(scene.other)
    assert (r.status_code, code(r)) == (403, "not_your_request")
    assert not await scene.is_back() and await scene.ended() == []


async def test_who_may_ask_and_decide(
    scene: Scene,
    with_key: KeyClient,  # noqa: F811
) -> None:
    request = await scene.asked()
    almost = sorted(ALL_PERMISSIONS - {"users.manage"})
    outsider = await scene.client_for(await scene.make_user(permissions=almost))
    # ``ann`` was an editor: managing users is not enough over her.
    desk = await scene.client_for(await scene.make_user(permissions=["users.manage"]))
    for c, refused in ((outsider, "permission_denied"), (desk, "insufficient_privilege")):
        for r in (
            await scene.ask(c),
            await scene.approve(request, c),
            await scene.reject(request, c),
        ):
            assert (r.status_code, code(r)) == (403, refused)
    # And is told nothing of the request.
    state = await scene.listed(desk)
    assert (state["restore_request"], state["second_approver_available"]) == (None, None)
    assert await scene.told(desk) == []

    made = await scene.other.post(
        f"{API}/api-keys", json={"name": "k", "expires_in_days": 5} | PASSWORD
    )
    key = with_key(made.json()["key"])
    for r in (
        await scene.ask(key),
        await scene.approve(request, key),
        await scene.reject(request, key),
        await scene.withdraw(key),
    ):
        assert (r.status_code, code(r)) == (403, "not_allowed_with_api_key")
    assert not await scene.is_back() and await scene.ended() == []


async def test_the_role_asked_for_counts_too(scene: Scene) -> None:
    """The desk may manage editors, not make somebody an administrator."""
    editor = await one(scene.db, "SELECT permissions FROM roles WHERE name = 'editor'")
    desk_user = await scene.make_user("desk", permissions=["users.manage", *editor])
    desk = await scene.client_for(desk_user)
    admin = await role_id(scene.db, "admin")
    r = await scene.ask(desk, role_id=admin)
    assert (r.status_code, code(r)) == (403, "insufficient_privilege")
    request = await scene.asked(role_id=admin)
    assert (await scene.listed(desk))["restore_request"]["may_decide"] is False
    r = await scene.approve(request, desk)
    assert (r.status_code, code(r)) == (403, "insufficient_privilege")
    # Not among those who are told, as they could not decide.
    assert await scene.told(desk) == [] and len(await scene.told(scene.other)) == 1
    assert (await scene.withdraw()).status_code == 204
    r = await scene.approve(await scene.asked(), desk)
    assert r.status_code == 200, r.text


async def test_both_prove_who_they_are(scene: Scene) -> None:
    for proof in ({"current_password": None}, {"current_password": "wrong"}):
        r = await scene.ask(**proof)
        assert (r.status_code, code(r)) == (403, "invalid_password")
    request = await scene.asked()
    for proof in ({"current_password": None}, {"current_password": "wrong"}):
        for r in (await scene.approve(request, **proof), await scene.reject(request, **proof)):
            assert (r.status_code, code(r)) == (403, "invalid_password")
    mfa_user = await scene.make_user("mfa", role="admin", mfa=True)
    mfa = await scene.client_for(mfa_user)
    r = await scene.approve(request, mfa)  # a password is not enough for them
    assert (r.status_code, code(r)) == (403, "mfa_code_required")
    assert not await scene.is_back() and await scene.ended() == []
    totp = code_for(secret_of(mfa_user), scene.clock)
    r = await scene.approve(request, mfa, current_password=None, mfa_code=totp)
    assert r.status_code == 200, r.text


async def test_a_request_expires(scene: Scene) -> None:
    request = await scene.asked()
    scene.clock.advance(timedelta(hours=72) - timedelta(seconds=1))
    await user_deletion.sweep(now=scene.clock.now())
    assert await scene.ended() == []
    scene.clock.advance(timedelta(seconds=1))
    asker = await scene.client_for(scene.asker_user)
    other = await scene.client_for(scene.other_user)
    assert (await scene.listed(other))["restore_request"] is None
    r = await scene.approve(request, other)
    assert (r.status_code, code(r)) == (409, "restore_request_expired")
    ((action, actor, details),) = await scene.ended()
    assert (action, actor, details["requested_by"]) == ("user.restore_expired", "system", "asker")
    assert [n["params"]["status"] for n in await scene.told(asker)] == ["expired"]
    r = await scene.approve(request, other)
    assert (r.status_code, code(r)) == (404, "restore_request_not_found")

    # By itself, when nobody comes; and a new one takes its place.
    assert (await scene.ask(asker)).status_code == 202
    await user_deletion.sweep(now=scene.clock.now() + timedelta(hours=72))
    await user_deletion.sweep(now=scene.clock.now() + timedelta(hours=72))
    assert len(await scene.ended()) == 2
    assert (await scene.ask(asker)).status_code == 202
    scene.clock.advance(timedelta(hours=72))
    asker = await scene.client_for(scene.asker_user)
    assert (await scene.ask(asker)).status_code == 202
    assert [e[0] for e in await scene.ended()] == ["user.restore_expired"] * 3
    assert not await scene.is_back()


async def test_a_request_does_not_outlive_the_retention(scene: Scene) -> None:
    scene.clock.advance(timedelta(days=29))
    asker = await scene.client_for(scene.asker_user)
    r = await scene.ask(asker)
    assert r.json()["request"]["expires_at"] == (await scene.listed(asker))["purge_at"]
    scene.clock.advance(timedelta(days=1))
    await user_deletion.sweep(now=scene.clock.now())
    assert [e[0] for e in await scene.ended()] == ["user.restore_expired"]
    assert len(await audit_events(scene.db, "user.purged")) == 1


async def test_withdrawn_or_replaced(scene: Scene) -> None:
    first = await scene.asked()
    assert (await scene.withdraw()).status_code == 204
    r = await scene.approve(first)
    assert (r.status_code, code(r)) == (404, "restore_request_not_found")
    r = await scene.withdraw()
    assert (r.status_code, code(r)) == (404, "restore_request_not_found")
    # Who decides was shown the first request, not this one.
    await scene.asked(role_id=await role_id(scene.db, "admin"))
    for r in (await scene.approve(first), await scene.reject(first)):
        assert (r.status_code, code(r)) == (409, "restore_request_changed")
    assert [e[:2] for e in await scene.ended()] == [("user.restore_withdrawn", "asker")]
    assert not await scene.is_back()


async def test_rejected(scene: Scene) -> None:
    request = await scene.asked()
    r = await scene.reject(request, reason="x" * 501)
    assert r.status_code == 422
    assert (await scene.reject(request, reason=" She left for good. ")).status_code == 204
    state = await scene.listed(scene.asker)
    assert state["restore_request"] is None
    assert state["restore_rejection"]["reason"] == "She left for good."
    assert state["restore_rejection"]["rejected_by_name"] == "Test User"
    ((action, actor, details),) = await scene.ended()
    assert (action, actor) == ("user.restore_rejected", "other")
    assert "left" not in str(details)
    (note,) = await scene.told(scene.asker)
    assert note["params"]["status"] == "rejected" and "left" not in str(note)
    assert note["link"] == {"type": "user_deletion", "id": str(scene.ann.id)}
    r = await scene.approve(request)
    assert (r.status_code, code(r)) == (404, "restore_request_not_found")
    assert not await scene.is_back()
    # Nothing prevents another request; the reason is optional.
    assert (await scene.reject(await scene.asked())).status_code == 204


async def _deactivated(scene: Scene) -> None:
    r = await scene.other.patch(f"{API}/users/{scene.asker_user.id}", json={"is_active": False})
    assert r.status_code == 200, r.text


async def _deleted(scene: Scene) -> None:
    assert (await delete(scene.other, scene.asker_user)).status_code == 204


async def _demoted(scene: Scene) -> None:
    body = {"role_id": await role_id(scene.db, "editor")}
    r = await scene.other.patch(f"{API}/users/{scene.asker_user.id}", json=body)
    assert r.status_code == 200, r.text


async def _lacks_one_of_the_role(scene: Scene) -> None:
    role = (await scene.make_user(permissions=["users.manage"])).role_id
    await scene.sql("UPDATE users SET role_id = :r WHERE id = :u", r=role, u=scene.asker_user.id)


@pytest.mark.parametrize(
    "lose", [_deactivated, _deleted, _demoted, _lacks_one_of_the_role], ids=lambda f: f.__name__
)
async def test_void_when_who_asked_could_not_ask_any_more(
    scene: Scene, lose: Callable[[Scene], Awaitable[None]]
) -> None:
    request = await scene.asked()
    await lose(scene)
    # Whoever decides proves who they are first: nothing ends before.
    r = await scene.approve(request, current_password="wrong")  # noqa: S106
    assert (r.status_code, code(r)) == (403, "invalid_password")
    assert await scene.ended() == []
    r = await scene.approve(request)
    assert (r.status_code, code(r)) == (409, "restore_request_void")
    ((action, actor, details),) = await scene.ended()
    assert (action, actor) == ("user.restore_voided", "other")
    assert details["reason"] == "requester_not_entitled"
    assert details["requested_by_id"] == str(scene.asker_user.id)
    assert not await scene.is_back()
    r = await scene.approve(request)
    assert (r.status_code, code(r)) == (404, "restore_request_not_found")


async def test_void_when_the_role_is_gone(scene: Scene) -> None:
    role = (await scene.make_user("temp", permissions=["sessions.use"])).role_id
    request = await scene.asked(role_id=str(role))
    await scene.sql("UPDATE users SET role_id = :r WHERE username = 'temp'", r=scene.ann.role_id)
    assert (await scene.other.delete(f"{API}/roles/{role}")).status_code == 204
    r = await scene.approve(request)
    assert (r.status_code, code(r)) == (409, "restore_request_void")
    assert (await scene.ended())[0][2]["reason"] == "role_deleted"
    assert not await scene.is_back()


async def test_the_approver_lost_a_right_while_the_request_was_let_in(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    from magi.casper import user_restore

    request = await scene.asked()
    role = (await scene.make_user(permissions=["users.manage"])).role_id
    original = user_restore.requester_of

    async def demoted_meanwhile(db: AsyncSession, request_id: uuid.UUID) -> uuid.UUID | None:
        await scene.sql(
            "UPDATE users SET role_id = :r WHERE id = :u", r=role, u=scene.other_user.id
        )
        return await original(db, request_id)

    monkeypatch.setattr(user_restore, "requester_of", demoted_meanwhile)
    r = await scene.approve(request)
    assert (r.status_code, code(r)) == (403, "insufficient_privilege")
    assert not await scene.is_back() and await scene.ended() == []


async def test_the_name_is_taken_before_or_while_waiting(scene: Scene) -> None:
    r = await scene.ask(username="Other")
    assert (r.status_code, code(r)) == (409, "username_taken")
    request = await scene.asked(username="ann-2")
    await scene.make_user("ann-2")
    r = await scene.approve(request)
    assert (r.status_code, code(r)) == (409, "username_taken")
    # Nothing happened, the request still waits: it can be withdrawn and made again.
    assert await scene.ended() == [] and not await scene.is_back()
    assert await audit_events(scene.db, "user.restored") == []
    assert (await scene.withdraw()).status_code == 204
    r = await scene.approve(await scene.asked(username="ann-3"))
    assert r.status_code == 200 and r.json()["user"]["username"] == "ann-3"


async def test_alone_the_answer_says_so_and_nothing_is_bypassed(scene: Scene) -> None:
    await _set_active(scene, scene.other_user, active=False)
    # Manages users, but not somebody like ``ann``.
    await scene.make_user(permissions=["users.manage"])
    assert (await scene.listed(scene.asker))["second_approver_available"] is False
    r = await scene.ask()
    assert r.status_code == 202 and r.json()["second_approver_available"] is False
    r = await scene.approve(r.json()["request"]["id"], scene.asker)
    assert (r.status_code, code(r)) == (403, "second_person_needed")
    assert not await scene.is_back()
    await _set_active(scene, scene.other_user, active=True)
    assert (await scene.listed(scene.asker))["second_approver_available"] is True


async def _set_active(scene: Scene, user: User, *, active: bool) -> None:
    await scene.sql("UPDATE users SET is_active = :a WHERE id = :u", a=active, u=user.id)


# --- the rule ------------------------------------------------------------------------


async def test_one_person_restores_when_the_rule_is_off(scene: Scene) -> None:
    request = await scene.asked()
    r = await scene.other.patch(SETTINGS, json=settings_patch({RULE: False} | PASSWORD))
    assert r.status_code == 200, r.text
    r = await scene.ask(scene.other, current_password="wrong")  # noqa: S106
    assert (r.status_code, code(r)) == (403, "invalid_password")
    assert (await scene.listed(scene.other))["restore_needs_approval"] is False
    r = await scene.ask(scene.other)
    assert r.status_code == 200, r.text
    assert r.json()["temporary_password"] and r.headers["Cache-Control"] == "no-store"
    assert await scene.is_back()
    # The request of the other one is over, on the record.
    ((action, actor, details),) = await scene.ended()
    assert (action, actor) == ("user.restore_voided", "other")
    assert (details["request_id"], details["reason"]) == (request, "restored_without_approval")
    (event,) = await audit_events(scene.db, "user.restored")
    assert event.details == {"username": "ann", "role": "editor"}


async def test_who_may_change_the_rule(scene: Scene) -> None:
    almost = sorted(ALL_PERMISSIONS - {"audit.read"})
    lesser = await scene.client_for(await scene.make_user(permissions=almost))
    outsider = await scene.client_for(await scene.make_user(role="editor"))
    body = {RULE: False}
    r = await lesser.patch(SETTINGS, json=settings_patch(body | PASSWORD))
    assert (r.status_code, code(r)) == (403, "insufficient_privilege")
    r = await outsider.patch(SETTINGS, json=settings_patch(body | PASSWORD))
    assert (r.status_code, code(r)) == (403, "permission_denied")
    for proof in ({}, {"current_password": "wrong"}):
        r = await scene.other.patch(
            SETTINGS, json=settings_patch(body | {"currency": "USD"} | proof)
        )
        assert (r.status_code, code(r)) == (403, "invalid_password")
    r = await scene.other.patch(SETTINGS, json=settings_patch(body | {"current_password": 5}))
    assert r.status_code == 422 and r.json()["detail"][0]["loc"] == ["body", "current_password"]
    # Pinning the value it has is a change too: the environment would not count any more.
    r = await lesser.patch(SETTINGS, json=settings_patch({RULE: True} | PASSWORD))
    assert (r.status_code, code(r)) == (403, "insufficient_privilege")
    # All or nothing, and the others settings need nothing more than before.
    assert await one(scene.db, "SELECT count(*) FROM instance_settings WHERE key = :k", k=RULE) == 0
    assert (
        await lesser.patch(SETTINGS, json=settings_patch({"currency": "USD"}))
    ).status_code == 200
    assert not [
        e for e in await audit_events(scene.db, "settings.updated") if RULE in str(e.details)
    ]
    r = await scene.ask()
    assert r.status_code == 202


async def test_a_change_of_the_rule_is_recorded_and_told(scene: Scene) -> None:
    desk = await scene.client_for(await scene.make_user(permissions=["users.manage"]))
    reader = await scene.client_for(await scene.make_user(permissions=["settings.manage"]))
    assert (
        await scene.other.patch(SETTINGS, json=settings_patch({RULE: False} | PASSWORD))
    ).status_code == 200
    (event,) = await audit_events(scene.db, "settings.updated")
    assert event.actor_username == "other"
    assert event.details == {"changes": [{"key": RULE, "before": True, "after": False}]}
    assert "password" not in str(event.details)
    for c in (scene.asker, desk):
        (note,) = await scene.told(c)
        assert note["kind"] == "user_restore.rule_changed"
        assert note["params"] == {"status": "off", "actor_name": "Test User"}
    assert await scene.told(scene.other) == [] and await scene.told(reader) == []

    # As it is already: whoever manages the settings may send it along.
    assert (await reader.patch(SETTINGS, json=settings_patch({RULE: False}))).status_code == 200
    # Back to the environment: guarded all the same.
    url = f"{SETTINGS}/{RULE}/reset"
    r = await reader.post(url, json=PASSWORD)
    assert (r.status_code, code(r)) == (403, "insufficient_privilege")
    r = await scene.other.post(url)
    assert (r.status_code, code(r)) == (403, "invalid_password")
    r = await scene.other.post(url, json=PASSWORD)
    assert r.status_code == 204, r.text
    assert [n["params"]["status"] for n in await scene.told(desk)] == ["on", "off"]
    assert len(await audit_events(scene.db, "settings.reset")) == 1


async def test_a_stale_cache_does_not_lift_the_rule(scene: Scene) -> None:
    """Another process just switched it on; this one has not heard yet."""
    assert (
        await scene.other.patch(SETTINGS, json=settings_patch({RULE: False} | PASSWORD))
    ).status_code == 200
    await scene.sql("UPDATE instance_settings SET value = 'true' WHERE key = :k", k=RULE)
    assert instance_settings.effective().user_restore_second_approver is False
    assert (await scene.ask()).status_code == 202
    assert not await scene.is_back()


# --- the mail ------------------------------------------------------------------------


async def test_the_mail_names_nobody(scene: Scene, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "public_url", PUBLIC_URL)
    await scene.sql(
        "UPDATE users SET email = 'o@example.org', display_name = 'CANARY-O' WHERE id = :u",
        u=scene.other_user.id,
    )
    await scene.sql("UPDATE user_deletions SET display_name = 'CANARY-A'")
    prefs = f"{API}/notifications/preferences/email"
    r = await scene.other.patch(prefs, json={"kinds": {"user_restore.requested": True}})
    assert r.status_code == 200, r.text
    async with smtp_server() as inbox:
        await set_up_mail(scene.db, inbox.port)
        await scene.asked()
        assert await mail_outbox.deliver() == 1
        (got,) = inbox.mails
        assert f"{PUBLIC_URL}/team?tab=deleted" in got.body
        whole = f"{got.subject}\n{got.body}".lower()
        for word in ("canary", "ann", "asker", "test user", str(scene.ann.id)):
            assert word not in whole, word
        # Withdrawn before it is sent: there is nothing left to say.
        assert (await scene.withdraw()).status_code == 204
        await scene.asked()
        assert (await scene.withdraw()).status_code == 204
        assert await mail_outbox.deliver() == 0


# --- at the same time ----------------------------------------------------------------


async def _in_turn(
    first: Awaitable[Any], second: Awaitable[Any], *, blocked: uuid.UUID | None = None
) -> tuple[Any, Any]:
    """Both are under way, waiting for the accounts in this order, when they are let go.
    ``blocked``: only that account is held meanwhile."""
    engine = create_async_engine(TEST_DATABASE_URL, poolclass=NullPool)
    waiting = (
        "SELECT count(*) FROM pg_stat_activity "
        "WHERE datname = current_database() AND wait_event_type = 'Lock'"
    )
    try:
        async with engine.connect() as blocker, engine.connect() as monitor:
            tx = await blocker.begin()
            held = select(User.id).with_for_update()
            await blocker.execute(held if blocked is None else held.where(User.id == blocked))
            tasks: list[asyncio.Future[Any]] = []
            for call in (first, second):
                tasks.append(asyncio.ensure_future(call))
                deadline = time.monotonic() + 15
                while (await monitor.execute(text(waiting))).scalar_one() < len(tasks):
                    await monitor.rollback()
                    assert time.monotonic() < deadline, "never queued on the lock"
                    await asyncio.sleep(0.02)
                await monitor.rollback()
            await tx.rollback()
            a, b = await asyncio.gather(*tasks)
            return a, b
    finally:
        await engine.dispose()


@pytest.mark.parametrize("approval_first", [True, False])
@pytest.mark.parametrize("rival", ["approve", "reject", "withdraw", "purge", "expire"])
async def test_a_request_ends_once(scene: Scene, rival: str, approval_first: bool) -> None:
    request = await scene.asked()
    third = await scene.client_for(await scene.make_user("third", role="admin"))

    def against() -> Awaitable[Any]:
        match rival:
            case "approve":
                return scene.approve(request, third)
            case "reject":
                return scene.reject(request, third)
            case "withdraw":
                return scene.withdraw()
            case "purge":
                return third.post(f"{scene.url}/purge", json=PASSWORD)
            case _:
                return user_deletion.sweep(now=scene.clock.now() + timedelta(hours=72))

    if approval_first:
        approval, other = await _in_turn(scene.approve(request), against())
    else:
        other, approval = await _in_turn(against(), scene.approve(request))

    # Who came first wins, whole; the other one finds nothing to do.
    ended = await scene.ended()
    assert len(ended) == 1, ended
    restored = await audit_events(scene.db, "user.restored")
    kept = await one(scene.db, "SELECT count(*) FROM user_deletions")
    won = approval.status_code == 200
    if rival != "expire":  # the sweep does not wait for the accounts of administrators
        assert won == approval_first, approval.text
    if won:
        assert ended[0][:2] == ("user.restore_approved", "other")
        assert await scene.is_back() and len(restored) == 1 and kept == 0
        if rival != "expire":
            assert (other.status_code, code(other)) == (404, "user_deletion_not_found")
    else:
        if rival != "expire":
            assert other.status_code in (200, 204), other.text
        assert approval.status_code == 404, approval.text
        assert await scene.is_back() == (rival == "approve") == (len(restored) == 1)
        assert kept == (0 if rival in ("approve", "purge") else 1)
        assert "temporary_password" not in approval.text


async def test_two_requests_at_once_make_one(scene: Scene) -> None:
    found = await _in_turn(scene.ask(), scene.ask(scene.other))
    assert [r.status_code for r in found] == [202, 409]
    assert code(found[1]) == "restore_request_pending"
    assert await one(scene.db, "SELECT count(*) FROM user_restore_requests") == 1


async def test_who_asked_is_deactivated_as_it_is_approved(scene: Scene) -> None:
    """Whichever comes first, the approval sees the rights of that moment."""
    request = await scene.asked()
    third = await scene.client_for(await scene.make_user("third", role="admin"))
    closing = third.patch(f"{API}/users/{scene.asker_user.id}", json={"is_active": False})
    closed, approval = await _in_turn(closing, scene.approve(request))
    assert closed.status_code == 200, closed.text
    assert (approval.status_code, code(approval)) == (409, "restore_request_void")
    assert not await scene.is_back()


async def test_a_purge_ends_the_request(scene: Scene) -> None:
    """One person is enough for it: nobody gains anything."""
    await scene.asked()
    r = await scene.other.post(f"{scene.url}/purge", json=PASSWORD)
    assert r.status_code == 204, r.text
    ((action, actor, details),) = await scene.ended()
    assert (action, actor, details["reason"]) == ("user.restore_voided", "other", "purged")
    (note,) = await scene.told(scene.asker)
    assert note["params"] == {"status": "void", "actor_name": "Test User"}
    assert note["link"] is None


@pytest.mark.parametrize("change", ["edit", "delete"])
async def test_a_change_and_a_reset_of_one_user_do_not_wait_for_each_other(
    scene: Scene, change: str
) -> None:
    """The reset holds the user and waits for its author, a manager. A change that locked the
    managers first and the user after them would wait for the reset: a deadlock."""
    first, last = sorted((scene.asker_user, scene.other_user), key=lambda u: u.id)
    for _ in range(200):
        user = await scene.make_user(role="reader")
        if user.id < first.id:
            break
    else:
        pytest.skip("no account comes before the managers")
    changer, resetter = await scene.client_for(first), await scene.client_for(last)
    url = f"{API}/users/{user.id}"
    changing = (
        changer.patch(url, json={"display_name": "Changed"})
        if change == "edit"
        else changer.post(f"{url}/delete", json=PASSWORD)
    )
    reset = resetter.post(f"{url}/reset-password", json={"password": "a temporary phrase"})
    a, b = await _in_turn(changing, reset, blocked=last.id)
    assert a.status_code in (200, 204), a.text
    # A deletion closes the account first and removes it after: the reset may come between.
    assert b.status_code == 200 or (change == "delete" and b.status_code == 404), b.text
    if change == "delete":
        gone = "SELECT deleted_at IS NOT NULL AND NOT is_active FROM users WHERE id = :u"
        assert await one(scene.db, gone, u=user.id)


# --- rights read under the locks -----------------------------------------------------


def _demoted_before_the_lock(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, module: Any, role: uuid.UUID
) -> None:
    """``other`` gets ``role`` after the request was let in, before the accounts are held."""
    original = module.hold_managers

    async def hold(*args: Any) -> Any:
        await scene.sql(
            "UPDATE users SET role_id = :r WHERE id = :u", r=role, u=scene.other_user.id
        )
        return await original(*args)

    monkeypatch.setattr(module, "hold_managers", hold)


@pytest.mark.parametrize("method", ["PUT", "DELETE"])
async def test_the_rule_is_not_changed_with_lost_permissions(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    if method == "DELETE":
        assert (
            await scene.asker.patch(SETTINGS, json=settings_patch({RULE: False} | PASSWORD))
        ).status_code == 200
    stored = "SELECT count(*) FROM instance_settings WHERE key = :k"
    before = await one(scene.db, stored, k=RULE)
    # Still manages settings and users, but no longer everything.
    almost = sorted(ALL_PERMISSIONS - {"audit.read"})
    lesser = (await scene.make_user(permissions=almost)).role_id
    _demoted_before_the_lock(scene, monkeypatch, settings_routes, lesser)
    if method == "PUT":
        r = await scene.other.patch(SETTINGS, json=settings_patch({RULE: False} | PASSWORD))
    else:
        r = await scene.other.post(f"{SETTINGS}/{RULE}/reset", json=PASSWORD)
    assert (r.status_code, code(r)) == (403, "insufficient_privilege")
    assert await one(scene.db, stored, k=RULE) == before


async def test_no_purge_with_lost_permissions(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    lesser = (await scene.make_user(permissions=["users.manage"])).role_id
    _demoted_before_the_lock(scene, monkeypatch, users_routes, lesser)
    r = await scene.other.post(f"{scene.url}/purge", json=PASSWORD)
    assert (r.status_code, code(r)) == (403, "insufficient_privilege")
    assert await one(scene.db, "SELECT count(*) FROM user_deletions") == 1
    assert await audit_events(scene.db, "user.purged") == []


@pytest.mark.parametrize("step", ["had", "given", "approval"])
async def test_the_roles_are_those_of_the_database(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    """A role the session read before the locks gained a permission the desk lacks."""
    editor = await one(scene.db, "SELECT permissions FROM roles WHERE name = 'editor'")
    desk = await scene.client_for(await scene.make_user(permissions=["users.manage", *editor]))
    given = (await scene.make_user(permissions=["sessions.use"])).role_id
    changed = scene.ann.role_id if step == "had" else given
    request = await scene.asked(role_id=str(given)) if step == "approval" else ""
    original = user_deletion.hold_kept
    read: list[Any] = []

    async def hold_kept(db: AsyncSession, user_id: uuid.UUID) -> Any:
        found = await original(db, user_id)
        read.append(await db.get(Role, changed))
        await scene.sql(
            "UPDATE roles SET permissions = permissions || '{audit.read}' WHERE id = :r",
            r=changed,
        )
        return found

    monkeypatch.setattr(user_deletion, "hold_kept", hold_kept)
    if step == "approval":
        r = await scene.approve(request, desk)
    else:
        r = await scene.ask(desk, **({"role_id": str(given)} if step == "given" else {}))
    assert (r.status_code, code(r)) == (403, "insufficient_privilege")
    assert not await scene.is_back()


# --- the rule, changed twice at once -------------------------------------------------


async def test_what_the_rule_was_is_read_under_the_lock(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Somebody switched it off just before it is stored as on: that is a change, told."""
    original = deps.hold_managers

    async def hold(*args: Any) -> Any:
        await scene.sql("INSERT INTO instance_settings (key, value) VALUES (:k, 'false')", k=RULE)
        return await original(*args)

    monkeypatch.setattr(settings_routes, "hold_managers", hold)
    r = await scene.other.patch(SETTINGS, json=settings_patch({RULE: True} | PASSWORD))
    assert r.status_code == 200, r.text
    (event,) = await audit_events(scene.db, "settings.updated")
    assert event.details == {"changes": [{"key": RULE, "before": False, "after": True}]}
    assert [n["params"]["status"] for n in await scene.told(scene.asker)] == ["on"]


async def test_a_value_that_stopped_being_the_stored_one_needs_the_proof(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Sent as it was, it needed none; meanwhile the rule was switched on again."""
    assert (
        await scene.other.patch(SETTINGS, json=settings_patch({RULE: False} | PASSWORD))
    ).status_code == 200
    original = deps.hold_account

    async def hold(*args: Any) -> Any:
        await scene.sql("UPDATE instance_settings SET value = 'true' WHERE key = :k", k=RULE)
        return await original(*args)

    monkeypatch.setattr(settings_routes, "hold_account", hold)
    reader = await scene.client_for(await scene.make_user(permissions=["settings.manage"]))
    r = await reader.patch(
        SETTINGS, json=settings_patch({RULE: False, "currency": "USD"} | PASSWORD)
    )
    assert (r.status_code, code(r)) == (403, "insufficient_privilege")
    r = await scene.other.patch(SETTINGS, json=settings_patch({RULE: False, "currency": "USD"}))
    assert (r.status_code, code(r)) == (403, "invalid_password")
    value = "SELECT value FROM instance_settings WHERE key = :k"
    assert await one(scene.db, value, k=RULE) is True
    assert await one(scene.db, "SELECT count(*) FROM instance_settings WHERE key = 'currency'") == 0
    assert len(await audit_events(scene.db, "settings.updated")) == 1


# --- who is told nothing -------------------------------------------------------------


async def test_a_withdrawal_does_not_tell_whether_there_is_a_request(scene: Scene) -> None:
    desk = await scene.client_for(await scene.make_user(permissions=["users.manage"]))

    async def answer(c: AsyncClient) -> tuple[int, Any]:
        r = await scene.withdraw(c)
        return r.status_code, r.json()

    without = await answer(desk)
    assert without[0] == 404 and without[1]["detail"]["code"] == "restore_request_not_found"
    await scene.asked()
    assert await answer(desk) == without
    # Nor by ending one whose time is over.
    await scene.sql("UPDATE user_restore_requests SET expires_at = '2000-01-01'")
    assert await answer(desk) == without
    assert await scene.ended() == []


async def test_who_lost_the_rights_still_withdraws(scene: Scene) -> None:
    await scene.asked()
    await _lacks_one_of_the_role(scene)
    assert (await scene.withdraw()).status_code == 204
    assert [e[:2] for e in await scene.ended()] == [("user.restore_withdrawn", "asker")]
    # With no request of their own, they are as anybody else.
    r = await scene.withdraw()
    assert (r.status_code, code(r)) == (404, "restore_request_not_found")


# --- the notice cannot be silenced ---------------------------------------------------


async def test_the_notice_of_a_change_cannot_be_switched_off(scene: Scene) -> None:
    kind = "user_restore.rule_changed"
    prefs = f"{API}/notifications/preferences"
    r = await scene.asker.patch(prefs, json={kind: False, "provider.down": False})
    assert (r.status_code, code(r)) == (422, "notification_always_on")
    assert (await scene.asker.get(prefs)).json()["provider.down"] is True
    # The whole map, as the page sends it, is fine.
    assert (await scene.asker.patch(prefs, json={kind: True})).status_code == 200
    # Not even by a switch stored before.
    await scene.sql("UPDATE notification_preferences SET enabled = false")
    assert (await scene.asker.get(prefs)).json()[kind] is True
    assert (
        await scene.other.patch(SETTINGS, json=settings_patch({RULE: False} | PASSWORD))
    ).status_code == 200
    assert [n["kind"] for n in await scene.told(scene.asker)] == [kind]


async def test_the_notice_can_be_mailed_without_names(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "public_url", PUBLIC_URL)
    await scene.sql("UPDATE users SET email = username || '@example.org', display_name = 'CANARY'")
    prefs = f"{API}/notifications/preferences/email"
    r = await scene.asker.patch(prefs, json={"kinds": {"user_restore.rule_changed": True}})
    assert r.status_code == 200, r.text
    async with smtp_server() as inbox:
        await set_up_mail(scene.db, inbox.port)
        r = await scene.other.patch(SETTINGS, json=settings_patch({RULE: False} | PASSWORD))
        assert r.status_code == 200, r.text
        assert await mail_outbox.deliver() == 1
        (got,) = inbox.mails
        assert f"{PUBLIC_URL}/notifications" in got.body
        assert "CANARY" not in f"{got.subject}{got.body}"
        # Who does not manage users any more is told nothing.
        assert (
            await scene.other.post(f"{SETTINGS}/{RULE}/reset", json=PASSWORD)
        ).status_code == 204
        scene.clock.advance(timedelta(hours=1))
        await _demoted(scene)
        assert await mail_outbox.deliver() == 0


# --- a code works once ---------------------------------------------------------------


async def test_a_code_stays_used_when_the_request_fails(scene: Scene) -> None:
    user = await scene.make_user("mfa", role="admin", mfa=True)
    mfa = await scene.client_for(user)
    proof = {"current_password": None, "mfa_code": code_for(secret_of(user), scene.clock)}
    r = await scene.ask(mfa, username="other", **proof)
    assert (r.status_code, code(r)) == (409, "username_taken")
    r = await scene.ask(mfa, **proof)
    assert (r.status_code, code(r)) == (403, "invalid_mfa_code")
    assert await one(scene.db, "SELECT count(*) FROM user_restore_requests") == 0
    assert await audit_events(scene.db, "user.restore_requested") == []

    # Nothing else of the failed request is kept.
    scene.clock.advance(timedelta(minutes=1))
    proof = {"mfa_code": code_for(secret_of(user), scene.clock)}
    url = f"{API}/users/{scene.other_user.id}/reset-password"
    r = await mfa.post(url, json=proof | {"password": "short"})
    assert (r.status_code, code(r)) == (400, "password_policy")
    r = await mfa.post(url, json=proof | {"password": "a temporary phrase"})
    assert (r.status_code, code(r)) == (403, "invalid_mfa_code")
    assert (await scene.other.get(f"{API}/auth/me")).status_code == 200


def test_the_default_asks_for_two_people() -> None:
    assert get_settings().user_restore_second_approver is True
    assert DEFAULT_PASSWORD == PASSWORD["current_password"]
