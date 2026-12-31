"""Variants of the last turn: asked again, edited, compared, activated. The negative cases:
only the last turn, only who may ask, nobody sees more through a variant than through the
answer list, and nothing but the active variant goes on."""

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar.types import ModelInfo
from magi.casper.models import User
from tests.conftest import AuthHeaders, ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.helpers import audit_events
from tests.live_helpers import live, of, wait_for
from tests.sse_driver import StreamCall, parse_sse, run_request
from tests.test_attachments import attach, code, listed, send_ok
from tests.test_orchestrator_api import KERBEROS, collection, new_session, shared_doc
from tests.test_participant_asking import invite
from tests.test_search import make_doc

pytestmark = pytest.mark.integration

API = "/api/v1"
EDITOR = ["sessions.use", "sessions.collaborate", "documents.write_own", "documents.read_shared"]


@pytest.fixture(autouse=True)
def _providers(fake_provider: FakeProvider, fake_embedder: Any) -> FakeProvider:
    fake_provider.models = [ModelInfo("llama3", "Llama 3"), ModelInfo("other", "Other")]
    return fake_provider


@pytest.fixture
async def ann_user(make_user: MakeUser) -> User:
    return await make_user("ann", role="editor")


@pytest.fixture
async def ann(ann_user: User, client_for: ClientFor) -> AsyncClient:
    return await client_for(ann_user)


async def variant(
    c: AsyncClient, sid: str, message_id: str, what: str, body: Any = None
) -> dict[str, Any]:
    r = await c.post(f"{API}/sessions/{sid}/messages/{message_id}/{what}", json=body)
    assert r.status_code == 200, r.text
    events = parse_sse(r.content)
    assert events[-1][0] == "done", events[-1]
    return dict(events[-1][1])


async def say(fake: FakeProvider, c: AsyncClient, sid: str, content: str, reply: str) -> str:
    """Ask; the id of the answer."""
    fake.deltas = [reply]
    return str((await send_ok(c, sid, content, []))["message_id"])


def history(fake: FakeProvider) -> list[str]:
    """What the last request carried, without the labels of who asked."""
    return [m.content.split("</asker>\n")[-1] for m in fake.requests[-1].messages]


OPEN = {"team_access": "read"}
OTHER = {"provider": "local", "model": "other"}


