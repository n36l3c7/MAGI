"""What was a deleted user's alone is kept for a while. Negative cases: in the meantime it
shows nowhere, for nobody, administrators included, except as a list of titles, sizes and
dates; only who manages users sees that list, restores or purges, and never somebody with
more rights than theirs; after the time is over nothing brings it back."""

import os
import uuid
from datetime import timedelta
from typing import Any

import anyio
import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi import cli
from magi.backup import database
from magi.casper import user_deletion
from magi.casper.clock import FakeClock
from magi.casper.models import User
from magi.casper.routes import providers
from magi.config import get_settings
from magi.melchior import storage
from tests.conftest import DEFAULT_PASSWORD, ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.helpers import (
    audit_events,
    settings_patch,
)
from tests.live_helpers import API
from tests.test_documents_visibility import probe
from tests.test_live_channel import answer_id, ask, invite, new_session
from tests.test_orchestrator_api import KERBEROS, collection
from tests.test_search import make_doc, search
from tests.test_user_deletion import PASSWORD, SECRET, code, delete, one, upload

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("fake_provider", "fake_embedder")]

DELETIONS = f"{API}/users/deletions"
IP = "203.0.113.77"
DAYS = timedelta(days=30)


async def purge(c: AsyncClient, user: User, body: Any = PASSWORD) -> Any:
    return await c.post(f"{DELETIONS}/{user.id}/purge", json=body)


async def restore(c: AsyncClient, user: User, **body: Any) -> Any:
    return await c.post(f"{DELETIONS}/{user.id}/restore", json=PASSWORD | body)


@pytest.fixture(autouse=True)
def one_person_restores(monkeypatch: pytest.MonkeyPatch) -> None:
    """What a restore brings back does not depend on how it was decided: two people are the
    subject of ``test_user_restore``."""
    monkeypatch.setattr(get_settings(), "user_restore_second_approver", False)


async def items(c: AsyncClient, user: User) -> list[dict[str, Any]]:
    r = await c.get(f"{DELETIONS}/{user.id}/items")
    assert r.status_code == 200, r.text
    found: list[dict[str, Any]] = r.json()["items"]
    assert r.json()["total"] == len(found)
    return found


async def material(ann: AsyncClient, general_id: str) -> dict[str, str]:
    """One of everything that is ann's alone, with ``SECRET`` in every text."""
    made = {
        "document": await make_doc(ann, general_id, f"{SECRET} {IP}", title=f"{SECRET} doc"),
        "trashed": await make_doc(ann, general_id, f"{SECRET} trash", title=f"{SECRET} bin"),
        "file": await upload(ann, general_id, f"{SECRET} file".encode(), "personal"),
        "session": await new_session(ann),
    }
    assert (await ann.delete(f"{API}/documents/{made['trashed']}")).status_code == 204
    note = {"body": f"{SECRET} note"}
    r = await ann.post(f"{API}/documents/{made['document']}/comments", json=note)
    assert r.status_code == 201, r.text
    await ask(ann, made["session"], f"{SECRET} question")
    r = await ann.post(
        f"{API}/session-templates", json={"name": f"{SECRET} template", "visibility": "personal"}
    )
    assert r.status_code == 201, r.text
    made["template"] = str(r.json()["id"])
    return made


