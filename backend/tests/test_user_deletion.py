"""Deleting a user. Negative cases: nobody gains sight of what was theirs alone (documents,
notes, private sessions, answers built on them), nobody deletes themselves, the last
administrator or somebody with more rights, no key does it, and nothing happens without
proving who asks.

Here nothing is kept (``MAGI_DELETED_USER_DAYS=0``): the deletion purges at once. What
happens while the material is kept: ``test_user_retention``."""

import json
import os
import uuid
from datetime import timedelta
from typing import Any

import anyio
import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import accounts, deps, user_deletion
from magi.casper.clock import FakeClock
from magi.casper.models import User
from magi.casper.routes import users
from magi.config import get_settings
from magi.melchior import storage
from tests.conftest import DEFAULT_PASSWORD, AuthHeaders, ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.helpers import audit_events
from tests.live_helpers import API, live, names, wait_closed
from tests.test_api_keys import new_key
from tests.test_auth_mfa import code_for, secret_of
from tests.test_live_channel import answer_id, ask, invite, new_session
from tests.test_orchestrator_api import KERBEROS
from tests.test_search import make_doc

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("fake_provider", "fake_embedder")]


@pytest.fixture(autouse=True)
def nothing_kept(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "deleted_user_days", 0)


USAGE = "SELECT count(*) FROM usage_events WHERE user_id = :u"
SECRET = "PRIVATECANARY"  # noqa: S105
PASSWORD = {"current_password": DEFAULT_PASSWORD}


async def delete(c: AsyncClient, user: User | uuid.UUID, body: Any = PASSWORD) -> Any:
    user_id = user.id if isinstance(user, User) else user
    return await c.request("DELETE", f"{API}/users/{user_id}", json=body)


def code(r: Any) -> str:
    return str(r.json()["detail"]["code"])


async def one(db: AsyncSession, sql: str, **params: Any) -> Any:
    found = (await db.execute(text(sql), params)).scalar()
    await db.commit()
    return found


async def upload(c: AsyncClient, collection_id: str, data: bytes, visibility: str) -> str:
    r = await c.post(
        f"{API}/documents/import",
        data={"collection_id": collection_id, "visibility": visibility},
        files={"file": ("note.txt", data, "text/plain")},
    )
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


