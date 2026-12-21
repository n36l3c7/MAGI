# ruff: noqa: F811
"""Search in past sessions: words in Italian and English, exact identifiers, snippets,
and the reading rules (rules 1 and 6) applied inside the SQL.

The world is the one of the feedback tests: alice owns a session shared with the team
whose second answer rests on a document of carol's that became personal afterwards, so
it is withheld from everybody but alice and carol.
"""

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.orchestrator.session_search import MARK_START, MARK_STOP, literal_snippet, parse
from tests.fake_provider import FakeProvider
from tests.test_disclosure_rules import pin, share
from tests.test_feedback_api import World, w  # noqa: F401  (fixture)
from tests.test_orchestrator_api import KERBEROS, ask, new_session, shared_doc

pytestmark = pytest.mark.integration

API = "/api/v1"
SEARCH = f"{API}/sessions/search"
IP = "198.51.100.23"
SHA = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
CVE = "CVE-2024-1234"


async def search(c: AsyncClient, q: str, **params: Any) -> dict[str, Any]:
    r = await c.get(SEARCH, params={"q": q, **params})
    assert r.status_code == 200, r.text
    body = dict(r.json())
    return body


async def add_message(
    db: AsyncSession,
    sid: str,
    role: str,
    content: str,
    *,
    status: str = "complete",
    at: datetime | None = None,
) -> str:
    """A message written straight to the table (no provider involved)."""
    row = await db.execute(
        text(
            "INSERT INTO messages (session_id, seq, role, author_id, content, status, "
            "created_at, updated_at) SELECT s.id, "
            "(SELECT coalesce(max(seq), 0) + 1 FROM messages WHERE session_id = s.id), "
            "CAST(:role AS varchar), "
            "CASE WHEN CAST(:role AS varchar) = 'user' THEN s.owner_id END, "
            ":content, :status, "
            ":at, :at FROM sessions s WHERE s.id = :sid RETURNING id"
        ),
        {
            "sid": sid,
            "role": role,
            "content": content,
            "status": status,
            "at": at or datetime.now(UTC),
        },
    )
    mid = str(row.scalar_one())
    await db.commit()
    return mid


async def listed(c: AsyncClient, sid: str) -> list[dict[str, Any]]:
    r = await c.get(f"{API}/sessions/{sid}/messages")
    assert r.status_code == 200, r.text
    return list(r.json()["items"])


# --- the reading rules ---------------------------------------------------------------


async def test_hits_follow_the_message_list_for_every_reader(w: World) -> None:
    """Table-driven: for each reader and token, the hits are exactly the messages of the
    message list that hold the token and are not withheld; ``total`` counts only them."""
    readers = {
        "alice": w.alice,
        "bob": w.bob,
        "carol": w.carol,
        "rita": w.rita,
        "boss": w.boss,
        "narrow": w.narrow,
    }
    tokens = ["FIRSTANSWER", "SECONDANSWER", "kerberoasting", "second question"]
    withheld_somewhere = False
    for name, c in readers.items():
        items = await listed(c, w.sid)
        for token in tokens:
            words = token.lower().split()
            expected = {
                m["id"]
                for m in items
                if not m.get("redacted")
                and m["status"] == "complete"
                and all(word in m["content"].lower() for word in words)
            }
            withheld_somewhere |= any(m.get("redacted") and m["role"] == "assistant" for m in items)
            found = await search(c, token, limit=50)
            got = {h["message_id"] for h in found["items"] if h["session_id"] == w.sid}
            assert got == expected, (name, token)
            assert found["total"] == len(found["items"]), (name, token)
    # The world really withholds something from someone.
    assert withheld_somewhere
    # The withheld answer: never found, never counted, for bob and the admin alike.
    for c in (w.bob, w.boss, w.rita):
        assert await search(c, "SECONDANSWER") == {"items": [], "total": 0}
    assert (await search(w.carol, "SECONDANSWER"))["total"] == 1
    assert (await search(w.alice, "SECONDANSWER"))["total"] == 1


