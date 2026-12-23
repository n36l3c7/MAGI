"""Two API processes on one database: this one, and a real second one under uvicorn.
Whatever happens through one is shown by the other, read again and filtered for each
receiver. Negative cases: a reader who may not read an answer gets no text of it from
either process, messages between processes hold ids only, a member removed through one
process is dropped by the other, an outsider's stop is refused, a draft leaves no row."""

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
import uuid
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from functools import partial
from typing import Any

import anyio
import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from magi.casper import bus as bus_module
from magi.casper import live as live_module
from magi.casper.bus import bus
from magi.casper.models import User
from magi.config import get_settings
from magi.orchestrator import tool_runner
from tests.conftest import BACKEND_DIR, AuthHeaders, ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.live_helpers import API, live, names, of, wait_closed, wait_for
from tests.sse_driver import StreamCall, run_request, wait_until
from tests.test_live_channel import answer_id, invite, named, new_session
from tests.test_orchestrator_api import KERBEROS, collection
from tests.test_search import make_doc
from tests.tool_helpers import FakeTools, registered
from tests.tool_helpers import call as tool_call

pytestmark = pytest.mark.integration

QUESTION = "kerberoasting detection"
TITLE = "TITLECANARY runbook"
PEER_TEXT = "PEERCANARY one [S1] PEERCANARY two"


@pytest.fixture(scope="module")
def peer_url(test_database: URL) -> Iterator[str]:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    env = {**os.environ, "MAGI_CHAT_HEARTBEAT_SECONDS": "1"}
    process = subprocess.Popen(  # noqa: S603
        [sys.executable, "-m", "tests.peer_process", str(port)], cwd=BACKEND_DIR, env=env
    )
    url = f"http://127.0.0.1:{port}"
    try:
        for _ in range(300):
            try:
                if httpx.get(f"{url}/health", timeout=2).status_code < 500:
                    break
            except httpx.HTTPError:
                pass
            assert process.poll() is None, "the second process ended"
            time.sleep(0.1)
        yield url
    finally:
        process.terminate()
        process.wait(timeout=20)


