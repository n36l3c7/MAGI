"""Messages: SSE streaming, persistence, cancellation, concurrency guard, access rules."""

import socket
import uuid
from datetime import timedelta
from functools import partial
from typing import Any

import anyio
import pytest
import uvicorn
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from magi import db as magi_db
from magi.balthasar import at_field
from magi.balthasar.types import ChatMessage, ProviderError
from magi.casper.clock import FakeClock, SystemClock
from magi.casper.deps import CSRF_HEADER
from magi.casper.models import Message, User
from magi.config import get_settings
from magi.main import close_stale_streams
from tests.conftest import DEFAULT_PASSWORD, AuthHeaders, ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.sse_driver import StreamCall, parse_sse, post_message_task, wait_until

# Every question is labelled with the display name of who asked it.
ASKED = "<asker>Test User</asker>\n"

pytestmark = pytest.mark.integration

ZERO = "00000000-0000-0000-0000-000000000000"
SECRET = "sk-ant-THIS-MUST-NOT-LEAK"  # noqa: S105


async def new_session(c: AsyncClient, provider: str = "local", model: str = "llama3") -> str:
    r = await c.post(
        "/api/v1/sessions", json={"title": "Triage", "provider": provider, "model": model}
    )
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


async def say(c: AsyncClient, sid: str, content: str = "Hi") -> tuple[int, list[tuple[str, Any]]]:
    r = await c.post(f"/api/v1/sessions/{sid}/messages", json={"content": content})
    if r.status_code != 200:
        return r.status_code, [("http", r.json())]
    return r.status_code, parse_sse(r.content)


async def messages(db: AsyncSession, sid: str) -> list[Message]:
    stmt = (
        select(Message)
        .where(Message.session_id == uuid.UUID(sid))
        .order_by(Message.seq)
        .execution_options(populate_existing=True)
    )
    rows = list((await db.execute(stmt)).scalars())
    await db.commit()
    return rows


@pytest.fixture
async def owner(make_user: MakeUser) -> User:
    return await make_user("owner")


# --- happy path ----------------------------------------------------------------------


async def test_stream_and_persist(
    owner: User,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    clock: FakeClock,
) -> None:
    c = await client_for(owner)
    sid = await new_session(c)
    r = await c.post(f"/api/v1/sessions/{sid}/messages", json={"content": "What is T1059?"})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["cache-control"] == "no-store"
    assert r.headers["x-accel-buffering"] == "no"
    assert "content-length" not in r.headers
    events = parse_sse(r.content)
    rows = await messages(db_session, sid)
    assert [e for e, _ in events] == ["phase", "phase", "phase", "delta", "delta", "delta", "done"]
    assert [d["phase"] for e, d in events if e == "phase"] == ["melchior", "at_field", "balthasar"]
    assert "".join(d["text"] for e, d in events if e == "delta") == "Hello, world"
    assert events[-1][1] == {
        "message_id": str(rows[1].id),
        "stop_reason": "end_turn",
        "usage": {
            "input_tokens": 12,
            "output_tokens": 3,
            "reasoning_tokens": None,
            "cost": None,
            "currency": None,
        },
        "citations": [],
        "attachments": [],
        "grounding": "none",
        "step_count": 1,
        "tools": "available",
        "limit_reached": None,
        "context": {
            "total_tokens": events[-1][1]["context"]["total_tokens"],
            "items": 0,
            "cited": 0,
        },
    }
    assert r.content.endswith(b"\n\n")

    user_msg, answer = rows
    assert (user_msg.seq, user_msg.role, user_msg.status) == (1, "user", "complete")
    assert user_msg.content == "What is T1059?"
    assert (answer.seq, answer.role, answer.status) == (2, "assistant", "complete")
    assert answer.content == "Hello, world"
    assert (answer.input_tokens, answer.output_tokens, answer.stop_reason) == (12, 3, "end_turn")
    assert (answer.provider, answer.model) == ("local", "llama3")
    assert answer.error_kind is None
    assert answer.completed_at == clock.now()

    sent = fake_provider.requests[0]
    assert sent.model == "llama3"
    assert sent.max_tokens == get_settings().chat_max_tokens
    assert sent.messages == [ChatMessage("user", f"{ASKED}What is T1059?")]
    assert fake_provider.streams_closed == 1

    listing = (await c.get(f"/api/v1/sessions/{sid}/messages")).json()
    assert listing["total"] == 2
    assert [m["content"] for m in listing["items"]] == ["What is T1059?", "Hello, world"]
    assert [m["status"] for m in listing["items"]] == ["complete", "complete"]


