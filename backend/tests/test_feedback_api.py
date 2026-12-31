"""Feedback on answers: leaving it, the review list, the summary, and the access rules.

Rule 1 and 6: feedback is only ever shown with an answer the caller may read, in a session
they may read. The world is the one of the disclosure tests: alice owns a shared session
whose second answer rests on a document of carol's that became personal afterwards, so it
is withheld from everybody but carol and alice.
"""

import uuid
from dataclasses import dataclass
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.permissions import EDITOR_PERMISSIONS
from tests.conftest import ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.helpers import audit_events
from tests.test_orchestrator_api import KERBEROS, ask, new_session, shared_doc

pytestmark = pytest.mark.integration

API = "/api/v1"
REVIEWER = sorted(EDITOR_PERMISSIONS | {"feedback.read", "evaluation.manage"})
LONG_QUESTION = "kerberoasting " + "detection " * 40  # well over 200 characters


def code(r: Any) -> str:
    return str(r.json()["detail"]["code"])


def url(sid: str, mid: str) -> str:
    return f"{API}/sessions/{sid}/messages/{mid}/feedback"


async def answers(c: AsyncClient, sid: str) -> list[dict[str, Any]]:
    r = await c.get(f"{API}/sessions/{sid}/messages")
    assert r.status_code == 200, r.text
    return [m for m in r.json()["items"] if m["role"] == "assistant"]


async def put(c: AsyncClient, sid: str, mid: str, **body: Any) -> Any:
    return await c.put(url(sid, mid), json=body)


@dataclass
class World:
    alice: AsyncClient  # owner, can review feedback and manage evaluation
    bob: AsyncClient
    carol: AsyncClient  # author of the document behind the second answer
    rita: AsyncClient  # feedback.read, no relation to the session but the team share
    boss: AsyncClient  # admin
    narrow: AsyncClient  # feedback.read without documents.read_shared
    sid: str
    first: str
    second: str
    team: str
    carols: str


@pytest.fixture
async def w(
    make_user: MakeUser,
    client_for: ClientFor,
    general_id: str,
    fake_provider: FakeProvider,
    fake_embedder: Any,
) -> World:
    alice = await client_for(await make_user("alice", permissions=REVIEWER))
    bob = await client_for(await make_user("bob", role="editor"))
    carol = await client_for(
        await make_user("carol", permissions=sorted(EDITOR_PERMISSIONS | {"feedback.read"}))
    )
    rita = await client_for(await make_user("rita", permissions=REVIEWER))
    boss = await client_for(await make_user("boss", role="admin"))
    narrow = await client_for(
        await make_user("narrow", permissions=["sessions.use", "feedback.read"])
    )
    team = await shared_doc(alice, general_id, KERBEROS + " TEAMDOC", title="Team")
    sid = await new_session(alice)
    fake_provider.deltas = ["FIRSTANSWER [S1]."]
    await ask(alice, sid, LONG_QUESTION)
    carols = await shared_doc(carol, general_id, KERBEROS + " CAROLDOC", title="Carol")
    await alice.put(f"{API}/sessions/{sid}/sources/{team}", json={"state": "excluded"})
    await alice.put(f"{API}/sessions/{sid}/sources/{carols}", json={"state": "pinned"})
    fake_provider.deltas = ["SECONDANSWER [S1]."]
    await ask(alice, sid, "second question kerberoasting")
    r = await alice.patch(
        f"{API}/sessions/{sid}", json={"team_access": "read", "acknowledge_personal_sources": True}
    )
    assert r.status_code == 200, r.text
    r = await carol.patch(f"{API}/documents/{carols}", json={"visibility": "personal"})
    assert r.status_code == 200, r.text
    first, second = [m["id"] for m in await answers(alice, sid)]
    return World(alice, bob, carol, rita, boss, narrow, sid, first, second, team, carols)


# --- leaving feedback ----------------------------------------------------------------


