"""``GET /notifications/stream``: a user's own changes, after commit, as ids and counts.
Negative cases: never anybody else's, nothing for a rollback, the end on revocation."""

import uuid
from datetime import timedelta
from typing import Any

import anyio
import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import live as live_module
from magi.casper import notification_stream, notify
from magi.casper.clock import FakeClock
from magi.config import get_settings
from tests.conftest import DEFAULT_PASSWORD, AuthHeaders, ClientFor, MakeUser
from tests.live_helpers import Live, live, names, of, wait_closed, wait_for
from tests.sse_driver import StreamCall, run_request, wait_until

pytestmark = pytest.mark.integration

API = "/api/v1"
NOTES = f"{API}/notifications"


@pytest.fixture(autouse=True)
def _setup(monkeypatch: pytest.MonkeyPatch, fake_provider: Any) -> None:
    monkeypatch.setattr(get_settings(), "chat_heartbeat_seconds", 0.1)


async def listen(room: Live, headers: dict[str, str]) -> StreamCall:
    call = StreamCall()
    room.calls.append(call)

    async def run() -> None:
        await run_request(room.app, "GET", f"{NOTES}/stream", headers=headers, call=call)

    room.tg.start_soon(run)
    with anyio.fail_after(5):
        await wait_until(lambda: b"notifications.sync" in call.body or call.finished.is_set())
    return call


async def sql(db: AsyncSession, statement: str, **params: Any) -> None:
    await db.execute(text(statement), params)
    await db.commit()


async def ids(c: AsyncClient) -> list[str]:
    return [i["id"] for i in (await c.get(NOTES)).json()["items"]]


async def test_changes_reach_their_owner_and_nobody_else(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    db_session: AsyncSession,
) -> None:
    boss = await make_user("boss", role="admin")
    other = await make_user("other", role="editor")
    c = await client_for(boss)
    async with live(app) as room:
        mine = await listen(room, await auth_headers(boss))
        again = await listen(room, await auth_headers(boss))
        theirs = await listen(room, await auth_headers(other))
        assert mine.headers["content-type"].startswith("text/event-stream")
        assert of(mine, "notifications.sync") == [{"unread": 0}]

        await notify.provider_down(db_session, provider_id="local")
        await notify.provider_down(db_session, provider_id="claude")
        await anyio.sleep(0.05)
        assert "notifications.created" not in names(mine)  # not committed yet
        await db_session.commit()
        for call in (mine, again):
            created = await wait_for(call, "notifications.created")
            assert created["unread"] == 2 and set(created) == {"ids", "unread"}
        listed = await ids(c)
        assert sorted(created["ids"]) == sorted(listed)

        assert (await c.post(f"{NOTES}/{listed[0]}/read")).status_code == 204
        assert await wait_for(mine, "notifications.read") == {"ids": [listed[0]], "unread": 1}
        assert (await c.post(f"{NOTES}/read-all")).status_code == 204
        read = await wait_for(mine, "notifications.read", count=2)
        assert read == {"ids": [listed[1]], "unread": 0}
        assert (await c.delete(f"{NOTES}/{listed[0]}")).status_code == 204
        assert await wait_for(mine, "notifications.deleted") == {"ids": [listed[0]], "unread": 0}
        await wait_for(again, "notifications.deleted")
        await anyio.sleep(0.25)  # a couple of heartbeats
        # The other user heard nothing but their own count and keep-alives.
        assert theirs.events == [("notifications.sync", {"unread": 0})]
        assert b": keep-alive" in theirs.body
        for item in listed:
            assert item.encode() not in theirs.body
    # The streams are gone from the hub.
    assert notification_stream.hub.open_streams(boss.id) == 0


async def test_a_rollback_publishes_nothing(
    app: Any, make_user: MakeUser, auth_headers: AuthHeaders, db_session: AsyncSession
) -> None:
    boss = await make_user("boss", role="admin")
    async with live(app) as room:
        call = await listen(room, await auth_headers(boss))
        await notify.provider_down(db_session, provider_id="local")
        await db_session.rollback()

        async def fails() -> None:
            await notify.provider_down(db_session, provider_id="claude")
            raise RuntimeError

        async def works() -> None:
            await notify.provider_down(db_session, provider_id="openai")

        # A failed savepoint is dropped, the rest of the transaction is published once,
        # at the real commit.
        await notify.guarded(db_session, "x", fails)
        await notify.guarded(db_session, "y", works)
        await anyio.sleep(0.05)
        assert names(call) == ["notifications.sync"]
        await db_session.commit()
        created = await wait_for(call, "notifications.created")
        assert len(created["ids"]) == 1 and created["unread"] == 1


async def test_rows_deleted_with_their_target_are_caught_by_the_heartbeat(
    app: Any, make_user: MakeUser, auth_headers: AuthHeaders, db_session: AsyncSession
) -> None:
    boss = await make_user("boss", role="admin")
    await notify.provider_down(db_session, provider_id="local")
    await db_session.commit()
    async with live(app) as room:
        call = await listen(room, await auth_headers(boss))
        assert of(call, "notifications.sync") == [{"unread": 1}]
        await db_session.execute(text("DELETE FROM notifications"))
        await db_session.commit()
        assert await wait_for(call, "notifications.sync", count=2) == {"unread": 0}


