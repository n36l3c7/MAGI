"""The floor: one writer at a time. Taken by drafting or posting, renewed by drafting,
lapsing after the idle time (on the test clock), released by clearing the draft or when
the answer ends, taken back by the owner. Negative cases: a second writer is refused, a
reader cannot draft, nobody but the owner takes the floor, drafts are rate limited, a
holder who loses the write level loses the floor."""

from datetime import timedelta
from typing import Any

import anyio
import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.clock import FakeClock
from magi.casper.models import User
from magi.config import get_settings
from tests.conftest import AuthHeaders, ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.live_helpers import API, live, wait_for
from tests.sse_driver import parse_sse
from tests.test_live_channel import invite, named, new_session

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _setup(fake_provider: FakeProvider, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "chat_heartbeat_seconds", 0.05)


def code(r: Any) -> str:
    return str(r.json()["detail"]["code"])


async def draft(c: AsyncClient, sid: str, text_: str = "typing") -> Any:
    return await c.put(f"{API}/sessions/{sid}/draft", json={"text": text_})


async def floor_row(db: AsyncSession, sid: str) -> tuple[Any, Any]:
    row = (
        await db.execute(
            text("SELECT floor_user_id, floor_expires_at FROM sessions WHERE id = :s"),
            {"s": sid},
        )
    ).one()
    await db.commit()
    return row[0], row[1]