@pytest.fixture
async def two(
    peer_url: str,
    live_runtime: None,
    fake_provider: FakeProvider,
    fake_embedder: Any,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[str]:
    """The bus of this process runs, and both processes know of each other."""
    monkeypatch.setattr(get_settings(), "chat_heartbeat_seconds", 0.2)
    monkeypatch.setattr(bus_module, "BEAT_SECONDS", 0.5)
    bus.start()
    try:
        with anyio.fail_after(10):
            await bus.listening.wait()
            while await scalar(db_session, "SELECT count(*) FROM api_instances") < 2:  # noqa: ASYNC110
                await anyio.sleep(0.05)
        yield peer_url
    finally:
        await live_module.shutdown()
        await bus.stop()


async def scalar(db: AsyncSession, sql: str, **params: Any) -> Any:
    found = (await db.execute(text(sql), params)).scalar()
    await db.commit()
    return found


@asynccontextmanager
async def remote_stream(
    url: str, path: str, headers: dict[str, str], body: Any = None
) -> AsyncIterator[StreamCall]:
    """An SSE stream of the second process, recorded while it runs."""
    call = StreamCall()

    async def read() -> None:
        async with (
            AsyncClient(base_url=url, headers=headers, timeout=None) as c,  # noqa: S113
            c.stream("GET" if body is None else "POST", path, json=body) as r,
        ):
            call.status = r.status_code
            async for chunk in r.aiter_bytes():
                call.body.extend(chunk)
        call.finished.set()

    task = asyncio.create_task(read())
    try:
        with anyio.fail_after(10):
            await wait_until(lambda: b"event: " in call.body or call.finished.is_set())
        yield call
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@asynccontextmanager
async def payloads() -> AsyncIterator[list[str]]:
    """Every message sent on the channel meanwhile."""
    seen: list[str] = []
    engine = create_async_engine(get_settings().async_database_url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            raw: Any = (await conn.get_raw_connection()).driver_connection
            await raw.add_listener(bus_module.CHANNEL, lambda *a: seen.append(str(a[3])))
            yield seen
    finally:
        await engine.dispose()


async def room_of(
    make_user: MakeUser, client_for: ClientFor, db: AsyncSession, general_id: str
) -> tuple[User, AsyncClient, str, User, User]:
    owner_user = await named(make_user, db, "olivia", role="editor")
    owner = await client_for(owner_user)
    await make_doc(owner, general_id, KERBEROS, title=TITLE, visibility="shared")
    sid = await new_session(owner)
    seeing = await named(make_user, db, "seeing")
    blind = await named(make_user, db, "blind", permissions=["sessions.use"])
    await invite(owner, sid, seeing, "write")
    await invite(owner, sid, blind, "read")
    return owner_user, owner, sid, seeing, blind


async def test_an_answer_of_the_other_process_is_shown_and_filtered_here(
    two: str,
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    db_session: AsyncSession,
    general_id: str,
) -> None:
    owner_user, owner, sid, seeing, blind = await room_of(
        make_user, client_for, db_session, general_id
    )
    r = await owner.post(f"{API}/sessions/{sid}/attachments", files={"file": ("a.txt", b"note")})
    attached = r.json()["id"]
    headers = await auth_headers(owner_user)
    body = {"content": QUESTION, "attachment_ids": [attached]}
    async with payloads() as sent, live(app) as room:
        s = await room.open(sid, await auth_headers(seeing))
        b = await room.open(sid, await auth_headers(blind))
        async with remote_stream(two, f"{API}/sessions/{sid}/messages", headers, body) as post:
            await wait_for(post, "delta", limit=10)
            mid = str(await answer_id(db_session, sid))
            await wait_for(b, "answer.withheld", limit=10)
            asked = {"id": str(owner_user.id), "display_name": "Olivia", "deleted": False}
            for call in (s, b):
                message = await wait_for(call, "message", limit=10)
                assert message["message"]["content"] == QUESTION
                assert message["message"]["asked_by"] == asked
                assert [a["id"] for a in message["message"]["attachments"]] == [attached]
                started = dict(await wait_for(call, "answer.started", limit=10))
                since = started.pop("started_at")
                assert started == {
                    "message_id": mid,
                    "asker_id": str(owner_user.id),
                    "asked_by": asked,
                }
            await wait_for(s, "answer.phase", lambda d: d["phase"] == "balthasar", limit=10)
            # Late joiners here, while the other process writes.
            late = await room.open(sid, await auth_headers(seeing))
            snapshot = await wait_for(late, "answer.snapshot", limit=10)
            assert snapshot["asked_by"] == asked and snapshot["retrieved_count"] == 1
            assert snapshot["started_at"] == since
            assert [p["phase"] for p in snapshot["phases"]] == ["melchior", "at_field", "balthasar"]
            late_blind = await room.open(sid, await auth_headers(blind))
            withheld = await wait_for(late_blind, "answer.withheld", limit=10)
            assert withheld["started_at"] == since
            assert all("retrieved_count" not in p for p in withheld["phases"])

            async with AsyncClient(base_url=two) as c:
                assert (await c.post("/_test/release")).status_code == 200
            for call in (s, b, late, late_blind):
                done = await wait_for(call, "answer.done", limit=10)
                assert done["message_id"] == mid and done["status"] == "complete"
            await wait_for(post, "done", limit=10)
    assert "".join(d["text"] for d in of(s, "answer.delta")) == PEER_TEXT
    assert snapshot["text"] + "".join(d["text"] for d in of(late, "answer.delta")) == PEER_TEXT
    for call in (b, late_blind):
        assert b"PEERCANARY" not in bytes(call.body) and b"TITLECANARY" not in bytes(call.body)
        assert not {"answer.delta", "answer.snapshot"} & set(names(call))
    # The floor is free when the answer ends, and is told so.
    assert of(s, "floor")[-1]["holder_id"] is None
    # Ids only, between the processes.
    assert sent
    for payload in sent:
        assert "CANARY" not in payload and QUESTION not in payload and "Olivia" not in payload
        assert len(payload) < 8000 and set(json.loads(payload)) <= set("oksmuc") | {
            "ids",
            "members",
        }
    assert await scalar(db_session, "SELECT count(*) FROM live_answers") == 0


async def test_a_late_joiner_here_learns_of_an_excluded_collection_only_if_they_can_see_it(
    two: str,
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    db_session: AsyncSession,
    general_id: str,
) -> None:
    """The phases saved by the other process are what its asker saw: filtered again here."""
    boss = await client_for(await make_user("boss", role="admin"))
    secret = await collection(boss, "SECRETCOLL", ["claude"])
    await make_doc(boss, secret, KERBEROS, title="hidden", visibility="shared")
    owner_user, _, sid, seeing, blind = await room_of(make_user, client_for, db_session, general_id)
    headers = await auth_headers(owner_user)

    def excluded(phases: list[dict[str, Any]]) -> list[str]:
        return [c["name"] for p in phases for c in p.get("excluded", [])]

    async with (
        live(app) as room,
        remote_stream(
            two, f"{API}/sessions/{sid}/messages", headers, {"content": QUESTION}
        ) as post,
    ):
        await wait_for(post, "delta", limit=10)
        assert excluded(of(post, "phase")) == ["SECRETCOLL"]
        s = await room.open(sid, await auth_headers(seeing))
        b = await room.open(sid, await auth_headers(blind))
        with anyio.fail_after(10):
            await wait_until(lambda: "answer.withheld" in names(b))
            await wait_until(lambda: b"SECRETCOLL" in bytes(s.body))
        async with AsyncClient(base_url=two) as c:
            assert (await c.post("/_test/release")).status_code == 200
        for call in (s, b):
            await wait_for(call, "answer.done", limit=10)
    for canary in (b"SECRETCOLL", b"PEERCANARY", b"TITLECANARY"):
        assert canary not in bytes(b.body)


async def test_an_answer_of_this_process_is_shown_there_and_stopped_from_there(
    two: str,
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    general_id: str,
) -> None:
    owner_user, _, sid, seeing, blind = await room_of(make_user, client_for, db_session, general_id)
    fake_provider.deltas = ["HERECANARY one ", "two"]
    fake_provider.hang_after = 1
    events = f"{API}/sessions/{sid}/events"
    async with (
        live(app) as room,
        remote_stream(two, events, await auth_headers(seeing)) as s,
        remote_stream(two, events, await auth_headers(blind)) as b,
    ):
        post = room.post(sid, await auth_headers(owner_user), QUESTION)
        with anyio.fail_after(10):
            await post.first_delta.wait()
        await wait_for(s, "answer.phase", lambda d: d["phase"] == "balthasar", limit=10)
        await wait_for(b, "answer.withheld", limit=10)
        mid = await answer_id(db_session, sid)
        stop = f"{API}/sessions/{sid}/messages/{mid}/stop"
        async with AsyncClient(base_url=two, timeout=20) as c:
            for refused in (seeing, blind):
                r = await c.post(stop, headers=await auth_headers(refused))
                assert r.status_code == 403, r.text
            assert not post.finished.is_set()
            r = await c.post(stop, headers=await auth_headers(owner_user))
            assert r.status_code == 204, r.text
            await wait_closed(post)
            for call in (s, b):
                done = await wait_for(call, "answer.done", limit=10)
                assert done["status"] == "cancelled"
            r = await c.post(stop, headers=await auth_headers(owner_user))
            assert r.status_code == 409 and r.json()["detail"]["code"] == "not_streaming"
    assert b"HERECANARY" not in bytes(b.body)
    assert "".join(d["text"] for d in of(s, "answer.delta")) == "HERECANARY one "


async def test_a_run_here_is_decided_and_filtered_there(
    two: str,
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    general_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The decision wakes the run in the process that carries it out. A reader there loses the
    answer as soon as a tool here reads what they may not."""
    monkeypatch.setattr(tool_runner, "POLL_SECONDS", 60.0)
    owner_user, _, sid, seeing, blind = await room_of(make_user, client_for, db_session, general_id)
    did = str(await scalar(db_session, "SELECT id FROM documents WHERE title = :t", t=TITLE))
    fake_provider.turns = [
        ["OPENTEXT", tool_call("fake__isolate_host", host="WS-1")],
        [tool_call("read_document", document_id=did)],
        "HERECANARY",
    ]
    events = f"{API}/sessions/{sid}/events"
    async with (
        registered(FakeTools()) as tools,
        live(app) as room,
        remote_stream(two, events, await auth_headers(seeing)) as s,
        remote_stream(two, events, await auth_headers(blind)) as b,
    ):
        post = room.post(sid, await auth_headers(owner_user), "qqq")
        wanted = (await wait_for(s, "answer.confirmation_wanted", limit=10))["call"]
        await wait_for(b, "answer.confirmation_wanted", limit=10)
        async with AsyncClient(base_url=two, timeout=20) as c:
            r = await c.post(
                f"{API}/sessions/{sid}/tool-calls/{wanted['id']}/decision",
                json={"decision": "once", "arguments_hash": wanted["arguments_hash"]},
                headers=await auth_headers(owner_user),
            )
            assert r.status_code == 200, r.text
        await wait_closed(post, limit=15)
        assert tools.ran == [{"host": "WS-1"}]
        await wait_for(b, "answer.withheld", limit=10)
        for call in (s, b):
            await wait_for(call, "answer.done", limit=10)
    assert len(of(s, "answer.tool_result")) == 2
    assert b"HERECANARY" in bytes(s.body)
    assert b"HERECANARY" not in bytes(b.body) and TITLE.encode() not in bytes(b.body)


async def test_presence_floor_and_drafts_cross_processes_and_leave_nothing(
    two: str,
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    db_session: AsyncSession,
    general_id: str,
) -> None:
    owner_user, owner, sid, seeing, blind = await room_of(
        make_user, client_for, db_session, general_id
    )
    events = f"{API}/sessions/{sid}/events"

    def people(d: Any) -> set[str]:
        return {p["display_name"] for p in d["participants"]}

    async with payloads() as sent, live(app) as room:
        o = await room.open(sid, await auth_headers(owner_user))
        async with remote_stream(two, events, await auth_headers(seeing)) as s:
            both = {"Olivia", "Seeing"}
            await wait_for(o, "presence", lambda d: people(d) == both, limit=10)
            await wait_for(s, "presence", lambda d: people(d) == both, limit=10)
            r = await owner.put(f"{API}/sessions/{sid}/draft", json={"text": "DRAFTCANARY"})
            assert r.status_code == 204, r.text
            author = str(owner_user.id)
            draft = await wait_for(s, "draft", lambda d: d["text"] != "", limit=10)
            assert draft == {"author_id": author, "text": "DRAFTCANARY"}
            await wait_for(s, "floor", lambda d: d["holder_id"] == author, limit=10)
            # Someone who joins there now finds the draft; the floor is taken there too.
            async with remote_stream(two, events, await auth_headers(blind)) as late:
                await wait_for(late, "draft", lambda d: d["text"] == "DRAFTCANARY", limit=10)
            async with AsyncClient(base_url=two, headers=await auth_headers(seeing)) as c:
                r = await c.put(f"{API}/sessions/{sid}/draft", json={"text": "mine"})
                assert r.status_code == 409 and r.json()["detail"]["code"] == "floor_taken"
            assert (await owner.delete(f"{API}/sessions/{sid}/draft")).status_code == 204
            await wait_for(s, "draft", lambda d: d["text"] == "", limit=10)
            await wait_for(s, "floor", lambda d: d["holder_id"] is None, count=2, limit=10)
            assert await scalar(db_session, "SELECT count(*) FROM live_drafts") == 0
        await wait_for(o, "presence", lambda d: people(d) == {"Olivia"}, count=2, limit=10)
    assert sent and not any("CANARY" in p for p in sent)
    logged = "SELECT count(*) FROM audit_events WHERE details::text LIKE '%DRAFTCANARY%'"
    assert await scalar(db_session, logged) == 0


async def test_access_and_notifications_changed_there_reach_the_streams_here(
    two: str,
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    db_session: AsyncSession,
    general_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner_user, _, sid, seeing, blind = await room_of(make_user, client_for, db_session, general_id)
    # Only the messages of the other process may wake these streams.
    monkeypatch.setattr(get_settings(), "chat_heartbeat_seconds", 60)
    async with live(app) as room:
        s = await room.open(sid, await auth_headers(seeing))
        b = await room.open(sid, await auth_headers(blind))
        note = StreamCall()
        room.calls.append(note)
        headers = await auth_headers(seeing)
        path = f"{API}/notifications/stream"
        room.tg.start_soon(partial(run_request, app, "GET", path, headers=headers, call=note))
        await wait_for(note, "notifications.sync")
        async with AsyncClient(base_url=two, headers=await auth_headers(owner_user)) as c:
            r = await c.delete(f"{API}/sessions/{sid}/members/{blind.id}")
            assert r.status_code < 300, r.text
            await wait_closed(b, limit=10)
            assert names(b)[-1] == "revoked"
            r = await c.put(f"{API}/sessions/{sid}/members/{seeing.id}", json={"level": "read"})
            assert r.status_code == 200, r.text
            await wait_for(s, "session", lambda d: d["reason"] == "level", limit=10)
            created = await wait_for(note, "notifications.created", limit=10)
            assert len(created["ids"]) == 1
            assert (await c.delete(f"{API}/sessions/{sid}")).status_code == 204
            await wait_closed(s, limit=10)
            assert names(s)[-1] == "revoked"


async def test_a_lost_connection_is_opened_again_and_nothing_stays_missed(
    two: str,
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    db_session: AsyncSession,
    general_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner_user, _, sid, seeing, blind = await room_of(make_user, client_for, db_session, general_id)
    monkeypatch.setattr(get_settings(), "chat_heartbeat_seconds", 60)
    monkeypatch.setattr(bus_module, "RECONNECT_SECONDS", (1.0,))
    async with (
        live(app) as room,
        AsyncClient(base_url=two, headers=await auth_headers(owner_user)) as c,
    ):
        s = await room.open(sid, await auth_headers(seeing))
        b = await room.open(sid, await auth_headers(blind))
        await scalar(
            db_session,
            "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity "
            "WHERE datname = current_database() AND pid <> pg_backend_pid() "
            "AND (query ILIKE 'LISTEN%' OR query = 'SELECT 1')",
        )
        with anyio.fail_after(10):
            await wait_until(lambda: not bus.listening.is_set())
        # Removed while nobody listens here.
        r = await c.delete(f"{API}/sessions/{sid}/members/{blind.id}")
        assert r.status_code < 300, r.text
        with anyio.fail_after(15):
            await bus.listening.wait()
        await wait_closed(b, limit=10)
        assert names(b)[-1] == "revoked"
        # And messages arrive again.
        r = await c.put(f"{API}/sessions/{sid}/members/{seeing.id}", json={"level": "read"})
        await wait_for(s, "session", lambda d: d["reason"] == "level", limit=10)


async def test_malformed_and_foreign_messages_are_ignored(two: str) -> None:
    async def notify(payload: str) -> None:
        engine = create_async_engine(get_settings().async_database_url, poolclass=NullPool)
        async with engine.begin() as conn:
            await conn.execute(text("SELECT pg_notify('magi_live', :p)"), {"p": payload})
        await engine.dispose()

    handled = anyio.Event()
    original = bus.on_message

    async def spy(kind: str, data: dict[str, Any]) -> None:
        await original(kind, data)
        if kind == "all":
            handled.set()

    bus.on_message = spy
    try:
        for payload in (
            "not json",
            "[]",
            "{}",
            json.dumps({"o": "x", "k": "unknown"}),
            json.dumps({"o": "x", "k": "user", "u": "not-an-id"}),
            json.dumps({"o": "x", "k": "answer", "s": str(uuid.uuid4()), "m": str(uuid.uuid4())}),
            json.dumps({"o": "x", "k": "all"}),
        ):
            await notify(payload)
        with anyio.fail_after(5):
            await handled.wait()
    finally:
        bus.on_message = original