@pytest.mark.parametrize("how", ["logout", "deactivated", "role_emptied"])
async def test_the_stream_ends_when_access_does(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    db_session: AsyncSession,
    how: str,
) -> None:
    user = await make_user("leaver", permissions=["sessions.use"])
    headers = await auth_headers(user)
    async with live(app) as room:
        call = await listen(room, headers)
        if how == "logout":
            await run_request(app, "POST", f"{API}/auth/logout", headers=headers)
        elif how == "deactivated":
            await db_session.execute(text("UPDATE users SET is_active = false"))
        else:
            await db_session.execute(
                text("UPDATE roles SET permissions = '{}' WHERE id = :r"), {"r": user.role_id}
            )
        await db_session.commit()
        await wait_closed(call)
    assert names(call)[-1] == "revoked"
    assert notification_stream.hub.open_streams(user.id) == 0


async def test_an_api_key_may_listen_until_it_is_revoked(
    app: Any, make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    boss = await make_user("boss", role="admin")
    c = await client_for(boss)
    body = {"name": "k", "expires_in_days": 5, "current_password": DEFAULT_PASSWORD}
    key = (await c.post(f"{API}/api-keys", json=body)).json()
    async with live(app) as room:
        call = await listen(room, {"Authorization": f"Bearer {key['key']}"})
        assert call.status == 200
        await notify.provider_down(db_session, provider_id="local")
        await db_session.commit()
        await wait_for(call, "notifications.created")
        assert (await c.delete(f"{API}/api-keys/{key['id']}")).status_code == 204
        await wait_closed(call)
    assert names(call)[-1] == "revoked"


@pytest.mark.parametrize("how", ["must_change_password", "role_mfa", "global_mfa"])
async def test_the_stream_ends_when_the_login_becomes_restricted(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    db_session: AsyncSession,
    how: str,
) -> None:
    user = await make_user("limited", permissions=["sessions.use"])
    async with live(app) as room:
        call = await listen(room, await auth_headers(user))
        if how == "must_change_password":
            await sql(
                db_session, "UPDATE users SET must_change_password = true WHERE id = :u", u=user.id
            )
        elif how == "role_mfa":
            await sql(
                db_session, "UPDATE roles SET mfa_required = true WHERE id = :r", r=user.role_id
            )
        else:
            admin = await client_for(await make_user("boss", role="admin", mfa=True))
            r = await admin.put(f"{API}/settings/security", json={"mfa_required_for_all": True})
            assert r.status_code == 200, r.text
        await wait_closed(call)
        # Nothing about later notifications.
        size = len(call.body)
        await notify.provider_down(db_session, provider_id="local")
        await db_session.commit()
        assert len(call.body) == size
    assert names(call)[-1] == "revoked"


@pytest.mark.parametrize("how", ["expired", "key_permission", "scope"])
async def test_a_key_stream_ends_when_the_key_is_no_longer_good(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    clock: FakeClock,
    how: str,
) -> None:
    role = {"sessions.use", "providers.manage", "api_keys.use", "documents.read_shared"}
    user = await make_user("keyed", permissions=sorted(role))
    body: dict[str, Any] = {
        "name": "k",
        "expires_in_days": 5,
        "current_password": DEFAULT_PASSWORD,
        # Narrower than its owner: it hears of the same ids, never of what they show.
        "scopes": ["sessions.use"],
    }
    r = await (await client_for(user)).post(f"{API}/api-keys", json=body)
    assert r.status_code == 201, r.text
    async with live(app) as room:
        call = await listen(room, {"Authorization": f"Bearer {r.json()['key']}"})
        assert call.status == 200
        await notify.provider_down(db_session, provider_id="local")
        await db_session.commit()
        created = await wait_for(call, "notifications.created")
        assert set(created) == {"ids", "unread"} and "revoked" not in names(call)
        if how == "expired":
            clock.advance(timedelta(days=6))
        else:
            lost = "api_keys.use" if how == "key_permission" else "sessions.use"
            await sql(
                db_session,
                "UPDATE roles SET permissions = array_remove(permissions, :p) WHERE id = :r",
                p=lost,
                r=user.role_id,
            )
        await wait_closed(call)
    assert names(call)[-1] == "revoked"
    assert notification_stream.hub.open_streams(user.id) == 0


async def test_refusals_cap_and_shutdown(
    app: Any,
    make_user: MakeUser,
    api_client: AsyncClient,
    auth_headers: AuthHeaders,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert (await api_client.get(f"{NOTES}/stream")).status_code == 401
    monkeypatch.setattr(get_settings(), "live_max_streams_per_user", 2)
    user = await make_user("many")
    async with live(app) as room:
        headers = await auth_headers(user)
        open_ = [await listen(room, headers) for _ in range(2)]
        refused = await listen(room, headers)
        assert refused.status == 429
        assert refused.json["detail"]["code"] == "too_many_live_streams"
        await live_module.shutdown()
        for call in open_:
            await wait_closed(call)
            assert "revoked" not in names(call)


def test_a_slow_stream_falls_back_to_the_count() -> None:
    sub = notification_stream.Subscriber(uuid.uuid4(), uuid.uuid4(), None, FakeClock())
    kept = uuid.uuid4()
    sub.add("created", [kept])
    sub.add("read", [kept])
    sub.add("deleted", [kept])
    assert sub.take() == (False, [("deleted", [str(kept)])])
    sub.add("created", [uuid.uuid4() for _ in range(notification_stream.MAX_PENDING_IDS + 1)])
    assert sub.take() == (True, [])
