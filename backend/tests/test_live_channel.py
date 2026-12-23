"""Live channel: presence, drafts, messages and answers fanned out to every reader of a
session, decided per subscriber. Negative cases: an outsider cannot listen, a reader
who may not read every source of an answer never receives a byte of it (live, late or
after a source changed), a revoked member, a logged-out or deactivated user is dropped,
drafts are never logged or audited, and leave no message."""

import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC
from typing import Any

import anyio
import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from magi import db as magi_db
from magi.casper import live as live_module
from magi.casper.clock import FakeClock
from magi.casper.models import AuditEvent, User
from magi.casper.session_access import Level
from magi.config import get_settings
from tests.conftest import AuthHeaders, ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.live_helpers import API, live, names, of, wait_closed, wait_for
from tests.sse_driver import StreamCall, parse_sse, wait_until
from tests.test_orchestrator_api import KERBEROS, collection
from tests.test_search import make_doc

pytestmark = pytest.mark.integration

ANSWER = ["ANSWERCANARY one ", "[S1] ANSWERCANARY two"]
TITLE = "TITLECANARY runbook"


@pytest.fixture(autouse=True)
def _setup(
    fake_provider: FakeProvider, fake_embedder: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Re-checks run on every heartbeat: keep it short.
    monkeypatch.setattr(get_settings(), "chat_heartbeat_seconds", 0.05)


async def named(make_user: MakeUser, db: AsyncSession, username: str, **kw: Any) -> User:
    user = await make_user(username, **kw)
    user.display_name = username.capitalize()
    await db.commit()
    return user


async def new_session(c: AsyncClient) -> str:
    r = await c.post(f"{API}/sessions", json={"title": "Room", "provider": "local", "model": "m"})
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


async def invite(owner: AsyncClient, sid: str, user: User, level: str) -> None:
    r = await owner.put(
        f"{API}/sessions/{sid}/members/{user.id}",
        json={"level": level, "acknowledge_personal_sources": True},
    )
    assert r.status_code == 200, r.text


async def ask(c: AsyncClient, sid: str, content: str) -> list[tuple[str, Any]]:
    r = await c.post(f"{API}/sessions/{sid}/messages", json={"content": content})
    assert r.status_code == 200, r.text
    return parse_sse(r.content)


async def answer_id(db: AsyncSession, sid: str) -> uuid.UUID:
    row = (
        await db.execute(
            text(
                "SELECT id FROM messages WHERE session_id = :s AND role = 'assistant' "
                "ORDER BY seq DESC LIMIT 1"
            ),
            {"s": sid},
        )
    ).scalar_one()
    await db.commit()
    return uuid.UUID(str(row))


async def started_at(db: AsyncSession, mid: str) -> str:
    """``created_at`` of the answer, as the API writes it."""
    row = (
        await db.execute(text("SELECT created_at FROM messages WHERE id = :m"), {"m": mid})
    ).scalar_one()
    await db.commit()
    return str(row.astimezone(UTC).isoformat()).replace("+00:00", "Z")


def answer_events(call: Any) -> list[str]:
    return [n for n in names(call) if n.startswith("answer.")]


# --- fan-out -------------------------------------------------------------------------


async def test_three_participants_see_presence_draft_message_and_answer(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    owner_user = await named(make_user, db_session, "olivia", role="editor")
    writer_user = await named(make_user, db_session, "walter")
    reader_user = await named(make_user, db_session, "rita")
    owner = await client_for(owner_user)
    sid = await new_session(owner)
    await invite(owner, sid, writer_user, "write")
    await invite(owner, sid, reader_user, "read")
    writer = await client_for(writer_user)

    async with live(app) as room:
        o = await room.open(sid, await auth_headers(owner_user))
        w = await room.open(sid, await auth_headers(writer_user))
        r = await room.open(sid, await auth_headers(reader_user))
        # Connection frames, in order.
        await wait_for(r, "floor")
        assert names(r)[:2] == ["presence", "floor"]
        assert of(r, "floor")[0] == {
            "holder_id": None,
            "holder_display_name": None,
            "expires_at": None,
        }
        everyone = {
            "participants": [
                {"user_id": str(owner_user.id), "display_name": "Olivia", "level": "owner"},
                {"user_id": str(writer_user.id), "display_name": "Walter", "level": "write"},
                {"user_id": str(reader_user.id), "display_name": "Rita", "level": "read"},
            ]
        }
        assert of(r, "presence")[-1] == everyone
        await wait_for(o, "presence", lambda d: d == everyone)

        # The draft reaches the others, not its author; the floor goes to the writer.
        resp = await writer.put(f"{API}/sessions/{sid}/draft", json={"text": "what about"})
        assert resp.status_code == 204, resp.text
        for call in (o, r):
            assert await wait_for(call, "draft") == {
                "author_id": str(writer_user.id),
                "text": "what about",
            }
            held = await wait_for(call, "floor", lambda d: d["holder_id"] is not None)
            assert held["holder_id"] == str(writer_user.id)
            assert held["holder_display_name"] == "Walter"
            assert held["expires_at"] is not None
        await wait_for(w, "floor", lambda d: d["holder_id"] == str(writer_user.id))
        assert "draft" not in names(w)

        events = await ask(writer, sid, "what about T1059?")
        assert events[-1][0] == "done"
        mid = await answer_id(db_session, sid)
        for call in (o, w, r):
            done = await wait_for(call, "answer.done")
            assert done == {"message_id": str(mid), "status": "complete", "grounding": "none"}
            (message,) = of(call, "message")
            assert message["message"]["content"] == "what about T1059?"
            assert message["message"]["author_id"] == str(writer_user.id)
            assert message["message"]["author_display_name"] == "Walter"
            assert message["message"]["asked_by"] == {
                "id": str(writer_user.id),
                "display_name": "Walter",
                "deleted": False,
            }
            assert of(call, "answer.started") == [
                {
                    "message_id": str(mid),
                    "asker_id": str(writer_user.id),
                    "asked_by": {
                        "id": str(writer_user.id),
                        "display_name": "Walter",
                        "deleted": False,
                    },
                    "started_at": await started_at(db_session, str(mid)),
                }
            ]
            phases = [d["phase"] for d in of(call, "answer.phase")]
            assert phases == ["melchior", "at_field", "balthasar"]
            text_ = "".join(d["text"] for d in of(call, "answer.delta"))
            assert text_ == "Hello, world"
            # The floor is released when the answer ends.
            await wait_for(call, "floor", lambda d: d["holder_id"] is None, count=2)
        # The poster's draft was cleared for the others.
        assert of(r, "draft")[-1] == {"author_id": str(writer_user.id), "text": ""}

        # Leaving updates presence for the others.
        r.disconnect.set()
        await wait_closed(r)
        left = {"participants": everyone["participants"][:2]}
        await wait_for(o, "presence", lambda d: d == left)


async def test_outsider_and_anonymous_cannot_listen(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    api_client: AsyncClient,
) -> None:
    owner = await client_for(await make_user("owner"))
    sid = await new_session(owner)
    async with live(app) as room:
        call = await room.open(sid, await auth_headers(await make_user("boss", role="admin")))
        await wait_closed(call)
        assert call.status == 404 and call.json["detail"]["code"] == "session_not_found"
        missing = await room.open(str(uuid.uuid4()), await auth_headers(await make_user("x")))
        await wait_closed(missing)
        assert missing.status == 404
        no_perm = await room.open(
            sid, await auth_headers(await make_user("np", permissions=["documents.read_shared"]))
        )
        await wait_closed(no_perm)
        assert no_perm.status == 403
    r = await api_client.get(f"{API}/sessions/{sid}/events")
    assert r.status_code == 401
    assert live_module.hub.rooms.get(uuid.UUID(sid)) is None or not (
        live_module.hub.rooms[uuid.UUID(sid)].subscribers
    )


# --- per-subscriber decision ---------------------------------------------------------


async def _room_with_source(
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    general_id: str,
) -> tuple[User, AsyncClient, str, str]:
    owner_user = await named(make_user, db_session, "owner", role="editor")
    owner = await client_for(owner_user)
    did = await make_doc(owner, general_id, KERBEROS, title=TITLE, visibility="shared")
    sid = await new_session(owner)
    return owner_user, owner, sid, did


async def test_withheld_answer_sends_no_text_to_a_reader_without_shared_access(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    general_id: str,
) -> None:
    owner_user, owner, sid, _ = await _room_with_source(
        make_user, client_for, db_session, general_id
    )
    blind = await named(make_user, db_session, "blind", permissions=["sessions.use"])
    seeing = await named(make_user, db_session, "seeing")
    await invite(owner, sid, blind, "read")
    await invite(owner, sid, seeing, "read")
    fake_provider.deltas = list(ANSWER)

    async with live(app) as room:
        b = await room.open(sid, await auth_headers(blind))
        s = await room.open(sid, await auth_headers(seeing))
        o = await room.open(sid, await auth_headers(owner_user))
        events = await ask(owner, sid, "kerberoasting detection")
        assert [c["label"] for c in events[-1][1]["citations"]] == ["S1"]
        mid = str(await answer_id(db_session, sid))
        for call in (b, s, o):
            await wait_for(call, "answer.done")

    raw = bytes(b.body)
    assert b"ANSWERCANARY" not in raw and b"TITLECANARY" not in raw
    assert of(b, "answer.withheld") == [
        {"message_id": mid, "started_at": await started_at(db_session, mid)}
    ]
    assert not {"answer.delta", "answer.reset", "answer.snapshot"} & set(names(b))
    # The withholding comes before anything about the answer's text.
    sequence = answer_events(b)
    assert sequence.index("answer.withheld") < sequence.index("answer.done")
    for call in (s, o):
        assert "answer.withheld" not in names(call)
        assert "ANSWERCANARY one [S1] ANSWERCANARY two" == "".join(
            d["text"] for d in of(call, "answer.delta")
        )
    # The list endpoint agrees afterwards.
    listing = (await (await client_for(blind)).get(f"{API}/sessions/{sid}/messages")).json()
    assert listing["items"][1]["redacted"] is True


async def test_withheld_when_a_source_becomes_personal_before_the_decision(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    general_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A document of a third user retrieved for the answer becomes personal right before
    the decision: a reader who could read it a moment ago gets nothing."""
    author = await named(make_user, db_session, "author", role="editor")
    did = await make_doc(
        await client_for(author), general_id, KERBEROS, title=TITLE, visibility="shared"
    )
    owner_user = await named(make_user, db_session, "owner", role="editor")
    owner = await client_for(owner_user)
    sid = await new_session(owner)
    seeing = await named(make_user, db_session, "seeing")
    await invite(owner, sid, seeing, "read")
    fake_provider.deltas = list(ANSWER)

    original = live_module.LiveTurn.context_ready

    async def flip_then_decide(self: Any, prepared: Any) -> None:
        async with magi_db.get_sessionmaker()() as db:
            await db.execute(
                text("UPDATE documents SET visibility = 'personal' WHERE id = :d"), {"d": did}
            )
            await db.commit()
        await original(self, prepared)

    monkeypatch.setattr(live_module.LiveTurn, "context_ready", flip_then_decide)
    async with live(app) as room:
        s = await room.open(sid, await auth_headers(seeing))
        await ask(owner, sid, "kerberoasting detection")
        await wait_for(s, "answer.done")
    assert "answer.withheld" in names(s)
    assert b"ANSWERCANARY" not in bytes(s.body) and b"TITLECANARY" not in bytes(s.body)


async def test_late_joiners_get_a_snapshot_or_the_withholding(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    general_id: str,
) -> None:
    owner_user, owner, sid, _ = await _room_with_source(
        make_user, client_for, db_session, general_id
    )
    blind = await named(make_user, db_session, "blind", permissions=["sessions.use"])
    seeing = await named(make_user, db_session, "seeing")
    await invite(owner, sid, blind, "read")
    await invite(owner, sid, seeing, "read")
    fake_provider.deltas = list(ANSWER)
    fake_provider.hang_after = 1

    async with live(app) as room:
        post = room.post(sid, await auth_headers(owner_user), "kerberoasting detection")
        with anyio.fail_after(5):
            await fake_provider.started.wait()
            await post.first_delta.wait()
        mid = str(await answer_id(db_session, sid))
        s = await room.open(sid, await auth_headers(seeing))
        b = await room.open(sid, await auth_headers(blind))
        asked = {
            "message_id": mid,
            "asker_id": str(owner_user.id),
            "asked_by": {"id": str(owner_user.id), "display_name": "Owner", "deleted": False},
            "started_at": await started_at(db_session, mid),
            "phase": "balthasar",
        }
        before = [
            {"phase": "melchior", "warnings": [], "personal_sources_disabled": True},
            {"phase": "at_field", "excluded": []},
        ]
        assert of(s, "answer.snapshot") == [
            {
                **asked,
                "phases": [*before, {"phase": "balthasar", "retrieved_count": 1}],
                "retrieved_count": 1,
                "text": "ANSWERCANARY one ",
                "steps": [],
                "limit": None,
            }
        ]
        # Connection frames in order: presence, floor, (no draft), the answer.
        assert names(s)[:3] == ["presence", "floor", "answer.snapshot"]
        # The phases as a listener who may not read the answer gets them live: no count.
        assert of(b, "answer.withheld") == [{**asked, "phases": [*before, {"phase": "balthasar"}]}]
        assert "answer.snapshot" not in names(b)
        fake_provider.release.set()
        for call in (s, b):
            await wait_for(call, "answer.done")
    assert "".join(d["text"] for d in of(s, "answer.delta")) == "[S1] ANSWERCANARY two"
    assert b"ANSWERCANARY" not in bytes(b.body) and b"TITLECANARY" not in bytes(b.body)


async def test_source_hidden_mid_stream_revokes_the_reader(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    general_id: str,
) -> None:
    author = await named(make_user, db_session, "author", role="editor")
    did = await make_doc(
        await client_for(author), general_id, KERBEROS, title=TITLE, visibility="shared"
    )
    owner_user = await named(make_user, db_session, "owner", role="editor")
    owner = await client_for(owner_user)
    sid = await new_session(owner)
    seeing = await named(make_user, db_session, "seeing")
    await invite(owner, sid, seeing, "read")
    fake_provider.deltas = list(ANSWER)
    fake_provider.hang_after = 1

    async with live(app) as room:
        s = await room.open(sid, await auth_headers(seeing))
        post = room.post(sid, await auth_headers(owner_user), "kerberoasting detection")
        await wait_for(s, "answer.delta")
        await db_session.execute(
            text("UPDATE documents SET visibility = 'personal' WHERE id = :d"), {"d": did}
        )
        await db_session.commit()
        await wait_closed(s)
        assert names(s)[-1] == "revoked"
        fake_provider.release.set()
        with anyio.fail_after(5):
            await post.finished.wait()
    assert b"ANSWERCANARY two" not in bytes(s.body)
    # The asker's own stream completed.
    assert post.events[-1][0] == "done"


async def test_retrieved_count_goes_only_to_who_may_read_the_answer(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    general_id: str,
) -> None:
    owner_user, owner, sid, _ = await _room_with_source(
        make_user, client_for, db_session, general_id
    )
    blind = await named(make_user, db_session, "blind", permissions=["sessions.use"])
    seeing = await named(make_user, db_session, "seeing")
    await invite(owner, sid, blind, "read")
    await invite(owner, sid, seeing, "read")

    def counts(call: StreamCall) -> dict[str, int | None]:
        return {d["phase"]: d.get("retrieved_count") for d in of(call, "answer.phase")}

    async with live(app) as room:
        b = await room.open(sid, await auth_headers(blind))
        s = await room.open(sid, await auth_headers(seeing))
        o = await room.open(sid, await auth_headers(owner_user))
        events = await ask(owner, sid, "kerberoasting detection")
        for call in (b, s, o):
            await wait_for(call, "answer.done")
    direct = {d["phase"]: d.get("retrieved_count") for e, d in events if e == "phase"}
    assert direct == {"melchior": None, "at_field": 1, "balthasar": None}
    assert counts(o) == {"melchior": None, "at_field": 1, "balthasar": 1}
    assert counts(s) == {"melchior": None, "at_field": None, "balthasar": 1}
    assert b"retrieved_count" not in bytes(b.body)


async def test_retrieved_count_leaves_out_documents_the_reader_may_not_see(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, general_id: str
) -> None:
    """Another user's personal document is not even counted (rule 1)."""
    asker = await named(make_user, db_session, "asker", role="editor")
    reader = await named(make_user, db_session, "reader1", role="admin")
    c = await client_for(asker)
    shared = await make_doc(await client_for(reader), general_id, KERBEROS, visibility="shared")
    personal = await make_doc(c, general_id, KERBEROS, visibility="personal")
    clock = FakeClock()
    turn = live_module.LiveTurn(
        hub=live_module.hub,
        session_id=uuid.uuid4(),
        message_id=uuid.uuid4(),
        asker_id=asker.id,
        owner_id=asker.id,
        clock=clock,
        retrieved=(uuid.UUID(shared), uuid.UUID(personal), uuid.UUID(personal)),
    )

    def listener(user: User, key: uuid.UUID | None = None, shared: bool = True) -> Any:
        return live_module.Subscriber(
            session_id=turn.session_id,
            user_id=user.id,
            display_name=user.display_name,
            login_session_id=None,
            clock=clock,
            kind=live_module.Kind.EVENTS,
            level=Level.READ,
            include_shared=shared,
            api_key_id=key,
        )

    own, other = listener(asker), listener(reader)
    narrow = listener(asker, uuid.uuid4(), shared=False)
    counts = await live_module._visible_retrieved(turn, [own, other, narrow])
    assert (counts[own], counts[other], counts[narrow]) == (3, 1, 2)


async def test_at_field_phase_hides_collections_the_reader_cannot_see(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    owner_user = await named(make_user, db_session, "owner", role="admin")
    owner = await client_for(owner_user)
    secret = await collection(owner, "SECRETCOLL", ["claude"])
    await make_doc(owner, secret, KERBEROS, title=TITLE, visibility="shared")
    sid = await new_session(owner)
    blind = await named(make_user, db_session, "blind", permissions=["sessions.use"])
    await invite(owner, sid, blind, "read")

    async with live(app) as room:
        b = await room.open(sid, await auth_headers(blind))
        o = await room.open(sid, await auth_headers(owner_user))
        events = await ask(owner, sid, "kerberoasting detection")
        await wait_for(b, "answer.done")
        await wait_for(o, "answer.done")
    at_field = [d for e, d in events if e == "phase" and d["phase"] == "at_field"]
    assert [c["name"] for c in at_field[0]["excluded"]] == ["SECRETCOLL"]
    mine = [d for d in of(o, "answer.phase") if d["phase"] == "at_field"]
    assert [c["name"] for c in mine[0]["excluded"]] == ["SECRETCOLL"]
    theirs = [d for d in of(b, "answer.phase") if d["phase"] == "at_field"]
    assert theirs[0]["excluded"] == []
    assert at_field[0]["retrieved_count"] == mine[0]["retrieved_count"] == 0
    assert "retrieved_count" not in theirs[0]
    assert b"SECRETCOLL" not in bytes(b.body)


# --- revocation ----------------------------------------------------------------------


async def test_member_removed_mid_stream_is_revoked_and_gets_nothing_after(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # A long heartbeat: the removal itself must drop the member.
    monkeypatch.setattr(get_settings(), "chat_heartbeat_seconds", 30.0)
    owner_user = await named(make_user, db_session, "owner")
    owner = await client_for(owner_user)
    sid = await new_session(owner)
    member = await named(make_user, db_session, "member")
    await invite(owner, sid, member, "read")
    fake_provider.deltas = ["first ", "AFTERCANARY"]
    fake_provider.hang_after = 1

    async with live(app) as room:
        m = await room.open(sid, await auth_headers(member))
        o = await room.open(sid, await auth_headers(owner_user))
        post = room.post(sid, await auth_headers(owner_user), "q")
        await wait_for(m, "answer.delta")
        r = await owner.delete(f"{API}/sessions/{sid}/members/{member.id}")
        assert r.status_code == 204
        await wait_closed(m)
        assert names(m)[-1] == "revoked"
        fake_provider.release.set()
        await wait_for(o, "answer.done")
        with anyio.fail_after(5):
            await post.finished.wait()
        # Presence of the others no longer lists them.
        await wait_for(
            o,
            "presence",
            lambda d: [p["user_id"] for p in d["participants"]] == [str(owner_user.id)],
        )
    assert b"AFTERCANARY" not in bytes(m.body)


async def test_unshare_and_delete_revoke_listeners(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "chat_heartbeat_seconds", 30.0)
    owner_user = await named(make_user, db_session, "owner")
    owner = await client_for(owner_user)
    sid = await new_session(owner)
    await owner.patch(f"{API}/sessions/{sid}", json={"team_access": "read"})
    peer = await named(make_user, db_session, "peer")
    async with live(app) as room:
        p = await room.open(sid, await auth_headers(peer))
        o = await room.open(sid, await auth_headers(owner_user))
        # A settings change only asks to refetch.
        await owner.patch(f"{API}/sessions/{sid}", json={"title": "renamed"})
        await wait_for(p, "session", lambda d: d == {"reason": "settings"})
        await owner.patch(f"{API}/sessions/{sid}", json={"visibility": "private"})
        await wait_closed(p)
        assert names(p)[-1] == "revoked"
        assert not o.finished.is_set()
        r = await owner.delete(f"{API}/sessions/{sid}")
        assert r.status_code == 204
        await wait_closed(o)
        assert names(o)[-1] == "revoked"


async def test_level_change_is_announced(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    db_session: AsyncSession,
) -> None:
    owner_user = await named(make_user, db_session, "owner")
    owner = await client_for(owner_user)
    sid = await new_session(owner)
    member = await named(make_user, db_session, "member")
    await invite(owner, sid, member, "read")
    async with live(app) as room:
        m = await room.open(sid, await auth_headers(member))
        await invite(owner, sid, member, "write")
        await wait_for(m, "session", lambda d: d == {"reason": "level"})
        await wait_for(
            m,
            "presence",
            lambda d: d["participants"][0]["level"] == "write",
        )


Breaker = Callable[[AsyncSession, User], Awaitable[None]]


async def _log_out(db: AsyncSession, user: User) -> None:
    await db.execute(
        text("UPDATE login_sessions SET revoked_at = now() WHERE user_id = :u"), {"u": user.id}
    )


async def _deactivate(db: AsyncSession, user: User) -> None:
    await db.execute(text("UPDATE users SET is_active = false WHERE id = :u"), {"u": user.id})


async def _restrict(db: AsyncSession, user: User) -> None:
    await db.execute(
        text("UPDATE users SET must_change_password = true WHERE id = :u"), {"u": user.id}
    )


@pytest.mark.parametrize("breaker", [_log_out, _deactivate, _restrict])
async def test_subscriber_dropped_at_the_next_heartbeat(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    db_session: AsyncSession,
    breaker: Breaker,
) -> None:
    owner_user = await named(make_user, db_session, "owner")
    owner = await client_for(owner_user)
    sid = await new_session(owner)
    await owner.patch(f"{API}/sessions/{sid}", json={"team_access": "read"})
    peer = await named(make_user, db_session, "peer")
    async with live(app) as room:
        p = await room.open(sid, await auth_headers(peer))
        await anyio.sleep(0.12)  # a few heartbeats pass without effect
        assert not p.finished.is_set()
        await breaker(db_session, peer)
        await db_session.commit()
        await wait_closed(p)
        assert names(p)[-1] == "revoked"


# --- bounded queues, drafts never kept -----------------------------------------------


def test_a_slow_subscriber_is_dropped_without_blocking(monkeypatch: pytest.MonkeyPatch) -> None:
    from magi.casper.clock import FakeClock
    from magi.casper.session_access import Level

    monkeypatch.setattr(live_module, "QUEUE_LIMIT", 3)
    hub = live_module.Hub()
    sid = uuid.uuid4()

    def sub() -> live_module.Subscriber:
        return live_module.Subscriber(
            session_id=sid,
            user_id=uuid.uuid4(),
            display_name="x",
            login_session_id=uuid.uuid4(),
            clock=FakeClock(),
            kind=live_module.Kind.EVENTS,
            level=Level.READ,
            include_shared=True,
        )

    slow, fast = sub(), sub()
    room = hub.room(sid)
    room.subscribers += [slow, fast]
    for i in range(3):
        hub.publish(sid, f"frame {i}".encode())
        fast.queue.get_nowait()
    assert not slow.closed and slow.queue.qsize() == 3
    hub.publish(sid, b"frame 3")  # one too many for the slow one
    assert slow.closed and fast.queue.get_nowait() == b"frame 3"
    # Its backlog is dropped: only the end marker is left.
    assert slow.queue.qsize() == 1 and slow.queue.get_nowait() is live_module._CLOSE
    hub.publish(sid, b"frame 4")
    assert slow.queue.empty() and fast.queue.get_nowait() == b"frame 4"


async def test_drafts_are_never_logged_audited_or_saved_as_messages(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    db_session: AsyncSession,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    owner_user = await named(make_user, db_session, "owner")
    owner = await client_for(owner_user)
    sid = await new_session(owner)
    secret = "DRAFTCANARY-" + uuid.uuid4().hex
    async with live(app) as room:
        o = await room.open(sid, await auth_headers(owner_user))
        r = await owner.put(f"{API}/sessions/{sid}/draft", json={"text": secret})
        assert r.status_code == 204
        too_long = await owner.put(
            f"{API}/sessions/{sid}/draft", json={"text": secret + "x" * 100_000}
        )
        assert too_long.status_code == 422 and secret not in too_long.text
        assert len(too_long.content) < 2_000
        await wait_for(o, "floor", lambda d: d["holder_id"] is not None)
    assert secret not in caplog.text
    dump = (await db_session.execute(text("SELECT row_to_json(m)::text FROM messages m"))).all()
    assert dump == []
    events = (await db_session.execute(select(AuditEvent))).scalars().all()
    assert all(secret not in str(e.details) for e in events)
    assert all("draft" not in e.action and "floor" not in e.action for e in events)


async def test_heartbeat_keeps_listeners_alive(
    app: Any, make_user: MakeUser, client_for: ClientFor, auth_headers: AuthHeaders
) -> None:
    owner_user = await make_user("owner")
    owner = await client_for(owner_user)
    sid = await new_session(owner)
    async with live(app) as room:
        o = await room.open(sid, await auth_headers(owner_user))
        with anyio.fail_after(5):
            await wait_until(lambda: bytes(o.body).count(b": keep-alive\n\n") >= 2)
        assert not o.finished.is_set()
