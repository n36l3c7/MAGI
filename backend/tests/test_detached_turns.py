"""Answers run on the server: they outlive the asker's request, stop only through the
stop endpoint (the asker or the owner) or on shutdown, and stay alive past the
stale-stream timeout while healthy. Negative cases: another participant may not stop an
answer, an outsider does not learn it exists."""

import uuid
from datetime import timedelta
from functools import partial
from typing import Any

import anyio
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar.registry import registry
from magi.casper import live as live_module
from magi.casper import run_recovery
from magi.casper.clock import FakeClock
from magi.config import get_settings
from tests.conftest import AuthHeaders, ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.live_helpers import API, live, of, wait_closed, wait_for
from tests.sse_driver import wait_until
from tests.test_live_channel import answer_id, invite, named, new_session

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _setup(fake_provider: FakeProvider, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "chat_heartbeat_seconds", 0.05)


async def statuses(db: AsyncSession, sid: str) -> list[tuple[str, str]]:
    rows = (
        await db.execute(
            text("SELECT status, content FROM messages WHERE session_id = :s ORDER BY seq"),
            {"s": sid},
        )
    ).all()
    await db.commit()
    return [(r[0], r[1]) for r in rows]


async def test_participant_disconnects_and_the_answer_reaches_everyone(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    owner_user = await named(make_user, db_session, "owner")
    owner = await client_for(owner_user)
    sid = await new_session(owner)
    alice = await named(make_user, db_session, "alice")
    await invite(owner, sid, alice, "write")
    fake_provider.hang_after = 1
    async with live(app) as room:
        o = await room.open(sid, await auth_headers(owner_user))
        post = room.post(sid, await auth_headers(alice), "question")
        with anyio.fail_after(5):
            await post.first_delta.wait()
        post.disconnect.set()
        await wait_closed(post)
        fake_provider.release.set()
        done = await wait_for(o, "answer.done")
    assert done["status"] == "complete"
    assert "".join(d["text"] for d in of(o, "answer.delta")) == "Hello, world"
    assert await statuses(db_session, sid) == [
        ("complete", "question"),
        ("complete", "Hello, world"),
    ]


async def test_who_may_stop_an_answer(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    owner_user = await named(make_user, db_session, "owner")
    owner = await client_for(owner_user)
    sid = await new_session(owner)
    users = {n: await named(make_user, db_session, n) for n in ("alice", "bob", "reader")}
    await invite(owner, sid, users["alice"], "write")
    await invite(owner, sid, users["bob"], "write")
    await invite(owner, sid, users["reader"], "read")
    clients = {n: await client_for(u) for n, u in users.items()}
    outsider = await client_for(await make_user("boss", role="admin"))

    for stopper in ("alice", "owner"):
        fake_provider.hang_after = 1
        fake_provider.started = anyio.Event()
        async with live(app) as room:
            o = await room.open(sid, await auth_headers(owner_user))
            post = room.post(sid, await auth_headers(users["alice"]), "q")
            with anyio.fail_after(5):
                await post.first_delta.wait()
            mid = await answer_id(db_session, sid)
            path = f"{API}/sessions/{sid}/messages/{mid}/stop"
            for name in ("bob", "reader"):
                r = await clients[name].post(path)
                assert r.status_code == 403, r.text
                assert r.json()["detail"]["code"] == "stop_not_allowed"
            r = await outsider.post(path)
            assert r.status_code == 404 and r.json()["detail"]["code"] == "session_not_found"
            # Ids that are not an answer of this session.
            for other in (uuid.uuid4(), uuid.UUID(str((await statuses_ids(db_session, sid))[-2]))):
                r = await owner.post(f"{API}/sessions/{sid}/messages/{other}/stop")
                assert r.status_code == 404
            assert (await statuses(db_session, sid))[-1][0] == "streaming"

            r = await (owner if stopper == "owner" else clients["alice"]).post(path)
            assert r.status_code == 204, r.text
            mine = str(mid)
            done = await wait_for(o, "answer.done", partial(_is_answer, mine))
            assert done["status"] == "cancelled"
            await wait_closed(post)
        assert (await statuses(db_session, sid))[-1] == ("cancelled", "Hello")
        r = await owner.post(path)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "not_streaming"
    assert fake_provider.streams_closed == 2


def _is_answer(message_id: str, data: Any) -> bool:
    return bool(data["message_id"] == message_id)


async def statuses_ids(db: AsyncSession, sid: str) -> list[str]:
    rows = (
        await db.execute(
            text("SELECT id FROM messages WHERE session_id = :s ORDER BY seq"), {"s": sid}
        )
    ).scalars()
    result = [str(r) for r in rows]
    await db.commit()
    return result


async def test_shutdown_leaves_running_answers_to_be_resumed(
    app: Any,
    clock: FakeClock,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    owner_user = await named(make_user, db_session, "owner")
    owner = await client_for(owner_user)
    sid = await new_session(owner)
    fake_provider.hang_after = 1
    async with live(app) as room:
        o = await room.open(sid, await auth_headers(owner_user))
        post = room.post(sid, await auth_headers(owner_user), "q")
        with anyio.fail_after(5):
            await post.first_delta.wait()
        with anyio.fail_after(10):
            await live_module.shutdown()
        await wait_closed(post)
        await wait_closed(o)
    # The streams end without saying that the answer did: it goes on after the restart.
    assert post.events[-1] == ("delta", {"text": "Hello"})
    assert of(o, "answer.done") == [] and of(o, "answer.error") == []
    assert await statuses(db_session, sid) == [("complete", "q"), ("streaming", "Hello")]
    owner_id = "SELECT instance_id FROM message_runs"
    assert (await db_session.execute(text(owner_id))).scalar_one() is None
    await db_session.commit()
    assert fake_provider.streams_closed == 1
    assert not live_module.manager._running
    # The provider lease was released: invalidating closes the adapter at once.
    await registry.invalidate("local")
    assert fake_provider.aclose_calls == 1
    # The answer still holds the floor, until it ends.
    holder = "SELECT floor_user_id FROM sessions"
    assert (await db_session.execute(text(holder))).scalar_one() == owner_user.id
    await db_session.commit()
    fake_provider.hang_after = None
    assert await run_recovery.sweep(clock) == 1
    with anyio.fail_after(10):
        await wait_until(lambda: not live_module.manager._running)
    assert (await statuses(db_session, sid))[-1] == ("complete", "Hello, world")
    assert (await db_session.execute(text(holder))).scalar_one() is None


async def test_a_healthy_answer_outlives_the_stale_timeout(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    clock: FakeClock,
) -> None:
    """The stale-stream expiry stays as a safety net and never closes a running answer:
    the turn touches its row on every heartbeat, whoever listens."""
    owner_user = await named(make_user, db_session, "owner")
    owner = await client_for(owner_user)
    sid = await new_session(owner)
    fake_provider.hang_after = 1
    async with live(app) as room:
        post = room.post(sid, await auth_headers(owner_user), "q")
        with anyio.fail_after(5):
            await post.first_delta.wait()
        post.disconnect.set()
        await wait_closed(post)
        clock.advance(timedelta(seconds=get_settings().chat_stream_stale_seconds + 5))
        touched = clock.now()

        async def refreshed() -> bool:
            row = (
                await db_session.execute(
                    text(
                        "SELECT updated_at FROM messages WHERE session_id = :s "
                        "AND role = 'assistant'"
                    ),
                    {"s": sid},
                )
            ).scalar_one()
            await db_session.commit()
            return bool(row >= touched)

        with anyio.fail_after(5):
            while not await refreshed():  # noqa: ASYNC110
                await anyio.sleep(0.02)
        # A request that sweeps stale answers leaves this one alone.
        r = await owner.put(f"{API}/sessions/{sid}/draft", json={"text": "x"})
        assert r.status_code == 409 and r.json()["detail"]["code"] == "stream_in_progress"
        assert (await statuses(db_session, sid))[-1][0] == "streaming"
        fake_provider.release.set()
        with anyio.fail_after(5):
            while live_module.manager._running:  # noqa: ASYNC110
                await anyio.sleep(0.01)
    assert (await statuses(db_session, sid))[-1] == ("complete", "Hello, world")
