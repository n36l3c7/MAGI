"""Limits and caches with more than one API process: the counts are in the database, and what
one process changes is what the other does next. "Another process" is a second limiter on the
same database, or the real one of ``test_multi_process``."""

import asyncio
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import anyio
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi import db as database
from magi.balthasar.registry import registry
from magi.casper import api_keys, attachments, instance_settings, shared_limits
from magi.casper import bus as bus_module
from magi.casper.models import User
from magi.casper.routes import nik as nik_routes
from magi.casper.routes import providers as provider_routes
from magi.casper.shared_limits import GateFull, LeaseGate, SlidingWindow
from magi.main import create_app
from tests.conftest import AuthHeaders, ClientFor, MakeUser
from tests.helpers import settings_patch
from tests.live_helpers import API, wait_for
from tests.sse_driver import wait_until
from tests.test_live_channel import new_session
from tests.test_multi_process import peer_url, remote_stream, scalar, two  # noqa: F401
from tests.test_orchestrator_api import KERBEROS
from tests.test_search import make_doc

pytestmark = pytest.mark.integration

MINUTE = timedelta(minutes=1)


async def take(limiter: SlidingWindow, subject: str, now: datetime) -> int | None:
    async with database.get_sessionmaker()() as db:
        return await limiter.take(db, subject, now)


@pytest.mark.parametrize(
    "limiter",
    [api_keys.failures, nik_routes.requests, nik_routes.questions],
    ids=lambda w: w.name,
)
async def test_a_window_is_shared_survives_a_restart_and_expires(
    clean_db: None, limiter: SlidingWindow
) -> None:
    other = SlidingWindow(limiter.name, limiter.limit, limiter.window)
    start = datetime.now(UTC)
    for i in range(limiter.limit):
        one = limiter if i % 2 else other
        assert await take(one, "s", start + timedelta(seconds=i / 100)) is None
    for one in (limiter, other):
        assert await take(one, "s", start + timedelta(seconds=10)) == 50
    assert await take(limiter, "somebody else", start) is None
    # A restart keeps what is counted; a refused attempt was not counted.
    await database.dispose_engine()
    assert await take(limiter, "s", start + timedelta(seconds=59)) == 1
    assert await take(limiter, "s", start + MINUTE) is None
    assert await shared_limits.purge_expired(start + 3 * MINUTE) >= 2
    async with database.get_sessionmaker()() as db:
        assert (await db.execute(text("SELECT count(*) FROM shared_windows"))).scalar_one() == 0


async def test_a_flood_of_subjects_does_not_grow_the_table(
    clean_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shared_limits, "SUBJECTS_PER_NAME", 3)
    flooded = SlidingWindow("flood", 2, MINUTE)
    other = SlidingWindow("other", 2, MINUTE)
    now = datetime.now(UTC)
    for _ in range(2):
        assert await take(flooded, "full", now) is None
    assert await take(other, "s", now) is None
    for i in range(6):
        assert await take(flooded, f"made-up-{i}", now + timedelta(seconds=1 + i)) is None
    assert await shared_limits.purge_expired(now + timedelta(seconds=10)) == 4
    async with database.get_sessionmaker()() as db:
        rows = (await db.execute(text("SELECT name, subject FROM shared_windows"))).all()
    assert {tuple(r) for r in rows} == {
        ("flood", "full"),
        ("flood", "made-up-4"),
        ("flood", "made-up-5"),
        ("other", "s"),
    }
    # The subject at its limit is still refused.
    assert await take(flooded, "full", now + timedelta(seconds=10)) == 50


