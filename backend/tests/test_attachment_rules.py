"""The rules of section 7 on attachments, mostly what must not happen: nobody sees one they
may not, a provider the TLP does not allow never receives one (at the question, after a
change of model, through an earlier answer, a summary or a suggestion), and nothing of a
deleted user stays, on the disk or in a backup."""

import json
import uuid
from typing import Any

import anyio.to_thread
import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.backup import database
from magi.balthasar.types import ChatRequest
from magi.casper.models import User
from magi.config import get_settings
from magi.orchestrator import attachments as sending
from magi.orchestrator import pipeline, suggestions, summary
from tests.conftest import DEFAULT_PASSWORD, AuthHeaders, ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.helpers import (
    audit_events,
    set_locality,
    settings_patch,
)
from tests.image_factory import png
from tests.live_helpers import live, of, wait_for
from tests.sse_driver import parse_sse
from tests.test_attachments import (
    attach,
    code,
    digest,
    listed,
    originals,
    send,
    send_ok,
    upload,
)
from tests.test_orchestrator_api import KERBEROS, new_session, shared_doc
from tests.test_participant_asking import invite
from tests.test_suggestions import settled

pytestmark = pytest.mark.integration

API = "/api/v1"
GUEST = ["sessions.use", "sessions.collaborate"]


@pytest.fixture(autouse=True)
async def _providers(
    fake_provider: FakeProvider, fake_embedder: Any, db_session: AsyncSession
) -> FakeProvider:
    # Under the default policy it reads only GREEN and CLEAR.
    await set_locality(db_session, "claude", "external")
    return fake_provider


@pytest.fixture
async def ann_user(make_user: MakeUser) -> User:
    return await make_user("ann", role="editor")


@pytest.fixture
async def ann(ann_user: User, client_for: ClientFor) -> AsyncClient:
    return await client_for(ann_user)


async def use(c: AsyncClient, sid: str, provider: str) -> None:
    r = await c.patch(f"{API}/sessions/{sid}", json={"provider": provider, "model": "llama3"})
    assert r.status_code == 200, r.text


def everything(fake: FakeProvider) -> str:
    """All the text of the last request."""
    request = fake.requests[-1]
    return (request.system or "") + "\n".join(m.content for m in request.messages)


# --- who sees one --------------------------------------------------------------------


async def test_an_unsent_attachment_is_its_authors_alone(
    ann: AsyncClient, make_user: MakeUser, client_for: ClientFor
) -> None:
    bob_user = await make_user("bob", permissions=GUEST)
    bob = await client_for(bob_user)
    sid = await new_session(ann)
    await invite(ann, sid, bob_user)
    aid = await attach(bob, sid, b"BOBCANARY", "bobcanary.txt")
    path = f"{API}/sessions/{sid}/attachments/{aid}"
    assert (await bob.get(f"{path}/content")).status_code == 200
    # Not even the owner of the session.
    assert (await ann.get(f"{API}/sessions/{sid}/attachments")).json()["items"] == []
    for r in (
        await ann.get(f"{path}/content"),
        await ann.delete(path),
        await ann.post(f"{path}/save-as-document", json={"collection_id": str(uuid.uuid4())}),
        await send(ann, sid, "take it", [aid]),
    ):
        assert (r.status_code, code(r)) == (404, "attachment_not_found")
        assert "canary" not in r.text.lower()
    await send_ok(bob, sid, "read", [aid])
    r = await ann.get(f"{path}/content")
    assert (r.status_code, r.content) == (200, b"BOBCANARY")


