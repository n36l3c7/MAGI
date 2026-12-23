"""Hardening of collaborative sessions: drafts coalesced and capped, queues bounded in
bytes, live streams capped per user, access changes acted on at once (including one
that lands between a subscriber's check and its attachment), unknown askers, redacted
answers that tell nothing, and an asker who loses the right to ask. Negative cases
throughout: what must be refused or stopped is."""

import uuid
from functools import partial
from typing import Any

import anyio
import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import live as live_module
from magi.casper.clock import FakeClock
from magi.casper.session_access import Level
from magi.config import get_settings
from magi.orchestrator import pipeline
from tests.conftest import AuthHeaders, ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.live_helpers import API, live, names, of, wait_closed, wait_for
from tests.sse_driver import parse_sse, wait_until
from tests.test_live_channel import answer_id, invite, named, new_session
from tests.test_orchestrator_api import KERBEROS
from tests.test_search import make_doc

pytestmark = pytest.mark.integration

COLLABORATOR = ["sessions.use", "sessions.collaborate", "documents.write_own"]


@pytest.fixture(autouse=True)
def _setup(
    fake_provider: FakeProvider, fake_embedder: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A long heartbeat: only the hooks under test may end a stream quickly.
    monkeypatch.setattr(get_settings(), "chat_heartbeat_seconds", 30.0)


def code(r: Any) -> str:
    return str(r.json()["detail"]["code"])


def _sub(session_id: uuid.UUID, user_id: uuid.UUID | None = None) -> live_module.Subscriber:
    return live_module.Subscriber(
        session_id=session_id,
        user_id=user_id or uuid.uuid4(),
        display_name="x",
        login_session_id=uuid.uuid4(),
        clock=FakeClock(),
        kind=live_module.Kind.EVENTS,
        level=Level.READ,
        include_shared=True,
    )


def _drain(sub: live_module.Subscriber) -> list[bytes]:
    out: list[bytes] = []
    while not sub.queue.empty():
        frame = sub.take(sub.queue.get_nowait())
        if frame is not None:
            out.append(frame)
    return out


# --- H1: drafts coalesced, queues bounded in bytes, draft cap -------------------------


def test_drafts_are_coalesced_per_author() -> None:
    hub = live_module.Hub()
    sid, alice, bob = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    listener = _sub(sid)
    hub.room(sid).subscribers.append(listener)
    for i in range(50):
        hub.set_draft(sid, alice, f"alice {i}")
    hub.publish(sid, b"event: floor\n\n")
    hub.set_draft(sid, bob, "bob 0")
    hub.set_draft(sid, alice, "alice last")
    # One pending draft per author, never a backlog.
    assert listener.queue.qsize() == 3
    frames = _drain(listener)
    assert len(frames) == 3
    assert b"alice last" in frames[0] and b"alice 49" not in frames[0]
    assert frames[1] == b"event: floor\n\n" and b"bob 0" in frames[2]
    assert listener.queued_bytes == 0
    # After it went out, the next draft queues again.
    hub.set_draft(sid, alice, "alice again")
    assert [b"alice again" in f for f in _drain(listener)] == [True]


def test_a_subscriber_too_far_behind_in_bytes_is_dropped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(live_module, "QUEUE_BYTES_LIMIT", 300)
    hub = live_module.Hub()
    sid = uuid.uuid4()
    slow, fast = _sub(sid), _sub(sid)
    hub.room(sid).subscribers += [slow, fast]
    hub.publish(sid, b"x" * 200)
    _drain(fast)
    assert not slow.closed and slow.queued_bytes == 200
    hub.publish(sid, b"y" * 200)  # 400 bytes waiting: too many
    assert slow.closed and slow.queued_bytes == 0
    assert _drain(fast) == [b"y" * 200]
    # A growing draft counts too, even when it replaces a pending one.
    other = _sub(sid)
    hub.room(sid).subscribers.append(other)
    author = uuid.uuid4()
    hub.set_draft(sid, author, "z" * 10)
    assert not other.closed and other.queue.qsize() == 1
    hub.set_draft(sid, author, "w" * 400)
    assert other.closed


async def test_draft_length_is_capped(
    make_user: MakeUser, client_for: ClientFor, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert get_settings().draft_max_chars == 8000
    owner = await client_for(await make_user("owner"))
    sid = await new_session(owner)
    path = f"{API}/sessions/{sid}/draft"
    r = await owner.put(path, json={"text": "x" * 8001})
    assert r.status_code == 422 and code(r) == "draft_too_long"
    assert "xxxx" not in r.text
    r = await owner.put(path, json={"text": "x" * 8000})
    assert r.status_code == 204, r.text
    monkeypatch.setattr(get_settings(), "draft_max_chars", 5)
    monkeypatch.setattr(get_settings(), "draft_min_interval_ms", 0)
    r = await owner.put(path, json={"text": "123456"})
    assert r.status_code == 422 and code(r) == "draft_too_long"
    assert (await owner.put(path, json={"text": "12345"})).status_code == 204


async def test_draft_cap_does_not_reveal_anything_to_a_reader(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    owner = await client_for(await make_user("owner"))
    sid = await new_session(owner)
    reader_user = await named(make_user, db_session, "reader")
    await invite(owner, sid, reader_user, "read")
    r = await (await client_for(reader_user)).put(
        f"{API}/sessions/{sid}/draft", json={"text": "x" * 9000}
    )
    assert r.status_code == 403 and code(r) == "session_read_only"


# --- H2: live streams per user -------------------------------------------------------


async def test_live_streams_are_capped_per_user(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert get_settings().live_max_streams_per_user == 12
    monkeypatch.setattr(get_settings(), "live_max_streams_per_user", 2)
    owner_user = await make_user("owner")
    owner = await client_for(owner_user)
    first, second = await new_session(owner), await new_session(owner)
    other_user = await make_user("other")
    await owner.patch(f"{API}/sessions/{first}", json={"team_access": "read"})
    async with live(app) as room:
        headers = await auth_headers(owner_user)
        a = await room.open(first, headers)
        b = await room.open(second, headers)
        refused = await room.open(first, headers)
        await wait_closed(refused)
        assert refused.status == 429
        assert refused.json["detail"]["code"] == "too_many_live_streams"
        assert not a.finished.is_set() and not b.finished.is_set()
        # Somebody else is not affected.
        c = await room.open(first, await auth_headers(other_user))
        assert c.status == 200 and not c.finished.is_set()
        # Closing one makes room again.
        b.disconnect.set()
        await wait_closed(b)
        with anyio.fail_after(5):
            await wait_until(lambda: live_module.hub.live_streams(owner_user.id) == 1)
        again = await room.open(second, headers)
        assert again.status == 200 and not again.finished.is_set()
        assert live_module.hub.live_streams(owner_user.id) == 2


# --- H3: access changes acted on at once ---------------------------------------------


async def test_revoke_between_check_and_attach_is_caught(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner_user = await named(make_user, db_session, "owner")
    owner = await client_for(owner_user)
    sid = await new_session(owner)
    member = await named(make_user, db_session, "member")
    await invite(owner, sid, member, "read")
    original = live_module.connect

    async def removed_meanwhile(db: Any, chat: Any, sub: Any) -> None:
        # The member is removed after their access check, before they attach.
        if sub.user_id == member.id:
            r = await owner.delete(f"{API}/sessions/{sid}/members/{member.id}")
            assert r.status_code == 204
        await original(db, chat, sub)

    monkeypatch.setattr(live_module, "connect", removed_meanwhile)
    async with live(app) as room:
        m = await room.open(sid, await auth_headers(member))
        await wait_closed(m)
        assert names(m)[-1] == "revoked"


async def test_attach_without_a_change_is_not_rechecked(
    app: Any, make_user: MakeUser, client_for: ClientFor, auth_headers: AuthHeaders
) -> None:
    owner_user = await make_user("owner")
    owner = await client_for(owner_user)
    sid = await new_session(owner)
    async with live(app) as room:
        o = await room.open(sid, await auth_headers(owner_user))
        (sub,) = live_module.hub.rooms[uuid.UUID(sid)].subscribers
        assert sub.mark == live_module.hub.mark(uuid.UUID(sid))
        await anyio.sleep(0.05)
        assert not o.finished.is_set()


async def _custom_role(admin: AsyncClient, name: str, perms: list[str]) -> str:
    r = await admin.post(f"{API}/roles", json={"name": name, "permissions": perms})
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


async def test_role_permission_change_drops_listeners_at_once(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    db_session: AsyncSession,
) -> None:
    admin = await client_for(await make_user("boss", role="admin"))
    role_id = await _custom_role(admin, "watchers", ["sessions.use", "documents.read_shared"])
    peer = await make_user("peer")
    r = await admin.patch(f"{API}/users/{peer.id}", json={"role_id": role_id})
    assert r.status_code == 200, r.text
    owner_user = await make_user("owner")
    owner = await client_for(owner_user)
    sid = await new_session(owner)
    await owner.patch(f"{API}/sessions/{sid}", json={"team_access": "read"})
    async with live(app) as room:
        p = await room.open(sid, await auth_headers(peer))
        o = await room.open(sid, await auth_headers(owner_user))
        r = await admin.patch(
            f"{API}/roles/{role_id}", json={"permissions": ["documents.read_shared"]}
        )
        assert r.status_code == 200, r.text
        await wait_closed(p)
        assert names(p)[-1] == "revoked"
        await anyio.sleep(0.05)
        assert not o.finished.is_set()


@pytest.mark.parametrize("how", ["deactivate", "logout"])
async def test_account_changes_drop_listeners_at_once(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    how: str,
) -> None:
    admin = await client_for(await make_user("boss", role="admin"))
    owner_user = await make_user("owner")
    owner = await client_for(owner_user)
    sid = await new_session(owner)
    await owner.patch(f"{API}/sessions/{sid}", json={"team_access": "read"})
    peer = await make_user("peer")
    headers = await auth_headers(peer)
    async with live(app) as room:
        p = await room.open(sid, headers)
        o = await room.open(sid, await auth_headers(owner_user))
        if how == "deactivate":
            r = await admin.patch(f"{API}/users/{peer.id}", json={"is_active": False})
        else:
            async with AsyncClient(
                transport=_transport(app), base_url="http://test", headers=headers
            ) as same_login:
                r = await same_login.post(f"{API}/auth/logout")
        assert r.status_code in (200, 204), r.text
        await wait_closed(p)
        assert names(p)[-1] == "revoked"
        assert not o.finished.is_set()


def _transport(app: Any) -> Any:
    from httpx import ASGITransport

    return ASGITransport(app=app)


async def test_document_made_personal_drops_readers_of_the_running_answer_at_once(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    general_id: str,
) -> None:
    author_user = await named(make_user, db_session, "author", role="editor")
    author = await client_for(author_user)
    did = await make_doc(author, general_id, KERBEROS, title="Runbook", visibility="shared")
    owner_user = await named(make_user, db_session, "owner", role="editor")
    owner = await client_for(owner_user)
    sid = await new_session(owner)
    seeing = await named(make_user, db_session, "seeing")
    await invite(owner, sid, seeing, "read")
    fake_provider.deltas = ["first ", "AFTERCANARY"]
    fake_provider.hang_after = 1
    async with live(app) as room:
        s = await room.open(sid, await auth_headers(seeing))
        post = room.post(sid, await auth_headers(owner_user), "kerberoasting detection")
        await wait_for(s, "answer.delta")
        r = await author.patch(f"{API}/documents/{did}", json={"visibility": "personal"})
        assert r.status_code == 200, r.text
        await wait_closed(s)
        assert names(s)[-1] == "revoked"
        fake_provider.release.set()
        with anyio.fail_after(5):
            await post.finished.wait()
    assert b"AFTERCANARY" not in bytes(s.body)


# --- H4: unknown asker ---------------------------------------------------------------


async def test_an_answer_with_an_unknown_asker_is_not_taken_for_the_owners(
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    general_id: str,
) -> None:
    author = await client_for(await named(make_user, db_session, "author", role="editor"))
    did = await make_doc(author, general_id, KERBEROS, title="Runbook", visibility="shared")
    owner = await client_for(await named(make_user, db_session, "owner", role="editor"))
    sid = await new_session(owner)
    fake_provider.deltas = ["UNKNOWNCANARY [S1]"]
    events = parse_sse(
        (
            await owner.post(f"{API}/sessions/{sid}/messages", json={"content": "kerberoasting"})
        ).content
    )
    mid = events[-1][1]["message_id"]
    # The source becomes personal to its author; the asker is unknown.
    await db_session.execute(
        text("UPDATE documents SET visibility = 'personal' WHERE id = :d"), {"d": did}
    )
    await db_session.execute(
        text("UPDATE messages SET author_id = NULL WHERE session_id = :s AND role = 'user'"),
        {"s": sid},
    )
    await db_session.commit()
    items = (await owner.get(f"{API}/sessions/{sid}/messages")).json()["items"]
    answer = next(m for m in items if m["id"] == mid)
    assert answer["redacted"] is True and "UNKNOWNCANARY" not in str(items)
    r = await owner.get(f"{API}/messages/{mid}/context")
    assert r.status_code == 200 and r.json()["system_prompt"] is None
    assert r.json()["user_turn"] is None


async def test_users_who_asked_cannot_be_deleted(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    from sqlalchemy.exc import IntegrityError

    owner_user = await make_user("owner")
    owner = await client_for(owner_user)
    sid = await new_session(owner)
    member = await named(make_user, db_session, "member")
    await invite(owner, sid, member, "write")
    r = await (await client_for(member)).post(
        f"{API}/sessions/{sid}/messages", json={"content": "q"}
    )
    assert r.status_code == 200
    with pytest.raises(IntegrityError):
        await db_session.execute(text("DELETE FROM users WHERE id = :u"), {"u": member.id})
        await db_session.commit()
    await db_session.rollback()


# --- H5: redacted answers tell nothing -----------------------------------------------


async def test_redacted_answers_carry_no_size_or_timing(
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    general_id: str,
) -> None:
    owner = await client_for(await named(make_user, db_session, "owner", role="editor"))
    await make_doc(owner, general_id, KERBEROS, title="Runbook", visibility="shared")
    sid = await new_session(owner)
    blind = await named(make_user, db_session, "blind", permissions=["sessions.use"])
    await invite(owner, sid, blind, "read")
    fake_provider.deltas = ["SIZECANARY [S1]"]
    r = await owner.post(f"{API}/sessions/{sid}/messages", json={"content": "kerberoasting"})
    assert parse_sse(r.content)[-1][0] == "done"
    mine = (await owner.get(f"{API}/sessions/{sid}/messages")).json()["items"][1]
    assert mine["input_tokens"] == 12 and mine["stop_reason"] == "end_turn"
    theirs = (await (await client_for(blind)).get(f"{API}/sessions/{sid}/messages")).json()
    answer = theirs["items"][1]
    assert answer["redacted"] is True
    for name in (
        "input_tokens",
        "output_tokens",
        "stop_reason",
        "error_kind",
        "completed_at",
        "provider",
        "model",
    ):
        assert answer[name] is None, name
    assert answer["content"] == "" and answer["citations"] == []
    assert {"id", "seq", "role", "status", "created_at"} <= set(answer)
    assert answer["status"] == "complete" and answer["seq"] == 2


# --- H6: an asker who may no longer ask ----------------------------------------------


async def test_second_barrier_refuses_an_asker_removed_before_sending(
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner_user = await named(make_user, db_session, "owner")
    owner = await client_for(owner_user)
    sid = await new_session(owner)
    member = await named(make_user, db_session, "member")
    await invite(owner, sid, member, "write")
    original = pipeline.second_barrier

    async def removed_meanwhile(inp: Any, assembly: Any, *behind: Any) -> Any:
        # Lowered to read straight in the database: no route hook, only the barrier.
        await db_session.execute(
            text("UPDATE session_members SET level = 'read' WHERE user_id = :u"),
            {"u": member.id},
        )
        await db_session.commit()
        return await original(inp, assembly, *behind)

    monkeypatch.setattr(pipeline, "second_barrier", removed_meanwhile)
    r = await (await client_for(member)).post(
        f"{API}/sessions/{sid}/messages", json={"content": "q"}
    )
    events = parse_sse(r.content)
    assert events[-1][0] == "error" and events[-1][1]["kind"] == "access_revoked"
    assert fake_provider.requests == []
    # The owner is never refused by it.
    r = await owner.post(f"{API}/sessions/{sid}/messages", json={"content": "q"})
    assert parse_sse(r.content)[-1][0] == "done"


async def _running_answer_of(
    room: Any, sid: str, headers: dict[str, str], fake: FakeProvider
) -> Any:
    fake.hang_after = 1
    fake.release = anyio.Event()
    post = room.post(sid, headers, "q")
    with anyio.fail_after(5):
        await post.first_delta.wait()
    return post


@pytest.mark.parametrize("change", ["remove", "lower", "unshare"])
async def test_losing_write_stops_the_running_answer(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    change: str,
) -> None:
    owner_user = await named(make_user, db_session, "owner")
    owner = await client_for(owner_user)
    sid = await new_session(owner)
    member = await named(make_user, db_session, "member")
    await invite(owner, sid, member, "write")
    async with live(app) as room:
        o = await room.open(sid, await auth_headers(owner_user))
        post = await _running_answer_of(room, sid, await auth_headers(member), fake_provider)
        mid = str(await answer_id(db_session, sid))
        if change == "remove":
            r = await owner.delete(f"{API}/sessions/{sid}/members/{member.id}")
        elif change == "lower":
            r = await owner.put(f"{API}/sessions/{sid}/members/{member.id}", json={"level": "read"})
        else:
            r = await owner.patch(f"{API}/sessions/{sid}", json={"visibility": "private"})
        assert r.status_code in (200, 204), r.text
        done = await wait_for(o, "answer.done", partial(_is, mid))
        assert done["status"] == "cancelled"
        await wait_closed(post)
    status = (
        await db_session.execute(text("SELECT status FROM messages WHERE id = :m"), {"m": mid})
    ).scalar_one()
    await db_session.commit()
    assert status == "cancelled"


async def test_unrelated_membership_changes_do_not_stop_the_answer(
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
    member = await named(make_user, db_session, "member")
    other = await named(make_user, db_session, "other")
    await invite(owner, sid, member, "write")
    await invite(owner, sid, other, "write")
    async with live(app) as room:
        o = await room.open(sid, await auth_headers(owner_user))
        post = await _running_answer_of(room, sid, await auth_headers(member), fake_provider)
        # Someone else lowered, the asker kept at write through team access.
        r = await owner.put(f"{API}/sessions/{sid}/members/{other.id}", json={"level": "read"})
        assert r.status_code == 200
        r = await owner.patch(f"{API}/sessions/{sid}", json={"team_access": "write"})
        assert r.status_code == 200
        r = await owner.put(f"{API}/sessions/{sid}/members/{member.id}", json={"level": "read"})
        assert r.status_code == 200  # still write through the team level
        await anyio.sleep(0.1)
        assert "answer.done" not in names(o)
        fake_provider.release.set()
        done = await wait_for(o, "answer.done")
        assert done["status"] == "complete"
        await wait_closed(post)
    assert of(o, "answer.done")[-1]["status"] == "complete"


def _is(message_id: str, data: Any) -> bool:
    return bool(data["message_id"] == message_id)