async def test_leave_change_and_remove_feedback(w: World, db_session: AsyncSession) -> None:
    r = await put(w.alice, w.sid, w.first, rating="down", reasons=["wrong_source"], note="N-A")
    assert r.status_code == 200, r.text
    assert r.json() == {"rating": "down", "reasons": ["wrong_source"], "note": "N-A"}
    mine = (await answers(w.alice, w.sid))[0]
    assert mine["my_feedback"] == r.json() and mine["feedback_summary"] == {"up": 0, "down": 1}

    # One per user: a second call replaces it.
    r = await put(w.alice, w.sid, w.first, rating="up")
    assert r.json() == {"rating": "up", "reasons": [], "note": None}
    r = await put(w.bob, w.sid, w.first, rating="down", reasons=["invented", "other"])
    assert r.status_code == 200, r.text

    seen_by_alice = (await answers(w.alice, w.sid))[0]
    assert seen_by_alice["feedback_summary"] == {"up": 1, "down": 1}
    assert seen_by_alice["my_feedback"]["rating"] == "up"
    seen_by_bob = (await answers(w.bob, w.sid))[0]
    assert seen_by_bob["my_feedback"]["reasons"] == ["invented", "other"]
    assert seen_by_bob["feedback_summary"] == {"up": 1, "down": 1}
    # The user messages carry neither.
    r = await w.bob.get(f"{API}/sessions/{w.sid}/messages")
    questions = [m for m in r.json()["items"] if m["role"] == "user"]
    assert all(m["my_feedback"] is None and m["feedback_summary"] is None for m in questions)

    assert (await w.bob.delete(url(w.sid, w.first))).status_code == 204
    assert (await answers(w.alice, w.sid))[0]["feedback_summary"] == {"up": 1, "down": 0}
    # Removing again is not an error.
    assert (await w.bob.delete(url(w.sid, w.first))).status_code == 204

    # Audited with author and time, never with the note.
    await put(w.alice, w.sid, w.first, rating="down", note="PRIVATE-NOTE-TEXT")
    events = await audit_events(db_session)
    kinds = [e.action for e in events if e.action.startswith("feedback.")]
    assert kinds.count("feedback.set") == 4 and kinds.count("feedback.removed") == 1
    assert all(e.actor_id and e.at for e in events if e.action.startswith("feedback."))
    assert "PRIVATE-NOTE-TEXT" not in str([e.details for e in events])


async def test_validation(w: World) -> None:
    bad: list[dict[str, Any]] = [
        {"rating": "up", "reasons": ["invented"]},  # reasons only with down
        {"rating": "down", "reasons": ["nonsense"]},
        {"rating": "down", "reasons": ["invented", "invented"]},
        {"rating": "down", "note": "x" * 2001},
        {"rating": "meh"},
        {"reasons": []},
        {"rating": "up", "extra": 1},
    ]
    for body in bad:
        r = await put(w.alice, w.sid, w.first, **body)
        assert r.status_code == 422, body
    assert (await put(w.alice, w.sid, w.first, rating="down", note="x" * 2000)).status_code == 200
    # A blank note is no note.
    r = await put(w.alice, w.sid, w.first, rating="up", note="   ")
    assert r.json()["note"] is None
    assert (await answers(w.alice, w.sid))[0]["feedback_summary"] == {"up": 1, "down": 0}


