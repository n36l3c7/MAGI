# ruff: noqa: F811
"""Second-read fixes of wave 11: audit visibility, counts, permissions, AT Field names,
atomic runs, and the SQL withholding rule against the message list."""

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import and_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.models import ChatSession, Message
from magi.casper.permissions import EDITOR_PERMISSIONS
from magi.melchior.models import Document
from magi.orchestrator.models import MessageContextItem
from magi.orchestrator.queries import Viewer, answer_not_withheld
from tests.conftest import ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.test_feedback_api import (  # noqa: F401
    REVIEWER,
    World,
    answers,
    feedback_id,
    listing,
    put,
    rate_everything,
    url,
    w,
)
from tests.test_orchestrator_api import KERBEROS, ask, collection, new_session, shared_doc
from tests.test_search import make_doc

pytestmark = pytest.mark.integration

API = "/api/v1"
EVAL = f"{API}/evaluation"
AUDITING = sorted(EDITOR_PERMISSIONS | {"audit.read"})


async def audit_actions(c: AsyncClient, prefix: str) -> list[dict[str, Any]]:
    r = await c.get(f"{API}/audit", params={"limit": 200})
    assert r.status_code == 200, r.text
    return [e for e in r.json()["items"] if e["action"].startswith(prefix)]


# --- 1. feedback audit follows the privacy of the session -------------------------------


async def test_feedback_audit_of_a_private_session_is_for_its_actor_only(
    make_user: MakeUser, client_for: ClientFor, fake_provider: FakeProvider, fake_embedder: Any
) -> None:
    actor = await client_for(await make_user("actor", permissions=AUDITING))
    auditor = await client_for(await make_user("auditor", permissions=["audit.read"]))
    sid = await new_session(actor)
    fake_provider.deltas = ["An answer."]
    await ask(actor, sid, "a question")
    mid = (await answers(actor, sid))[0]["id"]
    assert (await put(actor, sid, mid, rating="down", note="N")).status_code == 200
    assert (await actor.delete(url(sid, mid))).status_code == 204

    assert {e["action"] for e in await audit_actions(actor, "feedback.")} == {
        "feedback.set",
        "feedback.removed",
    }
    assert await audit_actions(auditor, "feedback.") == []

    # Once the session is shared, its feedback events are for every auditor.
    assert (
        await actor.patch(f"{API}/sessions/{sid}", json={"team_access": "read"})
    ).status_code == 200
    assert (await put(actor, sid, mid, rating="up")).status_code == 200
    seen = await audit_actions(auditor, "feedback.")
    assert [e["action"] for e in seen] == ["feedback.set"] and "'N'" not in str(seen)


# --- 2. summary counts only readable answers -----------------------------------------------


async def test_summary_leaves_out_private_sessions_and_withheld_answers(
    w: World,
    fake_provider: FakeProvider,
) -> None:
    await rate_everything(w)
    private = await new_session(w.alice)
    fake_provider.deltas = ["Private."]
    await ask(w.alice, private, "private question")
    pid = (await answers(w.alice, private))[0]["id"]
    assert (await put(w.alice, private, pid, rating="down")).status_code == 200
    row = {"provider": "local", "model": "llama3"}
    for c in (w.rita, w.boss):  # the second answer is withheld, the private one unreadable
        assert (await c.get(f"{API}/feedback/summary")).json()["items"] == [
            {**row, "up": 1, "down": 1}
        ]
    assert (await w.alice.get(f"{API}/feedback/summary")).json()["items"] == [
        {**row, "up": 2, "down": 3}
    ]
    assert (await w.narrow.get(f"{API}/feedback/summary")).json()["items"] == []


# --- 3. evaluation also needs documents.read_shared ---------------------------------------


async def test_evaluation_routes_need_to_read_shared_documents(
    make_user: MakeUser, client_for: ClientFor
) -> None:
    read = await client_for(await make_user(permissions=["evaluation.read"]))
    manage = await client_for(await make_user(permissions=["evaluation.manage"]))
    for c, calls in (
        (read, [("GET", "/cases"), ("GET", "/cases/export"), ("GET", "/runs")]),
        (
            manage,
            [("POST", "/cases"), ("POST", "/runs"), ("POST", "/cases/from-feedback")],
        ),
    ):
        for method, path in calls:
            r = await c.request(method, EVAL + path, json={} if method == "POST" else None)
            assert r.status_code == 403, (method, path)
            assert r.json()["detail"]["code"] == "permission_denied"
    both = await client_for(
        await make_user(permissions=["evaluation.read", "documents.read_shared"])
    )
    assert (await both.get(f"{EVAL}/cases")).status_code == 200


# --- 5. an excluded collection is named only if it holds a shared document -----------------