async def test_private_session_other_session_and_lost_access(
    ann: AsyncClient, make_user: MakeUser, client_for: ClientFor, fake_provider: FakeProvider
) -> None:
    bob_user = await make_user("bob", permissions=GUEST)
    bob, boss = await client_for(bob_user), await client_for(await make_user("boss", role="admin"))
    sid, other = await new_session(ann), await new_session(ann)
    aid = await attach(ann, sid, b"ANNCANARY")
    unsent = await attach(ann, sid, b"later")
    await send_ok(ann, sid, "read", [aid])
    path = f"{API}/sessions/{sid}/attachments/{aid}/content"
    # A private session exists for nobody else, administrators included.
    for c in (bob, boss):
        assert (await c.get(path)).status_code == 404
        assert (await upload(c, sid, b"x")).status_code == 404
        assert (await c.get(f"{API}/sessions/{sid}/attachments")).status_code == 404
    # An attachment is found only in its own session, also by its author.
    r = await ann.get(f"{API}/sessions/{other}/attachments/{aid}/content")
    assert (r.status_code, code(r)) == (404, "attachment_not_found")
    before = len(fake_provider.requests)
    for foreign in (aid, unsent, str(uuid.uuid4())):
        r = await send(ann, other, "read", [foreign])
        assert (r.status_code, code(r)) == (404, "attachment_not_found")
    assert await listed(ann, other) == [] and len(fake_provider.requests) == before

    await invite(ann, sid, bob_user)
    assert (await bob.get(path)).status_code == 200
    mine = await attach(bob, sid, b"BOB")
    assert (await ann.delete(f"{API}/sessions/{sid}/members/{bob_user.id}")).status_code == 204
    # Their own unsent attachment too: it was deleted with their access.
    for lost in (aid, mine):
        r = await bob.get(f"{API}/sessions/{sid}/attachments/{lost}/content")
        assert r.status_code == 404


async def test_uploading_needs_what_asking_needs(
    ann: AsyncClient, make_user: MakeUser, client_for: ClientFor
) -> None:
    reader_user = await make_user("rita", permissions=GUEST)
    writer_user = await make_user("walt", permissions=GUEST)
    reader, writer = await client_for(reader_user), await client_for(writer_user)
    sid = await new_session(ann)
    await invite(ann, sid, reader_user, "read")
    await invite(ann, sid, writer_user, "write")
    before = originals()
    r = await upload(reader, sid, b"x1")
    assert (r.status_code, code(r)) == (403, "session_read_only")
    draft = f"{API}/sessions/{sid}/draft"
    assert (await ann.put(draft, json={"text": "typing"})).status_code == 204
    r = await upload(writer, sid, b"x2")
    assert (r.status_code, code(r)) == (409, "floor_taken")
    assert (await upload(ann, sid, b"x3")).status_code == 201
    assert (await ann.delete(draft)).status_code == 204
    assert (await upload(writer, sid, b"x4")).status_code == 201
    assert (await ann.patch(f"{API}/sessions/{sid}", json={"archived": True})).status_code == 200
    r = await upload(ann, sid, b"x5")
    assert (r.status_code, code(r)) == (409, "session_archived")
    assert originals() - before == {digest(b"x3"), digest(b"x4")}


async def test_access_lost_while_the_file_arrives(
    ann: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
) -> None:
    bob_user = await make_user("bob", permissions=GUEST)
    bob = await client_for(bob_user)
    sid = await new_session(ann)
    await invite(ann, sid, bob_user)
    before = originals()

    async def body() -> Any:
        yield b'--b\r\nContent-Disposition: form-data; name="file"; filename="a"\r\n\r\nLATE'
        r = await ann.delete(f"{API}/sessions/{sid}/members/{bob_user.id}")
        assert r.status_code == 204
        yield b"\r\n--b--\r\n"

    r = await bob.post(
        f"{API}/sessions/{sid}/attachments",
        content=body(),
        headers={"content-type": "multipart/form-data; boundary=b"},
    )
    assert r.status_code == 404
    assert originals() == before
    assert (await db_session.execute(text("SELECT count(*) FROM attachments"))).scalar() == 0


async def test_live_events_carry_what_was_sent_and_nothing_before(
    app: Any,
    ann: AsyncClient,
    make_user: MakeUser,
    auth_headers: AuthHeaders,
) -> None:
    bob_user = await make_user("bob", permissions=GUEST)
    sid = await new_session(ann)
    await invite(ann, sid, bob_user, "read")
    async with live(app) as room:
        bob = await room.open(sid, await auth_headers(bob_user))
        aid = await attach(ann, sid, b"x", "SENTNAME.txt")
        await attach(ann, sid, b"y", "UNSENTNAME.txt")
        await send_ok(ann, sid, "read", [aid])
        await wait_for(bob, "answer.done")
        (message,) = of(bob, "message")
        assert [(a["id"], a["filename"]) for a in message["message"]["attachments"]] == [
            (aid, "SENTNAME.txt")
        ]
        assert b"UNSENTNAME" not in bob.body and b"stored_path" not in bob.body
        assert digest(b"x").encode() not in bob.body


