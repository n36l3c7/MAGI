"""What happens around the deletion of a user: requests that cross it, files that cannot be
removed, sessions left without an owner, the name in what the model was told. Nothing is kept
here, unless a test says so (see ``test_user_retention``).

Negative cases: nothing of a deleted user survives a request that was under way; no answer
becomes readable because a session changes owner, and those built on what was the deleted
owner's alone are withheld from everybody; who may delete an ownerless session may
not read it; a statement that fails never shows a question or a draft."""

import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import timedelta
from pathlib import Path
from threading import Event
from typing import Any

import anyio
import anyio.to_thread
import pytest
from httpx import AsyncClient, Response
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from magi import db as magi_db
from magi.backup import database as backup_database
from magi.backup import service as backup_service
from magi.casper import auth_service, permissions, session_access, user_deletion
from magi.casper import live as live_module
from magi.casper.clock import FakeClock
from magi.casper.routes import (
    chat_sessions,
    documents,
    messages,
    session_templates,
)
from magi.config import get_settings
from magi.melchior import service, storage
from magi.orchestrator import store
from tests.conftest import AuthHeaders, ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.helpers import audit_events
from tests.live_helpers import API, live, of, wait_for
from tests.test_live_channel import answer_id, ask, invite, named, new_session
from tests.test_orchestrator_api import KERBEROS, collection
from tests.test_search import make_doc
from tests.test_user_deletion import PASSWORD, SECRET, code, delete, one, upload

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("fake_provider", "fake_embedder")]


@pytest.fixture(autouse=True)
def nothing_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "deleted_user_days", 0)


Act = Callable[[AsyncClient, dict[str, str]], Awaitable[Response]]


async def run_sql(db: AsyncSession, statement: str, **params: Any) -> None:
    await db.execute(text(statement), params)
    await db.commit()


async def owner_of(db: AsyncSession, sid: str) -> uuid.UUID:
    return uuid.UUID(str(await one(db, "SELECT owner_id FROM sessions WHERE id = :s", s=sid)))


# --- requests that cross a deletion --------------------------------------------------


def _import(c: AsyncClient, at: dict[str, str]) -> Awaitable[Response]:
    return c.post(
        f"{API}/documents/import",
        data={"collection_id": at["general"], "visibility": "personal"},
        files={"file": ("late.txt", b"LATECANARY file", "text/plain")},
    )


def _document(c: AsyncClient, at: dict[str, str]) -> Awaitable[Response]:
    body = {"title": "LATECANARY", "collection_id": at["general"], "content": "x"}
    return c.post(f"{API}/documents", json=body)


def _edit(c: AsyncClient, at: dict[str, str]) -> Awaitable[Response]:
    return c.put(f"{API}/documents/{at['doc']}/content", json={"content": "LATECANARY"})


def _session(c: AsyncClient, at: dict[str, str]) -> Awaitable[Response]:
    body = {"title": "LATECANARY", "provider": "local", "model": "m"}
    return c.post(f"{API}/sessions", json=body)


def _question(c: AsyncClient, at: dict[str, str]) -> Awaitable[Response]:
    return c.post(f"{API}/sessions/{at['theirs']}/messages", json={"content": "LATECANARY"})


def _draft(c: AsyncClient, at: dict[str, str]) -> Awaitable[Response]:
    return c.put(f"{API}/sessions/{at['theirs']}/draft", json={"text": "LATECANARY"})


def _research(c: AsyncClient, at: dict[str, str]) -> Awaitable[Response]:
    body = {"title": "LATECANARY", "collection_id": at["general"]}
    return c.post(f"{API}/sessions/{at['theirs']}/save-as-document", json=body)


def _comment(c: AsyncClient, at: dict[str, str]) -> Awaitable[Response]:
    return c.post(f"{API}/documents/{at['doc']}/comments", json={"body": "LATECANARY"})


def _template(c: AsyncClient, at: dict[str, str]) -> Awaitable[Response]:
    body = {"name": "LATECANARY", "visibility": "personal"}
    return c.post(f"{API}/session-templates", json=body)


def _share_request(c: AsyncClient, at: dict[str, str]) -> Awaitable[Response]:
    return c.post(f"{API}/documents/{at['doc']}/share-requests", json={"note": "LATECANARY"})


def _key(c: AsyncClient, at: dict[str, str]) -> Awaitable[Response]:
    body = {"name": "LATECANARY", "expires_in_days": 5, **PASSWORD}
    return c.post(f"{API}/api-keys", json=body)


CROSSING: list[tuple[str, Act, Any, str]] = [
    ("import", _import, documents, "hold_account"),
    ("document", _document, documents, "hold_account"),
    ("edit", _edit, documents, "hold_account"),
    ("session", _session, chat_sessions, "hold_account"),
    ("question", _question, messages, "hold_account"),
    ("draft", _draft, session_access, "hold_account"),
    ("research", _research, session_access, "hold_account"),
    ("comment", _comment, documents, "hold_account"),
    ("template", _template, session_templates, "hold_account"),
    ("share request", _share_request, documents, "hold_account"),
    ("key", _key, auth_service, "confirm_identity"),
]