async def test_only_readable_complete_answers_take_feedback(
    w: World, db_session: AsyncSession, make_user: MakeUser, client_for: ClientFor
) -> None:
    unknown = await put(w.alice, w.sid, str(uuid.uuid4()), rating="up")
    assert unknown.status_code == 404 and code(unknown) == "message_not_found"
    # A question is not an answer.
    question = (await w.alice.get(f"{API}/sessions/{w.sid}/messages")).json()["items"][0]["id"]
    r = await put(w.alice, w.sid, question, rating="up")
    assert (r.status_code, r.json()) == (404, unknown.json())
    # An answer that did not complete.
    await db_session.execute(
        text("UPDATE messages SET status = 'error' WHERE id = :m"), {"m": w.first}
    )
    await db_session.commit()
    r = await put(w.alice, w.sid, w.first, rating="up")
    assert (r.status_code, r.json()) == (404, unknown.json())
    await db_session.execute(
        text("UPDATE messages SET status = 'complete' WHERE id = :m"), {"m": w.first}
    )
    await db_session.commit()

    # Withheld from bob (carol's document is personal now): the same 404, for PUT and DELETE.
    for c in (w.bob, w.rita, w.narrow):
        r = await put(c, w.sid, w.second, rating="down")
        assert (r.status_code, r.json()) == (404, unknown.json())
        r = await c.delete(url(w.sid, w.second))
        assert (r.status_code, r.json()) == (404, unknown.json())
    assert (await put(w.carol, w.sid, w.second, rating="up")).status_code == 200
    # ...and the first answer is withheld from a reader without documents.read_shared.
    assert (await put(w.narrow, w.sid, w.first, rating="up")).status_code == 404

    # A session the caller cannot read answers like a session that does not exist.
    private = await new_session(w.alice)
    for c in (w.bob, w.boss):
        r = await put(c, private, w.first, rating="up")
        missing = await put(c, str(uuid.uuid4()), w.first, rating="up")
        assert r.status_code == 404 and (r.status_code, r.json()) == (404, missing.json())
        assert code(r) == "session_not_found"
        # The answer of another, readable session through the wrong session id.
        r = await put(c, private, w.second, rating="up")
        assert r.status_code == 404
    # Nobody gets to see how the unreadable answer was rated.
    seen = (await answers(w.bob, w.sid))[1]
    assert seen["redacted"] and seen["my_feedback"] is None and seen["feedback_summary"] is None


# --- the review list -----------------------------------------------------------------


async def rate_everything(w: World) -> None:
    assert (
        await put(w.alice, w.sid, w.first, rating="down", reasons=["wrong_source"], note="NOTE-A1")
    ).status_code == 200
    assert (await put(w.bob, w.sid, w.first, rating="up")).status_code == 200
    assert (await put(w.alice, w.sid, w.second, rating="up", note="NOTE-A2")).status_code == 200
    r = await put(w.carol, w.sid, w.second, rating="down", reasons=["invented"], note="NOTE-C")
    assert r.status_code == 200, r.text


async def listing(c: AsyncClient, **params: Any) -> Any:
    r = await c.get(f"{API}/feedback", params=params)
    assert r.status_code == 200, r.text
    return r.json()


async def test_the_review_list_shows_only_what_the_caller_may_read(w: World) -> None:
    await rate_everything(w)
    notes = {"NOTE-A1", "NOTE-A2", "NOTE-C"}

    # The owner (and carol, who can read her own document) see everything.
    for c in (w.alice, w.carol):
        body = await listing(c)
        assert body["total"] == 4 and len(body["items"]) == 4

    # Team members and the admin read the session but not the second answer: its feedback
    # is neither listed nor counted, and nothing of it leaks.
    for c in (w.rita, w.boss):
        body = await listing(c)
        assert body["total"] == 2, body
        assert {i["message_id"] for i in body["items"]} == {w.first}
        assert (
            w.second not in str(body) and "NOTE-A2" not in str(body) and "NOTE-C" not in str(body)
        )
        assert {i["author_name"] for i in body["items"]} == {"Test User"}
        assert await listing(c, rating="down", reason="invented") == {"items": [], "total": 0}
    # No documents.read_shared: both answers rest on shared documents, none is readable.
    assert await listing(w.narrow) == {"items": [], "total": 0}

    first = (await listing(w.rita, rating="down"))["items"][0]
    assert first["reasons"] == ["wrong_source"] and first["note"] == "NOTE-A1"
    assert first["session_id"] == w.sid and first["session_title"] == "Triage"
    assert first["provider"] == "local" and first["model"] == "llama3"
    assert first["grounding"] in {"sourced", "partial", "none"}
    assert len(first["question_excerpt"]) == 200 and first["question_excerpt"].startswith("kerber")
    assert set(first) == {
        "id", "rating", "reasons", "note", "created_at", "author_name", "session_id",
        "session_title", "message_id", "question_excerpt", "provider", "model", "grounding",
    }  # fmt: skip
    del notes