async def test_exports_name_attachments_and_nothing_more(
    ann: AsyncClient, make_user: MakeUser, client_for: ClientFor
) -> None:
    bob_user = await make_user("bob", permissions=GUEST)
    bob = await client_for(bob_user)
    sid = await new_session(ann)
    sent = await attach(ann, sid, b"BODYCANARY", "# <b>report.txt", tlp="red")
    await attach(ann, sid, b"y", "UNSENTNAME.txt")
    await send_ok(ann, sid, "read", [sent])
    await invite(ann, sid, bob_user, "read")
    for c in (ann, bob):
        out = (await c.get(f"{API}/sessions/{sid}/export")).text
        assert "report.txt" in out and "\n# <b>" not in out and "<b>" not in out
        assert "BODYCANARY" not in out and "UNSENTNAME" not in out
        assert "- TLP: RED" in out
        meta = (await c.get(f"{API}/sessions/{sid}/export/meta")).json()
        assert meta == {"tlp": "red", "withheld": False}


# --- TLP -----------------------------------------------------------------------------


async def test_a_question_the_provider_may_not_receive_is_refused(
    ann: AsyncClient, fake_provider: FakeProvider
) -> None:
    sid = await new_session(ann, "claude")
    # Uploading is allowed: the model may still be changed.
    amber = await attach(ann, sid, b"AMBERCANARY")
    green = await attach(ann, sid, b"GREENCANARY", tlp="green")
    r = await send(ann, sid, "read", [green, amber])
    assert (r.status_code, code(r)) == (409, "attachment_tlp_blocked")
    assert r.json()["detail"]["attachment_ids"] == [amber]
    assert await listed(ann, sid) == [] and fake_provider.requests == []
    # Refused, it is not sent: it can still be deleted.
    await send_ok(ann, sid, "read", [green])
    assert "GREENCANARY" in everything(fake_provider)
    assert (await ann.delete(f"{API}/sessions/{sid}/attachments/{amber}")).status_code == 204


