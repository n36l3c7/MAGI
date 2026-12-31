"""Files after they were sent: who removes one and what is left of it, what sharing a session
shows, what became of each file, and whose an answer is when somebody else asks again."""

import json
import re
import uuid
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar.types import ChatRequest
from magi.casper.models import User
from magi.config import get_settings
from magi.orchestrator import pipeline, summary
from tests.conftest import DEFAULT_PASSWORD, AuthHeaders, ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.helpers import audit_events, set_locality
from tests.image_factory import png
from tests.live_helpers import live, of, wait_for
from tests.sse_driver import parse_sse
from tests.test_attachments import attach, code, digest, listed, originals, send, send_ok, upload
from tests.test_orchestrator_api import KERBEROS, new_session, shared_doc
from tests.test_participant_asking import invite
from tests.test_search import make_doc
from tests.test_variants import variant

pytestmark = pytest.mark.integration

API = "/api/v1"
GUEST = ["sessions.use", "sessions.collaborate"]
EDITOR = [*GUEST, "documents.write_own", "documents.read_shared"]


@pytest.fixture(autouse=True)
async def _providers(
    fake_provider: FakeProvider, fake_embedder: Any, db_session: AsyncSession
) -> FakeProvider:
    await set_locality(db_session, "claude", "external")
    return fake_provider


@pytest.fixture
async def ann_user(make_user: MakeUser) -> User:
    return await make_user("ann", role="editor")


@pytest.fixture
async def ann(ann_user: User, client_for: ClientFor) -> AsyncClient:
    return await client_for(ann_user)


@pytest.fixture
async def bob_user(make_user: MakeUser) -> User:
    return await make_user("bob", permissions=GUEST)


@pytest.fixture
async def bob(bob_user: User, client_for: ClientFor) -> AsyncClient:
    return await client_for(bob_user)


def path_of(sid: str, aid: str) -> str:
    return f"{API}/sessions/{sid}/attachments/{aid}"


def everything(fake: FakeProvider) -> str:
    request = fake.requests[-1]
    return (request.system or "") + "\n".join(m.content for m in request.messages)


# --- removal -------------------------------------------------------------------------


async def test_a_removed_file_leaves_its_name_and_nothing_else(
    ann: AsyncClient,
    ann_user: User,
    fake_provider: FakeProvider,
    general_id: str,
    db_session: AsyncSession,
) -> None:
    sid = await new_session(ann)
    aid = await attach(ann, sid, b"BODYCANARY <b>", "plan.txt")
    other = await attach(ann, sid, b"second file")
    first = (await send_ok(ann, sid, "read them", [aid, other]))["message_id"]
    assert "BODYCANARY" in everything(fake_provider)
    r = await ann.delete(path_of(sid, aid))
    assert r.status_code == 204, r.text
    assert (await ann.delete(path_of(sid, aid))).status_code == 204  # nothing more to do

    question = (await listed(ann, sid))[0]
    shown = {a["id"]: a for a in question["attachments"]}
    assert (shown[aid]["filename"], shown[aid]["removed"], shown[aid]["tlp"]) == (
        "plan.txt",
        True,
        "amber",
    )
    assert shown[other]["removed"] is False
    for r in (
        await ann.get(f"{path_of(sid, aid)}/content"),
        await ann.post(f"{path_of(sid, aid)}/save-as-document", json={"collection_id": general_id}),
    ):
        assert (r.status_code, code(r)) == (410, "attachment_removed")
    assert digest(b"BODYCANARY <b>") not in originals() and digest(b"second file") in originals()

    # Nowhere in the database: not the row, the saved prompt, or the hash of the file.
    for table in ("attachments", "message_contexts"):
        rows = await db_session.execute(text(f"SELECT to_jsonb(t)::text FROM {table} t"))  # noqa: S608
        dump = "".join(rows.scalars())
        assert "BODYCANARY" not in dump and digest(b"BODYCANARY <b>") not in dump
        assert digest(b"second file") in dump
    context = (await ann.get(f"{API}/sessions/{sid}/messages/{first}/context")).json()
    assert "read them" in context["user_turn"]
    assert {a["filename"] for a in context["attachments"]} == {"plan.txt", "note.txt"}

    # Never sent again: not as history, nor when the turn is asked again, nor when named.
    await variant(ann, sid, first, "regenerate")
    assert "BODYCANARY" not in everything(fake_provider)
    assert "plan.txt" not in everything(fake_provider)
    assert "second file" in everything(fake_provider)
    await send_ok(ann, sid, "go on", [])
    assert "second file" in everything(fake_provider)
    assert "plan.txt" not in everything(fake_provider)
    last = (await listed(ann, sid))[-2]
    body = {"content": "x", "attachment_ids": [aid]}
    r = await ann.post(f"{API}/sessions/{sid}/messages/{last['id']}/edit", json=body)
    assert (r.status_code, code(r)) == (404, "attachment_not_found")

    (event,) = await audit_events(db_session, "attachment.removed")
    assert event.actor_id == ann_user.id and event.details["attachment_id"] == aid
    assert "plan" not in json.dumps(event.details)