async def test_a_collection_of_personal_documents_is_not_named_by_the_at_field(
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    fake_embedder: Any,
    general_id: str,
) -> None:
    admin = await client_for(await make_user(role="admin"))
    alice = await client_for(await make_user("alice", role="editor"))
    secret = await collection(admin, "Cloud secrets", ["claude"])
    open_ = await collection(admin, "Cloud team", ["claude"])
    await make_doc(alice, secret, KERBEROS + " MINE", title="Mine", visibility="personal")
    await shared_doc(admin, open_, KERBEROS + " TEAM", title="Team")
    sid = await new_session(alice)
    r = await alice.put(
        f"{API}/sessions/{sid}/collections", json={"collection_ids": [secret, open_]}
    )
    assert r.status_code == 200
    await ask(alice, sid, "kerberoasting detection")
    system = fake_provider.requests[-1].system
    assert system is not None
    assert "Cloud team" in system and "Cloud secrets" not in system
    sent = fake_provider.requests[-1].messages[-1].content
    assert "Cloud secrets" not in sent


# --- 6. drafts are audited, cases may record their source -----------------------------------


async def test_drafting_and_creating_from_feedback_are_audited(
    w: World,
    fake_provider: FakeProvider,
    make_user: MakeUser,
    client_for: ClientFor,
) -> None:
    await rate_everything(w)
    auditor = await client_for(await make_user(permissions=["audit.read"]))
    # The shared session's feedback: events are for every auditor, ids only.
    from_db = await w.alice.get(f"{API}/feedback", params={"rating": "up"})
    fid = next(i["id"] for i in from_db.json()["items"] if i["message_id"] == w.first)
    r = await w.alice.post(f"{EVAL}/cases/from-feedback", json={"feedback_id": fid})
    assert r.status_code == 200
    seen = await audit_actions(auditor, "evaluation.case_drafted")
    assert len(seen) == 1 and seen[0]["details"]["feedback_id"] == fid
    assert seen[0]["details"]["session_id"] == w.sid
    assert "kerberoasting" not in str(seen[0])
    created = await w.alice.post(f"{EVAL}/cases", json={**r.json(), "source_feedback_id": fid})
    assert created.status_code == 201 and "source_feedback_id" not in created.json()
    ev = await audit_actions(auditor, "evaluation.case_created")
    assert ev[0]["details"]["source_feedback_id"] == fid
    bad = await w.alice.post(f"{EVAL}/cases", json={**r.json(), "source_feedback_id": "x"})
    assert bad.status_code == 422

    # A private session: the event is its actor's alone.
    private = await new_session(w.alice)
    fake_provider.deltas = ["Private."]
    await ask(w.alice, private, "private question")
    pid = (await answers(w.alice, private))[0]["id"]
    await put(w.alice, private, pid, rating="down")
    pfb = next(i["id"] for i in (await listing(w.alice))["items"] if i["message_id"] == pid)
    assert (
        await w.alice.post(f"{EVAL}/cases/from-feedback", json={"feedback_id": pfb})
    ).status_code == 200
    assert len(await audit_actions(auditor, "evaluation.case_drafted")) == 1


# --- 9 and 10. the SQL rule against the message list -------------------------------------------


async def agree(c: AsyncClient, sid: str, rated: set[str]) -> None:
    py = {a["id"] for a in await answers(c, sid) if not a["redacted"]}
    r = await c.get(f"{API}/feedback", params={"limit": 200})
    assert r.status_code == 200, r.text
    sql = {i["message_id"] for i in r.json()["items"] if i["session_id"] == sid}
    assert sql == py & rated


async def test_sql_and_python_agree_for_an_owner_without_shared_read(
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    fake_embedder: Any,
    general_id: str,
) -> None:
    alice = await client_for(
        await make_user(
            "alice",
            permissions=[
                "sessions.use",
                "sessions.collaborate",
                "documents.write_own",
                "feedback.read",
            ],
        )
    )
    bob = await client_for(
        await make_user("bob", permissions=sorted(EDITOR_PERMISSIONS | {"feedback.read"}))
    )
    await shared_doc(bob, general_id, KERBEROS + " BOBDOC", title="Bob")
    sid = await new_session(alice)
    fake_provider.deltas = ["Owner answer."]
    await ask(alice, sid, "owner question")
    assert (
        await alice.patch(f"{API}/sessions/{sid}", json={"team_access": "write"})
    ).status_code == 200
    fake_provider.deltas = ["Participant answer [S1]."]
    await ask(bob, sid, "kerberoasting detection")
    mine, theirs = [a["id"] for a in await answers(bob, sid)]
    assert (await put(alice, sid, mine, rating="up")).status_code == 200
    assert (await put(bob, sid, theirs, rating="up")).status_code == 200
    # The owner cannot read what the participant's answer rests on.
    seen = await answers(alice, sid)
    assert [a["redacted"] for a in seen] == [False, True]
    rated = {mine, theirs}
    await agree(alice, sid, rated)
    await agree(bob, sid, rated)