async def test_a_private_session_never_shows_its_feedback_to_a_reviewer(
    w: World, fake_provider: FakeProvider
) -> None:
    private = await new_session(w.alice)
    fake_provider.deltas = ["PRIVATEANSWER."]
    await ask(w.alice, private, "private question kerberoasting")
    mid = (await answers(w.alice, private))[0]["id"]
    assert (await put(w.alice, private, mid, rating="down", note="HIDDEN")).status_code == 200
    mine = await listing(w.alice)
    assert mine["total"] == 1 and mine["items"][0]["note"] == "HIDDEN"
    for c in (w.rita, w.boss, w.carol, w.narrow):
        body = await listing(c)
        assert mid not in str(body) and "HIDDEN" not in str(body) and private not in str(body)
        assert body["total"] == 0
        assert (await listing(c, provider="local"))["total"] == 0
    # Sharing opens it; making it private again closes it.
    assert (
        await w.alice.patch(f"{API}/sessions/{private}", json={"team_access": "read"})
    ).status_code == 200
    assert (await listing(w.rita))["total"] == 1
    assert (
        await w.alice.patch(f"{API}/sessions/{private}", json={"team_access": "none"})
    ).status_code == 200
    assert (await listing(w.rita))["total"] == 0


async def test_the_sql_filter_agrees_with_the_message_list(w: World) -> None:
    """The review list and the message list must withhold exactly the same answers."""
    await rate_everything(w)
    for c in (w.alice, w.bob, w.carol, w.rita, w.boss, w.narrow):
        visible = {a["id"] for a in await _readable_answers(c, w.sid)}
        r = await c.get(f"{API}/feedback")
        if r.status_code == 403:  # bob holds no feedback.read: use the summary of his own view
            continue
        listed = {i["message_id"] for i in r.json()["items"]}
        assert listed <= visible
        assert listed == visible & {w.first, w.second}


async def _readable_answers(c: AsyncClient, sid: str) -> list[dict[str, Any]]:
    return [a for a in await answers(c, sid) if not a["redacted"]]


async def test_filters_pagination_and_dates(w: World) -> None:
    await rate_everything(w)
    assert (await listing(w.alice, rating="up"))["total"] == 2
    assert (await listing(w.alice, rating="down", reason="invented"))["total"] == 1
    assert (await listing(w.alice, provider="claude"))["total"] == 0
    assert (await listing(w.alice, provider="local"))["total"] == 4
    page = await listing(w.alice, limit=1, offset=1)
    assert page["total"] == 4 and len(page["items"]) == 1
    assert (await listing(w.alice, **{"from": "2999-01-01"}))["total"] == 0
    assert (await listing(w.alice, to="2000-01-01"))["total"] == 0
    assert (await listing(w.alice, **{"from": "2000-01-01", "to": "2999-12-31"}))["total"] == 4
    # A date as the upper bound includes that whole day.
    today = (await listing(w.alice))["items"][0]["created_at"][:10]
    assert (await listing(w.alice, **{"from": today, "to": today}))["total"] == 4
    for params in ({"rating": "meh"}, {"reason": "x"}, {"from": "yesterday"}, {"limit": 0}):
        r = await w.alice.get(f"{API}/feedback", params=params)
        assert r.status_code == 422, params


async def test_summary_is_counts_only(w: World) -> None:
    await rate_everything(w)
    r = await w.rita.get(f"{API}/feedback/summary")
    assert r.status_code == 200
    # Rita cannot read the second answer: only the first one is counted for her.
    assert r.json()["items"] == [{"provider": "local", "model": "llama3", "up": 1, "down": 1}]
    own = await w.alice.get(f"{API}/feedback/summary")
    assert own.json()["items"] == [{"provider": "local", "model": "llama3", "up": 2, "down": 2}]
    assert w.second not in r.text and "NOTE" not in r.text and w.sid not in r.text
    r = await w.rita.get(f"{API}/feedback/summary", params={"from": "2999-01-01"})
    assert r.json()["items"] == []
    assert (await w.bob.get(f"{API}/feedback/summary")).status_code == 403
    assert (await w.bob.get(f"{API}/feedback")).status_code == 403