async def test_answers_built_from_a_removed_file_keep_its_tlp(
    ann: AsyncClient, fake_provider: FakeProvider
) -> None:
    sid = await new_session(ann)
    aid = await attach(ann, sid, b"x", tlp="red")
    fake_provider.deltas = ["DERIVEDCANARY"]
    await send_ok(ann, sid, "first", [aid])
    assert (await ann.delete(path_of(sid, aid))).status_code == 204
    r = await ann.patch(f"{API}/sessions/{sid}", json={"provider": "claude", "model": "llama3"})
    assert r.status_code == 200, r.text
    await send_ok(ann, sid, "second", [])
    assert "DERIVEDCANARY" not in everything(fake_provider)
    out = (await ann.get(f"{API}/sessions/{sid}/export")).text
    assert "- TLP: RED" in out and re.search(r"note\.txt \\?\(removed", out)


async def test_who_may_remove_a_sent_file(
    ann: AsyncClient,
    ann_user: User,
    bob: AsyncClient,
    bob_user: User,
    make_user: MakeUser,
    client_for: ClientFor,
) -> None:
    eve_user = await make_user("eve", permissions=GUEST)
    eve = await client_for(eve_user)
    boss = await client_for(await make_user("boss", role="admin"))
    sid, other = await new_session(ann), await new_session(ann)
    await invite(ann, sid, bob_user)
    await invite(ann, sid, eve_user)
    hers = await attach(ann, sid, b"ann's")
    await send_ok(ann, sid, "read", [hers])
    his = [await attach(bob, sid, b"one"), await attach(bob, sid, b"two")]
    await send_ok(bob, sid, "read", his)
    # Neither who uploaded it nor the owner of the session, whatever else they may do there.
    for c, aid in ((bob, hers), (eve, hers), (eve, his[0])):
        r = await c.delete(path_of(sid, aid))
        assert (r.status_code, code(r)) == (403, "attachment_removal_not_allowed")
        assert (await c.get(f"{path_of(sid, aid)}/content")).status_code == 200
    # No administrator either, and only in its own session.
    assert (await boss.delete(path_of(sid, hers))).status_code == 404
    r = await ann.delete(path_of(other, hers))
    assert (r.status_code, code(r)) == (404, "attachment_not_found")
    # Who uploaded it, also once they only read; and the owner.
    await ann.put(f"{API}/sessions/{sid}/members/{bob_user.id}", json={"level": "read"})
    assert (await bob.delete(path_of(sid, his[0]))).status_code == 204
    assert (await ann.delete(path_of(sid, his[1]))).status_code == 204
    for c in (ann, bob, eve):
        for aid in his:
            assert (await c.get(f"{path_of(sid, aid)}/content")).status_code == 410
    # Not any more after they left.
    await send_ok(ann, sid, "again", [again := await attach(ann, sid, b"three")])
    assert (await ann.delete(f"{API}/sessions/{sid}/members/{eve_user.id}")).status_code == 204
    assert (await eve.delete(path_of(sid, again))).status_code == 404