async def test_regenerate_edit_and_go_on(
    ann: AsyncClient, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    sid = await new_session(ann)
    await say(fake_provider, ann, sid, "one", "A1")
    first = await say(fake_provider, ann, sid, "two", "A2")
    fake_provider.deltas = ["A2 again"]
    second = (await variant(ann, sid, first, "regenerate"))["message_id"]
    # Asked again as if it were the first time.
    assert history(fake_provider) == ["one", "A1", "two"]

    items = await listed(ann, sid)
    assert [m["content"] for m in items] == ["one", "A1", "two", "A2 again"]
    question, answer = items[2:]
    assert answer["active"] and answer["replaces_id"] == first
    assert [(v["id"], v["active"], v["model"]) for v in answer["variants"]] == [
        (first, False, "llama3"),
        (second, True, "llama3"),
    ]
    assert answer["variants"][1]["question_id"] == question["id"]
    assert items[1]["variants"] == question["variants"] == []

    fake_provider.deltas = ["A3"]
    done = await variant(ann, sid, question["id"], "edit", {"content": "two, better"})
    assert history(fake_provider) == ["one", "A1", "two, better"]
    items = await listed(ann, sid)
    assert [m["content"] for m in items] == ["one", "A1", "two, better", "A3"]
    assert [v["active"] for v in items[3]["variants"]] == [False, False, True]

    # The session goes on from the active one, and the others can no longer be chosen.
    await say(fake_provider, ann, sid, "three", "A4")
    assert history(fake_provider) == ["one", "A1", "two, better", "A3", "three"]
    for what, body in (("regenerate", None), ("compare", OTHER), ("activate", None)):
        path = f"{API}/sessions/{sid}/messages/{done['message_id']}/{what}"
        r = await ann.post(path, json=body)
        assert (r.status_code, code(r)) == (409, "not_last_turn"), what
    total = (await ann.get(f"{API}/sessions/{sid}/messages")).json()["total"]
    assert total == 6
    # All of them can still be read.
    for message_id in (first, question["id"], done["message_id"]):
        r = await ann.get(f"{API}/sessions/{sid}/messages/{message_id}/variants")
        assert [m["content"] for m in r.json()["items"]] == [
            "two",
            "A2",
            "two",
            "A2 again",
            "two, better",
            "A3",
        ]
    actions = [e.action for e in await audit_events(db_session)]
    assert actions.count("answer.regenerated") == actions.count("question.edited") == 1


async def test_compare_stays_beside_until_activated(
    ann: AsyncClient, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    sid = await new_session(ann)
    first = await say(fake_provider, ann, sid, "one", "A1")
    fake_provider.deltas = ["B1"]
    second = (await variant(ann, sid, first, "compare", OTHER))["message_id"]
    assert fake_provider.requests[-1].model == "other"
    assert history(fake_provider) == ["one"]
    items = await listed(ann, sid)
    assert [m["content"] for m in items] == ["one", "A1"]
    assert [(v["model"], v["active"]) for v in items[1]["variants"]] == [
        ("llama3", True),
        ("other", False),
    ]
    r = await ann.post(f"{API}/sessions/{sid}/messages/{second}/activate")
    assert [(m["content"], m["active"]) for m in r.json()["items"]] == [
        ("one", False),
        ("A1", False),
        ("one", True),
        ("B1", True),
    ]
    # Again: nothing to do, nothing recorded.
    assert (await ann.post(f"{API}/sessions/{sid}/messages/{second}/activate")).status_code == 200
    events = [e for e in await audit_events(db_session) if e.action == "answer.activated"]
    assert len(events) == 1
    assert events[0].details["model"] == "other"
    await say(fake_provider, ann, sid, "two", "A2")
    assert history(fake_provider) == ["one", "B1", "two"]
    # The session keeps its own model.
    assert fake_provider.requests[-1].model == "llama3"


async def test_the_model_to_compare_must_exist(
    ann: AsyncClient, fake_provider: FakeProvider
) -> None:
    sid = await new_session(ann)
    first = await say(fake_provider, ann, sid, "one", "A1")
    for body in ({"provider": "local", "model": "nope"}, {"provider": "openai", "model": "x"}):
        r = await ann.post(f"{API}/sessions/{sid}/messages/{first}/compare", json=body)
        assert r.status_code == 422, r.text
    assert len(await listed(ann, sid)) == 2


async def test_a_failed_answer_can_be_left_for_the_earlier_one(
    ann: AsyncClient, fake_provider: FakeProvider
) -> None:
    sid = await new_session(ann)
    first = await say(fake_provider, ann, sid, "one", "A1")
    fake_provider.error_after = 0
    r = await ann.post(f"{API}/sessions/{sid}/messages/{first}/regenerate")
    assert parse_sse(r.content)[-1][0] == "error"
    fake_provider.error_after = None
    assert (await listed(ann, sid))[1]["status"] == "error"
    assert (await ann.post(f"{API}/sessions/{sid}/messages/{first}/activate")).status_code == 200
    await say(fake_provider, ann, sid, "two", "A2")
    assert history(fake_provider) == ["one", "A1", "two"]


async def test_attachments_of_a_variant(ann: AsyncClient, fake_provider: FakeProvider) -> None:
    sid = await new_session(ann)
    old, new = await attach(ann, sid, b"OLDFILE"), await attach(ann, sid, b"NEWFILE")
    first = (await send_ok(ann, sid, "read", [old]))["message_id"]

    def sent() -> str:
        return fake_provider.requests[-1].messages[-1].content

    again = (await variant(ann, sid, first, "regenerate"))["message_id"]
    assert "OLDFILE" in sent()
    question = (await listed(ann, sid))[0]
    assert [a["id"] for a in question["attachments"]] == [old]
    await variant(ann, sid, question["id"], "edit", {"content": "x", "attachment_ids": [new, old]})
    assert "OLDFILE" in sent() and "NEWFILE" in sent()
    question = (await listed(ann, sid))[0]
    await variant(ann, sid, question["id"], "edit", {"content": "y", "attachment_ids": []})
    assert "FILE" not in sent()
    # Sent with a variant of its own, an attachment is not free to be sent elsewhere.
    question = (await listed(ann, sid))[0]
    path = f"{API}/sessions/{sid}/messages/{question['id']}/edit"
    r = await ann.post(path, json={"content": "z", "attachment_ids": [old]})
    assert (r.status_code, code(r)) == (404, "attachment_not_found")
    assert (await ann.post(f"{API}/sessions/{sid}/messages/{again}/activate")).status_code == 200


async def test_only_the_active_variant_counts(
    ann: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    general_id: str,
) -> None:
    await make_doc(ann, general_id, KERBEROS, visibility="shared")
    sid = await new_session(ann)
    first = await say(fake_provider, ann, sid, "kerberoasting", "OLDCANARY [S1]")
    r = await ann.put(f"{API}/sessions/{sid}/messages/{first}/feedback", json={"rating": "up"})
    assert r.status_code < 300, r.text
    boss = await client_for(await make_user("boss", role="admin"))
    r = await ann.patch(f"{API}/sessions/{sid}", json=OPEN)
    assert r.status_code == 200, r.text
    assert (await boss.get(f"{API}/feedback")).json()["total"] == 1
    fake_provider.deltas = ["NEWCANARY [S1]"]
    await variant(ann, sid, first, "regenerate")

    assert (await boss.get(f"{API}/feedback")).json()["total"] == 0
    assert (await boss.get(f"{API}/feedback/summary")).json()["items"] == []
    (source,) = (await ann.get(f"{API}/sessions/{sid}/sources")).json()["items"]
    assert (source["times_retrieved"], source["times_cited"]) == (1, 1)
    exported = (await ann.get(f"{API}/sessions/{sid}/export")).text
    assert "NEWCANARY" in exported and "OLDCANARY" not in exported
    for word, count in (("NEWCANARY", 1), ("OLDCANARY", 0)):
        found = (await ann.get(f"{API}/sessions", params={"q": word})).json()
        assert found["total"] == count, word
    r = await ann.post(
        f"{API}/sessions/{sid}/save-as-document",
        json={"title": "T", "collection_id": general_id},
    )
    content = (await ann.get(f"{API}/documents/{r.json()['id']}")).json()["content"]
    assert "NEWCANARY" in content and "OLDCANARY" not in content


async def test_one_active_variant_at_most(
    ann: AsyncClient, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    sid = await new_session(ann)
    first = await say(fake_provider, ann, sid, "one", "A1")
    await variant(ann, sid, first, "regenerate")
    with pytest.raises(IntegrityError):
        await db_session.execute(text("UPDATE messages SET active = true"))
    await db_session.rollback()


# --- who -----------------------------------------------------------------------------


async def test_same_rules_as_asking(
    ann: AsyncClient,
    ann_user: User,
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
) -> None:
    reader_user = await make_user("rita", permissions=EDITOR)
    writer_user = await make_user("walt", permissions=EDITOR)
    reader, writer = await client_for(reader_user), await client_for(writer_user)
    stranger = await client_for(await make_user("sam", role="admin"))
    sid, other = await new_session(ann), await new_session(ann)
    first = await say(fake_provider, ann, sid, "one", "A1")
    elsewhere = await say(fake_provider, ann, other, "secret", "S1")
    await invite(ann, sid, reader_user, "read")
    await invite(ann, sid, writer_user, "write")
    question = (await listed(ann, sid))[0]["id"]
    calls = [
        (first, "regenerate", None),
        (question, "edit", {"content": "x"}),
        (first, "compare", OTHER),
        (first, "activate", None),
    ]
    before = len(fake_provider.requests)
    for message_id, what, body in calls:
        path = f"{API}/sessions/{sid}/messages/{message_id}/{what}"
        assert (await reader.post(path, json=body)).status_code == 403, what
        assert (await stranger.post(path, json=body)).status_code == 404, what
        # A message of a session of the same owner is not one of this session; a question is
        # not an answer.
        for wrong in (elsewhere, str(uuid.uuid4()), first if what == "edit" else question):
            r = await writer.post(f"{API}/sessions/{sid}/messages/{wrong}/{what}", json=body)
            assert (r.status_code, code(r)) == (404, "message_not_found"), what
    r = await stranger.get(f"{API}/sessions/{sid}/messages/{first}/variants")
    assert r.status_code == 404
    r = await writer.get(f"{API}/sessions/{sid}/messages/{elsewhere}/variants")
    assert r.status_code == 404

    # Somebody else holds the floor.
    assert (
        await ann.put(f"{API}/sessions/{sid}/draft", json={"text": "typing"})
    ).status_code == 204
    for message_id, what, body in calls:
        path = f"{API}/sessions/{sid}/messages/{message_id}/{what}"
        r = await writer.post(path, json=body)
        assert (r.status_code, code(r)) == (409, "floor_taken"), what
    assert (await ann.delete(f"{API}/sessions/{sid}/draft")).status_code == 204
    assert len(fake_provider.requests) == before

    # Who may ask may do it. The question stays its author's.
    await variant(writer, sid, first, "regenerate")
    items = await listed(ann, sid)
    assert {m["asked_by"]["id"] for m in items} == {str(ann_user.id)}
    assert items[0]["regenerated_by"] is None
    assert items[1]["regenerated_by"]["id"] == str(writer_user.id)
    r = await ann.patch(f"{API}/sessions/{sid}", json={"archived": True})
    assert r.status_code == 200
    r = await ann.post(f"{API}/sessions/{sid}/messages/{first}/activate")
    assert (r.status_code, code(r)) == (409, "session_archived")


async def test_a_variant_shows_nobody_more(
    ann: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
) -> None:
    """An answer built on material a participant may not read stays withheld as a variant,
    whatever list it comes from, and tells nothing of its model."""
    boss = await client_for(await make_user("boss", role="admin"))
    team = await collection(boss, "team", ["local", "claude"])
    await shared_doc(ann, team, KERBEROS)
    guest_user = await make_user("gus", permissions=["sessions.use", "sessions.collaborate"])
    guest = await client_for(guest_user)
    sid = await new_session(ann)
    first = await say(fake_provider, ann, sid, "kerberoasting detection", "HIDDENCANARY [S1]")
    await invite(ann, sid, guest_user)
    # Asked by the guest, who reads no shared document: built from nothing.
    fake_provider.deltas = ["OPEN"]
    again = (await variant(guest, sid, first, "regenerate"))["message_id"]
    assert "Kerberoasting" not in fake_provider.requests[-1].messages[-1].content

    answer = (await listed(guest, sid))[1]
    assert (answer["content"], answer["redacted"]) == ("OPEN", False)
    assert [(v["id"], v["model"]) for v in answer["variants"]] == [
        (first, None),
        (again, "llama3"),
    ]
    r = await guest.get(f"{API}/sessions/{sid}/messages/{first}/variants")
    assert "HIDDENCANARY" not in r.text
    assert [m["redacted"] for m in r.json()["items"]] == [False, True, False, False]
    r = await guest.post(f"{API}/sessions/{sid}/messages/{first}/activate")
    assert r.status_code == 200 and "HIDDENCANARY" not in r.text
    assert (await listed(guest, sid))[1]["redacted"] is True
    assert (await listed(ann, sid))[1]["content"] == "HIDDENCANARY [S1]"


async def test_each_variant_has_its_own_at_field(
    ann: AsyncClient, make_user: MakeUser, client_for: ClientFor, fake_provider: FakeProvider
) -> None:
    fake_provider.models = [ModelInfo("llama3", "Llama 3")]
    boss = await client_for(await make_user("boss", role="admin"))
    closed = await collection(boss, "closed", ["local"])
    await shared_doc(ann, closed, KERBEROS)
    sid = await new_session(ann)
    first = await say(fake_provider, ann, sid, "kerberoasting detection", "A1 [S1]")
    assert "4769" in fake_provider.requests[-1].messages[-1].content
    fake_provider.deltas = ["B1"]
    second = (await variant(ann, sid, first, "compare", {"provider": "claude", "model": "llama3"}))[
        "message_id"
    ]
    request = fake_provider.requests[-1]
    assert "4769" not in "".join(m.content for m in request.messages)
    saved = (await ann.get(f"{API}/sessions/{sid}/messages/{second}/context")).json()
    assert (saved["provider"], saved["items"]) == ("claude", [])
    assert [e["id"] for e in saved["at_field_excluded"]] == [closed]


# --- live ----------------------------------------------------------------------------


async def test_listeners_follow_a_variant(
    app: Any,
    ann: AsyncClient,
    ann_user: User,
    make_user: MakeUser,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
) -> None:
    reader_user = await make_user("rita", permissions=EDITOR)
    sid = await new_session(ann)
    first = await say(fake_provider, ann, sid, "one", "A1")
    await invite(ann, sid, reader_user, "read")
    async with live(app) as room:
        reader = await room.open(sid, await auth_headers(reader_user))
        fake_provider.hang_after = 0
        call = StreamCall()
        room.calls.append(call)
        headers = await auth_headers(ann_user)
        path = f"{API}/sessions/{sid}/messages/{first}/compare"

        async def compare() -> None:
            await run_request(app, "POST", path, headers=headers, body=OTHER, call=call)

        room.tg.start_soon(compare)
        shown = await wait_for(reader, "message")
        assert shown["message"]["content"] == "one"
        assert shown["message"]["active"] is False
        assert shown["message"]["replaces_id"] is not None
        started = await wait_for(reader, "answer.started")
        # One answer at a time, variants included.
        for what in ("regenerate", "activate"):
            r = await ann.post(f"{API}/sessions/{sid}/messages/{first}/{what}")
            assert (r.status_code, code(r)) == (409, "stream_in_progress"), what
        fake_provider.release.set()
        await wait_for(reader, "answer.done")
        seen = len(of(reader, "session"))
        r = await ann.post(f"{API}/sessions/{sid}/messages/{started['message_id']}/activate")
        assert r.status_code == 200
        await wait_for(reader, "session", count=seen + 1)