@pytest.mark.parametrize(
    ("act", "module", "guard"), [c[1:] for c in CROSSING], ids=[c[0] for c in CROSSING]
)
async def test_a_request_that_crosses_the_deletion_leaves_nothing(
    act: Act,
    module: Any,
    guard: str,
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    general_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The account is deleted after the request was let in, right before it writes."""
    boss = await client_for(await make_user("boss", role="admin"))
    r = await boss.put(f"{API}/settings", json={"sharing_review_required": True})
    assert r.status_code == 200, r.text
    ann_user = await make_user("ann", role="editor")
    ann, bob = await client_for(ann_user), await client_for(await make_user("bob"))
    theirs = await new_session(bob)
    await ask(bob, theirs, "a question")
    await invite(bob, theirs, ann_user, "write")
    at = {"general": general_id, "theirs": theirs, "doc": await make_doc(ann, general_id, "mine")}
    original = getattr(module, guard)
    crossed: list[int] = []

    async def late(*args: Any, **kwargs: Any) -> Any:
        if not crossed:
            crossed.append(0)
            crossed[0] = (await delete(boss, ann_user)).status_code
        return await original(*args, **kwargs)

    monkeypatch.setattr(module, guard, late)
    r = await act(ann, at)
    assert crossed == [204]
    assert r.status_code == 401, r.text
    for table, column in (
        ("documents", "author_id"),
        ("sessions", "owner_id"),
        ("messages", "author_id"),
        ("document_comments", "author_id"),
        ("session_templates", "owner_id"),
        ("share_requests", "requested_by"),
        ("api_keys", "user_id"),
        ("live_drafts", "author_id"),
        ("login_sessions", "user_id"),
    ):
        sql = f"SELECT count(*) FROM {table} WHERE {column} = :u"  # noqa: S608
        assert await one(db_session, sql, u=ann_user.id) == 0, table
    assert await one(db_session, "SELECT count(*) FROM documents WHERE original_path > ''") == 0


async def test_a_deletion_waits_for_what_is_being_written(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, general_id: str
) -> None:
    """The other order: the request holds the account, and its document goes too."""
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user = await make_user("ann")
    async with magi_db.get_sessionmaker()() as writing:
        await writing.execute(
            text("SELECT 1 FROM users WHERE id = :u FOR SHARE"), {"u": ann_user.id}
        )
        await writing.execute(
            text(
                "INSERT INTO documents (collection_id, author_id, title, kind) "
                "VALUES (:c, :u, 'x', 'native')"
            ),
            {"c": general_id, "u": ann_user.id},
        )
        async with anyio.create_task_group() as tg:
            answers: list[Response] = []

            async def go() -> None:
                answers.append(await delete(boss, ann_user))

            tg.start_soon(go)
            await anyio.sleep(0.4)
            assert not answers
            await writing.commit()
    assert answers[0].status_code == 204, answers[0].text
    mine = "SELECT count(*) FROM documents WHERE author_id = :u"
    assert await one(db_session, mine, u=ann_user.id) == 0


async def test_an_account_reactivated_meanwhile_is_not_purged(
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    general_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user = await make_user("ann", role="editor")
    did = await make_doc(await client_for(ann_user), general_id, "hers")
    stop = live_module.stop_answers_of

    async def reactivated(user_id: uuid.UUID, now: Any) -> None:
        await stop(user_id, now)
        r = await boss.patch(f"{API}/users/{user_id}", json={"is_active": True})
        assert r.status_code == 200, r.text

    monkeypatch.setattr(live_module, "stop_answers_of", reactivated)
    r = await delete(boss, ann_user)
    assert (r.status_code, code(r)) == (409, "account_reactivated")
    assert await one(db_session, "SELECT count(*) FROM documents WHERE id = :d", d=did) == 1
    gone = "SELECT deleted_at FROM users WHERE id = :u"
    assert await one(db_session, gone, u=ann_user.id) is None


async def test_the_sweep_clears_what_came_late_and_only_that(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, general_id: str
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user, bob_user = await make_user("ann", role="editor"), await make_user("bob")
    ann, bob = await client_for(ann_user), await client_for(bob_user)
    kept = await make_doc(ann, general_id, KERBEROS, visibility="shared")
    bobs = await make_doc(bob, general_id, "bob's own")
    theirs = await new_session(bob)
    assert (await delete(boss, ann_user)).status_code == 204
    assert await user_deletion.sweep() == 0

    path, _ = storage.store(b"late file")
    await run_sql(
        db_session,
        "INSERT INTO documents (collection_id, author_id, title, kind, original_path) "
        "VALUES (:c, :u, :t, 'imported', :p)",
        c=general_id,
        u=ann_user.id,
        t=SECRET,
        p=path,
    )
    await run_sql(
        db_session,
        "INSERT INTO session_members (session_id, user_id, level) VALUES (:s, :u, 'read')",
        s=theirs,
        u=ann_user.id,
    )
    await run_sql(db_session, "UPDATE sessions SET visibility = 'shared' WHERE id = :s", s=theirs)
    assert await user_deletion.sweep() == 1
    left = "SELECT count(*) FROM documents WHERE author_id = :u"
    assert await one(db_session, left, u=ann_user.id) == 1  # the shared one
    found = storage.resolve(path)
    assert found is None or not Path(found).exists()  # noqa: ASYNC240
    assert (await bob.get(f"{API}/sessions/{theirs}")).json()["visibility"] == "private"
    assert (await bob.get(f"{API}/sessions/{theirs}/members")).json() == []
    for doc in (kept, bobs):
        assert (await bob.get(f"{API}/documents/{doc}")).status_code == 200
    assert await user_deletion.sweep() == 0


async def test_a_pending_share_request_goes_with_its_document(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, general_id: str
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    await boss.put(f"{API}/settings", json={"sharing_review_required": True})
    ann_user = await make_user("ann", role="editor")
    ann = await client_for(ann_user)
    did = await make_doc(ann, general_id, SECRET, title=SECRET)
    r = await ann.post(f"{API}/documents/{did}/share-requests", json={"note": "please"})
    assert r.status_code == 201, r.text
    assert r.json()["requested_by_deleted"] is False
    request = r.json()["id"]
    assert (await boss.get(f"{API}/share-requests/{request}")).status_code == 200
    assert (await delete(boss, ann_user)).status_code == 204
    assert (await boss.get(f"{API}/share-requests")).json()["total"] == 0
    for path in (f"share-requests/{request}", f"documents/{did}"):
        assert (await boss.get(f"{API}/{path}")).status_code == 404
    r = await boss.post(f"{API}/share-requests/{request}/approve", json={})
    assert r.status_code == 404
    # Its reviewers are not left with a notification about it.
    left = "SELECT count(*) FROM notifications WHERE document_id IS NOT NULL"
    assert await one(db_session, left) == 0


# --- files ---------------------------------------------------------------------------


async def test_a_file_that_cannot_be_removed_is_removed_later(
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    general_id: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user = await make_user("ann", role="editor")
    ann = await client_for(ann_user)
    for data in (b"stuck file", b"free file"):
        await upload(ann, general_id, data, "personal")
    paths = [
        str(p)
        for p in (
            await db_session.execute(
                text("SELECT original_path FROM documents ORDER BY original_size DESC")
            )
        ).scalars()
    ]
    await db_session.commit()
    stuck, free = (storage.resolve(p) for p in paths)
    assert stuck is not None and free is not None
    remove = storage.remove

    def refuses(path: str) -> None:
        if path == paths[0]:
            raise PermissionError(13, "in use", str(stuck))
        remove(path)

    monkeypatch.setattr(storage, "remove", refuses)
    monkeypatch.setattr(storage.log, "disabled", False)  # migrations switch loggers off
    assert (await delete(boss, ann_user)).status_code == 204
    assert stuck.exists() and not free.exists()
    assert "PermissionError" in caplog.text and paths[0] not in caplog.text
    waiting = "SELECT count(*) FROM file_removals"
    assert await one(db_session, waiting) == 1
    monkeypatch.setattr(storage, "remove", remove)
    await user_deletion.sweep()
    assert not stuck.exists() and await one(db_session, waiting) == 0


async def test_no_file_goes_while_a_backup_runs(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, general_id: str
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user = await make_user("ann", role="editor")
    await upload(await client_for(ann_user), general_id, b"in the backup", "personal")
    path = await one(db_session, "SELECT original_path FROM documents")
    file = storage.resolve(str(path))
    assert file is not None
    held, release = Event(), Event()

    def backup() -> None:
        with backup_database.originals_kept():
            held.set()
            assert release.wait(20)

    async with anyio.create_task_group() as tg:
        tg.start_soon(anyio.to_thread.run_sync, backup)
        assert await anyio.to_thread.run_sync(held.wait, 10)
        try:
            # The deletion itself does not wait for the backup.
            assert (await delete(boss, ann_user)).status_code == 204
            assert await one(db_session, "SELECT count(*) FROM documents") == 0
            assert file.exists() and await storage.run_removals() == 0
        finally:
            release.set()
    assert await storage.run_removals() == 1
    assert not file.exists()


async def test_a_backup_leaves_out_files_waiting_to_be_removed(
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    general_id: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user = await make_user("ann", role="editor")
    ann = await client_for(ann_user)
    for data in (b"hers alone", b"also bob's"):
        await upload(ann, general_id, data, "personal")
    bob = await client_for(await make_user("bob"))
    await upload(bob, general_id, b"also bob's", "personal")
    storage.store(b"of no document")

    def refuses(path: str) -> None:
        raise PermissionError(13, "in use")

    monkeypatch.setattr(storage, "remove", refuses)
    assert (await delete(boss, ann_user)).status_code == 204
    assert await one(db_session, "SELECT count(*) FROM file_removals") == 1
    # Waiting, and in use all the same: the file of bob's document has to be there.
    shared = storage.relative_path(storage.sha256_hex(b"also bob's"))
    await run_sql(db_session, "INSERT INTO file_removals (path) VALUES (:p)", p=shared)
    monkeypatch.setattr(backup_database, "find_program", lambda name, given: name)
    monkeypatch.setattr(backup_database, "dump", lambda program, target: target.write_bytes(b"d"))
    out = tmp_path / "b.tar"
    manifest = await anyio.to_thread.run_sync(lambda: backup_service.create(out, passphrase=None))
    assert set(manifest.files) == {f"data/{shared}"}
    assert b"hers alone" not in out.read_bytes()


@pytest.mark.parametrize("used", [False, True], ids=["alone", "used by another"])
async def test_a_failed_import_leaves_no_file(
    used: bool,
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    general_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ann = await client_for(await make_user("ann", role="editor"))
    if used:
        await upload(ann, general_id, b"the bytes", "personal")
    file = storage.resolve(storage.relative_path(storage.sha256_hex(b"the bytes")))
    assert file is not None

    async def fails(*_: Any, **__: Any) -> None:
        assert file.exists()
        raise RuntimeError("no")

    monkeypatch.setattr(service, "save_content", fails)
    with pytest.raises(RuntimeError):
        await upload(ann, general_id, b"the bytes", "personal")
    assert await one(db_session, "SELECT count(*) FROM documents") == int(used)
    assert await one(db_session, "SELECT count(*) FROM file_removals") == 1
    await user_deletion.sweep()
    assert file.exists() is used
    assert await one(db_session, "SELECT count(*) FROM file_removals") == 0


# --- sessions left without their owner -----------------------------------------------


async def test_a_shared_session_passes_to_its_oldest_writer(
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    clock: FakeClock,
    general_id: str,
    fake_provider: FakeProvider,
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user = await make_user("ann", role="editor")
    ann = await client_for(ann_user)
    sid = await new_session(ann)
    # First in, but read only, deactivated, or in a role that may not ask with others.
    readers = await named(make_user, db_session, "early")
    off = await named(make_user, db_session, "off")
    alone = await named(make_user, db_session, "alone", permissions=["sessions.use"])
    dan_user, cid_user = await make_user("dan", role="editor"), await make_user("cid")
    for user, level in (
        (readers, "read"),
        (off, "write"),
        (alone, "write"),
        (dan_user, "write"),
        (cid_user, "write"),
    ):
        await invite(ann, sid, user, level)
        clock.advance(timedelta(minutes=1))
    r = await boss.patch(f"{API}/users/{off.id}", json={"is_active": False})
    assert r.status_code == 200, r.text
    dan, cid = await client_for(dan_user), await client_for(cid_user)
    assert (await dan.get(f"{API}/sessions/{sid}")).json()["owner_transferred_at"] is None

    assert (await delete(boss, ann_user)).status_code == 204
    shown = (await dan.get(f"{API}/sessions/{sid}")).json()
    assert shown["owned"] and shown["owner_id"] == str(dan_user.id)
    assert shown["owner_transferred_at"] and not shown["owner_deleted"]
    assert shown["archived_at"] is None and shown["visibility"] == "shared"
    members = (await dan.get(f"{API}/sessions/{sid}/members")).json()
    assert {m["user_id"] for m in members} == {str(u.id) for u in (readers, off, alone, cid_user)}
    assert not any(m["deleted"] for m in members)
    seen = (await cid.get(f"{API}/sessions/{sid}")).json()
    assert not seen["owned"] and seen["my_level"] == "write"
    # The new owner is told, and nobody else.
    notes = (await dan.get(f"{API}/notifications")).json()["items"]
    (note,) = [n for n in notes if n["kind"] == "session.owner_changed"]
    assert note["params"]["session_title"] == "Room" and note["link"]
    assert "session.owner_changed" not in (await cid.get(f"{API}/notifications")).text
    (event,) = await audit_events(db_session, "session.owner_changed")
    assert event.actor_username == "boss" and event.target_id == sid
    assert event.details == {
        "from": str(ann_user.id),
        "to": str(dan_user.id),
        "archived": False,
        "personal": False,
    }
    # Theirs to manage, and the next question works.
    await ask(dan, sid, "and now")
    assert (await cid.delete(f"{API}/sessions/{sid}")).status_code == 403
    assert (await dan.delete(f"{API}/sessions/{sid}")).status_code == 204


async def test_a_session_passes_while_its_next_owner_is_being_answered(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    """The deletion neither waits for a colleague's answer nor breaks it."""
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user, bob_user = await make_user("ann"), await make_user("bob")
    ann, bob = await client_for(ann_user), await client_for(bob_user)
    sid = await new_session(ann)
    await invite(ann, sid, bob_user, "write")
    fake_provider.deltas, fake_provider.hang_after = ["one ", "two"], 1
    async with live(app) as room:
        post = room.post(sid, await auth_headers(bob_user), "a question")
        with anyio.fail_after(5):
            await post.first_delta.wait()
        assert (await delete(boss, ann_user)).status_code == 204
        fake_provider.release.set()
        with anyio.fail_after(5):
            await post.finished.wait()
    assert await owner_of(db_session, sid) == bob_user.id
    answer = (await bob.get(f"{API}/sessions/{sid}/messages")).json()["items"][1]
    assert (answer["content"], answer["status"]) == ("one two", "complete")


IP = "203.0.113.9"


async def places(c: AsyncClient, db: AsyncSession, sid: str, mid: uuid.UUID) -> set[str]:
    """Where ``c`` finds the answer ``mid`` (ANSWERCANARY), its summary (SUMMARYCANARY) or
    the document behind it (DOCCANARY)."""
    found = {
        "messages": await c.get(f"{API}/sessions/{sid}/messages"),
        "export": await c.get(f"{API}/sessions/{sid}/export", params={"format": "markdown"}),
        "summary": await c.get(f"{API}/sessions/{sid}/summary"),
        "context": await c.get(f"{API}/messages/{mid}/context"),
        "sources": await c.get(f"{API}/sessions/{sid}/sources"),
    }
    assert all(r.status_code == 200 for r in found.values()), {
        k: r.status_code for k, r in found.items()
    }
    seen = {name for name, r in found.items() if "CANARY" in r.text}
    r = await c.get(f"{API}/sessions/search", params={"q": "ANSWERCANARY"})
    if r.json()["total"]:
        seen.add("search")
    r = await c.get(f"{API}/entities/ip/detail", params={"value": IP})
    assert r.status_code == 200, r.text
    if any(s["session_id"] == sid for s in r.json()["sessions"]):
        seen.add("entities")
    r = await c.get(f"{API}/messages/{mid}/entities")
    if r.status_code == 200 and r.json()["items"]:
        seen.add("answer entities")
    return seen


async def summarize(db: AsyncSession, sid: str, mid: uuid.UUID) -> None:
    await run_sql(
        db,
        "WITH made AS (INSERT INTO session_summaries "
        "(session_id, up_to_message_id, up_to_seq, text, provider, model) "
        "SELECT session_id, id, seq, 'SUMMARYCANARY', 'local', 'm' FROM messages WHERE id = :m "
        "RETURNING id) INSERT INTO session_summary_answers (summary_id, message_id) "
        "SELECT id, :m FROM made",
        m=mid,
    )


async def test_answers_built_on_the_deleted_owners_documents_are_withheld_from_everyone(
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    general_id: str,
    fake_provider: FakeProvider,
) -> None:
    """Ann accepted to disclose them to those she shared with. The next owner cannot pass
    that on: not to the team, not by sharing the session again."""
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user, dan_user = (
        await make_user("ann", role="editor"),
        await make_user("dan", role="editor"),
    )
    bob_user = await make_user("bob")
    ann, dan, bob = [await client_for(u) for u in (ann_user, dan_user, bob_user)]
    tim = await client_for(await make_user("tim"))
    # Both hold the address; the second one stays readable to everybody.
    await make_doc(ann, general_id, f"DOCCANARY beaconing {IP}", title="hers")
    await make_doc(boss, general_id, f"beaconing {IP}", title="team", visibility="shared")
    sid = await new_session(ann)
    fake_provider.deltas = [f"ANSWERCANARY {IP} [S1] [S2]"]
    await ask(ann, sid, f"beaconing {IP}")
    mid = await answer_id(db_session, sid)
    await invite(ann, sid, dan_user, "write")
    await invite(ann, sid, bob_user, "read")
    shown = {"messages", "export", "summary", "search", "entities", "answer entities"}
    for c in (dan, bob):
        await summarize(db_session, sid, mid)
        assert await places(c, db_session, sid, mid) >= shown

    assert (await delete(boss, ann_user)).status_code == 204
    assert await owner_of(db_session, sid) == dan_user.id
    await summarize(db_session, sid, mid)  # were one made again
    for c in (dan, bob):
        assert await places(c, db_session, sid, mid) == set()
    # Nothing of his own is in it: nothing to accept, and nothing is accepted for ann.
    r = await dan.patch(f"{API}/sessions/{sid}", json={"team_access": "read"})
    assert r.status_code == 200, r.text
    assert await places(tim, db_session, sid, mid) == set()
    r = await dan.patch(f"{API}/sessions/{sid}", json={"visibility": "private"})
    assert r.status_code == 200, r.text
    body = {"team_access": "read", "acknowledge_personal_sources": True}
    r = await dan.patch(f"{API}/sessions/{sid}", json=body)
    assert r.status_code == 200, r.text
    for c in (dan, tim):
        assert await places(c, db_session, sid, mid) == set()
    held = "SELECT acknowledged_author_ids FROM sessions WHERE id = :s"
    assert await one(db_session, held, s=sid) == []


@pytest.mark.parametrize("archived", [False, True], ids=["open", "archived before"])
async def test_an_ownerless_session_withholds_what_was_built_on_the_owners_documents(
    archived: bool,
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    general_id: str,
    fake_provider: FakeProvider,
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user, bob_user = await make_user("ann", role="editor"), await make_user("bob")
    ann, bob = await client_for(ann_user), await client_for(bob_user)
    await make_doc(ann, general_id, f"DOCCANARY beaconing {IP}", title="hers")
    await make_doc(boss, general_id, f"beaconing {IP}", title="team", visibility="shared")
    sid = await new_session(ann)
    fake_provider.deltas = [f"ANSWERCANARY {IP} [S1] [S2]"]
    await ask(ann, sid, f"beaconing {IP}")
    mid = await answer_id(db_session, sid)
    await invite(ann, sid, bob_user, "read")
    if archived:
        r = await ann.patch(f"{API}/sessions/{sid}", json={"archived": True})
        assert r.status_code == 200, r.text
    assert await places(bob, db_session, sid, mid) >= {"messages", "export", "entities"}

    assert (await delete(boss, ann_user)).status_code == 204
    shown = (await bob.get(f"{API}/sessions/{sid}")).json()
    assert shown["archived_at"] and shown["owner_deleted"]
    await summarize(db_session, sid, mid)
    assert await places(bob, db_session, sid, mid) == set()
    held = "SELECT acknowledged_author_ids FROM sessions WHERE id = :s"
    assert await one(db_session, held, s=sid) == []


async def test_the_new_owner_accepts_for_their_own_documents_only(
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    general_id: str,
    fake_provider: FakeProvider,
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user, dan_user = (
        await make_user("ann", role="editor"),
        await make_user("dan", role="editor"),
    )
    bob_user = await make_user("bob")
    ann, dan, bob = [await client_for(u) for u in (ann_user, dan_user, bob_user)]
    sid = await new_session(ann)
    await make_doc(ann, general_id, KERBEROS, title="hers")
    fake_provider.deltas = ["HERCANARY [S1]"]
    await ask(ann, sid, "kerberoasting detection")
    await invite(ann, sid, dan_user, "write")
    await invite(ann, sid, bob_user, "read")
    dans = await make_doc(dan, general_id, f"beaconing {IP}", title="his", visibility="shared")
    fake_provider.deltas = ["HISCANARY [S1]"]
    await ask(ann, sid, f"beaconing {IP}")
    r = await dan.patch(f"{API}/documents/{dans}", json={"visibility": "personal"})
    assert r.status_code == 200, r.text

    async def seen(c: AsyncClient) -> list[str]:
        items = (await c.get(f"{API}/sessions/{sid}/messages")).json()["items"]
        assert all(m["redacted"] is (m["content"] == "") for m in items[1::2])
        return [m["content"] for m in items[1::2]]

    assert await seen(bob) == ["HERCANARY [S1]", ""]
    assert (await delete(boss, ann_user)).status_code == 204
    assert await seen(bob) == ["", ""] and await seen(dan) == ["", "HISCANARY [S1]"]
    # Private again and shared once more: now the new owner is asked, and accepts.
    member = f"{API}/sessions/{sid}/members/{bob_user.id}"
    assert (await dan.delete(member)).status_code == 204
    r = await dan.put(member, json={"level": "read"})
    assert (r.status_code, code(r)) == (409, "personal_sources_require_acknowledgement")
    await invite(dan, sid, bob_user, "read")
    assert await seen(bob) == ["", "HISCANARY [S1]"]


async def test_becoming_the_owner_shows_nothing_that_was_withheld(
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    clock: FakeClock,
    general_id: str,
    fake_provider: FakeProvider,
) -> None:
    """Dan asked, cid's document answered, cid made it personal: withheld from dan, as from
    any participant, and still so when the session becomes his."""
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user, dan_user = await make_user("ann", role="editor"), await make_user("dan")
    ann, dan = await client_for(ann_user), await client_for(dan_user)
    cid = await client_for(await make_user("cid", role="editor"))
    cids = await make_doc(
        cid, general_id, f"DOCCANARY beaconing {IP}", title="hers", visibility="shared"
    )
    await make_doc(boss, general_id, f"beaconing {IP}", title="team", visibility="shared")
    sid = await new_session(ann)
    await invite(ann, sid, dan_user, "write")
    fake_provider.deltas = [f"ANSWERCANARY {IP} [S1] [S2]"]
    await ask(dan, sid, f"beaconing {IP}")
    mid = await answer_id(db_session, sid)
    await summarize(db_session, sid, mid)
    everywhere = {"messages", "export", "summary", "context", "search", "entities"}
    assert await places(dan, db_session, sid, mid) >= everywhere
    r = await cid.patch(f"{API}/documents/{cids}", json={"visibility": "personal"})
    assert r.status_code == 200, r.text
    assert await places(dan, db_session, sid, mid) == set()

    assert (await delete(boss, ann_user)).status_code == 204
    assert await owner_of(db_session, sid) == dan_user.id
    clock.advance(timedelta(seconds=1))
    await summarize(db_session, sid, mid)
    assert await places(dan, db_session, sid, mid) == set()
    r = await dan.put(f"{API}/sessions/{sid}/messages/{mid}/feedback", json={"rating": "up"})
    assert r.status_code == 404, r.text

    # What he asks as the owner is his own, whatever happens to its sources later; the
    # earlier answer does not reach the model either.
    later = await make_doc(cid, general_id, KERBEROS, visibility="shared")
    fake_provider.deltas = ["OWNANSWER [S1]"]
    await ask(dan, sid, "kerberoasting detection")
    assert "CANARY" not in repr(fake_provider.requests[-1])
    await cid.patch(f"{API}/documents/{later}", json={"visibility": "personal"})
    items = (await dan.get(f"{API}/sessions/{sid}/messages")).json()["items"]
    assert [m["content"] for m in items[1::2]] == ["", "OWNANSWER [S1]"]


@pytest.mark.parametrize("days", [0, 30], ids=["purged at once", "kept"])
async def test_a_running_answer_is_shown_whatever_happens_to_the_owner(
    days: int,
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    db_session: AsyncSession,
    general_id: str,
    fake_provider: FakeProvider,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Dan's answer uses a pinned document of ann, who makes it personal and is deleted while
    he is being answered: everybody in the session reads it to the end and afterwards, as if
    she were still there. The document itself is nobody's to see, and the answer before it,
    already written, is withheld."""
    monkeypatch.setattr(get_settings(), "deleted_user_days", days)
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user, dan_user = await make_user("ann", role="editor"), await make_user("dan")
    bob_user, cid_user = await make_user("bob"), await make_user("cid")
    ann = await client_for(ann_user)
    did = await make_doc(
        ann,
        general_id,
        f"DOCCANARY pinned text {IP}",
        title="DOCCANARY",
        visibility="shared",
    )
    sid = await new_session(ann)
    await invite(ann, sid, dan_user, "write")
    for reader in (bob_user, cid_user):
        await invite(ann, sid, reader, "read")
    r = await ann.put(f"{API}/sessions/{sid}/sources/{did}", json={"state": "pinned"})
    assert r.status_code == 200, r.text
    fake_provider.deltas = ["EARLIERANSWER [S1]"]
    before = dict(await ask(await client_for(dan_user), sid, "before"))["done"]
    assert before["citations"][0]["document_id"] == did and before["context"]["cited"] == 1
    whole = f"FIRSTCANARY ANSWERCANARY {IP} [S1]"
    fake_provider.deltas = ["FIRSTCANARY ", f"ANSWERCANARY {IP} [S1]"]
    fake_provider.hang_after = 1
    async with live(app) as room:
        listening = await room.open(sid, await auth_headers(bob_user))
        post = room.post(sid, await auth_headers(dan_user), "a question")
        with anyio.fail_after(5):
            await post.first_delta.wait()
        assert "DOCCANARY" in repr(fake_provider.requests[-1])
        r = await ann.patch(f"{API}/documents/{did}", json={"visibility": "personal"})
        assert r.status_code == 200, r.text
        assert (await delete(boss, ann_user)).status_code == 204
        late = await room.open(sid, await auth_headers(cid_user))
        await wait_for(late, "answer.snapshot")
        await anyio.sleep(0.2)
        fake_provider.release.set()
        with anyio.fail_after(5):
            await post.finished.wait()
        for call in (listening, late):
            await wait_for(call, "answer.done")
            shown = bytes(call.body)
            assert b"FIRSTCANARY" in shown and b"ANSWERCANARY" in shown
            assert b"DOCCANARY" not in shown and not of(call, "answer.withheld")
        # Nor is it named to dan, who asked, when his answer ends.
        (done,) = of(post, "done")
        assert done["citations"] == [] and done["context"]["cited"] == 0
        for word in ("DOCCANARY", did):
            assert word not in str(done)
        written = bytes(post.body)
        told = written[written.index(b"FIRSTCANARY") :]
        assert b"DOCCANARY" not in told and did.encode() not in told
    assert await owner_of(db_session, sid) == dan_user.id
    mid = await answer_id(db_session, sid)
    used = "SELECT DISTINCT document_id FROM message_provenance WHERE message_id = :m"
    assert str(await one(db_session, used, m=mid)) == did
    if not days:  # nothing of her text is saved with it
        saved = "SELECT count(*) FROM message_context_items WHERE message_id = :m"
        assert await one(db_session, saved, m=mid) == 0
        saved = "SELECT system_prompt || user_turn FROM message_contexts WHERE message_id = :m"
        assert "CANARY" not in str(await one(db_session, saved, m=mid))
    for user in (dan_user, bob_user, cid_user):
        c = await client_for(user)
        items = (await c.get(f"{API}/sessions/{sid}/messages")).json()["items"]
        assert [(m["content"], m["redacted"]) for m in items[1::2]] == [("", True), (whole, False)]
        found = (await c.get(f"{API}/sessions/search", params={"q": "ANSWERCANARY"})).json()
        assert found["total"] == 1
        for path in (f"messages/{mid}/context", f"sessions/{sid}/sources", "documents"):
            r = await c.get(f"{API}/{path}")
            assert "DOCCANARY" not in r.text and did not in r.text, path
        assert (await c.get(f"{API}/documents/{did}")).status_code == 404
    # It does not go back to a model: whoever asks may not read what it was made from.
    dan = await client_for(dan_user)
    fake_provider.deltas, fake_provider.hang_after = ["later"], None
    await ask(dan, sid, "and now")
    assert "CANARY" not in repr(fake_provider.requests[-1])


async def test_the_sweep_erases_a_context_saved_after_the_deletion(
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    general_id: str,
    fake_provider: FakeProvider,
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user = await make_user("ann", role="editor")
    ann, bob = await client_for(ann_user), await client_for(await make_user("bob"))
    did = await make_doc(ann, general_id, KERBEROS, visibility="shared")
    sid = await new_session(bob)
    fake_provider.deltas = ["fine [S1]"]
    await ask(bob, sid, "kerberoasting detection")
    await ann.patch(f"{API}/documents/{did}", json={"visibility": "personal"})
    assert (await delete(boss, ann_user)).status_code == 204
    text_left = (
        "SELECT string_agg(i.title || i.content || c.user_turn, '') FROM message_context_items i "
        "JOIN message_contexts c USING (message_id)"
    )
    assert await one(db_session, text_left) == ""
    await run_sql(db_session, "UPDATE message_context_items SET content = 'LATECANARY'")
    await run_sql(db_session, "UPDATE message_contexts SET user_turn = 'LATECANARY'")
    await user_deletion.sweep()
    assert await one(db_session, text_left) == ""


async def test_a_session_nobody_can_take_over(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user, bob_user = await make_user("ann"), await make_user("bob")
    ann, bob = await client_for(ann_user), await client_for(bob_user)
    named_only, team, private = [await new_session(ann) for _ in range(3)]
    await invite(ann, named_only, bob_user, "read")
    r = await ann.patch(f"{API}/sessions/{team}", json={"team_access": "write"})
    assert r.status_code == 200, r.text
    # While its owner is there, deleting users gives no right on it.
    assert (await boss.delete(f"{API}/sessions/{named_only}")).status_code == 404
    assert (await delete(boss, ann_user)).status_code == 204
    assert (await bob.get(f"{API}/sessions/{private}")).status_code == 404
    for sid in (named_only, team):
        shown = (await bob.get(f"{API}/sessions/{sid}")).json()
        assert shown["archived_at"] and shown["owner_deleted"]
        assert shown["owner_transferred_at"] is None and not shown["owned"]
        assert (await bob.delete(f"{API}/sessions/{sid}")).status_code == 403
        r = await bob.post(f"{API}/sessions/{sid}/messages", json={"content": "x"})
        assert r.status_code in (403, 409)
    events = await audit_events(db_session, "session.owner_changed")
    assert {(e.target_id, e.details["to"], e.details["archived"]) for e in events} == {
        (named_only, None, True),
        (team, None, True),
    }
    assert await user_deletion.sweep() == 0  # nothing said twice

    # Deleting is all it gives.
    for path in ("", "/messages", "/members", "/sources"):
        assert (await boss.get(f"{API}/sessions/{named_only}{path}")).status_code == 404
    r = await boss.patch(f"{API}/sessions/{named_only}", json={"archived": False})
    assert r.status_code == 404
    assert (await boss.delete(f"{API}/sessions/{named_only}")).status_code == 204
    event = next(
        e for e in await audit_events(db_session, "session.deleted") if e.target_id == named_only
    )
    assert event.actor_username == "boss" and event.details["owner_deleted"] is True
    assert (await bob.get(f"{API}/sessions/{named_only}")).status_code == 404


async def test_an_ownerless_session_goes_with_its_last_reader(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user, bob_user, cid_user = [await make_user(n) for n in ("ann", "bob", "cid")]
    sid = await new_session(ann := await client_for(ann_user))
    await invite(ann, sid, bob_user, "read")
    await invite(ann, sid, cid_user, "read")
    there = "SELECT count(*) FROM sessions WHERE id = :s"
    for user, left in ((ann_user, 1), (bob_user, 1), (cid_user, 0)):
        assert (await delete(boss, user)).status_code == 204
        assert await one(db_session, there, s=sid) == left


# --- the name ------------------------------------------------------------------------


async def test_the_name_goes_from_what_the_model_was_told(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user = await named(make_user, db_session, "annabel")
    bob_user = await named(make_user, db_session, "bob")
    ann, bob = await client_for(ann_user), await client_for(bob_user)
    sid, other = await new_session(bob), await new_session(bob)
    await invite(bob, sid, ann_user, "write")
    await ask(ann, sid, "first question")
    await ask(bob, sid, "second question")
    await ask(bob, other, "elsewhere")
    summary = (
        "INSERT INTO session_summaries "
        "(session_id, up_to_message_id, up_to_seq, text, provider, model) "
        "SELECT session_id, id, seq, 'Annabel asked', 'local', 'm' FROM messages WHERE id = :m"
    )
    for session in (sid, other):
        await run_sql(db_session, summary, m=await answer_id(db_session, session))
    # As sent with a summary that names her.
    await run_sql(
        db_session,
        "UPDATE message_contexts SET user_turn = "
        "E'<conversation_summary>\\nAnnabel asked &lt;x\\n</conversation_summary>\\n\\n' "
        "|| user_turn WHERE message_id = :m",
        m=await answer_id(db_session, sid),
    )
    assert (await delete(boss, ann_user)).status_code == 204
    turns = [
        str(t)
        for t in (
            await db_session.execute(
                text(
                    "SELECT user_turn FROM message_contexts c JOIN messages m "
                    "ON m.id = c.message_id WHERE m.session_id = :s ORDER BY m.seq"
                ),
                {"s": sid},
            )
        ).scalars()
    ]
    await db_session.commit()
    assert turns == ["first question", "<asker>Bob</asker>\nsecond question"]
    kept = "SELECT count(*) FROM session_summaries WHERE session_id = :s"
    assert await one(db_session, kept, s=sid) == 0
    assert await one(db_session, kept, s=other) == 1  # she never asked there
    asked = (await bob.get(f"{API}/sessions/{sid}/messages")).json()["items"]
    assert asked[0]["author_deleted"] and asked[0]["asked_by"]["deleted"]
    assert not asked[2]["author_deleted"] and not asked[2]["asked_by"]["deleted"]


async def test_old_notifications_do_not_name_a_deleted_user(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user = await named(make_user, db_session, "annabel")
    dan_user, bob_user = await make_user("dan"), await make_user("bob")
    ann, dan, bob = [await client_for(u) for u in (ann_user, dan_user, bob_user)]
    sid = await new_session(ann)
    await invite(ann, sid, dan_user, "write")
    await invite(ann, sid, bob_user, "read")

    async def told(c: AsyncClient) -> tuple[Any, bool]:
        r = await c.get(f"{API}/notifications")
        (note,) = [n for n in r.json()["items"] if n["kind"] == "session.invited"]
        return note["params"].get("actor_name"), note["actor_deleted"]

    assert await told(bob) == ("Annabel", False)
    assert (await delete(boss, ann_user)).status_code == 204
    for c in (dan, bob):
        assert await told(c) == ("Deleted user", True)
        assert "Annabel" not in (await c.get(f"{API}/notifications")).text
    # Nothing about whoever it was once the session is closed to the reader.
    r = await dan.delete(f"{API}/sessions/{sid}/members/{bob_user.id}")
    assert r.status_code == 204, r.text
    assert await told(bob) == (None, False)


# --- collections, roles, usage, users ------------------------------------------------


async def test_emptied_documents_do_not_keep_a_collection(
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    general_id: str,
    fake_provider: FakeProvider,
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user, cid_user = await make_user("ann", role="editor"), await make_user("cid")
    ann, bob = await client_for(ann_user), await client_for(await make_user("bob"))
    cid = await client_for(cid_user)
    old = await collection(boss, "Old", ["local"])
    did = await make_doc(ann, old, KERBEROS, visibility="shared")
    sid = await new_session(bob)
    fake_provider.deltas = ["ANSWERCANARY [S1]"]
    await ask(bob, sid, "kerberoasting detection")
    await invite(bob, sid, cid_user, "read")
    await ann.patch(f"{API}/documents/{did}", json={"visibility": "personal"})
    r = await boss.delete(f"{API}/collections/{old}")
    assert (r.status_code, code(r)) == (409, "collection_held")
    assert (await delete(boss, ann_user)).status_code == 204
    r = await boss.delete(f"{API}/collections/{old}")
    assert r.status_code == 204, r.text
    row = (
        await db_session.execute(
            text("SELECT collection_id, allowed_providers FROM documents WHERE id = :d"),
            {"d": did},
        )
    ).one()
    await db_session.commit()
    assert str(row[0]) == general_id and row[1] == ["local"]  # no provider more than before
    answer = (await cid.get(f"{API}/sessions/{sid}/messages")).json()["items"][1]
    assert answer["redacted"] and answer["content"] == ""


async def test_counts_shapes_and_role_rules(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, general_id: str
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user = await make_user("ann", role="editor")
    ann = await client_for(ann_user)
    did = await make_doc(ann, general_id, KERBEROS, visibility="shared")
    said = {"body": "a word"}
    assert (await ann.post(f"{API}/documents/{did}/comments", json=said)).status_code == 201
    body = {"name": "T", "visibility": "shared"}
    assert (await ann.post(f"{API}/session-templates", json=body)).status_code == 201
    await ask(ann, await new_session(ann), "counted")

    async def flags() -> list[bool]:
        doc = (await boss.get(f"{API}/documents/{did}")).json()
        (comment,) = (await boss.get(f"{API}/documents/{did}/comments")).json()["items"]
        (template,) = (await boss.get(f"{API}/session-templates")).json()["items"]
        (usage,) = (await boss.get(f"{API}/usage", params={"group": "user"})).json()["items"]
        return [
            doc["author_deleted"],
            comment["author_deleted"],
            template["owner_deleted"],
            usage["deleted"],
        ]

    assert await flags() == [False] * 4
    assert (await delete(boss, ann_user)).status_code == 204
    assert await flags() == [True] * 4
    # Tombstones are in no role, in the list and in the detail alike.
    for role in (await boss.get(f"{API}/roles")).json()["items"]:
        shown = (await boss.get(f"{API}/roles/{role['id']}")).json()["user_count"]
        assert role["user_count"] == shown == (1 if role["name"] == "admin" else 0)

    # Deleting users needs the user list.
    alone, both = ["users.delete"], ["users.delete", "users.manage"]
    r = await boss.post(f"{API}/roles", json={"name": "cleaner", "permissions": alone})
    assert (r.status_code, code(r)) == (422, "delete_requires_manage")
    r = await boss.post(f"{API}/roles", json={"name": "cleaner", "permissions": both} | PASSWORD)
    assert r.status_code == 201, r.text
    r = await boss.patch(f"{API}/roles/{r.json()['id']}", json={"permissions": alone})
    assert (r.status_code, code(r)) == (422, "delete_requires_manage")

    listed = (await boss.get(f"{API}/api-keys")).json()["forbidden_scopes"]
    assert listed == sorted(permissions.ALL_PERMISSIONS - permissions.KEY_ALLOWED_PERMISSIONS)
    assert "users.delete" in listed and "sessions.use" not in listed


# --- drafts and what a failure shows -------------------------------------------------


async def test_a_draft_goes_with_the_floor_and_with_its_author(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    ann_user, bob_user = await make_user("ann"), await make_user("bob")
    ann = await client_for(ann_user)
    sid = await new_session(ann)
    typed = "INSERT INTO live_drafts (session_id, author_id, text) VALUES (:s, :u, 'typed')"
    rows = "SELECT count(*) FROM live_drafts"
    member = f"{API}/sessions/{sid}/members/{bob_user.id}"

    async def bob_types() -> None:
        await invite(ann, sid, bob_user, "write")
        await run_sql(db_session, typed, s=sid, u=bob_user.id)

    await bob_types()
    assert (await ann.post(f"{API}/sessions/{sid}/floor/take")).status_code == 204
    assert await one(db_session, rows) == 0
    await bob_types()
    assert (await ann.delete(member)).status_code == 204
    assert await one(db_session, rows) == 0
    await bob_types()
    await invite(ann, sid, bob_user, "read")
    assert await one(db_session, rows) == 0
    await bob_types()
    r = await ann.patch(f"{API}/sessions/{sid}", json={"visibility": "private"})
    assert r.status_code == 200 and await one(db_session, rows) == 0
    # The owner's own is not lost with a member.
    await invite(ann, sid, bob_user, "write")
    await run_sql(db_session, typed, s=sid, u=ann_user.id)
    assert (await ann.delete(member)).status_code == 204
    assert await one(db_session, rows) == 1


async def test_a_question_or_draft_with_nul_is_refused(
    make_user: MakeUser, client_for: ClientFor
) -> None:
    c = await client_for(await make_user())
    sid = await new_session(c)
    r = await c.put(f"{API}/sessions/{sid}/draft", json={"text": "a\x00b"})
    assert r.status_code == 422, r.text
    r = await c.post(f"{API}/sessions/{sid}/messages", json={"content": "a\x00b"})
    assert r.status_code == 422, r.text


async def test_a_failing_statement_never_shows_what_was_typed(
    make_user: MakeUser,
    client_for: ClientFor,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    c = await client_for(await make_user())
    sid = await new_session(c)

    async def fails(db: AsyncSession, *args: Any, **_: Any) -> None:
        await db.execute(text("SELECT CAST(:t AS text), 1 / 0"), {"t": str(args[-1])})

    monkeypatch.setattr(live_module, "save_draft", fails)
    monkeypatch.setattr(store, "open_turn", lambda db, _c, q, *a, **k: fails(db, q))
    for method, path, body in (
        ("PUT", "draft", {"text": "TYPEDCANARY"}),
        ("POST", "messages", {"content": "TYPEDCANARY"}),
    ):
        with pytest.raises(DBAPIError) as failure:
            await c.request(method, f"{API}/sessions/{sid}/{path}", json=body)
        logging.getLogger("tests.failing").error("failed", exc_info=failure.value)
    assert "division by zero" in caplog.text and "TYPEDCANARY" not in caplog.text


@pytest.mark.parametrize(
    ("statement", "says"),
    [
        ("INSERT INTO live_drafts (session_id, text) VALUES (:s, :t)", "null value in column"),
        (
            "INSERT INTO documents (collection_id, author_id, title, kind) "
            "SELECT :s, :s, CAST(:t AS text), 'nonsense'",
            "violates check constraint",
        ),
        ("SELECT CAST(:t AS integer)", "invalid input for query argument"),
    ],
    ids=["not null", "check", "argument"],
)
async def test_an_error_never_quotes_the_failing_row(
    statement: str, says: str, db_session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    """The server repeats the row in the DETAIL, the driver the argument in its message."""
    values = {"s": uuid.uuid4(), "t": "TYPEDCANARY"}  # not on a line of the traceback
    engine = magi_db.make_engine()
    try:
        async with engine.connect() as conn:
            with pytest.raises(DBAPIError) as failure:
                await conn.execute(text(statement), values)
    finally:
        await engine.dispose()
    logging.getLogger("tests.failing").error("failed", exc_info=failure.value)
    assert says in caplog.text
    assert "TYPEDCANARY" not in caplog.text and "DETAIL" not in caplog.text


# --- late joiners --------------------------------------------------------------------


async def test_nobody_joins_late_a_session_just_made_private(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    owner_user, bob_user = await make_user("owner"), await make_user("bob")
    owner = await client_for(owner_user)
    sid = await new_session(owner)
    await invite(owner, sid, bob_user, "read")
    fake_provider.deltas, fake_provider.hang_after = ["LATECANARY one ", "two"], 1
    async with live(app) as room:
        post = room.post(sid, await auth_headers(owner_user), "a question")
        with anyio.fail_after(5):
            await post.first_delta.wait()
        r = await owner.patch(f"{API}/sessions/{sid}", json={"visibility": "private"})
        assert r.status_code == 200, r.text
        late = await room.open(sid, await auth_headers(bob_user))
        assert late.status == 404 and b"LATECANARY" not in bytes(late.body)
        mine = await room.open(sid, await auth_headers(owner_user))
        snapshot = await wait_for(mine, "answer.snapshot")
        assert snapshot["text"] == "LATECANARY one " and snapshot["started_at"]
        assert len(of(mine, "answer.snapshot")) == 1
        fake_provider.release.set()