async def test_the_caches_are_reloaded_after_a_reconnect_and_now_and_then(
    clean_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(bus_module, "BEAT_SECONDS", 0.05)
    monkeypatch.setattr(bus_module, "REFRESH_SECONDS", 3600.0)
    reloads = 0

    async def broken() -> None:
        raise OSError("unreachable")

    async def reload() -> None:
        nonlocal reloads
        reloads += 1

    one = bus_module.Bus()
    one.resync_hooks += [broken, reload]
    one.start()
    try:
        with anyio.fail_after(10):
            await wait_until(lambda: reloads == 1)
        # The connection drops: what was sent meanwhile is lost, so everything is read again.
        async with database.get_sessionmaker()() as db:
            await db.execute(
                text(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND pid <> pg_backend_pid() "
                    "AND (query ILIKE 'LISTEN%' OR query = 'SELECT 1')"
                )
            )
        with anyio.fail_after(15):
            await wait_until(lambda: reloads == 2)
        # The floor, with no message and no reconnect.
        monkeypatch.setattr(bus_module, "REFRESH_SECONDS", 0.1)
        with anyio.fail_after(10):
            await wait_until(lambda: reloads >= 4)
    finally:
        await one.stop()


async def test_racing_processes_never_pass_the_limit(clean_db: None) -> None:
    window = SlidingWindow("race", 5, MINUTE)
    now = datetime.now(UTC)
    found = await asyncio.gather(*(take(window, "s", now) for _ in range(12)))
    assert found.count(None) == 5


class _Down:
    """A database that cannot be asked."""

    async def execute(self, *_: Any, **__: Any) -> Any:
        raise OSError("unreachable")

    async def rollback(self) -> None:
        raise OSError("unreachable")


async def test_without_the_database_a_window_refuses() -> None:
    now = datetime.now(UTC)
    assert await api_keys.failures.take(_Down(), "a", now) == 60  # type: ignore[arg-type]


async def test_without_the_database_a_gate_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    def down() -> Any:
        raise OSError("unreachable")

    monkeypatch.setattr(shared_limits, "get_sessionmaker", down)
    with pytest.raises(GateFull):
        async with LeaseGate("g").place(
            "s", size=1, max_waiting=1, max_wait_seconds=1, turn=anyio.CapacityLimiter(1)
        ):
            raise AssertionError("let in")


def place(gate: LeaseGate, wait: float = 0.5, waiting: int = 5) -> Any:
    return gate.place(
        "s", size=1, max_waiting=waiting, max_wait_seconds=wait, turn=anyio.CapacityLimiter(1)
    )


async def test_the_places_of_a_gate_are_shared(clean_db: None) -> None:
    here, there = LeaseGate("g"), LeaseGate("g")
    entered = anyio.Event()

    async def second() -> None:
        async with place(there, wait=10):
            entered.set()

    with anyio.fail_after(10):
        async with anyio.create_task_group() as tg:
            async with place(here):
                with pytest.raises(GateFull):
                    async with place(there):
                        raise AssertionError("two at a time")
                with pytest.raises(GateFull):
                    async with place(there, waiting=0):
                        raise AssertionError("no room to wait")
                tg.start_soon(second)
                await anyio.sleep(0.5)
                assert not entered.is_set()
            await entered.wait()


async def test_a_process_that_died_frees_its_place(
    clean_db: None, db_session: AsyncSession
) -> None:
    dead, gate = uuid.uuid4(), LeaseGate("g")
    assert await gate._enter("s", dead, 1)  # never given back
    with pytest.raises(GateFull):
        async with place(gate):
            raise AssertionError("two at a time")
    await db_session.execute(text("UPDATE shared_leases SET expires_at = now() - interval '1 s'"))
    await db_session.commit()
    async with place(gate):
        pass
    assert await scalar(db_session, "SELECT count(*) FROM shared_leases") == 0


async def test_a_lease_is_renewed_while_it_is_held(
    clean_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shared_limits, "LEASE_SECONDS", 0.8)
    async with place(LeaseGate("g")):
        await anyio.sleep(1.6)
        with pytest.raises(GateFull):
            async with place(LeaseGate("g"), wait=0.1):
                raise AssertionError("the lease ran out")


async def test_uploads_in_another_process_take_the_places(clean_db: None, monkeypatch: Any) -> None:
    monkeypatch.setattr(attachments, "_MAX_WAIT_SECONDS", 0.5)
    user = uuid.uuid4()
    elsewhere = LeaseGate(attachments._uploads.name)
    holders = [uuid.uuid4() for _ in range(4)]
    for holder in holders:
        assert await elsewhere._enter(str(user), holder, 4)
    with pytest.raises(Exception, match="429"):
        async with attachments.upload_slot(user):
            raise AssertionError("a fifth upload")
    await elsewhere._leave(holders[0])
    async with attachments.upload_slot(user):
        pass


# --- with a second process -------------------------------------------------------------


@pytest.fixture
async def here() -> AsyncIterator[AsyncClient]:
    """This process with the real clock, which is that of the other one."""
    transport = ASGITransport(app=create_app(), client=("127.0.0.1", 1))
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


async def test_failed_keys_and_provider_tests_count_across_processes(
    two: str,  # noqa: F811
    here: AsyncClient,
    make_user: MakeUser,
    auth_headers: AuthHeaders,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bad = {"Authorization": "Bearer magi_wrong"}
    async with AsyncClient(base_url=two) as there:
        for i in range(api_keys.failures.limit):
            client = there if i % 2 else here
            assert (await client.get(f"{API}/sessions", headers=bad)).status_code == 401
        for client in (there, here):
            r = await client.get(f"{API}/sessions", headers=bad)
            assert r.status_code == 429 and r.json()["detail"]["code"] == "too_many_requests"
            assert 1 <= int(r.headers["retry-after"]) <= 60

        admin = await auth_headers(await make_user("boss", role="admin"))
        monkeypatch.setattr(provider_routes, "TEST_COOLDOWN_SECONDS", 5.0)
        url = f"{API}/providers/claude/test"
        assert (await there.post(url, headers=admin)).status_code == 200
        r = await here.post(url, headers=admin)
        assert r.status_code == 429 and r.headers["retry-after"] == "5"


async def sent_there(url: str) -> list[str]:
    async with AsyncClient(base_url=url) as c:
        return list((await c.get("/_test/requests")).json())


async def ask_there(url: str, sid: str, headers: dict[str, str]) -> None:
    """A whole answer of the other process."""
    path = f"{API}/sessions/{sid}/messages"
    body = {"content": "kerberoasting detection"}
    async with remote_stream(url, path, headers, body) as post:
        await wait_for(post, "delta", limit=10)
        async with AsyncClient(base_url=url) as c:
            await c.post("/_test/release")
        await wait_for(post, "done", limit=10)


async def test_the_other_process_does_not_send_what_was_forbidden_here(
    two: str,  # noqa: F811
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    general_id: str,
) -> None:
    boss_user: User = await make_user("boss", role="admin")
    boss = await client_for(boss_user)
    await make_doc(boss, general_id, KERBEROS, title="TLPCANARY", visibility="shared")
    r = await boss.post(
        f"{API}/sessions", json={"title": "t", "provider": "claude", "model": "claude-x"}
    )
    assert r.status_code == 201, r.text
    sid, headers = r.json()["id"], await auth_headers(boss_user)

    await ask_there(two, sid, headers)
    before = await sent_there(two)
    assert "TLPCANARY" in before[-1]  # allowed so far

    policy = (await boss.get(f"{API}/tlp-policy")).json()
    policy.update(amber="local", amber_strict="local", green="local", clear="local")
    assert (await boss.put(f"{API}/tlp-policy", json=policy)).status_code == 200
    other = await new_session(boss)
    r = await boss.patch(
        f"{API}/sessions/{other}", json={"provider": "claude", "model": "claude-x"}
    )
    assert r.status_code == 200, r.text
    await ask_there(two, other, headers)
    after = await sent_there(two)
    assert len(after) > len(before)
    assert not any("TLPCANARY" in sent for sent in after[len(before) :])

    r = await boss.patch(f"{API}/providers/claude", json={"enabled": False})
    assert r.status_code == 200, r.text
    async with AsyncClient(base_url=two, headers=headers) as there:
        r = await there.post(f"{API}/sessions/{sid}/messages", json={"content": "again"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "provider_unavailable"
    assert await sent_there(two) == after


async def test_a_change_there_reaches_the_caches_here_at_once(
    two: str,  # noqa: F811
    make_user: MakeUser,
    auth_headers: AuthHeaders,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Without the message, nothing would be read again during this test.
    monkeypatch.setattr(instance_settings, "CACHE_SECONDS", 3600.0)
    await instance_settings.refresh_if_stale()
    admin = await auth_headers(await make_user("boss", role="admin"))
    row = await registry.load(db_session, "claude")
    await db_session.commit()
    await (await registry.acquire(row)).release()
    assert "claude" in registry._entries
    async with AsyncClient(base_url=two, headers=admin) as there:
        r = await there.patch(
            f"{API}/settings", json=settings_patch({"sharing_review_required": True})
        )
        assert r.status_code == 200, r.text
        with anyio.fail_after(5):
            await wait_until(lambda: instance_settings.effective().sharing_review_required)
        r = await there.patch(f"{API}/providers/claude", json={"enabled": False})
        assert r.status_code == 200, r.text
        with anyio.fail_after(5):
            await wait_until(lambda: "claude" not in registry._entries)