async def test_private_session_of_another_user_never_matches(
    w: World, fake_provider: FakeProvider
) -> None:
    sid = await new_session(w.alice)
    fake_provider.deltas = ["PRIVATEANSWER here."]
    await ask(w.alice, sid, "PRIVATEQUESTION about the lab")
    mine = await search(w.alice, "PRIVATEQUESTION")
    assert mine["total"] == 1 and mine["items"][0]["session_id"] == sid
    assert (await search(w.alice, "PRIVATEANSWER"))["total"] == 1
    for c in (w.bob, w.boss, w.rita, w.carol, w.narrow):
        for token in ("PRIVATEQUESTION", "PRIVATEANSWER"):
            assert await search(c, token, owner="all") == {"items": [], "total": 0}
            assert await search(c, token, owner="shared") == {"items": [], "total": 0}


async def test_shared_session_matches_and_owner_filter(
    w: World, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    own = await new_session(w.bob)
    await add_message(db_session, own, "user", "OWNERTOKEN in bob's own session")
    await add_message(db_session, w.sid, "user", "OWNERTOKEN in alice's shared session")
    everything = await search(w.bob, "OWNERTOKEN")
    assert {h["session_id"] for h in everything["items"]} == {own, w.sid}
    assert everything["total"] == 2
    mine = await search(w.bob, "OWNERTOKEN", owner="mine")
    assert [h["session_id"] for h in mine["items"]] == [own] and mine["total"] == 1
    shared = await search(w.bob, "OWNERTOKEN", owner="shared")
    assert [h["session_id"] for h in shared["items"]] == [w.sid] and shared["total"] == 1
    # The title comes with the hit, the role says what matched.
    assert shared["items"][0]["title"] == "Triage" and shared["items"][0]["role"] == "user"
    # Alice does not see bob's private session.
    assert [h["session_id"] for h in (await search(w.alice, "OWNERTOKEN"))["items"]] == [w.sid]
    r = await w.bob.get(SEARCH, params={"q": "OWNERTOKEN", "owner": "theirs"})
    assert r.status_code == 422


async def test_unshared_session_stops_matching(w: World, db_session: AsyncSession) -> None:
    await add_message(db_session, w.sid, "user", "UNSHARETOKEN question")
    assert (await search(w.bob, "UNSHARETOKEN"))["total"] == 1
    r = await w.alice.patch(f"{API}/sessions/{w.sid}", json={"visibility": "private"})
    assert r.status_code == 200, r.text
    assert (await search(w.bob, "UNSHARETOKEN"))["total"] == 0
    assert (await search(w.alice, "UNSHARETOKEN"))["total"] == 1


async def test_streaming_and_incomplete_answers_are_excluded(
    w: World, db_session: AsyncSession
) -> None:
    sid = await new_session(w.alice)
    await add_message(db_session, sid, "user", "question before STREAMTOKEN")
    await add_message(db_session, sid, "assistant", "partial STREAMTOKEN", status="streaming")
    await add_message(db_session, sid, "assistant", "broken ERRORTOKEN", status="error")
    found = await search(w.alice, "STREAMTOKEN")
    assert [h["role"] for h in found["items"]] == ["user"] and found["total"] == 1
    assert (await search(w.alice, "ERRORTOKEN"))["total"] == 0


# --- matching ------------------------------------------------------------------------


async def test_questions_and_answers_match_with_stemming(
    w: World, fake_provider: FakeProvider
) -> None:
    sid = await new_session(w.alice)
    fake_provider.deltas = ["Detections of lateral movements by the attackers."]
    await ask(w.alice, sid, "Come rilevare gli attacchi di phishing nelle caselle?")
    # Italian: "attacco" finds "attacchi"; English: "movement" finds "movements".
    italian = await search(w.alice, "attacco phishing")
    assert [(h["session_id"], h["role"]) for h in italian["items"]] == [(sid, "user")]
    english = await search(w.alice, "lateral movement")
    assert [(h["session_id"], h["role"]) for h in english["items"]] == [(sid, "assistant")]
    # Every word must match.
    assert (await search(w.alice, "attacco ransomware"))["total"] == 0


async def test_exact_identifiers_match_exactly(w: World, db_session: AsyncSession) -> None:
    sid = await new_session(w.alice)
    target = await add_message(
        db_session, sid, "user", f"Traffico verso {IP}, hash {SHA}, legato a {CVE}."
    )
    await add_message(
        db_session,
        sid,
        "user",
        f"Altro: {IP}4 e {CVE}5 e {SHA[:-1]}0 e event 4769",
    )
    for token in (IP, SHA, CVE, CVE.lower(), SHA.upper()):
        found = await search(w.alice, token)
        assert [h["message_id"] for h in found["items"]] == [target], token
        snippet = found["items"][0]["snippet"]
        assert f"{MARK_START}{token.lower()}" in snippet.lower(), token
        assert snippet.count(MARK_START) == snippet.count(MARK_STOP) >= 1
    # A bare number is matched as a token, not inside a longer one.
    assert (await search(w.alice, "4769"))["total"] == 1
    assert (await search(w.alice, "476"))["total"] == 0


async def test_snippets_are_plain_text_with_markers(w: World, db_session: AsyncSession) -> None:
    sid = await new_session(w.alice)
    long_tail = " filler" * 80
    await add_message(
        db_session,
        sid,
        "user",
        f"<b>Bold</b> MARKTOKEN before {MARK_START}forged{MARK_STOP} markers{long_tail}",
    )
    (hit,) = (await search(w.alice, "marktoken"))["items"]
    snippet = hit["snippet"]
    # The text's own control characters are gone; only the match is marked.
    assert snippet.count(MARK_START) == 1 and snippet.count(MARK_STOP) == 1
    assert f"{MARK_START}MARKTOKEN{MARK_STOP}" in snippet
    assert "forged" in snippet
    # The search adds no HTML of its own (``<b>`` here is the text's, not a marker).
    assert "<mark>" not in snippet and f"<b>{MARK_START}" not in snippet
    assert len(snippet) <= 260
    # Identifiers far into a long text: the window is around them.
    await add_message(db_session, sid, "user", "start" + long_tail + f" end {IP} tail")
    (hit,) = (await search(w.alice, IP))["items"]
    assert f"{MARK_START}{IP}{MARK_STOP}" in hit["snippet"] and len(hit["snippet"]) <= 260


async def test_dates_pagination_and_validation(w: World, db_session: AsyncSession) -> None:
    sid = await new_session(w.alice)
    old = await add_message(
        db_session, sid, "user", "PAGETOKEN old", at=datetime(2020, 1, 1, 12, tzinfo=UTC)
    )
    for n in range(6):
        await add_message(db_session, sid, "user", f"PAGETOKEN number {n}")
    seen: list[str] = []
    for offset in (0, 3, 6):
        page = await search(w.alice, "PAGETOKEN", limit=3, offset=offset)
        assert page["total"] == 7
        seen += [h["message_id"] for h in page["items"]]
    assert len(seen) == 7 == len(set(seen))
    # Same rank: newest first, so the old one comes last.
    assert seen[-1] == old
    day = await search(w.alice, "PAGETOKEN", **{"from": "2020-01-01", "to": "2020-01-01"})
    assert [h["message_id"] for h in day["items"]] == [old] and day["total"] == 1
    later = await search(w.alice, "PAGETOKEN", **{"from": "2020-01-02T00:00:00"})
    assert later["total"] == 6
    for params in (
        {"q": "PAGETOKEN", "from": "yesterday"},
        {"q": "PAGETOKEN", "to": "2020-13-01"},
    ):
        r = await w.alice.get(SEARCH, params=params)
        assert r.status_code == 422 and r.json()["detail"]["code"] == "invalid_date"
    bad: list[dict[str, Any]] = [
        {"q": "a"},
        {"q": "  "},
        {"q": "x" * 201},
        {"q": "PAGETOKEN", "limit": 51},
        {"q": "PAGETOKEN", "offset": -1},
        {},
    ]
    for params in bad:
        r = await w.alice.get(SEARCH, params=params)
        assert r.status_code == 422, params


async def test_route_is_not_taken_for_a_session_id(w: World) -> None:
    r = await w.alice.get(SEARCH, params={"q": "kerberoasting"})
    assert r.status_code == 200 and r.json()["total"] >= 1
    # A real session id still works, and an unknown one is still 404.
    assert (await w.alice.get(f"{API}/sessions/{w.sid}")).status_code == 200
    assert (await w.alice.get(f"{API}/sessions/{uuid.uuid4()}")).status_code == 404


async def test_search_needs_sessions_use(make_user: Any, client_for: Any) -> None:
    nobody = await client_for(await make_user("nobody", permissions=["documents.read_shared"]))
    assert (await nobody.get(SEARCH, params={"q": "kerberoasting"})).status_code == 403


# --- pure helpers --------------------------------------------------------------------


def test_parse_splits_identifiers_numbers_and_words() -> None:
    parsed = parse(f"attacchi da {IP} con {CVE} evento 4769")
    assert IP in parsed.literals and CVE in parsed.literals and "4769" in parsed.literals
    assert "attacchi" in parsed.terms and "evento" in parsed.terms
    assert parse("di la").empty


def test_literal_snippet_marks_every_identifier_in_the_window() -> None:
    body = f"x {IP} y {IP} z {MARK_START}"
    snippet = literal_snippet(body, [IP])
    assert snippet == f"x {MARK_START}{IP}{MARK_STOP} y {MARK_START}{IP}{MARK_STOP} z"


# --- second read ---------------------------------------------------------------------


async def test_withheld_answer_is_not_found_through_its_identifiers(
    make_user: Any,
    client_for: Any,
    general_id: str,
    fake_provider: FakeProvider,
    fake_embedder: Any,
) -> None:
    alice = await client_for(await make_user("alice", role="editor"))
    bob = await client_for(await make_user("bob", role="editor"))
    carol = await client_for(await make_user("carol", role="editor"))
    carols = await shared_doc(carol, general_id, KERBEROS + " CAROLDOC", title="Carol")
    sid = await new_session(alice)
    await pin(alice, sid, carols)
    fake_provider.deltas = [f"Seen from {IP} with {SHA} [S1]."]
    await ask(alice, sid, "kerberoasting from where?")
    await share(alice, sid)
    r = await carol.patch(f"{API}/documents/{carols}", json={"visibility": "personal"})
    assert r.status_code == 200
    assert [m["redacted"] for m in await listed(bob, sid) if m["role"] == "assistant"] == [True]
    for token in (IP, SHA, f'"{IP}"'):
        assert await search(bob, token) == {"items": [], "total": 0}
        assert (await search(alice, token))["total"] == 1


async def test_owner_without_read_shared_does_not_find_a_participants_answer(
    make_user: Any,
    client_for: Any,
    general_id: str,
    fake_provider: FakeProvider,
    fake_embedder: Any,
) -> None:
    owner_user = await make_user(
        "owner", permissions=["sessions.use", "sessions.collaborate", "documents.write_own"]
    )
    owner = await client_for(owner_user)
    bob_user = await make_user("bob", role="editor")
    bob = await client_for(bob_user)
    await shared_doc(bob, general_id, KERBEROS + " BOBDOC", title="Bob")
    sid = await new_session(owner)
    r = await owner.put(f"{API}/sessions/{sid}/members/{bob_user.id}", json={"level": "write"})
    assert r.status_code == 200, r.text
    fake_provider.deltas = ["PARTICIPANTANSWER from 192.0.2.77 [S1]."]
    await ask(bob, sid, "kerberoasting detection please")
    answers = [m for m in await listed(owner, sid) if m["role"] == "assistant"]
    assert [m["redacted"] for m in answers] == [True]
    for token in ("PARTICIPANTANSWER", "192.0.2.77"):
        assert await search(owner, token) == {"items": [], "total": 0}
        assert (await search(bob, token))["total"] == 1
    # The question is the owner's to read, as in the message list.
    assert (await search(owner, "kerberoasting detection"))["total"] == 1


async def test_blank_quoted_query_is_refused_without_error(w: World) -> None:
    r = await w.alice.get(SEARCH, params={"q": '"   "'})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "invalid_query"
    r = await w.alice.get(SEARCH, params={"q": "di la"})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "invalid_query"
    # The document search does not fail on it either.
    r = await w.alice.post(f"{API}/search", json={"query": '"   "'})
    assert r.status_code in (200, 422), r.text
    assert parse('"   "').empty