async def test_a_change_of_model_leaves_blocked_turns_out(
    ann: AsyncClient, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    sid = await new_session(ann)
    aid = await attach(ann, sid, b"FILECANARY", "plan.txt")
    fake_provider.deltas = ["it says FILECANARY"]
    await send_ok(ann, sid, "first question", [aid])
    # Built on the first answer, without the file itself.
    fake_provider.deltas = ["again FILECANARY"]
    await send_ok(ann, sid, "second question", [])
    await use(ann, sid, "claude")
    r = await send(ann, sid, "third question", [])
    events = parse_sse(r.content)
    assert events[-1][0] == "done"
    sent = everything(fake_provider)
    assert "FILECANARY" not in sent and "first question" not in sent and "second" not in sent
    (phase,) = [d for e, d in events if e == "phase" and d["phase"] == "at_field"]
    entry = {"id": aid, "name": "plan.txt", "reason": "attachment_tlp", "tlp": "amber"}
    assert phase["excluded"] == [entry]
    answer = (await listed(ann, sid))[-1]
    saved = (await ann.get(f"{API}/sessions/{sid}/messages/{answer['id']}/context")).json()
    assert [e["reason"] for e in saved["at_field_excluded"]] == ["attachment_tlp"]
    assert saved["composition"]["dropped"]["history_attachment_tlp"] == 2
    # Back to a provider that may read it.
    await use(ann, sid, "local")
    await send_ok(ann, sid, "fourth question", [])
    assert "FILECANARY" in everything(fake_provider)


async def test_a_variant_is_checked_against_its_own_provider(
    ann: AsyncClient, fake_provider: FakeProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    sid = await new_session(ann)
    aid = await attach(ann, sid, b"FILECANARY")
    done = await send_ok(ann, sid, "read", [aid])
    before = len(fake_provider.requests)
    path = f"{API}/sessions/{sid}/messages/{done['message_id']}"
    r = await ann.post(f"{path}/compare", json={"provider": "claude", "model": "llama3"})
    assert (r.status_code, code(r)) == (409, "attachment_tlp_blocked")
    await use(ann, sid, "claude")
    r = await ann.post(f"{path}/regenerate")
    assert (r.status_code, code(r)) == (409, "attachment_tlp_blocked")
    question = (await listed(ann, sid))[0]["id"]
    r = await ann.post(f"{API}/sessions/{sid}/messages/{question}/edit", json={"content": "x"})
    assert (r.status_code, code(r)) == (409, "attachment_tlp_blocked")
    assert len(fake_provider.requests) == before
    # Nothing changed: the first answer is still the active one.
    assert [m["active"] for m in await listed(ann, sid)] == [True, True]


@pytest.mark.parametrize("through_history", [False, True])
async def test_the_check_is_repeated_right_before_the_request(
    ann: AsyncClient,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    through_history: bool,
) -> None:
    """The policy or the locality changes after the checks and before the request."""
    sid = await new_session(ann)
    aid = await attach(ann, sid, b"FILECANARY")
    if through_history:
        await send_ok(ann, sid, "first", [aid])
    before = len(fake_provider.requests)
    second = pipeline.second_barrier

    async def changed(*args: Any) -> Any:
        await set_locality(db_session, "local", "external")
        return await second(*args)

    monkeypatch.setattr(pipeline, "second_barrier", changed)
    r = await send(ann, sid, "read", [] if through_history else [aid])
    name, data = parse_sse(r.content)[-1]
    assert (name, data["code"]) == ("error", "at_field")
    assert len(fake_provider.requests) == before
    (blocked,) = [e for e in await audit_events(db_session) if e.action == "at_field.blocked"]
    assert blocked.details["attachment_ids"] == [aid]


async def test_a_summary_never_carries_a_blocked_attachment(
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
    for i in range(4):
        await send_ok(ann, sid, f"question {i}", [])
    assert "SUMMARY of FILECANARY" in everything(fake_provider)
    await use(ann, sid, "claude")
    seen = len(fake_provider.requests)
    await send_ok(ann, sid, "last", [])
    for request in fake_provider.requests[seen:]:
        assert "FILECANARY" not in "".join(m.content for m in request.messages)


@pytest.mark.parametrize("locality", ["local", "trusted"])
async def test_suggestions_are_checked_too(
    ann: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    general_id: str,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    locality: str,
) -> None:
    """The answer goes to the model once more, to ask for suggestions: not when the
    provider may no longer receive the attachment behind it."""
    boss = await client_for(await make_user("boss", role="admin"))
    r = await boss.patch(f"{API}/settings", json=settings_patch({"suggestions_enabled": True}))
    assert r.status_code == 200, r.text
    await shared_doc(ann, general_id, KERBEROS, tlp="green")
    sid = await new_session(ann)
    aid = await attach(ann, sid, b"x", tlp="red")
    original, calls = pipeline.barrier, 0

    async def closing(*args: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 2:
            await set_locality(db_session, "local", locality)
        return await original(*args)

    monkeypatch.setattr(pipeline, "barrier", closing)
    await send_ok(ann, sid, "kerberoasting detection", [aid])
    await settled()
    assert calls == 2
    asked = [r for r in fake_provider.requests if r.system == suggestions.SYSTEM_PROMPT]
    assert len(asked) == (1 if locality == "local" else 0)


async def test_an_attachment_is_allowed_only_in_its_session(
    ann: AsyncClient, db_session: AsyncSession
) -> None:
    sid, other = await new_session(ann), await new_session(ann)
    aid = uuid.UUID(await attach(ann, sid, b"x"))
    assert await sending.allowed(db_session, uuid.UUID(sid), [aid], "local") == {aid}
    assert await sending.allowed(db_session, uuid.UUID(other), [aid], "local") == set()
    assert await sending.allowed(db_session, uuid.UUID(sid), [aid], "nobody") == set()


async def test_the_transcript_inherits_the_tlp(
    ann: AsyncClient, fake_provider: FakeProvider, general_id: str
) -> None:
    sid = await new_session(ann)
    await send_ok(ann, sid, "read", [await attach(ann, sid, b"x", tlp="red")])
    r = await ann.post(
        f"{API}/sessions/{sid}/save-as-document", json={"title": "T", "collection_id": general_id}
    )
    assert (r.status_code, r.json()["tlp"]) == (201, "red")


# --- what is written down ------------------------------------------------------------


async def test_the_audit_log_names_no_file(
    ann: AsyncClient, ann_user: User, general_id: str, db_session: AsyncSession
) -> None:
    sid = await new_session(ann)
    aid = await attach(ann, sid, b"BODYCANARY", "NAMECANARY.txt")
    path = f"{API}/sessions/{sid}/attachments/{aid}"
    r = await ann.post(f"{path}/save-as-document", json={"collection_id": general_id})
    assert r.status_code == 201, r.text
    assert (await ann.delete(path)).status_code == 204
    events = [e for e in await audit_events(db_session) if e.action.startswith("attachment.")]
    assert sorted(e.action for e in events) == [
        "attachment.deleted",
        "attachment.saved_as_document",
        "attachment.uploaded",
    ]
    for event in events:
        assert event.actor_id == ann_user.id and event.details["personal"]
        assert event.details["attachment_id"] == aid
        assert "CANARY" not in json.dumps(event.details)
        assert digest(b"BODYCANARY") not in json.dumps(event.details)


# --- deletion ------------------------------------------------------------------------


async def test_files_go_with_the_session(ann: AsyncClient) -> None:
    sid, other = await new_session(ann), await new_session(ann)
    await send_ok(ann, sid, "read", [await attach(ann, sid, b"SENT")])
    await attach(ann, sid, b"UNSENT")
    await attach(ann, sid, b"BOTH")
    await attach(ann, other, b"BOTH")
    assert (await ann.delete(f"{API}/sessions/{sid}")).status_code == 204
    left = originals()
    assert not {digest(b"SENT"), digest(b"UNSENT")} & left
    assert digest(b"BOTH") in left


async def test_a_deleted_user_leaves_no_file_on_disk_or_in_backups(
    ann: AsyncClient,
    ann_user: User,
    make_user: MakeUser,
    client_for: ClientFor,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "deleted_user_days", 0)
    boss = await client_for(await make_user("boss", role="admin"))
    bob_user = await make_user("bob", permissions=GUEST)
    bob = await client_for(bob_user)
    private, shared = await new_session(ann), await new_session(ann)
    await send_ok(ann, private, "read", [await attach(ann, private, b"PRIVATE")])
    await attach(ann, private, b"PRIVATEUNSENT")
    kept = await attach(ann, shared, png())
    await send_ok(ann, shared, "look", [kept])
    await attach(ann, shared, b"SHAREDUNSENT")
    await invite(ann, shared, bob_user)
    theirs = await new_session(bob)
    await invite(bob, theirs, ann_user)
    await attach(ann, theirs, b"THEIRSUNSENT")

    everywhere = {b"PRIVATE", b"PRIVATEUNSENT", b"SHAREDUNSENT", b"THEIRSUNSENT"}
    # Files not sent yet are in no backup.
    paths = await anyio.to_thread.run_sync(database.original_paths)
    assert {p.rsplit("/", 1)[1] for p in paths} == {digest(b"PRIVATE"), digest(png())}
    r = await boss.post(
        f"{API}/users/{ann_user.id}/delete", json={"current_password": DEFAULT_PASSWORD}
    )
    assert r.status_code == 204, r.text
    assert not {digest(d) for d in everywhere} & originals()
    # What was sent in a session that passed to somebody stays with the question.
    paths = await anyio.to_thread.run_sync(database.original_paths)
    assert {p.rsplit("/", 1)[1] for p in paths} == {digest(png())}
    r = await bob.get(f"{API}/sessions/{shared}/attachments/{kept}/content")
    assert (r.status_code, r.content) == (200, png())