async def test_a_file_is_not_removed_under_a_running_answer(
    app: Any, ann: AsyncClient, ann_user: User, auth_headers: AuthHeaders, fake_provider: Any
) -> None:
    sid = await new_session(ann)
    aid = await attach(ann, sid, b"x")
    await send_ok(ann, sid, "first", [aid])
    async with live(app) as room:
        listener = await room.open(sid, await auth_headers(ann_user))
        fake_provider.hang_after = 0
        room.post(sid, await auth_headers(ann_user), "second")
        await wait_for(listener, "answer.started")
        r = await ann.delete(path_of(sid, aid))
        assert (r.status_code, code(r)) == (409, "stream_in_progress")
        fake_provider.release.set()
        await wait_for(listener, "answer.done")
        seen = len(of(listener, "session"))
        assert (await ann.delete(path_of(sid, aid))).status_code == 204
        # Whoever listens reads the messages again.
        await wait_for(listener, "session", count=seen + 1)


async def test_a_removed_file_and_the_deletion_of_its_author(
    ann: AsyncClient, ann_user: User, make_user: MakeUser, client_for: ClientFor
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    sid = await new_session(ann)
    aid = await attach(ann, sid, b"x")
    await send_ok(ann, sid, "first", [aid])
    assert (await ann.delete(path_of(sid, aid))).status_code == 204
    second = await new_session(ann)
    again = await attach(ann, second, b"y")
    await send_ok(ann, second, "first", [again])
    assert (await ann.delete(path_of(second, again))).status_code == 204
    assert (await ann.delete(f"{API}/sessions/{second}")).status_code == 204
    r = await boss.post(
        f"{API}/users/{ann_user.id}/delete", json={"current_password": DEFAULT_PASSWORD}
    )
    assert r.status_code == 204, r.text


# --- sharing -------------------------------------------------------------------------


async def test_the_files_that_sharing_shows_are_counted(
    ann: AsyncClient, bob: AsyncClient, bob_user: User
) -> None:
    async def counts() -> tuple[int, int]:
        body = (await ann.get(f"{API}/sessions/{sid}")).json()
        return body["attachment_count"], body["attachment_inactive_count"]

    sid = await new_session(ann)
    assert await counts() == (0, 0)
    dropped = await attach(ann, sid, b"DROPPED")
    kept = await attach(ann, sid, b"KEPT")
    removed = await attach(ann, sid, b"REMOVED")
    unsent = await attach(ann, sid, b"UNSENT")
    await send_ok(ann, sid, "read", [dropped, kept, removed])
    assert await counts() == (3, 0)
    question = (await listed(ann, sid))[0]
    await variant(
        ann, sid, question["id"], "edit", {"content": "better", "attachment_ids": [kept, removed]}
    )
    assert await counts() == (3, 1)
    assert (await ann.delete(path_of(sid, removed))).status_code == 204
    assert await counts() == (2, 1)
    r = await ann.get(f"{API}/sessions")
    assert r.json()["items"][0]["attachment_count"] is None

    assert (await bob.get(f"{path_of(sid, dropped)}/content")).status_code == 404
    r = await ann.patch(f"{API}/sessions/{sid}", json={"team_access": "read"})
    assert (r.json()["attachment_count"], r.json()["attachment_inactive_count"]) == (2, 1)
    # What was counted is what they can open.
    opened = {
        a: (await bob.get(f"{path_of(sid, a)}/content")).status_code
        for a in (dropped, kept, removed, unsent)
    }
    assert opened == {dropped: 200, kept: 200, removed: 410, unsent: 404}
    # Private again, nothing is.
    r = await ann.patch(f"{API}/sessions/{sid}", json={"team_access": "none"})
    assert r.status_code == 200
    assert (await bob.get(f"{path_of(sid, dropped)}/content")).status_code == 404


@pytest.mark.parametrize("how", ["member", "team"])
async def test_unsent_files_go_with_the_access_of_their_author(
    ann: AsyncClient,
    ann_user: User,
    bob: AsyncClient,
    bob_user: User,
    db_session: AsyncSession,
    how: str,
) -> None:
    sid = await new_session(ann)
    if how == "team":
        await ann.patch(f"{API}/sessions/{sid}", json={"team_access": "write"})
    else:
        await invite(ann, sid, bob_user)
    sent = await attach(bob, sid, b"BOBSENT")
    await send_ok(bob, sid, "read", [sent])
    await attach(bob, sid, b"BOBUNSENT", "NAMECANARY.txt")
    await attach(bob, sid, b"BOBSECOND")
    await attach(ann, sid, b"ANNUNSENT")
    if how == "team":
        r = await ann.patch(f"{API}/sessions/{sid}", json={"team_access": "none"})
    else:
        r = await ann.delete(f"{API}/sessions/{sid}/members/{bob_user.id}")
    assert r.status_code in (200, 204), r.text
    assert digest(b"BOBUNSENT") not in originals()
    assert {digest(b"BOBSENT"), digest(b"ANNUNSENT")} <= originals()
    left = await db_session.execute(text("SELECT count(*) FROM attachments"))
    assert left.scalar_one() == 2
    (event,) = await audit_events(db_session, "attachment.unsent_removed")
    assert (event.actor_id, event.target_id) == (ann_user.id, sid)
    assert event.details == {"count": 2, "reason": "access_lost", "personal": False}


async def test_unsent_files_stay_while_their_author_still_reads(
    ann: AsyncClient, bob: AsyncClient, bob_user: User, db_session: AsyncSession
) -> None:
    sid = await new_session(ann)
    await invite(ann, sid, bob_user)
    aid = await attach(bob, sid, b"BOBUNSENT")
    r = await ann.patch(f"{API}/sessions/{sid}", json={"team_access": "write"})
    assert r.status_code == 200
    assert (await ann.delete(f"{API}/sessions/{sid}/members/{bob_user.id}")).status_code == 204
    await send_ok(bob, sid, "read", [aid])
    assert await audit_events(db_session, "attachment.unsent_removed") == []


async def test_an_edit_takes_only_files_of_its_author_and_session(
    ann: AsyncClient, bob: AsyncClient, bob_user: User, fake_provider: FakeProvider
) -> None:
    sid, other = await new_session(ann), await new_session(ann)
    await invite(ann, sid, bob_user)
    await send_ok(ann, sid, "read", [])
    question = (await listed(ann, sid))[0]["id"]
    foreign = [
        await attach(bob, sid, b"BOBCANARY"),
        await attach(ann, other, b"OTHERCANARY"),
        str(uuid.uuid4()),
    ]
    mine = await attach(ann, sid, b"mine")
    before = len(fake_provider.requests)
    for aid in foreign:
        body = {"content": "x", "attachment_ids": [mine, aid]}
        r = await ann.post(f"{API}/sessions/{sid}/messages/{question}/edit", json=body)
        assert (r.status_code, code(r)) == (404, "attachment_not_found")
        assert "CANARY" not in r.text
    assert len(fake_provider.requests) == before
    assert len(await listed(ann, sid)) == 2
    assert len((await ann.get(f"{API}/sessions/{sid}/attachments")).json()["items"]) == 1


# --- withheld answers ----------------------------------------------------------------


async def test_a_withheld_answer_tells_nothing_of_its_files_and_makes_the_export_red(
    ann: AsyncClient,
    bob: AsyncClient,
    bob_user: User,
    general_id: str,
    fake_provider: FakeProvider,
) -> None:
    # Bob may not read shared documents: the answer built from one is withheld from him.
    await shared_doc(ann, general_id, KERBEROS, tlp="green")
    sid = await new_session(ann)
    aid = await attach(ann, sid, b"x", tlp="green")
    fake_provider.deltas = ["HIDDENCANARY [S1]"]
    first = (await send_ok(ann, sid, "kerberoasting detection", [aid]))["message_id"]
    await invite(ann, sid, bob_user, "read")
    assert (await listed(bob, sid))[1]["redacted"] is True

    seen = (await bob.get(f"{API}/sessions/{sid}/messages/{first}/context")).json()
    assert seen["attachments"] == [] and "note.txt" not in json.dumps(seen)
    assert [seen[k] for k in ("provider", "model", "budget_tokens")] == [None] * 3
    assert seen["personal_instructions"] is None
    own = (await ann.get(f"{API}/sessions/{sid}/messages/{first}/context")).json()
    assert (own["provider"], own["model"]) == ("local", "llama3") and own["budget_tokens"] > 0
    assert own["personal_instructions"] is False
    assert [a["status"] for a in own["attachments"]] == ["sent"]
    # The question shows the file, not what became of it.
    assert [a["status"] for a in (await listed(ann, sid))[0]["attachments"]] == ["sent"]
    assert [a["status"] for a in (await listed(bob, sid))[0]["attachments"]] == [None]

    # Everything Bob sees is GREEN, and so is what he does not: he is told neither.
    meta = f"{API}/sessions/{sid}/export/meta"
    assert (await ann.get(meta)).json() == {"tlp": "green", "withheld": False}
    assert (await bob.get(meta)).json() == {"tlp": "red", "withheld": True}
    out = (await bob.get(f"{API}/sessions/{sid}/export")).text
    assert "- TLP: RED" in out and "HIDDENCANARY" not in out


async def test_one_answer_exported_alone_has_the_tlp_of_its_history(
    ann: AsyncClient, general_id: str, fake_provider: FakeProvider
) -> None:
    await shared_doc(ann, general_id, KERBEROS, tlp="red")
    sid = await new_session(ann)
    fake_provider.deltas = ["DERIVEDCANARY [S1]"]
    await send_ok(ann, sid, "kerberoasting detection", [])
    used = (await ann.get(f"{API}/sessions/{sid}/sources")).json()["items"][0]["document_id"]
    r = await ann.put(f"{API}/sessions/{sid}/sources/{used}", json={"state": "excluded"})
    assert r.status_code < 300, r.text
    second = (await send_ok(ann, sid, "say it shorter", []))["message_id"]
    assert "DERIVEDCANARY" in everything(fake_provider)
    assert (await ann.get(f"{API}/sessions/{sid}/messages/{second}/context")).json()["items"] == []
    out = await ann.get(f"{API}/sessions/{sid}/messages/{second}/export")
    assert "DERIVEDCANARY" in out.text and "- TLP: RED" in out.text


async def test_an_export_counts_files_no_answer_was_made_from(
    ann: AsyncClient, fake_provider: FakeProvider
) -> None:
    sid = await new_session(ann)
    red = await attach(ann, sid, b"x", tlp="red")
    fake_provider.error_after = 0
    r = await send(ann, sid, "read", [red])
    assert parse_sse(r.content)[-1][0] == "error"
    assert "- TLP: RED" in (await ann.get(f"{API}/sessions/{sid}/export")).text


# --- what became of each file, and the cost ------------------------------------------


async def test_the_status_of_files_is_kept_and_reaches_the_others(
    ann: AsyncClient,
    bob: AsyncClient,
    bob_user: User,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sid = await new_session(ann)
    small = await attach(ann, sid, b"short", "small.txt")
    long = await attach(ann, sid, b"word " * 100_000, "long.txt")
    broken = (await upload(ann, sid, b"%PDF-1.4 nothing", "broken.pdf")).json()["id"]
    done = await send_ok(ann, sid, "read", [small, long, broken])
    await invite(ann, sid, bob_user, "read")
    wanted = {small: "sent", long: "cut", broken: "unreadable"}
    assert {a["id"]: a["status"] for a in done["attachments"]} == wanted
    for c in (ann, bob):
        question = (await listed(c, sid))[0]
        assert {a["id"]: a["status"] for a in question["attachments"]} == wanted
    # Each question has its own: another variant may treat the same file differently.
    question = (await listed(ann, sid))[0]
    body = {"content": "x", "attachment_ids": [small]}
    await variant(ann, sid, question["id"], "edit", body)
    r = await ann.get(f"{API}/sessions/{sid}/messages/{question['id']}/variants")
    statuses = [
        [a["status"] for a in m["attachments"]] for m in r.json()["items"] if m["role"] == "user"
    ]
    assert statuses == [["sent", "cut", "unreadable"], ["sent"]]
    assert (await ann.get(f"{API}/sessions/{sid}/attachments")).json()["items"] == []


async def test_a_file_of_a_failed_request_has_a_status_only_if_it_left(
    ann: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    sid = await new_session(ann)
    aid = await attach(ann, sid, b"x")

    async def broken(*_: Any, **__: Any) -> Any:
        raise RuntimeError("before anything is sent")

    monkeypatch.setattr(pipeline, "second_barrier", broken)
    await send(ann, sid, "read", [aid])
    assert (await listed(ann, sid))[0]["attachments"][0]["status"] is None


async def test_the_cost_of_an_answer(
    ann: AsyncClient,
    bob: AsyncClient,
    bob_user: User,
    general_id: str,
    db_session: AsyncSession,
    fake_provider: FakeProvider,
) -> None:
    sid = await new_session(ann)
    assert (await send_ok(ann, sid, "one", []))["usage"]["cost"] is None
    assert (await listed(ann, sid))[1]["cost"] is None  # no price is known
    await db_session.execute(
        text(
            "INSERT INTO model_prices (provider_id, model, input_per_million, output_per_million, "
            "valid_from) VALUES ('local', 'llama3', 2, 10, now() - interval '1 hour')"
        )
    )
    await db_session.commit()
    await shared_doc(ann, general_id, KERBEROS)
    usage = (await send_ok(ann, sid, "kerberoasting detection", []))["usage"]
    expected = Decimal(usage["input_tokens"] * 2 + usage["output_tokens"] * 10) / 1_000_000
    assert Decimal(usage["cost"]) == expected and usage["currency"] == "EUR"
    await invite(ann, sid, bob_user, "read")
    question, answer = (await listed(ann, sid))[2:]
    assert Decimal(answer["cost"]) == expected and answer["currency"] == "EUR"
    assert question["cost"] is None
    # Of an answer withheld from him Bob learns nothing.
    withheld = (await listed(bob, sid))[3]
    assert (withheld["redacted"], withheld["cost"], withheld["currency"]) == (True, None, None)


# --- asked again by somebody else ----------------------------------------------------


async def test_the_question_stays_its_authors_and_the_answer_is_the_runners(
    ann: AsyncClient,
    ann_user: User,
    bob_user: User,
    make_user: MakeUser,
    client_for: ClientFor,
    general_id: str,
    db_session: AsyncSession,
    fake_provider: FakeProvider,
) -> None:
    walt_user = await make_user("walt", permissions=EDITOR)
    walt = await client_for(walt_user)
    await db_session.execute(text("UPDATE users SET display_name = upper(username) || ' NAMED'"))
    await db_session.commit()
    r = await walt.put(f"{API}/auth/me/instructions", json={"instructions": "WALTPREFERENCE"})
    assert r.status_code < 300, r.text
    await make_doc(ann, general_id, KERBEROS + " ANNPERSONAL", visibility="personal")
    sid = await new_session(ann)
    first = (await send_ok(ann, sid, "kerberoasting", []))["message_id"]
    r = await ann.put(
        f"{API}/sessions/{sid}/members/{walt_user.id}",
        json={"level": "write", "acknowledge_personal_sources": True},
    )
    assert r.status_code == 200, r.text
    second = (await variant(walt, sid, first, "regenerate"))["message_id"]
    # Asked by Ann, with Walt's rights: none of her personal documents.
    request = everything(fake_provider)
    assert "ANN NAMED" in request and "WALT NAMED" not in request
    assert "WALTPREFERENCE" in request and "ANNPERSONAL" not in request.split("<asker>")[0]

    question, answer = (await listed(ann, sid))[-2:]
    assert question["asked_by"]["id"] == answer["asked_by"]["id"] == str(ann_user.id)
    assert question["author_id"] == str(ann_user.id)
    assert answer["regenerated_by"] == {
        "id": str(walt_user.id),
        "display_name": "WALT NAMED",
        "deleted": False,
    }
    old = (await ann.get(f"{API}/sessions/{sid}/messages/{first}/variants")).json()["items"][1]
    assert old["id"] == first and old["regenerated_by"] is None

    # The full record of the request, with his preferences, is his and not hers.
    context = f"{API}/sessions/{sid}/messages/{second}/context"
    assert "WALTPREFERENCE" in (await walt.get(context)).json()["system_prompt"]
    hers = (await ann.get(context)).json()
    assert hers["system_prompt"] is None and "WALTPREFERENCE" not in json.dumps(hers)
    # So is its cost.
    rows = await db_session.execute(
        text("SELECT user_id::text FROM usage_events ORDER BY created_at")
    )
    assert list(rows.scalars()) == [str(ann_user.id), str(walt_user.id)]
    (event,) = await audit_events(db_session, "answer.regenerated")
    assert event.actor_id == walt_user.id
    assert event.details["asked_by"] == str(ann_user.id)

    # Compared is the same; edited, the question is a new one, of who wrote it.
    body = {"provider": "local", "model": "llama3"}
    third = (await variant(walt, sid, second, "compare", body))["message_id"]
    turn = (await ann.get(f"{API}/sessions/{sid}/messages/{third}/variants")).json()["items"]
    assert turn[-1]["regenerated_by"]["id"] == str(walt_user.id)
    assert turn[-1]["asked_by"]["id"] == str(ann_user.id)
    await variant(walt, sid, question["id"], "edit", {"content": "his own words"})
    question, answer = (await listed(ann, sid))[-2:]
    assert question["asked_by"]["id"] == answer["asked_by"]["id"] == str(walt_user.id)
    assert answer["regenerated_by"] is None


async def test_an_answer_run_by_a_participant_is_not_taken_for_the_owners(
    ann: AsyncClient,
    ann_user: User,
    make_user: MakeUser,
    client_for: ClientFor,
    general_id: str,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    """The owner reads all of their own answers. One that somebody else had written may hold
    material the owner may not read, also when the question was theirs."""
    gus_user = await make_user("gus", permissions=GUEST)
    gus = await client_for(gus_user)
    await shared_doc(ann, general_id, KERBEROS)
    sid = await new_session(gus)
    fake_provider.deltas = ["NOTHING FOUND"]
    first = (await send_ok(gus, sid, "kerberoasting detection", []))["message_id"]
    await invite(gus, sid, ann_user)
    fake_provider.deltas = ["HIDDENCANARY [S1]"]
    await variant(ann, sid, first, "regenerate")
    question, answer = await listed(gus, sid)
    assert question["content"] == "kerberoasting detection"
    assert (answer["redacted"], answer["content"]) == (True, "")
    assert "HIDDENCANARY" not in (await gus.get(f"{API}/sessions/{sid}/export")).text
    found = (await gus.get(f"{API}/sessions", params={"q": "HIDDENCANARY"})).json()
    assert found["total"] == 0


async def test_the_deletion_of_a_runner_erases_only_their_preferences(
    app: Any,
    ann: AsyncClient,
    ann_user: User,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    walt_user = await make_user("walt", permissions=EDITOR)
    eve_user = await make_user("eve", permissions=EDITOR)
    walt, eve = await client_for(walt_user), await client_for(eve_user)
    for c, mine in ((walt, "WALTPREFERENCE"), (eve, "EVEPREFERENCE")):
        await c.put(f"{API}/auth/me/instructions", json={"instructions": mine})
    sid = await new_session(ann)
    await invite(ann, sid, walt_user)
    await invite(ann, sid, eve_user)
    first = (await send_ok(eve, sid, "question", []))["message_id"]
    await variant(walt, sid, first, "regenerate")
    prompts = text("SELECT system_prompt FROM message_contexts ORDER BY created_at")
    before = "".join((await db_session.execute(prompts)).scalars())
    assert "WALTPREFERENCE" in before and "EVEPREFERENCE" in before
    await db_session.commit()
    r = await boss.post(
        f"{API}/users/{walt_user.id}/delete", json={"current_password": DEFAULT_PASSWORD}
    )
    assert r.status_code == 204, r.text
    # His preferences go; hers, of her own answer, stay.
    after = "".join((await db_session.execute(prompts)).scalars())
    assert "WALTPREFERENCE" not in after and "EVEPREFERENCE" in after
    answer = (await listed(ann, sid))[1]
    assert answer["regenerated_by"]["deleted"] is True
    assert answer["asked_by"]["id"] == str(eve_user.id) and not answer["asked_by"]["deleted"]


# --- the policy changes between the choice and the request ----------------------------


async def test_the_second_barrier_holds_for_a_comparison(
    ann: AsyncClient,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sid = await new_session(ann, "claude")
    aid = await attach(ann, sid, b"FILECANARY", tlp="green")
    first = (await send_ok(ann, sid, "read", [aid]))["message_id"]
    await set_locality(db_session, "local", "local")
    second, before = pipeline.second_barrier, len(fake_provider.requests)

    async def changed(*args: Any) -> Any:
        await db_session.execute(text("UPDATE attachments SET tlp = 'red'"))
        await db_session.commit()
        await set_locality(db_session, "local", "external")
        return await second(*args)

    monkeypatch.setattr(pipeline, "second_barrier", changed)
    r = await ann.post(
        f"{API}/sessions/{sid}/messages/{first}/compare",
        json={"provider": "local", "model": "llama3"},
    )
    name, data = parse_sse(r.content)[-1]
    assert (name, data["code"]) == ("error", "at_field")
    assert len(fake_provider.requests) == before
    (blocked,) = await audit_events(db_session, "at_field.blocked")
    assert blocked.details["attachment_ids"] == [aid]


async def test_the_second_barrier_holds_for_a_summary(
    ann: AsyncClient,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "chat_history_token_budget", 700)

    def reply(request: ChatRequest) -> str:
        if request.system == summary.SYSTEM_PROMPT:
            return "SUMMARY of FILECANARY"
        return "FILECANARY " + "detail " * 150

    fake_provider.script = reply
    sid = await new_session(ann)
    aid = await attach(ann, sid, b"FILECANARY")
    await send_ok(ann, sid, "first", [aid])
    original, changed = pipeline.barrier, False

    async def closing(*args: Any) -> Any:
        nonlocal changed
        # Only the call made for the summary names no attachment of a question.
        if len(args) == 3 and not changed:
            changed = True
            await set_locality(db_session, "local", "external")
        return await original(*args)

    monkeypatch.setattr(pipeline, "barrier", closing)
    seen = len(fake_provider.requests)
    for i in range(4):
        await send(ann, sid, f"question {i}", [])
    assert changed
    for request in fake_provider.requests[seen:]:
        assert request.system != summary.SYSTEM_PROMPT or "FILECANARY" not in "".join(
            m.content for m in request.messages
        )


async def test_an_image_removed_is_not_looked_for(
    ann: AsyncClient, fake_provider: FakeProvider
) -> None:
    sid = await new_session(ann)
    pic = await attach(ann, sid, png(), "pic.png")
    await send_ok(ann, sid, "look", [pic])
    assert (await ann.delete(path_of(sid, pic))).status_code == 204
    await send_ok(ann, sid, "again", [])
    assert all(not m.images for m in fake_provider.requests[-1].messages)