async def test_everything_private_goes_and_shared_work_stays(
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    general_id: str,
    fake_provider: FakeProvider,
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user, bob_user = await make_user("ann", role="editor"), await make_user("bob")
    ann, bob = await client_for(ann_user), await client_for(bob_user)

    shared_doc = await make_doc(ann, general_id, KERBEROS, title="Runbook", visibility="shared")
    personal = await make_doc(ann, general_id, f"{SECRET} 203.0.113.77", title=SECRET)
    trashed = await make_doc(ann, general_id, f"{SECRET} trash", title=SECRET)
    assert (await ann.delete(f"{API}/documents/{trashed}")).status_code == 204
    # The same file in a personal and in a shared document, and one in a personal one alone.
    same = await upload(ann, general_id, b"kept by both", "personal")
    kept = await upload(ann, general_id, b"kept by both", "shared")
    alone = await upload(ann, general_id, f"{SECRET} file".encode(), "personal")
    paths = {
        str(i): p
        for i, p in (await db_session.execute(text("SELECT id, original_path FROM documents")))
        .tuples()
        .all()
    }
    await db_session.commit()
    assert paths[same] == paths[kept] != paths[alone]
    note = {"body": f"{SECRET} note"}
    assert (await ann.post(f"{API}/documents/{personal}/comments", json=note)).status_code == 201
    said = {"body": "a public word"}
    assert (await ann.post(f"{API}/documents/{shared_doc}/comments", json=said)).status_code == 201
    for visibility in ("shared", "personal"):
        body = {"name": f"T-{visibility}", "visibility": visibility}
        assert (await ann.post(f"{API}/session-templates", json=body)).status_code == 201

    private = await new_session(ann)
    await ask(ann, private, f"{SECRET} question")
    team = await new_session(ann)
    await ask(ann, team, "kerberoasting detection")
    await invite(ann, team, bob_user, "read")
    # Somebody else's session where only ann was a guest, and where she asked.
    theirs = await new_session(bob)
    await invite(bob, theirs, ann_user, "write")
    fake_provider.deltas = ["A fine answer"]
    await ask(ann, theirs, "a guest question")
    await new_key(ann)
    usage = await one(db_session, USAGE, u=ann_user.id)
    assert usage == 3

    r = await boss.get(f"{API}/users/{ann_user.id}/deletion-preview")
    assert r.status_code == 200, r.text
    assert r.json() == {
        "user_id": str(ann_user.id),
        "username": "ann",
        "display_name": "Test User",
        "shared_documents": 2,
        "shared_sessions": 1,
        "shared_templates": 1,
        "comments": 1,
        "active_logins": 1,
        "active_keys": 1,
        "mfa_required": False,
        "password_required": True,
        "retention_days": 0,
    }
    r = await delete(boss, ann_user)
    assert r.status_code == 204, r.text

    # Gone.
    assert (await ann.get(f"{API}/auth/me")).status_code == 401
    for table, column in (
        ("login_sessions", "user_id"),
        ("api_keys", "user_id"),
        ("session_members", "user_id"),
        ("notifications", "user_id"),
    ):
        sql = f"SELECT count(*) FROM {table} WHERE {column} = :u"  # noqa: S608
        assert await one(db_session, sql, u=ann_user.id) == 0
    assert await one(db_session, "SELECT count(*) FROM sessions WHERE id = :s", s=private) == 0
    for doc in (personal, trashed, same, alone):
        assert await one(db_session, "SELECT count(*) FROM documents WHERE id = :d", d=doc) == 0
    for table in (
        "documents",
        "chunks",
        "document_versions",
        "document_comments",
        "messages",
        "message_contexts",
        "audit_events",
    ):
        sql = f"SELECT count(*) FROM {table} t WHERE t::text LIKE '%{SECRET}%'"  # noqa: S608
        assert await one(db_session, sql) == 0, table
    assert await one(db_session, "SELECT count(*) FROM entities WHERE value LIKE '203.0.113%'") == 0
    kept_file, gone_file = storage.resolve(paths[kept]), storage.resolve(paths[alone])
    assert kept_file is not None and os.path.exists(kept_file)  # noqa: ASYNC240
    assert gone_file is None or not os.path.exists(gone_file)  # noqa: ASYNC240

    # Kept, as written by a deleted user.
    row = (
        (await db_session.execute(text("SELECT * FROM users WHERE id = :u"), {"u": ann_user.id}))
        .mappings()
        .one()
    )
    await db_session.commit()
    assert row["username"] == f"deleted-{ann_user.id}" and row["display_name"] == "Deleted user"
    assert not row["is_active"] and row["deleted_at"] is not None
    for column in ("email", "password_hash", "totp_secret_encrypted", "external_subject"):
        assert row[column] is None
    assert (await bob.get(f"{API}/documents/{shared_doc}")).json()["title"] == "Runbook"
    comments = (await bob.get(f"{API}/documents/{shared_doc}/comments")).json()["items"]
    assert [c["author_display_name"] for c in comments] == ["Deleted user"]
    templates = (await bob.get(f"{API}/session-templates")).json()
    assert [t["name"] for t in templates["items"]] == ["T-shared"]
    messages = (await bob.get(f"{API}/sessions/{team}/messages")).json()["items"]
    assert messages[1]["content"] and not messages[1]["redacted"]
    assert messages[0]["asked_by"] == {
        "id": str(ann_user.id),
        "display_name": "Deleted user",
        "deleted": True,
    }
    # Alone again: her membership was the only one.
    r = await bob.get(f"{API}/sessions/{theirs}")
    assert r.json()["visibility"] == "private"
    assert (await one(db_session, USAGE, u=ann_user.id)) == usage

    # Not a user any more, for anybody.
    listed = (await boss.get(f"{API}/users")).json()
    assert str(ann_user.id) not in str(listed) and listed["total"] == 2
    assert (await boss.get(f"{API}/users/{ann_user.id}")).status_code == 404
    assert (await boss.get(f"{API}/users/{ann_user.id}/deletion-preview")).status_code == 404
    assert (
        await boss.patch(f"{API}/users/{ann_user.id}", json={"is_active": True})
    ).status_code == 404
    assert (await delete(boss, ann_user)).status_code == 404
    # The name is free.
    role = await one(db_session, "SELECT id FROM roles WHERE name = 'reader'")
    r = await boss.post(
        f"{API}/users",
        json={
            "username": "ann",
            "display_name": "New",
            "role_id": str(role),
            "password": "a temporary passphrase",
        },
    )
    assert r.status_code == 201, r.text

    (event,) = await audit_events(db_session, "user.deleted")
    assert event.target_id == str(ann_user.id) and event.actor_username == "boss"
    # What is personal is not counted for the administrators either (rule 1).
    assert event.details == {
        "shared_documents": 2,
        "shared_sessions": 1,
        "shared_templates": 1,
        "comments": 1,
    }


async def test_answers_built_on_a_personal_document_stay_as_visible_as_they_were(
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    general_id: str,
    fake_provider: FakeProvider,
) -> None:
    """A document of ann, shared for a while, is behind an answer in bob's shared session;
    it is personal again. The answer is withheld from cid, and must stay withheld."""
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user, cid_user = await make_user("ann", role="editor"), await make_user("cid")
    ann = await client_for(ann_user)
    bob, cid = await client_for(await make_user("bob")), await client_for(cid_user)
    did = await make_doc(
        ann, general_id, f"{KERBEROS} {SECRET}", title=f"{SECRET} title", visibility="shared"
    )
    sid = await new_session(bob)
    fake_provider.deltas = ["ANSWERCANARY [S1]"]
    await ask(bob, sid, "kerberoasting detection")
    await invite(bob, sid, cid_user, "read")
    r = await ann.patch(f"{API}/documents/{did}", json={"visibility": "personal"})
    assert r.status_code == 200, r.text

    async def seen(c: AsyncClient) -> tuple[str, bool]:
        answer = (await c.get(f"{API}/sessions/{sid}/messages")).json()["items"][1]
        return answer["content"], answer["redacted"]

    before = [await seen(c) for c in (bob, cid)]
    assert before[1] == ("", True)
    assert (await delete(boss, ann_user)).status_code == 204
    assert [await seen(c) for c in (bob, cid)] == before

    # Of the document, only what keeps the answer withheld is left: no word of it.
    left = (
        (await db_session.execute(text("SELECT * FROM documents WHERE id = :d"), {"d": did}))
        .mappings()
        .one()
    )
    await db_session.commit()
    assert left["title"] == "" and left["visibility"] == "personal"
    assert left["deleted_at"] is not None and left["author_id"] == ann_user.id
    for table in ("document_versions", "message_context_items", "message_contexts", "chunks"):
        dumped = f"SELECT count(*) FROM {table} t WHERE t::text LIKE '%{SECRET}%'"  # noqa: S608
        assert await one(db_session, dumped) == 0, table
    mid = await answer_id(db_session, sid)
    for c in (boss, bob, cid):
        assert (await c.get(f"{API}/documents/{did}")).status_code == 404
        for path in (f"messages/{mid}/context", f"sessions/{sid}/sources", "documents"):
            assert SECRET not in (await c.get(f"{API}/{path}")).text


async def test_who_may_delete_whom(
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    clock: FakeClock,
) -> None:
    boss_user = await make_user("boss", role="admin")
    boss = await client_for(boss_user)
    ann = await make_user("ann")
    for role in ("reader", "editor"):
        c = await client_for(await make_user(role=role))
        assert (await c.get(f"{API}/users/{ann.id}/deletion-preview")).status_code == 403
        assert (await delete(c, ann)).status_code == 403
    # Managing users is not deleting them; deleting needs the rights of the target.
    desk = await client_for(await make_user(permissions=["users.manage"]))
    assert (await delete(desk, ann)).status_code == 403
    narrow_user = await make_user(permissions=["users.manage", "users.delete"])
    narrow = await client_for(narrow_user)
    for target in (boss_user, ann):
        assert (await delete(narrow, target)).status_code == 403

    # Oneself: this guard, before the one that keeps a last administrator.
    r = await delete(boss, boss_user)
    assert (r.status_code, code(r)) == (403, "insufficient_privilege")
    assert r.json()["detail"]["message"] == "You cannot delete yourself"
    assert (await delete(boss, uuid.uuid4())).status_code == 404

    # Proof of who asks.
    for body, status, error in (
        ({}, 403, "invalid_password"),
        ({"current_password": "wrong"}, 403, "invalid_password"),
    ):
        r = await delete(boss, ann, body)
        assert (r.status_code, code(r)) == (status, error)
    mfa_user = await make_user("mfa", role="admin", mfa=True)
    mfa = await client_for(mfa_user)
    shown = (await mfa.get(f"{API}/users/{ann.id}/deletion-preview")).json()
    assert shown["mfa_required"] and not shown["password_required"]
    r = await delete(mfa, ann, PASSWORD)
    assert (r.status_code, code(r)) == (403, "mfa_code_required")
    r = await delete(mfa, ann, {"mfa_code": "000000"})
    assert r.status_code in (400, 403) and code(r) == "invalid_mfa_code"
    assert await one(db_session, "SELECT is_active FROM users WHERE id = :u", u=ann.id)
    assert await audit_events(db_session, "user.deleted") == []

    clock.advance(timedelta(seconds=60))
    r = await delete(mfa, ann, {"mfa_code": code_for(secret_of(mfa_user), clock)})
    assert r.status_code == 204, r.text
    # Two administrators: one may delete the other, and then nobody is left to do it.
    clock.advance(timedelta(seconds=60))
    r = await delete(mfa, boss_user, {"mfa_code": code_for(secret_of(mfa_user), clock)})
    assert r.status_code == 204, r.text


async def test_the_last_manager_stays(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    only = await make_user("only", role="admin")
    # Holds every permission of an administrator but does not count as able to manage.
    everything = await one(db_session, "SELECT permissions FROM roles WHERE name = 'admin'")
    actor = await make_user("actor", permissions=[p for p in everything if p != "roles.manage"])
    c = await client_for(actor)
    # The target holds more than the caller: that guard comes first, whoever is left.
    r = await delete(c, only)
    assert (r.status_code, code(r)) == (403, "insufficient_privilege")
    assert "roles.manage" in r.json()["detail"]["message"]
    assert await one(db_session, "SELECT is_active FROM users WHERE id = :u", u=only.id)


async def test_the_last_manager_stays_when_the_caller_loses_the_right_meanwhile(
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Whoever may delete the target holds what the target holds, so somebody able to manage
    is left: unless their own role was narrowed since the request was let in."""
    only = await make_user("only", role="admin")
    everything = await one(db_session, "SELECT permissions FROM roles WHERE name = 'admin'")
    actor = await make_user("actor", permissions=list(everything))
    c = await client_for(actor)
    original = deps.hold_managers

    async def narrowed(db: AsyncSession, ctx: Any, *also: uuid.UUID) -> dict[str, int]:
        await db_session.execute(
            text(
                "UPDATE roles SET permissions = array_remove(permissions, 'roles.manage') "
                "WHERE id = :r"
            ),
            {"r": actor.role_id},
        )
        await db_session.commit()
        return await original(db, ctx, *also)

    monkeypatch.setattr(users, "hold_managers", narrowed)
    r = await delete(c, only)
    assert r.status_code == 409 and code(r) in {c for _, c, _ in accounts.GUARDED_PERMISSIONS}
    assert await one(db_session, "SELECT is_active FROM users WHERE id = :u", u=only.id)


async def test_no_key_deletes_a_user(make_user: MakeUser, client_for: ClientFor, app: Any) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    ann = await make_user("ann")
    r = await boss.post(
        f"{API}/api-keys",
        json={"name": "k", "expires_in_days": 5, "permissions": ["users.delete"], **PASSWORD},
    )
    assert r.status_code == 422, r.text
    key = (await new_key(boss))["key"]
    boss.headers["Authorization"] = f"Bearer {key}"
    assert (await boss.get(f"{API}/users/{ann.id}/deletion-preview")).status_code == 403
    assert (await delete(boss, ann)).status_code == 403


async def test_a_running_answer_is_stopped_and_streams_end(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user, bob_user = await make_user("ann"), await make_user("bob")
    bob = await client_for(bob_user)
    sid = await new_session(bob)
    await invite(bob, sid, ann_user, "write")
    fake_provider.hang_after = 1
    async with live(app) as room:
        a = await room.open(sid, await auth_headers(ann_user))
        post = room.post(sid, await auth_headers(ann_user), "a question")
        with anyio.fail_after(5):
            await post.first_delta.wait()
        r = await delete(boss, ann_user)
        assert r.status_code == 204, r.text
        await wait_closed(a)
        await wait_closed(post)
        assert names(a)[-1] == "revoked"
    # The question stays in bob's session.
    items = (await bob.get(f"{API}/sessions/{sid}/messages")).json()["items"]
    assert items[0]["content"] == "a question" and items[1]["status"] == "cancelled"


async def test_an_interrupted_deletion_leaves_a_closed_account_and_can_be_repeated(
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    general_id: str,
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user = await make_user("ann", role="editor")
    ann = await client_for(ann_user)
    did = await make_doc(ann, general_id, SECRET)
    original = user_deletion._wipe_account

    async def fails(*_: Any) -> None:
        raise RuntimeError("the database went away")

    monkeypatch.setattr(user_deletion, "_wipe_account", fails)
    with pytest.raises(RuntimeError):
        await delete(boss, ann_user)
    assert await one(db_session, "SELECT count(*) FROM documents WHERE id = :d", d=did) == 1
    assert not await one(db_session, "SELECT is_active FROM users WHERE id = :u", u=ann_user.id)
    assert (await ann.get(f"{API}/auth/me")).status_code == 401
    monkeypatch.setattr(user_deletion, "_wipe_account", original)
    assert (await delete(boss, ann_user)).status_code == 204
    assert await one(db_session, "SELECT count(*) FROM documents WHERE id = :d", d=did) == 0
    # Nobody signs in as a tombstone.
    r = await boss.post(
        f"{API}/auth/login",
        json={"username": f"deleted-{ann_user.id}", "password": DEFAULT_PASSWORD},
    )
    assert r.status_code == 401
    assert SECRET not in json.dumps([e.details for e in await audit_events(db_session)])