async def test_sql_and_python_agree_with_an_unknown_asker(w: World) -> None:
    await rate_everything(w)
    rated = {w.first, w.second}
    await agree(w.alice, w.sid, rated)
    await w.alice.get(f"{API}/feedback")
    from magi.db import get_sessionmaker

    async with get_sessionmaker()() as db:
        await db.execute(text("UPDATE messages SET author_id = NULL WHERE role = 'user'"))
        await db.commit()
    # Nobody is known to have asked: the owner's second answer, built on a document that
    # is personal to carol, is withheld from her too (and so from nobody else but carol).
    assert [a["redacted"] for a in await answers(w.alice, w.sid)] == [False, True]
    for c in (w.alice, w.carol, w.rita, w.boss, w.narrow):
        await agree(c, w.sid, rated)


async def test_sql_and_python_agree_as_a_document_changes(w: World) -> None:
    await rate_everything(w)
    rated = {w.first, w.second}

    async def everyone() -> None:
        for c in (w.alice, w.carol, w.rita, w.boss, w.narrow):
            await agree(c, w.sid, rated)

    async def visibility(value: str) -> None:
        r = await w.carol.patch(f"{API}/documents/{w.carols}", json={"visibility": value})
        assert r.status_code == 200, r.text

    await everyone()  # personal
    await visibility("shared")
    assert {a["id"] for a in await answers(w.rita, w.sid) if not a["redacted"]} == rated
    await everyone()
    await visibility("personal")
    assert {a["id"] for a in await answers(w.rita, w.sid) if not a["redacted"]} == {w.first}
    await everyone()
    await visibility("shared")
    await everyone()
    # A soft-deleted source stays readable where it was used: nothing changes.
    assert (await w.carol.delete(f"{API}/documents/{w.carols}")).status_code == 204
    assert (await w.alice.delete(f"{API}/documents/{w.team}")).status_code == 204
    assert {a["id"] for a in await answers(w.rita, w.sid) if not a["redacted"]} == rated
    await everyone()


async def test_the_sql_rule_survives_an_outer_join_on_documents(
    w: World,
    db_session: AsyncSession,
) -> None:
    await rate_everything(w)
    viewer = Viewer(uuid.UUID(int=0), True)
    rita = (
        await db_session.execute(text("SELECT id FROM users WHERE username = 'rita'"))
    ).scalar_one()
    viewer = Viewer(rita, True)
    plain = select(Message.id).join(ChatSession, ChatSession.id == Message.session_id)
    joined = (
        select(Message.id)
        .join(ChatSession, ChatSession.id == Message.session_id)
        .outerjoin(MessageContextItem, MessageContextItem.message_id == Message.id)
        .outerjoin(Document, and_(Document.id == MessageContextItem.document_id))
    )
    ok = set((await db_session.execute(plain.where(answer_not_withheld(viewer)))).scalars())
    again = set((await db_session.execute(joined.where(answer_not_withheld(viewer)))).scalars())
    assert again == ok and uuid.UUID(w.second) not in ok and uuid.UUID(w.first) in ok


# --- 10. other negatives ----------------------------------------------------------------------


async def test_from_feedback_on_an_answer_withheld_from_its_owner(
    w: World, db_session: AsyncSession
) -> None:
    await rate_everything(w)
    carols_feedback = await feedback_id(db_session, w.second, "carol")
    await db_session.execute(text("UPDATE messages SET author_id = NULL WHERE role = 'user'"))
    await db_session.commit()
    assert (await answers(w.alice, w.sid))[1]["redacted"] is True
    r = await w.alice.post(f"{EVAL}/cases/from-feedback", json={"feedback_id": carols_feedback})
    assert r.status_code == 404 and r.json()["detail"]["code"] == "feedback_not_found"
    unknown = await w.alice.post(
        f"{EVAL}/cases/from-feedback", json={"feedback_id": str(uuid.uuid4())}
    )
    assert unknown.json() == r.json()


async def test_balanced_deep_nesting_inside_the_size_limit_is_refused(
    make_user: MakeUser, client_for: ClientFor, fake_embedder: Any
) -> None:
    mgr = await client_for(await make_user(permissions=REVIEWER))
    depth = 200_000
    nested = b"version: 1\ncases: " + b"[" * depth + b"]" * depth + b"\n"
    assert len(nested) < 1024 * 1024
    r = await mgr.post(
        f"{EVAL}/cases/import", content=nested, headers={"Content-Type": "application/yaml"}
    )
    assert r.status_code == 422 and r.json()["detail"]["code"] == "invalid_yaml"
    assert (await mgr.get(f"{EVAL}/cases")).json()["total"] == 0