@pytest.fixture
async def room(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> tuple[dict[str, User], dict[str, AsyncClient], str]:
    users = {
        "owner": await named(make_user, db_session, "owner"),
        "alice": await named(make_user, db_session, "alice"),
        "bob": await named(make_user, db_session, "bob"),
        "reader": await named(make_user, db_session, "reader"),
    }
    clients = {k: await client_for(u) for k, u in users.items()}
    sid = await new_session(clients["owner"])
    await invite(clients["owner"], sid, users["alice"], "write")
    await invite(clients["owner"], sid, users["bob"], "write")
    await invite(clients["owner"], sid, users["reader"], "read")
    return users, clients, sid


Room = tuple[dict[str, User], dict[str, AsyncClient], str]


async def test_concurrent_drafts_exactly_one_takes_the_floor(
    room: Room, db_session: AsyncSession
) -> None:
    users, clients, sid = room
    results: dict[str, Any] = {}

    async def go(name: str) -> None:
        results[name] = await draft(clients[name], sid, f"{name} typing")

    for _ in range(3):
        results.clear()
        async with anyio.create_task_group() as tg:
            tg.start_soon(go, "alice")
            tg.start_soon(go, "bob")
        statuses = sorted(r.status_code for r in results.values())
        assert statuses == [204, 409], {k: r.text for k, r in results.items()}
        winner = next(k for k, r in results.items() if r.status_code == 204)
        loser = next(k for k, r in results.items() if r.status_code == 409)
        detail = results[loser].json()["detail"]
        assert detail["code"] == "floor_taken"
        assert detail["holder_id"] == str(users[winner].id)
        assert detail["holder_display_name"] == winner.capitalize()
        assert (await floor_row(db_session, sid))[0] == users[winner].id
        # The holder renews; the other is still refused.
        assert (await draft(clients[winner], sid)).status_code == 204
        assert (await draft(clients[loser], sid)).status_code == 409
        r = await clients[winner].delete(f"{API}/sessions/{sid}/draft")
        assert r.status_code == 204
        assert await floor_row(db_session, sid) == (None, None)


async def test_idle_floor_lapses_on_the_clock_and_is_announced(
    app: Any, room: Room, auth_headers: AuthHeaders, clock: FakeClock, db_session: AsyncSession
) -> None:
    users, clients, sid = room
    async with live(app) as stream:
        watcher = await stream.open(sid, await auth_headers(users["reader"]))
        assert (await draft(clients["alice"], sid, "half a question")).status_code == 204
        held = await wait_for(watcher, "floor", lambda d: d["holder_id"] is not None)
        expected = clock.now() + timedelta(seconds=get_settings().floor_idle_seconds)
        assert held["expires_at"] == expected.isoformat()
        assert (await draft(clients["bob"], sid)).status_code == 409

        clock.advance(timedelta(seconds=get_settings().floor_idle_seconds + 1))
        # Announced at the next check, with the abandoned draft cleared.
        await wait_for(watcher, "floor", lambda d: d["holder_id"] is None, count=2)
        await wait_for(watcher, "draft", lambda d: d["text"] == "")
        assert await floor_row(db_session, sid) == (None, None)
        assert (await draft(clients["bob"], sid)).status_code == 204


async def test_lapsed_floor_is_free_even_before_it_is_announced(
    room: Room, clock: FakeClock
) -> None:
    users, clients, sid = room
    assert (await draft(clients["alice"], sid)).status_code == 204
    clock.advance(timedelta(seconds=get_settings().floor_idle_seconds))
    assert (await draft(clients["bob"], sid)).status_code == 204


async def test_owner_takes_the_floor_back(
    app: Any, room: Room, auth_headers: AuthHeaders, db_session: AsyncSession
) -> None:
    users, clients, sid = room
    async with live(app) as stream:
        watcher = await stream.open(sid, await auth_headers(users["reader"]))
        assert (await draft(clients["alice"], sid, "unfinished")).status_code == 204
        await wait_for(watcher, "draft", lambda d: d["text"] == "unfinished")
        for name in ("alice", "bob", "reader"):
            r = await clients[name].post(f"{API}/sessions/{sid}/floor/take")
            assert r.status_code == 403 and code(r) == "not_session_owner"
        r = await clients["owner"].post(f"{API}/sessions/{sid}/floor/take")
        assert r.status_code == 204
        taken = await wait_for(watcher, "floor", lambda d: d["holder_id"] == str(users["owner"].id))
        assert taken["holder_display_name"] == "Owner"
        cleared = await wait_for(watcher, "draft", lambda d: d["text"] == "")
        assert cleared == {"author_id": str(users["alice"].id), "text": ""}
        r = await draft(clients["alice"], sid)
        assert r.status_code == 409 and r.json()["detail"]["holder_id"] == str(users["owner"].id)
        # Posting is refused too while someone else holds the floor.
        r = await clients["alice"].post(f"{API}/sessions/{sid}/messages", json={"content": "q"})
        assert r.status_code == 409 and code(r) == "floor_taken"
        assert (await floor_row(db_session, sid))[0] == users["owner"].id


async def test_who_may_draft(
    room: Room, make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    users, clients, sid = room
    r = await draft(clients["reader"], sid)
    assert r.status_code == 403 and code(r) == "session_read_only"
    no_perm = await make_user("noperm", permissions=["sessions.use", "documents.read_shared"])
    await invite(clients["owner"], sid, no_perm, "write")
    r = await draft(await client_for(no_perm), sid)
    assert r.status_code == 403 and code(r) == "session_read_only"
    outsider = await client_for(await make_user("boss", role="admin"))
    for call in (
        outsider.put(f"{API}/sessions/{sid}/draft", json={"text": "x"}),
        outsider.delete(f"{API}/sessions/{sid}/draft"),
        outsider.post(f"{API}/sessions/{sid}/floor/take"),
    ):
        r = await call
        assert r.status_code == 404 and code(r) == "session_not_found"
    assert await floor_row(db_session, sid) == (None, None)
    # Clearing a draft one does not have is harmless.
    assert (await clients["reader"].delete(f"{API}/sessions/{sid}/draft")).status_code == 204


async def test_drafts_are_rate_limited(room: Room, monkeypatch: pytest.MonkeyPatch) -> None:
    users, clients, sid = room
    monkeypatch.setattr(get_settings(), "draft_min_interval_ms", 60_000)
    assert (await draft(clients["alice"], sid)).status_code == 204
    r = await draft(clients["alice"], sid)
    assert r.status_code == 429 and code(r) == "draft_rate_limited"


async def test_answer_keeps_the_floor_until_it_ends(
    app: Any,
    room: Room,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    clock: FakeClock,
) -> None:
    users, clients, sid = room
    fake_provider.hang_after = 1
    async with live(app) as stream:
        watcher = await stream.open(sid, await auth_headers(users["reader"]))
        post = stream.post(sid, await auth_headers(users["alice"]), "question")
        with anyio.fail_after(5):
            await fake_provider.started.wait()
        held = await wait_for(watcher, "floor", lambda d: d["holder_id"] == str(users["alice"].id))
        assert held["expires_at"] is None
        # Nobody drafts or takes the floor while the answer streams, whatever the time.
        clock.advance(timedelta(seconds=get_settings().floor_idle_seconds * 3))
        await anyio.sleep(0.12)
        for name in ("alice", "bob"):
            r = await draft(clients[name], sid)
            assert r.status_code == 409 and code(r) == "stream_in_progress"
        r = await clients["owner"].post(f"{API}/sessions/{sid}/floor/take")
        assert r.status_code == 409 and code(r) == "stream_in_progress"
        # Clearing the draft does not drop the answer's hold.
        assert (await clients["alice"].delete(f"{API}/sessions/{sid}/draft")).status_code == 204
        assert (await floor_row(db_session, sid))[0] == users["alice"].id
        fake_provider.release.set()
        with anyio.fail_after(5):
            await post.finished.wait()
        await wait_for(watcher, "floor", lambda d: d["holder_id"] is None, count=2)
    assert parse_sse(bytes(post.body))[-1][0] == "done"
    assert await floor_row(db_session, sid) == (None, None)
    assert (await draft(clients["bob"], sid)).status_code == 204


async def test_holder_who_loses_write_loses_the_floor(
    app: Any, room: Room, auth_headers: AuthHeaders, db_session: AsyncSession
) -> None:
    users, clients, sid = room
    async with live(app) as stream:
        watcher = await stream.open(sid, await auth_headers(users["reader"]))
        assert (await draft(clients["alice"], sid, "mine")).status_code == 204
        await wait_for(watcher, "floor", lambda d: d["holder_id"] == str(users["alice"].id))
        await invite(clients["owner"], sid, users["alice"], "read")
        await wait_for(watcher, "floor", lambda d: d["holder_id"] is None, count=2)
        await wait_for(watcher, "draft", lambda d: d["text"] == "")
    assert await floor_row(db_session, sid) == (None, None)
    assert (await draft(clients["bob"], sid)).status_code == 204


async def test_stale_hold_without_an_answer_is_free(room: Room, db_session: AsyncSession) -> None:
    """A hold for an answer left behind by a crash does not block anybody."""
    users, clients, sid = room
    await db_session.execute(
        text("UPDATE sessions SET floor_user_id = :u, floor_expires_at = NULL WHERE id = :s"),
        {"u": users["alice"].id, "s": sid},
    )
    await db_session.commit()
    assert (await draft(clients["bob"], sid)).status_code == 204
    r = await clients["bob"].post(f"{API}/sessions/{sid}/messages", json={"content": "q"})
    assert r.status_code == 200 and parse_sse(r.content)[-1][0] == "done"
    assert await floor_row(db_session, sid) == (None, None)