async def test_history_alternates_and_skips_failed_turns(
    owner: User, client_for: ClientFor, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    c = await client_for(owner)
    sid = await new_session(c)
    await say(c, sid, "q1")
    fake_provider.error_after = 1
    status, events = await say(c, sid, "q2")
    assert status == 200 and events[-1][0] == "error"
    fake_provider.error_after = None
    await say(c, sid, "q3")
    assert fake_provider.requests[-1].messages == [
        ChatMessage("user", f"{ASKED}q1"),
        ChatMessage("assistant", "Hello, world"),
        ChatMessage("user", f"{ASKED}q3"),
    ]
    assert [m.seq for m in await messages(db_session, sid)] == [1, 2, 3, 4, 5, 6]


async def test_history_drops_oldest_over_budget(
    owner: User,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c = await client_for(owner)
    sid = await new_session(c)
    for i in range(3):
        await say(c, sid, f"question {i} " + "x" * 40)
    # Each exchange costs about 22 tokens; leave room for the question and one pair.
    monkeypatch.setattr(get_settings(), "chat_history_token_budget", 30)
    await say(c, sid, "last")
    sent = fake_provider.requests[-1].messages
    assert [m.role for m in sent] == ["user", "assistant", "user"]
    assert sent[0].content.startswith(f"{ASKED}question 2")
    assert sent[-1].content == f"{ASKED}last"


# --- provider failures ---------------------------------------------------------------


async def test_provider_error_mid_stream_keeps_partial_text(
    owner: User, client_for: ClientFor, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    c = await client_for(owner)
    sid = await new_session(c)
    fake_provider.error_after = 2
    fake_provider.error = ProviderError("auth", f"invalid x-api-key {SECRET}")
    r = await c.post(f"/api/v1/sessions/{sid}/messages", json={"content": "Hi"})
    assert r.status_code == 200
    events = parse_sse(r.content)
    assert [e for e, _ in events] == ["phase", "phase", "phase", "delta", "delta", "error"]
    assert events[-1][1]["code"] == "auth"
    assert SECRET not in r.text
    answer = (await messages(db_session, sid))[1]
    assert (answer.status, answer.content, answer.error_kind) == ("error", "Hello, ", "auth")
    assert answer.completed_at is not None
    assert fake_provider.streams_closed == 1


async def test_unexpected_provider_exception_is_masked(
    owner: User, client_for: ClientFor, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    c = await client_for(owner)
    sid = await new_session(c)
    fake_provider.error_after = 0
    fake_provider.error = RuntimeError(f"HTTP 401 body={{'key': '{SECRET}'}}")
    r = await c.post(f"/api/v1/sessions/{sid}/messages", json={"content": "Hi"})
    events = parse_sse(r.content)
    assert events[-1] == (
        "error",
        {"code": "unknown", "message": "The provider request failed"},
    )
    assert SECRET not in r.text
    answer = (await messages(db_session, sid))[1]
    assert (answer.status, answer.content, answer.error_kind) == ("error", "", "unknown")


async def test_at_field_violation_blocks_the_provider(
    owner: User,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The route goes through dispatch: a failing AT Field check means no provider call."""
    c = await client_for(owner)
    sid = await new_session(c)
    seen: list[str] = []

    def deny(provider_id: str, items: Any) -> None:
        seen.append(provider_id)
        raise at_field.ATFieldViolation(provider_id, ["c1"])

    monkeypatch.setattr(at_field, "check", deny)
    status, events = await say(c, sid)
    assert status == 200
    assert events[-1][1]["code"] == "at_field"
    assert seen == ["local"]
    assert fake_provider.streams_opened == 0
    assert fake_provider.requests == []
    answer = (await messages(db_session, sid))[1]
    assert (answer.status, answer.error_kind) == ("error", "at_field")


# --- cancellation, concurrency, no held connections ----------------------------------


async def test_disconnect_does_not_stop_the_answer(
    app: Any,
    owner: User,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    """The answer runs on the server: the asker closing their stream changes nothing."""
    c = await client_for(owner)
    sid = await new_session(c)
    fake_provider.hang_after = 1
    headers = await auth_headers(owner)
    call = StreamCall()
    path = f"/api/v1/sessions/{sid}/messages"

    async with anyio.create_task_group() as tg:
        tg.start_soon(post_message_task(app, path, headers, call))
        with anyio.fail_after(5):
            await fake_provider.started.wait()
            await call.first_delta.wait()
        assert call.status == 200

        # While the provider is streaming, no pooled connection is checked out.
        await db_session.close()
        assert magi_db.get_engine().pool.checkedout() == 0  # type: ignore[attr-defined]

        rows = await messages(db_session, sid)
        assert rows[1].status == "streaming"

        # A second message on the same session is refused.
        r = await c.post(path, json={"content": "again"})
        assert r.status_code == 409
        assert r.json()["detail"]["code"] == "stream_in_progress"

        call.disconnect.set()
        with anyio.fail_after(5):
            await call.finished.wait()

    # Still running after the asker left.
    assert fake_provider.streams_closed == 0
    assert (await messages(db_session, sid))[1].status == "streaming"
    fake_provider.release.set()
    with anyio.fail_after(5):
        while (await messages(db_session, sid))[1].status == "streaming":  # noqa: ASYNC110
            await anyio.sleep(0.01)
    rows = await messages(db_session, sid)
    assert (rows[1].status, rows[1].content) == ("complete", "Hello, world")
    assert fake_provider.streams_closed == 1

    # The session is usable again.
    fake_provider.hang_after = None
    status, events = await say(c, sid, "next")
    assert status == 200 and events[-1][0] == "done"


async def test_stop_cancels_provider_and_saves_partial(
    app: Any,
    owner: User,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    c = await client_for(owner)
    sid = await new_session(c)
    fake_provider.hang_after = 1
    headers = await auth_headers(owner)
    call = StreamCall()
    path = f"/api/v1/sessions/{sid}/messages"

    async with anyio.create_task_group() as tg:
        tg.start_soon(post_message_task(app, path, headers, call))
        with anyio.fail_after(5):
            await fake_provider.started.wait()
            await call.first_delta.wait()
        answer_id = (await messages(db_session, sid))[1].id
        r = await c.post(f"{path}/{answer_id}/stop")
        assert r.status_code == 204, r.text
        with anyio.fail_after(5):
            await call.finished.wait()

    assert not fake_provider.release.is_set()
    assert fake_provider.streams_closed == 1
    # The asker's stream ends with the stop.
    assert call.events[-1] == ("error", {"code": "cancelled", "message": "The answer was stopped"})
    rows = await messages(db_session, sid)
    assert len(rows) == 2
    assert (rows[1].status, rows[1].content) == ("cancelled", "Hello")
    assert rows[1].completed_at is not None
    # Stopping again: not running any more.
    r = await c.post(f"{path}/{answer_id}/stop")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "not_streaming"

    fake_provider.hang_after = None
    status, events = await say(c, sid, "next")
    assert status == 200 and events[-1][0] == "done"


async def test_concurrent_posts_one_wins(
    app: Any,
    owner: User,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    c = await client_for(owner)
    sid = await new_session(c)
    fake_provider.hang_after = 0
    path = f"/api/v1/sessions/{sid}/messages"
    calls = [StreamCall() for _ in range(4)]
    headers = await auth_headers(owner)

    async with anyio.create_task_group() as tg:
        for call in calls:
            tg.start_soon(post_message_task(app, path, headers, call))
        with anyio.fail_after(5):
            await fake_provider.started.wait()
            await wait_until(lambda: sum(1 for c in calls if c.finished.is_set()) == 3)
        refused = [call for call in calls if call.finished.is_set()]
        assert all(call.status == 409 for call in refused)
        assert all(call.json["detail"]["code"] == "stream_in_progress" for call in refused)
        fake_provider.release.set()

    winners = [call for call in calls if call.status == 200]
    assert len(winners) == 1
    assert winners[0].events[-1][0] == "done"
    rows = await messages(db_session, sid)
    assert [(m.seq, m.role, m.status) for m in rows] == [
        (1, "user", "complete"),
        (2, "assistant", "complete"),
    ]


async def test_database_allows_one_streaming_answer_per_session(
    owner: User, client_for: ClientFor, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    c = await client_for(owner)
    sid = uuid.UUID(await new_session(c))
    now = SystemClock().now()

    def streaming(seq: int) -> Message:
        return Message(
            session_id=sid,
            seq=seq,
            role="assistant",
            status="streaming",
            created_at=now,
            updated_at=now,
        )

    db_session.add(streaming(1))
    await db_session.commit()
    db_session.add(streaming(2))
    with pytest.raises(IntegrityError, match="uq_messages_one_streaming"):
        await db_session.commit()
    await db_session.rollback()
    db_session.add(
        Message(
            session_id=sid, seq=1, role="user", status="complete", created_at=now, updated_at=now
        )
    )
    with pytest.raises(IntegrityError, match="uq_messages_session_seq"):
        await db_session.commit()


async def test_stale_streaming_row_is_expired_on_next_request(
    owner: User,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    clock: FakeClock,
) -> None:
    c = await client_for(owner)
    sid = await new_session(c)
    stale = clock.now() - timedelta(seconds=get_settings().chat_stream_stale_seconds + 1)
    db_session.add_all(
        [
            Message(
                session_id=uuid.UUID(sid),
                seq=1,
                role="user",
                content="q",
                status="complete",
                created_at=stale,
                updated_at=stale,
            ),
            Message(
                session_id=uuid.UUID(sid),
                seq=2,
                role="assistant",
                content="part",
                status="streaming",
                created_at=stale,
                updated_at=stale,
            ),
        ]
    )
    await db_session.commit()
    status, events = await say(c, sid, "again")
    assert status == 200 and events[-1][0] == "done"
    rows = await messages(db_session, sid)
    assert [(m.seq, m.status) for m in rows] == [
        (1, "complete"),
        (2, "error"),
        (3, "complete"),
        (4, "complete"),
    ]
    assert (rows[1].error_kind, rows[1].content) == ("interrupted", "part")
    # The unanswered question is not sent again.
    assert fake_provider.requests[-1].messages == [ChatMessage("user", f"{ASKED}again")]


async def test_recent_streaming_row_still_blocks(
    owner: User,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    clock: FakeClock,
) -> None:
    c = await client_for(owner)
    sid = await new_session(c)
    recent = clock.now() - timedelta(seconds=5)
    db_session.add(
        Message(
            session_id=uuid.UUID(sid),
            seq=1,
            role="assistant",
            status="streaming",
            created_at=recent,
            updated_at=recent,
        )
    )
    await db_session.commit()
    status, body = await say(c, sid)
    assert status == 409 and body[0][1]["detail"]["code"] == "stream_in_progress"
    assert fake_provider.requests == []


async def test_startup_sweep_closes_only_stale_rows(
    owner: User, client_for: ClientFor, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    c = await client_for(owner)
    s1, s2 = uuid.UUID(await new_session(c)), uuid.UUID(await new_session(c))
    now = SystemClock().now()
    old = now - timedelta(seconds=get_settings().chat_stream_stale_seconds + 60)
    db_session.add_all(
        [
            Message(
                session_id=s1,
                seq=1,
                role="assistant",
                status="streaming",
                created_at=old,
                updated_at=old,
            ),
            Message(
                session_id=s2,
                seq=1,
                role="assistant",
                status="streaming",
                created_at=now,
                updated_at=now,
            ),
        ]
    )
    await db_session.commit()
    assert await close_stale_streams() == 1
    assert [m.status for m in await messages(db_session, str(s1))] == ["error"]
    assert [m.status for m in await messages(db_session, str(s2))] == ["streaming"]


async def test_heartbeat_while_provider_is_quiet(
    app: Any,
    owner: User,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c = await client_for(owner)
    sid = await new_session(c)
    monkeypatch.setattr(get_settings(), "chat_heartbeat_seconds", 0.05)
    fake_provider.hang_after = 0
    call = StreamCall()
    headers = await auth_headers(owner)
    async with anyio.create_task_group() as tg:
        tg.start_soon(post_message_task(app, f"/api/v1/sessions/{sid}/messages", headers, call))
        with anyio.fail_after(5):
            await wait_until(lambda: bytes(call.body).count(b": keep-alive\n\n") >= 2)
        fake_provider.release.set()
    assert call.events[-1][0] == "done"


# --- access rules --------------------------------------------------------------------


async def test_requires_authentication_and_permission(
    api_client: AsyncClient, make_user: MakeUser, client_for: ClientFor
) -> None:
    for method in ("GET", "POST"):
        r = await api_client.request(method, f"/api/v1/sessions/{ZERO}/messages")
        assert r.status_code == 401
    c = await client_for(await make_user(permissions=["documents.read_shared"]))
    assert (await c.get(f"/api/v1/sessions/{ZERO}/messages")).status_code == 403
    r = await c.post(f"/api/v1/sessions/{ZERO}/messages", json={"content": "x"})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "permission_denied"


async def test_private_session_messages_hidden_from_others(
    owner: User,
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    c = await client_for(owner)
    sid = await new_session(c)
    await say(c, sid, "secret question")
    for other in (await make_user("peer"), await make_user("boss", role="admin")):
        oc = await client_for(other)
        r = await oc.get(f"/api/v1/sessions/{sid}/messages")
        assert r.status_code == 404 and r.json()["detail"]["code"] == "session_not_found"
        assert "secret question" not in r.text
        r = await oc.post(f"/api/v1/sessions/{sid}/messages", json={"content": "x"})
        assert r.status_code == 404
    assert len(await messages(db_session, sid)) == 2
    assert len(fake_provider.requests) == 1


async def test_shared_session_readable_but_read_level_cannot_post(
    owner: User,
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    c = await client_for(owner)
    sid = await new_session(c)
    await say(c, sid, "shared question")
    await c.patch(f"/api/v1/sessions/{sid}", json={"team_access": "read"})
    peer = await client_for(await make_user("peer"))
    r = await peer.get(f"/api/v1/sessions/{sid}/messages")
    assert r.status_code == 200 and r.json()["total"] == 2
    r = await peer.post(f"/api/v1/sessions/{sid}/messages", json={"content": "hijack"})
    # Sharing with ``visibility`` opens the session to the team for reading only.
    assert r.status_code == 403 and r.json()["detail"]["code"] == "session_read_only"
    assert len(await messages(db_session, sid)) == 2
    assert len(fake_provider.requests) == 1


async def test_archived_session_refuses_messages(
    owner: User, client_for: ClientFor, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    c = await client_for(owner)
    sid = await new_session(c)
    await c.patch(f"/api/v1/sessions/{sid}", json={"archived": True})
    status, body = await say(c, sid)
    assert status == 409 and body[0][1]["detail"]["code"] == "session_archived"
    assert await messages(db_session, sid) == []
    assert (await c.get(f"/api/v1/sessions/{sid}/messages")).status_code == 200


async def test_disabled_provider_refuses_messages(
    owner: User, client_for: ClientFor, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    c = await client_for(owner)
    sid = await new_session(c)
    await db_session.execute(text("UPDATE providers SET enabled = false WHERE id = 'local'"))
    await db_session.commit()
    status, body = await say(c, sid)
    assert status == 409 and body[0][1]["detail"]["code"] == "provider_unavailable"
    assert await messages(db_session, sid) == []
    assert fake_provider.requests == []


async def test_message_validation(
    owner: User, client_for: ClientFor, fake_provider: FakeProvider
) -> None:
    c = await client_for(owner)
    sid = await new_session(c)
    for bad in ({}, {"content": ""}, {"content": "   "}, {"content": "x", "role": "assistant"}):
        r = await c.post(f"/api/v1/sessions/{sid}/messages", json=bad)
        assert r.status_code == 422, bad
    r = await c.post(f"/api/v1/sessions/{ZERO}/messages", json={"content": "x"})
    assert r.status_code == 404


async def test_cookie_auth_needs_csrf_header(
    app: Any, owner: User, fake_provider: FakeProvider
) -> None:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        r = await c.post(
            "/api/v1/auth/login",
            json={"username": "owner", "password": DEFAULT_PASSWORD, "transport": "cookie"},
        )
        assert r.status_code == 200
        r = await c.post(
            "/api/v1/sessions",
            json={"title": "t", "provider": "local", "model": "m"},
            headers={CSRF_HEADER: "1"},
        )
        sid = r.json()["id"]
        path = f"/api/v1/sessions/{sid}/messages"
        r = await c.post(path, json={"content": "Hi"})
        assert r.status_code == 403 and r.json()["detail"]["code"] == "csrf_header_required"
        assert fake_provider.requests == []
        r = await c.post(path, json={"content": "Hi"}, headers={CSRF_HEADER: "1"})
        assert r.status_code == 200
        assert parse_sse(r.content)[-1][0] == "done"
        assert (await c.get(path)).json()["total"] == 2


async def test_real_server_disconnect_keeps_the_answer(
    app: Any,
    owner: User,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    """Through uvicorn and a real socket: closing the connection does not stop the
    answer; the stop endpoint does."""
    c = await client_for(owner)
    sid = await new_session(c)
    fake_provider.hang_after = 1
    headers = await auth_headers(owner)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="warning"))

    async with anyio.create_task_group() as tg:
        tg.start_soon(partial(server.serve, sockets=[sock]))
        with anyio.fail_after(10):
            await wait_until(lambda: server.started)
            async with AsyncClient(base_url=f"http://127.0.0.1:{port}", headers=headers) as real:
                path = f"/api/v1/sessions/{sid}/messages"
                async with real.stream("POST", path, json={"content": "Hi"}) as r:
                    assert r.status_code == 200
                    assert r.headers["content-type"].startswith("text/event-stream")
                    async for chunk in r.aiter_bytes():
                        if b"event: delta" in chunk:
                            break
                await anyio.sleep(0.2)
                assert fake_provider.streams_closed == 0
                answer_id = (await messages(db_session, sid))[1].id
                stopped = await real.post(f"{path}/{answer_id}/stop")
                assert stopped.status_code == 204
            await wait_until(lambda: fake_provider.streams_closed == 1)
        server.should_exit = True

    assert not fake_provider.release.is_set()
    rows = await messages(db_session, sid)
    assert (rows[1].status, rows[1].content) == ("cancelled", "Hello")


# --- access, limits, cleanup ---------------------------------------------------------


async def test_peer_loses_access_when_the_session_is_unshared(
    owner: User, make_user: MakeUser, client_for: ClientFor, fake_provider: FakeProvider
) -> None:
    c = await client_for(owner)
    sid = await new_session(c)
    await say(c, sid, "q")
    peer = await client_for(await make_user("peer"))
    assert (await peer.get(f"/api/v1/sessions/{sid}/messages")).status_code == 404
    await c.patch(f"/api/v1/sessions/{sid}", json={"team_access": "read"})
    assert (await peer.get(f"/api/v1/sessions/{sid}/messages")).status_code == 200
    await c.patch(f"/api/v1/sessions/{sid}", json={"team_access": "none"})
    r = await peer.get(f"/api/v1/sessions/{sid}/messages")
    assert r.status_code == 404
    assert "q" not in r.text.replace("session", "")  # nothing of the content
    r = await peer.post(f"/api/v1/sessions/{sid}/messages", json={"content": "x"})
    assert r.status_code == 404


async def test_oversized_message_is_refused_without_echo(
    owner: User, client_for: ClientFor, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    c = await client_for(owner)
    sid = await new_session(c)
    big = "SENTINEL-" + "A" * 100_000
    r = await c.post(f"/api/v1/sessions/{sid}/messages", json={"content": big})
    assert r.status_code == 422
    assert "SENTINEL" not in r.text and len(r.content) < 2_000
    assert await messages(db_session, sid) == []
    assert fake_provider.requests == []


async def test_unusual_stop_reason_still_finalizes_the_row(
    owner: User, client_for: ClientFor, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    """A value the database rejects must not leave the answer ``streaming``."""
    fake_provider.stop_reason = "x" * 500  # longer than the column
    c = await client_for(owner)
    sid = await new_session(c)
    status, events = await say(c, sid, "q")
    assert status == 200 and events[-1][0] == "done"
    answer = (await messages(db_session, sid))[1]
    assert answer.status == "complete" and answer.content == "Hello, world"
    assert answer.stop_reason is None and answer.completed_at is not None
    status, _ = await say(c, sid, "again")  # no stuck streaming row
    assert status == 200


async def test_per_user_stream_cap_across_sessions(
    owner: User,
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("MAGI_CHAT_MAX_STREAMS_PER_USER", "2")
    get_settings.cache_clear()
    try:
        c = await client_for(owner)
        busy = [await new_session(c) for _ in range(2)]
        target = await new_session(c)
        for sid in busy:  # two answers to the owner's questions streaming elsewhere
            db_session.add(
                Message(
                    session_id=uuid.UUID(sid),
                    seq=1,
                    role="user",
                    author_id=owner.id,
                    content="q",
                    status="complete",
                    created_at=clock.now(),
                    updated_at=clock.now(),
                )
            )
            db_session.add(
                Message(
                    session_id=uuid.UUID(sid),
                    seq=2,
                    role="assistant",
                    content="",
                    status="streaming",
                    created_at=clock.now(),
                    updated_at=clock.now(),
                )
            )
        await db_session.commit()

        status, body = await say(c, target, "q")
        assert status == 429 and body[0][1]["detail"]["code"] == "too_many_streams"
        assert await messages(db_session, target) == []  # nothing was saved
        assert fake_provider.requests == []

        # Another user is not affected, and finishing an answer frees a slot.
        other = await client_for(await make_user("other"))
        assert (await say(other, await new_session(other), "hi"))[0] == 200
        await db_session.execute(
            text("UPDATE messages SET status = 'cancelled' WHERE session_id = :s"),
            {"s": uuid.UUID(busy[0])},
        )
        await db_session.commit()
        assert (await say(c, target, "q"))[0] == 200
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


async def _post_with_failing_send(
    app: Any, headers: dict[str, str], sid: str, fail_on: int
) -> None:
    """POST a message through an ASGI ``send`` that raises on its n-th call (1-based)."""
    sent = 0

    async def send(message: Any) -> None:
        nonlocal sent
        sent += 1
        if sent == fail_on:
            raise OSError("client went away")

    received = False

    async def receive() -> Any:
        nonlocal received
        if not received:
            received = True
            return {"type": "http.request", "body": b'{"content": "Hi"}', "more_body": False}
        await anyio.sleep_forever()

    path = f"/api/v1/sessions/{sid}/messages"
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"test"), (b"content-type", b"application/json")]
        + [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        "client": ("127.0.0.1", 50000),
        "server": ("test", 80),
    }
    with anyio.move_on_after(5):
        try:
            await app(scope, receive, send)
        except OSError:
            pass


@pytest.mark.parametrize("fail_on_send", [1, 2])
async def test_answer_completes_and_lease_is_released_when_the_request_stream_fails(
    app: Any,
    owner: User,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    fail_on_send: int,
) -> None:
    """Before, a stream that could not even start cancelled the answer; now the answer
    does not depend on the request at all."""
    from magi.balthasar.registry import registry
    from magi.casper import live

    c = await client_for(owner)
    sid = await new_session(c)
    await _post_with_failing_send(app, await auth_headers(owner), sid, fail_on_send)
    with anyio.fail_after(5):
        while live.manager._running:  # noqa: ASYNC110
            await anyio.sleep(0.01)
    rows = await messages(db_session, sid)
    assert [(m.status, m.content) for m in rows] == [
        ("complete", "Hi"),
        ("complete", "Hello, world"),
    ]
    await registry.invalidate("local")  # closes the adapter only if no lease is left
    assert fake_provider.aclose_calls == 1