async def test_what_is_kept_shows_nowhere_to_nobody(
    make_user: MakeUser,
    client_for: ClientFor,
    clock: FakeClock,
    db_session: AsyncSession,
    general_id: str,
    fake_provider: FakeProvider,
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user, bob_user = await make_user("ann", role="editor"), await make_user("bob")
    ann, bob = await client_for(ann_user), await client_for(bob_user)
    made = await material(ann, general_id)
    shared = await make_doc(ann, general_id, KERBEROS, title="Runbook", visibility="shared")
    mid = await answer_id(db_session, made["session"])
    # Shared when bob's answer was made from it, personal since.
    withdrawn = await make_doc(
        ann, general_id, f"{SECRET} zebra stripes", title=f"{SECRET} once", visibility="shared"
    )
    theirs = await new_session(bob)
    fake_provider.deltas = ["Stripes [S1]"]
    await ask(bob, theirs, "zebra stripes")
    built = await answer_id(db_session, theirs)
    r = await ann.patch(f"{API}/documents/{withdrawn}", json={"visibility": "personal"})
    assert r.status_code == 200, r.text

    before = [(await c.get(f"{API}/documents")).json()["total"] for c in (boss, bob)]
    assert (await delete(boss, ann_user)).status_code == 204
    assert (await ann.get(f"{API}/auth/me")).status_code == 401
    r = await ann.post(f"{API}/auth/login", json={"username": "ann", "password": DEFAULT_PASSWORD})
    assert r.status_code == 401
    # Still there, which is what makes the rest of this test worth something.
    for table in ("documents", "chunks", "messages", "document_comments", "session_templates"):
        sql = f"SELECT count(*) FROM {table} t WHERE t::text LIKE '%{SECRET}%'"  # noqa: S608
        assert await one(db_session, sql) > 0, table

    for c, total in zip((boss, bob), before, strict=True):
        listed = (await c.get(f"{API}/documents")).json()
        assert listed["total"] == total and [d["id"] for d in listed["items"]] == [shared]
        for doc in ("document", "trashed", "file"):
            # As for a document that never was (403: the permission is asked first).
            assert await probe(c, made[doc]) == await probe(c, str(uuid.uuid4())), doc
            assert (await c.get(f"{API}/documents/{made[doc]}")).status_code == 404
            for path in ("comments", "versions/1", "original"):
                r = await c.get(f"{API}/documents/{made[doc]}/{path}")
                assert r.status_code == 404, path
        for path in ("", "/messages", "/sources", "/export", "/summary", "/live"):
            r = await c.get(f"{API}/sessions/{made['session']}{path}")
            assert r.status_code == 404, path
        assert (await c.delete(f"{API}/sessions/{made['session']}")).status_code == 404
        assert (
            await c.get(f"{API}/sessions/{made['session']}/messages/{mid}/context")
        ).status_code == 404
        assert SECRET not in repr(await search(c, SECRET))
        assert not [i for i in await search(c, IP) if i["document_id"] != shared]
        for path, params in (
            ("documents", {"deleted": True}),
            ("documents", {"scope": "mine"}),
            ("documents", {"q": SECRET}),
            ("entities", {"type": "ip", "value": IP}),
            ("sessions", {}),
            ("sessions/search", {"q": SECRET}),
            ("session-templates", {}),
            ("notifications", {}),
        ):
            found = await c.get(f"{API}/{path}", params=params)
            assert found.status_code == 200, (path, params, found.text)
            assert SECRET not in found.text and made["document"] not in found.text, path
            assert withdrawn not in found.text, path
        if c is bob:
            for path in (
                f"sessions/{theirs}/messages/{built}/context",
                f"sessions/{theirs}/sources",
            ):
                found = await c.get(f"{API}/{path}")
                assert found.status_code == 200 and SECRET not in found.text, path
                assert withdrawn not in found.text, path
        tree = (await c.get(f"{API}/collections/{general_id}/folders")).json()
        assert tree["root_document_count"] == total
        (general,) = [
            x for x in (await c.get(f"{API}/collections")).json()["items"] if x["id"] == general_id
        ]
        assert general["document_count"] == total
    for path in ("sessions/ownerless", "share-requests", "audit", "users", "usage", "feedback"):
        found = await boss.get(f"{API}/{path}")
        assert found.status_code == 200 and SECRET not in found.text, path
        assert path == "audit" or withdrawn not in found.text, path
    assert (await boss.get(f"{API}/sessions/ownerless")).json()["total"] == 0

    # Nor does it reach a model.
    fake_provider.requests.clear()
    await ask(bob, await new_session(bob), f"{SECRET} {IP}")
    sent = "".join(m.content for m in fake_provider.requests[-1].messages[:-1])
    turn = fake_provider.requests[-1].messages[-1].content
    assert SECRET not in sent and turn.count(SECRET) == 1  # the question itself

    # The numbers for the administrators do not count it either: the event says when it goes.
    (event,) = await audit_events(db_session, "user.deleted")
    assert event.details == {
        "shared_documents": 1,
        "shared_sessions": 0,
        "shared_templates": 0,
        "comments": 0,
        "purge_at": (clock.now() + DAYS).isoformat(),
    }


async def test_who_manages_users_sees_what_is_kept_and_never_what_it_says(
    make_user: MakeUser,
    client_for: ClientFor,
    clock: FakeClock,
    db_session: AsyncSession,
    general_id: str,
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user, bob_user = await make_user("ann", role="editor"), await make_user("bob")
    ann = await client_for(ann_user)
    made = await material(ann, general_id)
    await make_doc(ann, general_id, KERBEROS, title="Runbook", visibility="shared")
    team = await new_session(ann)
    await invite(ann, team, bob_user, "read")
    assert (await boss.get(DELETIONS)).json()["total"] == 0
    assert (await delete(boss, ann_user)).status_code == 204

    page = (await boss.get(DELETIONS)).json()
    (kept,) = page["items"]
    assert page["total"] == 1 and kept["user_id"] == str(ann_user.id)
    assert (kept["username"], kept["role_name"]) == ("ann", "editor")
    assert (kept["deleted_by_name"], kept["item_count"]) == ("Test User", 5)
    assert kept["password_required"] and not kept["mfa_required"]
    assert kept["purge_at"][:10] == (clock.now() + DAYS).date().isoformat()

    found = {i["id"]: i for i in await items(boss, ann_user)}
    assert {i: f["kind"] for i, f in found.items()} == {
        made["document"]: "document",
        made["trashed"]: "document",
        made["file"]: "file",
        made["session"]: "session",
        made["template"]: "template",
    }
    assert [i for i, f in found.items() if f["trashed"]] == [made["trashed"]]
    assert found[made["document"]]["title"] == f"{SECRET} doc"
    assert found[made["document"]]["size"] == len(f"{SECRET} {IP}")
    assert found[made["file"]]["size"] == len(f"{SECRET} file")
    assert (found[made["session"]]["size"], found[made["template"]]["size"]) == (0, None)
    # What it is, and nothing else.
    for item in found.values():
        assert set(item) == {
            "id", "kind", "title", "size", "created_at", "updated_at", "trashed"
        }  # fmt: skip
    r = await boss.get(f"{DELETIONS}/{ann_user.id}/items", params={"limit": 2, "offset": 4})
    assert (len(r.json()["items"]), r.json()["total"]) == (1, 5)
    text_of = r.text + str(list(found.values()))
    for word in (IP, f"{SECRET} question", f"{SECRET} note", "Runbook"):
        assert word not in text_of
    viewed = await audit_events(db_session, "user.deletion_viewed")
    assert {(e.actor_username, e.target_id) for e in viewed} == {("boss", str(ann_user.id))}

    # Of a user who is there, or of nobody, there is nothing to see.
    for user_id in (bob_user.id, uuid.uuid4()):
        r = await boss.get(f"{DELETIONS}/{user_id}/items")
        assert (r.status_code, code(r)) == (404, "user_deletion_not_found")
        r = await boss.post(f"{DELETIONS}/{user_id}/restore", json=PASSWORD)
        assert (r.status_code, code(r)) == (404, "user_deletion_not_found")
        r = await boss.post(f"{DELETIONS}/{user_id}/purge", json=PASSWORD)
        assert (r.status_code, code(r)) == (404, "user_deletion_not_found")
    assert await one(db_session, "SELECT is_active FROM users WHERE id = :u", u=bob_user.id)


async def test_who_may_restore_and_purge(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user = await make_user("ann", role="editor")
    assert (await delete(boss, ann_user)).status_code == 204
    other = [p for p in await all_permissions(db_session) if p != "users.manage"]
    for user in (
        await make_user(role="reader"),
        await make_user(role="editor"),
        await make_user(permissions=other),
    ):
        c = await client_for(user)
        for r in (
            await c.get(DELETIONS),
            await c.get(f"{DELETIONS}/{ann_user.id}/items"),
            await restore(c, ann_user),
            await purge(c, ann_user),
        ):
            assert (r.status_code, code(r)) == (403, "permission_denied")
    # Managing users, but with less than the role the account had, or would get.
    desk = await client_for(await make_user(permissions=["users.manage"]))
    empty = await one(
        db_session, "INSERT INTO roles (name, permissions) VALUES ('bare', '{}') RETURNING id"
    )
    for r in (
        await restore(desk, ann_user),
        await restore(desk, ann_user, role_id=str(empty)),
        await purge(desk, ann_user),
        await desk.get(f"{DELETIONS}/{ann_user.id}/items"),
    ):
        assert (r.status_code, code(r)) == (403, "insufficient_privilege")
    for body, error in (({}, "invalid_password"), ({"current_password": "no"}, "invalid_password")):
        r = await purge(boss, ann_user, body)
        assert (r.status_code, code(r)) == (403, error)
        r = await boss.post(f"{DELETIONS}/{ann_user.id}/restore", json=body)
        assert (r.status_code, code(r)) == (403, error)
    mfa = await client_for(await make_user("mfa", role="admin", mfa=True))
    r = await restore(mfa, ann_user)  # a password is not enough for them
    assert (r.status_code, code(r)) == (403, "mfa_code_required")
    # Nobody chooses the password.
    assert (await restore(boss, ann_user, password="a chosen passphrase")).status_code == 422
    r = await restore(boss, ann_user, role_id=str(uuid.uuid4()))
    assert r.status_code == 422
    assert (await boss.get(DELETIONS)).json()["total"] == 1
    for action in ("user.restored", "user.purged"):
        assert await audit_events(db_session, action) == []


async def test_who_holds_less_does_not_learn_what_an_administrator_left(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, general_id: str
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    desk = await client_for(await make_user("desk", permissions=["users.manage"]))
    chief_user = await make_user("chief", role="admin")
    small_user = await make_user("small", permissions=["users.manage"])
    await make_doc(
        await client_for(chief_user), general_id, "12345", title=f"{SECRET} plan", index=False
    )
    for user in (chief_user, small_user):
        assert (await delete(boss, user)).status_code == 204
    r = await desk.get(f"{DELETIONS}/{chief_user.id}/items")
    assert (r.status_code, code(r)) == (403, "insufficient_privilege")
    assert SECRET not in r.text
    assert await audit_events(db_session, "user.deletion_viewed") == []

    async def amounts(c: AsyncClient) -> dict[str, tuple[Any, Any]]:
        found = (await c.get(DELETIONS)).json()["items"]
        return {i["username"]: (i["item_count"], i["total_bytes"]) for i in found}

    assert await amounts(desk) == {"chief": (None, None), "small": (0, 0)}
    assert await amounts(boss) == {"chief": (1, 5), "small": (0, 0)}
    assert await items(desk, small_user) == []


async def test_a_role_that_is_gone_opens_its_user_to_full_administrators_only(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, general_id: str
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    almost = [p for p in await all_permissions(db_session) if p != "audit.read"]
    lesser = [
        await client_for(await make_user(permissions=["users.manage"])),
        await client_for(await make_user(permissions=almost)),
    ]
    ann_user = await make_user("ann", role="editor")
    await make_doc(await client_for(ann_user), general_id, "x", title=SECRET, index=False)
    assert (await delete(boss, ann_user)).status_code == 204
    await db_session.execute(text("UPDATE user_deletions SET role_id = NULL"))
    await db_session.commit()
    reader = str(await one(db_session, "SELECT id FROM roles WHERE name = 'reader'"))
    for c in lesser:
        for r in (
            await c.get(f"{DELETIONS}/{ann_user.id}/items"),
            await restore(c, ann_user, role_id=reader),
            await purge(c, ann_user),
        ):
            assert (r.status_code, code(r)) == (403, "insufficient_privilege")
            assert SECRET not in r.text
        (kept,) = (await c.get(DELETIONS)).json()["items"]
        assert (kept["item_count"], kept["total_bytes"]) == (None, None)
    assert len(await items(boss, ann_user)) == 1
    assert (await restore(boss, ann_user, role_id=reader)).status_code == 200


async def all_permissions(db: AsyncSession) -> list[str]:
    found = await db.execute(text("SELECT unnest(permissions) FROM roles WHERE name = 'admin'"))
    await db.commit()
    return [str(p) for p in found.scalars()]


async def test_a_restored_user_finds_what_was_theirs(
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    api_client: AsyncClient,
    general_id: str,
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user, bob_user = await make_user("ann", role="editor", mfa=True), await make_user("bob")
    cid_user = await make_user("cid")
    ann, bob = await client_for(ann_user), await client_for(bob_user)
    made = await material(ann, general_id)
    label = await ann.post(f"{API}/session-labels", json={"name": "mine"})
    assert label.status_code in (200, 201), label.text
    passed, left = await new_session(ann), await new_session(ann)
    await ask(ann, left, "a team question")
    await invite(ann, passed, bob_user, "write")
    await invite(ann, left, cid_user, "read")
    guest = await new_session(bob)
    await invite(bob, guest, ann_user, "write")
    assert (await delete(boss, ann_user)).status_code == 204

    r = await restore(boss, ann_user)
    assert r.status_code == 200, r.text
    back_out, temporary = r.json()["user"], r.json()["temporary_password"]
    assert r.headers["Cache-Control"] == "no-store"
    assert (back_out["id"], back_out["username"]) == (str(ann_user.id), "ann")
    assert back_out["is_active"] and back_out["must_change_password"]
    assert (await boss.get(DELETIONS)).json()["total"] == 0
    assert (await boss.get(f"{DELETIONS}/{ann_user.id}/items")).status_code == 404
    (event,) = await audit_events(db_session, "user.restored")
    assert (event.actor_username, event.target_id) == ("boss", str(ann_user.id))
    assert event.details == {"username": "ann", "role": "editor"}
    assert (await ann.get(f"{API}/auth/me")).status_code == 401  # old logins stay closed

    # The old password is not hers any more; the new one only opens the change of password.
    login = f"{API}/auth/login"
    r = await api_client.post(login, json={"username": "ann", "password": DEFAULT_PASSWORD})
    assert r.status_code == 401
    r = await api_client.post(login, json={"username": "ann", "password": temporary})
    assert r.status_code == 200, r.text
    mfa = "SELECT count(*) FROM users WHERE id = :u AND totp_secret_encrypted IS NOT NULL"
    assert await one(db_session, mfa, u=ann_user.id) == 0
    await db_session.execute(
        text("UPDATE users SET must_change_password = false WHERE id = :u"), {"u": ann_user.id}
    )
    await db_session.commit()
    back_user = await db_session.get(User, ann_user.id, populate_existing=True)
    assert back_user is not None
    back = await client_for(back_user)

    listed = (await back.get(f"{API}/documents", params={"scope": "mine"})).json()
    assert {d["id"] for d in listed["items"]} == {made["document"], made["file"]}
    assert made["document"] in {i["document_id"] for i in await search(back, IP)}
    r = await back.get(f"{API}/documents/{made['file']}/original")
    assert (r.status_code, r.content) == (200, f"{SECRET} file".encode())
    r = await back.post(f"{API}/documents/{made['trashed']}/restore")
    assert r.status_code == 200, r.text
    r = await back.get(f"{API}/documents/{made['document']}/comments")
    assert [c["body"] for c in r.json()["items"]] == [f"{SECRET} note"]
    messages = (await back.get(f"{API}/sessions/{made['session']}/messages")).json()["items"]
    assert messages[0]["content"] == f"{SECRET} question" and messages[1]["content"]
    assert SECRET in (await back.get(f"{API}/session-templates")).text
    assert "mine" in (await back.get(f"{API}/session-labels")).text

    # What passed to somebody is theirs; what nobody took is hers again, archived.
    owner = "SELECT owner_id FROM sessions WHERE id = :s"
    assert await one(db_session, owner, s=passed) == bob_user.id
    assert (await back.get(f"{API}/sessions/{passed}")).status_code == 404
    assert (await back.get(f"{API}/sessions/{guest}")).status_code == 404
    r = await back.get(f"{API}/sessions/{left}")
    assert r.status_code == 200 and r.json()["archived_at"] is not None
    assert (await boss.get(f"{API}/sessions/ownerless")).json()["total"] == 0
    # For the others hers is as invisible as ever.
    for c in (boss, bob):
        assert (await c.get(f"{API}/documents/{made['document']}")).status_code == 404
    # And a sweep has nothing to say about her.
    await user_deletion.sweep()
    assert (await back.get(f"{API}/documents/{made['document']}")).status_code == 200


async def test_the_name_may_be_somebody_elses_by_now(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user = await make_user("ann")
    assert (await delete(boss, ann_user)).status_code == 204
    await make_user("ann")  # the name was free
    r = await restore(boss, ann_user)
    assert (r.status_code, code(r)) == (409, "username_taken")
    r = await restore(boss, ann_user, username="Boss")
    assert (r.status_code, code(r)) == (409, "username_taken")
    r = await restore(boss, ann_user, username="ann-2")
    assert r.status_code == 200 and r.json()["user"]["username"] == "ann-2"

    # A role that is gone: a new one has to be named.
    role = await one(
        db_session, "INSERT INTO roles (name, permissions) VALUES ('temp', '{}') RETURNING id"
    )
    r = await boss.patch(f"{API}/users/{ann_user.id}", json={"role_id": str(role)})
    assert r.status_code == 200, r.text
    assert (await delete(boss, ann_user)).status_code == 204
    r = await boss.delete(f"{API}/roles/{role}")
    if r.status_code == 204:
        assert (await restore(boss, ann_user)).status_code == 422
        reader = await one(db_session, "SELECT id FROM roles WHERE name = 'reader'")
        r = await restore(boss, ann_user, role_id=str(reader))
        assert r.status_code == 200, r.text
        details = [e.details for e in await audit_events(db_session, "user.restored")]
        assert {"username": "ann-2", "role": "reader", "previous_role": None} in details
    bob_user = await make_user("bob", role="editor")
    assert (await delete(boss, bob_user)).status_code == 204
    reader = await one(db_session, "SELECT id FROM roles WHERE name = 'reader'")
    assert (await restore(boss, bob_user, role_id=str(reader))).status_code == 200
    (event,) = [
        e
        for e in await audit_events(db_session, "user.restored")
        if e.target_id == str(bob_user.id)
    ]
    assert event.details == {"username": "bob", "role": "reader", "previous_role": "editor"}


async def gone(db: AsyncSession, ann_user: User, file_path: str) -> None:
    """Nothing of what was kept is left, in the database or on the disk."""
    for table in (
        "documents",
        "chunks",
        "document_versions",
        "document_comments",
        "sessions",
        "messages",
        "message_contexts",
        "session_templates",
        "user_deletions",
        "audit_events",
    ):
        sql = f"SELECT count(*) FROM {table} t WHERE t::text LIKE '%{SECRET}%'"  # noqa: S608
        assert await one(db, sql) == 0, table
    assert await one(db, "SELECT count(*) FROM user_deletions") == 0
    path = storage.resolve(file_path)
    assert path is None or not os.path.exists(path)  # noqa: ASYNC240
    row = "SELECT deleted_at IS NOT NULL AND NOT is_active FROM users WHERE id = :u"
    assert await one(db, row, u=ann_user.id)


async def path_of(db: AsyncSession, doc: str) -> str:
    return str(await one(db, "SELECT original_path FROM documents WHERE id = :d", d=doc))


async def test_purged_before_its_time(
    make_user: MakeUser,
    client_for: ClientFor,
    clock: FakeClock,
    db_session: AsyncSession,
    general_id: str,
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user = await make_user("ann", role="editor")
    ann = await client_for(ann_user)
    made = await material(ann, general_id)
    shared = await make_doc(ann, general_id, KERBEROS, title="Runbook", visibility="shared")
    assert (await delete(boss, ann_user)).status_code == 204
    file = await path_of(db_session, made["file"])
    # In a backup meanwhile, like what is in the trash.
    assert file in await anyio.to_thread.run_sync(database.original_paths)
    r = await purge(boss, ann_user)
    assert r.status_code == 204, r.text
    await gone(db_session, ann_user, file)
    assert (await boss.get(f"{API}/documents/{shared}")).json()["title"] == "Runbook"
    (event,) = await audit_events(db_session, "user.purged")
    assert (event.actor_username, event.target_id) == ("boss", str(ann_user.id))
    assert event.details == {"purge_at": (clock.now() + DAYS).isoformat(), "early": True}
    for r in (await purge(boss, ann_user), await restore(boss, ann_user)):
        assert (r.status_code, code(r)) == (404, "user_deletion_not_found")


async def test_purged_by_itself_when_the_time_is_over(
    make_user: MakeUser,
    client_for: ClientFor,
    clock: FakeClock,
    db_session: AsyncSession,
    general_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    boss_user = await make_user("boss", role="admin")
    boss = await client_for(boss_user)
    ann_user, bob_user = await make_user("ann", role="editor"), await make_user("bob")
    made = await material(await client_for(ann_user), general_id)
    assert (await delete(boss, ann_user)).status_code == 204
    file = await path_of(db_session, made["file"])
    # The date was fixed with the deletion: a shorter time is for the next ones.
    monkeypatch.setattr(get_settings(), "deleted_user_days", 1)
    assert (await delete(boss, bob_user)).status_code == 204
    dates = [i["purge_at"] for i in (await boss.get(DELETIONS)).json()["items"]]
    assert dates == sorted(dates) and len(dates) == 2

    await user_deletion.sweep(now=clock.now() + DAYS - timedelta(seconds=1))
    (event,) = await audit_events(db_session, "user.purged")
    assert event.target_id == str(bob_user.id)
    assert len(await items(boss, ann_user)) == 5

    # Too late for a restore, even when the sweep has not come yet.
    clock.advance(DAYS)
    boss = await client_for(boss_user)
    r = await restore(boss, ann_user)
    assert (r.status_code, code(r)) == (409, "retention_over")
    await user_deletion.sweep(now=clock.now())
    await gone(db_session, ann_user, file)
    (event,) = [
        e for e in await audit_events(db_session, "user.purged") if e.target_id == str(ann_user.id)
    ]
    assert (event.actor_id, event.actor_username) == (None, "system")
    assert event.details["early"] is False
    await user_deletion.sweep(now=clock.now())
    assert len(await audit_events(db_session, "user.purged")) == 2


async def test_a_request_to_share_ends_with_the_account(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, general_id: str
) -> None:
    """It let who decides read a personal document."""
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user = await make_user("ann", role="editor")
    ann = await client_for(ann_user)
    r = await boss.patch(f"{API}/settings", json=settings_patch({"sharing_review_required": True}))
    assert r.status_code == 200, r.text
    did = await make_doc(ann, general_id, f"{SECRET} text", title=f"{SECRET} doc")
    r = await ann.post(f"{API}/documents/{did}/share-requests", json={"note": SECRET})
    assert r.status_code == 201, r.text
    request = f"{API}/share-requests/{r.json()['id']}"
    assert SECRET in (await boss.get(request)).text
    told = "SELECT count(*) FROM notifications WHERE document_id = :d"
    assert await one(db_session, told, d=did) > 0
    assert (await delete(boss, ann_user)).status_code == 204
    for path in (request, f"{API}/share-requests", f"{API}/notifications"):
        assert SECRET not in (await boss.get(path)).text, path
    for status in ("pending", "withdrawn"):
        r = await boss.get(f"{API}/share-requests", params={"status": status})
        assert SECRET not in r.text, status
    for verdict in ("approve", "reject"):
        r = await boss.post(f"{request}/{verdict}", json={"note": "x"})
        assert r.status_code in (404, 409), r.text
    assert await one(db_session, told, d=did) == 0
    state = "SELECT visibility FROM documents WHERE id = :d"
    assert await one(db_session, state, d=did) == "personal"
    assert await one(db_session, "SELECT status FROM share_requests") == "withdrawn"
    assert len(await audit_events(db_session, "share_request.withdrawn")) == 1


async def test_a_restore_and_a_purge_at_once(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, general_id: str
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    for turn in range(4):
        user = await make_user(f"ann-{turn}")
        did = await make_doc(await client_for(user), general_id, "x", index=False)
        assert (await delete(boss, user)).status_code == 204
        got: dict[str, int] = {}

        async def run(name: str, call: Any, user: User = user, got: dict[str, int] = got) -> None:
            got[name] = (await call(boss, user)).status_code

        async with anyio.create_task_group() as tg:
            tg.start_soon(run, "restore", restore)
            tg.start_soon(run, "purge", purge)
        assert got in ({"restore": 200, "purge": 404}, {"restore": 404, "purge": 204})
        left = await one(db_session, "SELECT count(*) FROM documents WHERE id = :d", d=did)
        active = await one(db_session, "SELECT is_active FROM users WHERE id = :u", u=user.id)
        assert (left == 1) == active == (got["restore"] == 200)


async def test_a_collection_does_not_tell_what_a_deleted_user_left_in_it(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user = await make_user("ann", role="editor")
    cid = await collection(boss, "Case", ["local"])
    did = await make_doc(await client_for(ann_user), cid, "x", index=False)
    assert (await delete(boss, ann_user)).status_code == 204
    r = await boss.patch(
        f"{API}/collections/{cid}", json={"allowed_providers": ["local", "claude"]}
    )
    assert r.status_code == 200, r.text
    events = [e for e in await audit_events(db_session) if e.target_id == cid]
    assert events and did not in str([e.details for e in events])
    assert not [e for e in events for v in e.details.values() if type(v) is int and v > 0]
    # It is kept: not even an administrator removes it with its collection. The answer is
    # the one for a session of somebody else that searches it.
    r = await boss.delete(f"{API}/collections/{cid}")
    assert (r.status_code, code(r)) == (409, "collection_held")
    other = await collection(boss, "Other", ["local"])
    bob = await client_for(await make_user("bob"))
    await select_only(bob, await new_session(bob), other)
    same = await boss.delete(f"{API}/collections/{other}")
    assert (same.status_code, same.content) == (r.status_code, r.content)
    assert (await purge(boss, ann_user)).status_code == 204
    assert (await boss.delete(f"{API}/collections/{cid}")).status_code == 204


async def select_only(c: AsyncClient, sid: str, cid: str) -> None:
    r = await c.put(f"{API}/sessions/{sid}/collections", json={"collection_ids": [cid]})
    assert r.status_code == 200, r.text


async def test_kept_sessions_do_not_hold_a_collection(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user = await make_user("ann", role="editor")
    ann = await client_for(ann_user)
    cid = await collection(boss, "Case", ["local"])
    sid = await new_session(ann)
    await select_only(ann, sid, cid)
    r = await boss.delete(f"{API}/collections/{cid}")
    assert (r.status_code, code(r)) == (409, "collection_held")
    assert (await delete(boss, ann_user)).status_code == 204
    assert (await boss.delete(f"{API}/collections/{cid}")).status_code == 204
    assert await one(db_session, "SELECT count(*) FROM session_collections") == 0
    assert await one(db_session, "SELECT count(*) FROM sessions WHERE id = :s", s=sid) == 1


async def test_numbers_and_guards_leave_out_what_is_kept(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, general_id: str
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user = await make_user("ann", role="editor")
    ann = await client_for(ann_user)
    await make_doc(ann, general_id, "x", visibility="shared")
    did = await make_doc(ann, general_id, "y")
    allowed = await one(db_session, "SELECT allowed_providers[1] FROM collections LIMIT 1")
    r = await ann.patch(f"{API}/documents/{did}", json={"allowed_providers": [allowed]})
    assert r.status_code == 200, r.text
    await db_session.execute(text("UPDATE collections SET allowed_providers = '{}'"))
    await db_session.commit()
    assert await providers._named_in_allowed_lists(db_session, allowed)
    assert (await delete(boss, ann_user)).status_code == 204
    assert not await providers._named_in_allowed_lists(db_session, allowed)
    assert await cli.reindex(db_session, None) == 1
    (event,) = await audit_events(db_session, "document.reindex_requested")
    assert event.details["queued"] == 1
    # Indexed again all the same: it may come back.
    waiting = "SELECT count(*) FROM documents WHERE index_status = 'pending'"
    assert await one(db_session, waiting) == 2
