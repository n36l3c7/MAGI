"""Provenance closure of answers: an answer that only builds on an earlier one (through
the history sent to the model) carries the sources of that earlier one, and every
reader decision uses that closure. Negative cases: a reader who may not read a document
gets neither the answer built from it nor any answer that restates it, live, in the
list, through the owner's view or through save-as-research; positive control: an answer
whose history holds only readable material is not withheld."""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.models import User
from magi.config import get_settings
from tests.conftest import AuthHeaders, ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.live_helpers import API, live, names, of, wait_for
from tests.sse_driver import parse_sse
from tests.test_orchestrator_api import KERBEROS
from tests.test_search import make_doc

pytestmark = pytest.mark.integration

COLLABORATOR = ["sessions.use", "sessions.collaborate", "documents.write_own"]
FIRST = ["SOURCECANARY one ", "[S1] SOURCECANARY two"]
RESTATED = ["RESTATEDCANARY ", "again"]
# No word of the source: nothing is retrieved for these (exact or by meaning).
FOLLOW_UP = "please restate your previous reply using plain simple wording"
FOLLOW_UP_2 = "now shorten that restated reply into three plain bullets please"


@pytest.fixture(autouse=True)
def _setup(
    fake_provider: FakeProvider, fake_embedder: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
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


async def ask(c: AsyncClient, sid: str, content: str) -> str:
    """Ask, wait for the end; the answer's id."""
    r = await c.post(f"{API}/sessions/{sid}/messages", json={"content": content})
    assert r.status_code == 200, r.text
    events = parse_sse(r.content)
    assert events[-1][0] == "done", events[-1]
    return str(events[-1][1]["message_id"])


async def listed(c: AsyncClient, sid: str) -> dict[str, dict[str, Any]]:
    r = await c.get(f"{API}/sessions/{sid}/messages")
    assert r.status_code == 200, r.text
    return {m["id"]: m for m in r.json()["items"]}


async def items_of(db: AsyncSession, message_id: str) -> int:
    count = (
        await db.execute(
            text("SELECT count(*) FROM message_context_items WHERE message_id = :m"),
            {"m": message_id},
        )
    ).scalar_one()
    await db.commit()
    return int(count)


async def provenance(db: AsyncSession, message_id: str) -> set[str]:
    rows = (
        await db.execute(
            text("SELECT document_id FROM message_provenance WHERE message_id = :m"),
            {"m": message_id},
        )
    ).scalars()
    found = {str(r) for r in rows}
    await db.commit()
    return found


def history_text(fake: FakeProvider) -> str:
    return str(fake.requests[-1].messages[:-1])


async def test_an_answer_built_on_a_withheld_answer_is_withheld_too(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    general_id: str,
) -> None:
    owner_user = await named(make_user, db_session, "owner", role="editor")
    owner = await client_for(owner_user)
    did = await make_doc(owner, general_id, KERBEROS, title="Runbook", visibility="shared")
    sid = await new_session(owner)
    asker_user = await named(make_user, db_session, "asker")
    blind = await named(make_user, db_session, "blind", permissions=["sessions.use"])
    seeing = await named(make_user, db_session, "seeing")
    await invite(owner, sid, asker_user, "write")
    await invite(owner, sid, blind, "read")
    await invite(owner, sid, seeing, "read")
    asker = await client_for(asker_user)

    fake_provider.deltas = list(FIRST)
    a1 = await ask(asker, sid, "kerberoasting detection")
    assert await items_of(db_session, a1) > 0
    assert await provenance(db_session, a1) == {did}

    fake_provider.deltas = list(RESTATED)
    async with live(app) as room:
        b = await room.open(sid, await auth_headers(blind))
        s = await room.open(sid, await auth_headers(seeing))
        a2 = await ask(asker, sid, FOLLOW_UP)
        for call in (b, s):
            await wait_for(call, "answer.done")
    # The chain is real: A2 retrieved nothing, but A1 (built from the document) reached
    # the model as history.
    assert await items_of(db_session, a2) == 0
    assert "SOURCECANARY" in history_text(fake_provider)
    assert await provenance(db_session, a2) == {did}

    # Live: the blind reader gets the withholding and not a byte of the text.
    assert [d["message_id"] for d in of(b, "answer.withheld")] == [a2]
    assert not {"answer.delta", "answer.reset", "answer.snapshot"} & set(names(b))
    assert b"RESTATEDCANARY" not in bytes(b.body) and b"SOURCECANARY" not in bytes(b.body)
    assert "answer.withheld" not in names(s)
    assert "".join(d["text"] for d in of(s, "answer.delta")) == "RESTATEDCANARY again"

    # Later, in the list.
    seen = await listed(await client_for(blind), sid)
    for answer in (a1, a2):
        assert seen[answer]["redacted"] is True and seen[answer]["content"] == ""
    assert "RESTATEDCANARY" not in str(seen) and "SOURCECANARY" not in str(seen)
    other = await listed(await client_for(seeing), sid)
    assert not other[a1]["redacted"] and not other[a2]["redacted"]

    # A third answer built on A2 inherits the closure.
    fake_provider.deltas = ["THIRDCANARY"]
    a3 = await ask(asker, sid, FOLLOW_UP_2)
    assert "RESTATEDCANARY" in history_text(fake_provider)
    assert await items_of(db_session, a3) == 0
    assert await provenance(db_session, a3) == {did}
    seen = await listed(await client_for(blind), sid)
    assert seen[a3]["redacted"] is True and "THIRDCANARY" not in str(seen)

    # The blind reader's history, were they allowed to ask, would not carry it either:
    # the asker keeps their own answers.
    mine = await listed(asker, sid)
    assert not any(mine[a]["redacted"] for a in (a1, a2, a3))


async def test_history_of_readable_material_only_is_not_withheld(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    general_id: str,
) -> None:
    """No over-blocking: answers without sources, chained, stay readable by a reader
    without ``documents.read_shared``, live and in the list."""
    owner_user = await named(make_user, db_session, "owner", role="editor")
    owner = await client_for(owner_user)
    await make_doc(owner, general_id, KERBEROS, title="Runbook", visibility="shared")
    sid = await new_session(owner)
    blind = await named(make_user, db_session, "blind", permissions=["sessions.use"])
    await invite(owner, sid, blind, "read")

    fake_provider.deltas = ["PLAINCANARY first"]
    a1 = await ask(owner, sid, "tell me about walrus migration patterns this season")
    assert await provenance(db_session, a1) == set()
    fake_provider.deltas = ["PLAINCANARY second"]
    async with live(app) as room:
        b = await room.open(sid, await auth_headers(blind))
        a2 = await ask(owner, sid, FOLLOW_UP)
        await wait_for(b, "answer.done")
    assert "PLAINCANARY first" in history_text(fake_provider)
    assert "answer.withheld" not in names(b)
    assert "".join(d["text"] for d in of(b, "answer.delta")) == "PLAINCANARY second"
    seen = await listed(await client_for(blind), sid)
    assert not seen[a1]["redacted"] and not seen[a2]["redacted"]
    assert seen[a2]["content"] == "PLAINCANARY second"


async def test_owner_without_the_permission_never_reads_a_restating_answer(
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    general_id: str,
) -> None:
    author = await client_for(await named(make_user, db_session, "author", role="editor"))
    did = await make_doc(author, general_id, KERBEROS, title="Runbook", visibility="shared")
    # An owner without ``documents.read_shared``, a member with it.
    owner = await client_for(await named(make_user, db_session, "owner", permissions=COLLABORATOR))
    member_user = await named(make_user, db_session, "member")
    member = await client_for(member_user)
    sid = await new_session(owner)
    fake_provider.deltas = ["LASAGNACANARY"]
    mine = await ask(owner, sid, "anything on lasagna recipes tonight?")
    await invite(owner, sid, member_user, "write")

    fake_provider.deltas = list(FIRST)
    a1 = await ask(member, sid, "kerberoasting detection")
    fake_provider.deltas = list(RESTATED)
    a2 = await ask(member, sid, FOLLOW_UP)
    assert await items_of(db_session, a2) == 0
    assert await provenance(db_session, a2) == {did}

    seen = await listed(owner, sid)
    assert seen[a1]["redacted"] and seen[a2]["redacted"]
    assert not seen[mine]["redacted"]
    body = (await owner.get(f"{API}/sessions/{sid}/messages")).text
    assert "RESTATEDCANARY" not in body and "SOURCECANARY" not in body

    # The owner's own next question does not get them as history either.
    fake_provider.deltas = ["OWNERNEXT"]
    await ask(owner, sid, "and what about lasagna with spinach then?")
    sent = history_text(fake_provider)
    assert "LASAGNACANARY" in sent
    assert "RESTATEDCANARY" not in sent and "SOURCECANARY" not in sent
    assert "kerberoasting" not in sent.lower()

    # Save as research leaves both out, with the note.
    r = await owner.post(
        f"{API}/sessions/{sid}/save-as-document",
        json={"title": "Research", "collection_id": general_id},
    )
    assert r.status_code == 201, r.text
    content = (
        await db_session.execute(
            text(
                "SELECT v.content FROM documents d JOIN document_versions v "
                "ON v.id = d.current_version_id WHERE d.id = :d"
            ),
            {"d": r.json()["id"]},
        )
    ).scalar_one()
    await db_session.commit()
    assert "LASAGNACANARY" in content
    assert "RESTATEDCANARY" not in content and "SOURCECANARY" not in content
    assert "2 question(s) and answer(s)" in content


async def test_save_as_research_leaves_out_a_restating_answer(
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    general_id: str,
) -> None:
    """The owner asked both, then the source became personal to its author: the answer
    that only restated it is left out too, and the restriction it inherits counts."""
    author = await client_for(await named(make_user, db_session, "author", role="editor"))
    did = await make_doc(author, general_id, KERBEROS, title="Runbook", visibility="shared")
    owner = await client_for(await named(make_user, db_session, "owner", role="editor"))
    sid = await new_session(owner)
    fake_provider.deltas = ["LASAGNACANARY"]
    await ask(owner, sid, "anything on lasagna recipes tonight?")
    fake_provider.deltas = list(FIRST)
    await ask(owner, sid, "kerberoasting detection")
    fake_provider.deltas = list(RESTATED)
    a2 = await ask(owner, sid, FOLLOW_UP)
    assert await provenance(db_session, a2) == {did}
    await db_session.execute(
        text("UPDATE documents SET visibility = 'personal' WHERE id = :d"), {"d": did}
    )
    await db_session.commit()

    r = await owner.post(
        f"{API}/sessions/{sid}/save-as-document",
        json={"title": "Research", "collection_id": general_id},
    )
    assert r.status_code == 201, r.text
    content = (
        await db_session.execute(
            text(
                "SELECT v.content FROM documents d JOIN document_versions v "
                "ON v.id = d.current_version_id WHERE d.id = :d"
            ),
            {"d": r.json()["id"]},
        )
    ).scalar_one()
    await db_session.commit()
    assert "LASAGNACANARY" in content
    assert "RESTATEDCANARY" not in content and "SOURCECANARY" not in content


async def test_provenance_is_kept_when_the_context_cannot_be_saved(
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    general_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Written before any text exists: an answer that closes with text but without its
    saved context still carries the history part of its closure, and a reader who may
    not read the source does not get its text."""
    from magi.orchestrator import pipeline

    owner_user = await named(make_user, db_session, "owner", role="editor")
    owner = await client_for(owner_user)
    did = await make_doc(owner, general_id, KERBEROS, title="Runbook", visibility="shared")
    sid = await new_session(owner)
    blind = await named(make_user, db_session, "blind", permissions=["sessions.use"])
    await invite(owner, sid, blind, "read")
    fake_provider.deltas = list(FIRST)
    await ask(owner, sid, "kerberoasting detection")

    def broken(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("context lost")

    monkeypatch.setattr(pipeline, "add_context", broken)
    fake_provider.deltas = ["PARTIALCANARY text"]
    r = await owner.post(f"{API}/sessions/{sid}/messages", json={"content": FOLLOW_UP})
    assert parse_sse(r.content)[-1][0] == "error"
    a2, content = (
        await db_session.execute(
            text(
                "SELECT m.id, m.content FROM messages m WHERE m.session_id = :s "
                "AND m.role = 'assistant' ORDER BY m.seq DESC LIMIT 1"
            ),
            {"s": sid},
        )
    ).one()
    no_context = (
        await db_session.execute(
            text("SELECT count(*) FROM message_contexts WHERE message_id = :m"), {"m": a2}
        )
    ).scalar_one()
    await db_session.commit()
    assert no_context == 0 and "PARTIALCANARY" in content
    assert await provenance(db_session, str(a2)) == {did}
    seen = await listed(await client_for(blind), sid)
    assert seen[str(a2)]["redacted"] is True
    assert "PARTIALCANARY" not in str(seen)