# --- a case draft from feedback ---------------------------------------------------------


async def feedback_id(db: AsyncSession, message_id: str, username: str) -> str:
    row = await db.execute(
        text(
            "SELECT f.id FROM answer_feedback f JOIN users u ON u.id = f.user_id "
            "WHERE f.message_id = :m AND u.username = :u"
        ),
        {"m": message_id, "u": username},
    )
    return str(row.scalar_one())


async def test_a_draft_from_feedback(
    w: World, db_session: AsyncSession, make_user: MakeUser, client_for: ClientFor
) -> None:
    await rate_everything(w)
    first_fb = await feedback_id(db_session, w.first, "bob")
    second_fb = await feedback_id(db_session, w.second, "carol")

    r = await w.alice.post(f"{API}/evaluation/cases/from-feedback", json={"feedback_id": first_fb})
    assert r.status_code == 200, r.text
    draft = r.json()
    assert draft["question"] == LONG_QUESTION and draft["kind"] == "semantic"
    assert draft["expected_document_ids"] == [w.team]
    assert draft["expected_phrases"] == [] and draft["notes"] == ""
    assert set(draft) == {
        "question", "kind", "collection_ids", "expected_document_ids", "expected_phrases", "notes",
    }  # fmt: skip
    # Nothing was saved, and no note or author came along.
    assert (await w.alice.get(f"{API}/evaluation/cases")).json() == {"items": [], "total": 0}
    assert "NOTE" not in r.text

    # A manager who cannot read the answer gets the 404 of an unknown feedback.
    unknown = await w.rita.post(
        f"{API}/evaluation/cases/from-feedback", json={"feedback_id": str(uuid.uuid4())}
    )
    assert unknown.status_code == 404
    refused = await w.rita.post(
        f"{API}/evaluation/cases/from-feedback", json={"feedback_id": second_fb}
    )
    assert (refused.status_code, refused.json()) == (404, unknown.json())
    # ...and so does a team member for the answer withheld from them (the first answer of a
    # shared session is theirs to read, so drafting from it is allowed).
    outsider = await client_for(
        await make_user(permissions=["evaluation.manage", "documents.read_shared"])
    )
    r = await outsider.post(
        f"{API}/evaluation/cases/from-feedback", json={"feedback_id": second_fb}
    )
    assert r.status_code == 404 and r.json() == unknown.json()


async def test_a_draft_never_lists_a_personal_or_deleted_document(
    w: World, db_session: AsyncSession, general_id: str, fake_provider: FakeProvider
) -> None:
    # An answer in a private session that cited a shared and a personal document.
    mine = (
        await w.alice.post(
            f"{API}/documents",
            json={
                "title": "Mine",
                "collection_id": general_id,
                "content": KERBEROS + " MINE",
                "visibility": "personal",
            },
        )
    ).json()["id"]
    from magi.melchior import indexer

    await indexer.index_document(uuid.UUID(mine))
    sid = await new_session(w.alice)
    await w.alice.put(f"{API}/sessions/{sid}/sources/{mine}", json={"state": "pinned"})
    await w.alice.put(f"{API}/sessions/{sid}/sources/{w.team}", json={"state": "pinned"})
    fake_provider.deltas = ["A [S1] and [S2]."]
    await ask(w.alice, sid, "kerberoasting")
    mid = (await answers(w.alice, sid))[0]
    assert {c["document_id"] for c in mid["citations"]} == {mine, w.team}
    assert (await put(w.alice, sid, mid["id"], rating="down")).status_code == 200
    fid = await feedback_id(db_session, mid["id"], "alice")
    r = await w.alice.post(f"{API}/evaluation/cases/from-feedback", json={"feedback_id": fid})
    assert r.json()["expected_document_ids"] == [w.team]
    # Once the shared document is deleted it is no longer offered either.
    assert (await w.alice.delete(f"{API}/documents/{w.team}")).status_code == 204
    r = await w.alice.post(f"{API}/evaluation/cases/from-feedback", json={"feedback_id": fid})
    assert r.json()["expected_document_ids"] == []
