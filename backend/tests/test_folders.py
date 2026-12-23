"""Folders of a collection. Negative cases: nobody learns from a folder, its counts, a
deletion or the audit log that it holds somebody else's personal document; without
``documents.edit_shared`` nobody changes the tree; no loop, no ninth level, nothing in the
folder of another collection."""

import uuid
from typing import Any

import anyio
import pytest
from httpx import AsyncClient, Response
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from magi.melchior import folders
from tests.conftest import ClientFor, MakeUser
from tests.helpers import audit_events
from tests.test_documents_visibility import API
from tests.test_orchestrator_api import collection
from tests.test_search import make_doc

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("fake_provider", "fake_embedder")]

DOCUMENTS = f"{API}/documents"


def code(r: Response) -> tuple[int, str]:
    return r.status_code, str(r.json()["detail"]["code"])


async def folder(c: AsyncClient, cid: str, name: str, parent: str | None = None) -> str:
    r = await c.post(f"{API}/collections/{cid}/folders", json={"name": name, "parent_id": parent})
    assert r.status_code == 201, r.text
    assert r.json()["name"] == name and r.json()["parent_id"] == parent
    return str(r.json()["id"])


async def tree(c: AsyncClient, cid: str) -> dict[str, Any]:
    r = await c.get(f"{API}/collections/{cid}/folders")
    assert r.status_code == 200, r.text
    found: dict[str, Any] = r.json()
    return found


async def shape(c: AsyncClient, cid: str) -> list[tuple[int, str]]:
    return [(f["depth"], f["name"]) for f in (await tree(c, cid))["items"]]


async def counts(c: AsyncClient, cid: str) -> dict[str, tuple[int, int]]:
    found = await tree(c, cid)
    return {"": (found["root_document_count"], 0)} | {
        f["name"]: (f["document_count"], f["total_document_count"]) for f in found["items"]
    }


async def listed(c: AsyncClient, **params: Any) -> list[str]:
    r = await c.get(DOCUMENTS, params=params)
    assert r.status_code == 200, r.text
    assert r.json()["total"] == len(r.json()["items"])
    return sorted(d["title"] for d in r.json()["items"])


async def test_a_tree_is_made_renamed_moved_and_deleted(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, general_id: str
) -> None:
    c = await client_for(await make_user("ed", role="editor"))
    reports = await folder(c, general_id, "Reports")
    year = await folder(c, general_id, "2026", reports)
    await folder(c, general_id, "alpha")
    assert await shape(c, general_id) == [(1, "alpha"), (1, "Reports"), (2, "2026")]
    assert (await tree(c, general_id))["max_depth"] == 8

    # Case apart, siblings have different names; elsewhere the name is free.
    path = f"{API}/collections/{general_id}/folders"
    r = await c.post(path, json={"name": " REPORTS "})
    assert code(r) == (409, "folder_name_taken")
    r = await c.post(path, json={"name": "2026", "parent_id": reports})
    assert code(r) == (409, "folder_name_taken")
    await folder(c, general_id, "2026")
    r = await c.patch(f"{API}/folders/{year}", json={"parent_id": None})
    assert code(r) == (409, "folder_name_taken")
    # Both at once: only where it ends up counts.
    r = await c.patch(f"{API}/folders/{year}", json={"parent_id": None, "name": "2027"})
    assert r.status_code == 200, r.text
    assert (r.json()["name"], r.json()["parent_id"], r.json()["depth"]) == ("2027", None, 1)
    r = await c.patch(f"{API}/folders/{reports}", json={"name": "reports"})  # its own name
    assert r.status_code == 200 and r.json()["name"] == "reports"
    for body in ({"name": ""}, {"name": "  "}, {"name": None}, {"name": "a\x00"}, {"name": "a\nb"}):
        assert (await c.patch(f"{API}/folders/{reports}", json=body)).status_code == 422, body
    assert (await c.post(path, json={"name": "x" * 101})).status_code == 422

    assert (await c.delete(f"{API}/folders/{reports}")).status_code == 204
    assert code(await c.delete(f"{API}/folders/{reports}")) == (404, "folder_not_found")
    assert await shape(c, general_id) == [(1, "2026"), (1, "2027"), (1, "alpha")]
    unknown = uuid.uuid4()
    r = await c.get(f"{API}/collections/{unknown}/folders")
    assert code(r) == (404, "collection_not_found")
    r = await c.post(f"{API}/collections/{unknown}/folders", json={"name": "x"})
    assert code(r) == (404, "collection_not_found")

    events = [e for e in await audit_events(db_session) if e.action.startswith("folder.")]
    assert {e.actor_username for e in events} == {"ed"}
    assert sorted(e.action for e in events if e.target_id == year) == [
        "folder.created",
        "folder.moved",
        "folder.renamed",
    ]
    (gone,) = await audit_events(db_session, "folder.deleted")
    assert gone.target_type == "folder" and gone.target_id == reports
    assert gone.details == {"collection_id": general_id, "name": "reports", "parent_id": None}


async def test_no_loop_and_no_ninth_level(
    make_user: MakeUser, client_for: ClientFor, general_id: str
) -> None:
    c = await client_for(await make_user(role="editor"))
    chain: list[str] = []
    for level in range(1, folders.MAX_DEPTH + 1):
        chain.append(await folder(c, general_id, f"L{level}", chain[-1] if chain else None))
    r = await c.post(
        f"{API}/collections/{general_id}/folders", json={"name": "L9", "parent_id": chain[-1]}
    )
    assert code(r) == (422, "folder_too_deep")
    for target in (chain[0], chain[1], chain[-1]):
        r = await c.patch(f"{API}/folders/{chain[0]}", json={"parent_id": target})
        assert code(r) == (409, "folder_cycle")
    # A branch counts with all its levels.
    pair = await folder(c, general_id, "pair")
    await folder(c, general_id, "below", pair)
    r = await c.patch(f"{API}/folders/{pair}", json={"parent_id": chain[6]})
    assert code(r) == (422, "folder_too_deep")
    r = await c.patch(f"{API}/folders/{pair}", json={"parent_id": chain[5]})
    assert r.status_code == 200 and r.json()["depth"] == 7


async def test_a_collection_holds_so_many_folders(
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    general_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    boss = await client_for(await make_user(role="admin"))
    other = await collection(boss, "Other", ["local"])
    monkeypatch.setattr(folders, "MAX_FOLDERS", 2)
    first = await folder(boss, general_id, "a")
    await folder(boss, general_id, "b", first)
    path = f"{API}/collections/{general_id}/folders"
    r = await boss.post(path, json={"name": "c"})
    assert code(r) == (409, "too_many_folders")
    assert len(await audit_events(db_session, "folder.created")) == 2
    await folder(boss, other, "c")  # each collection has its own
    assert (await boss.delete(f"{API}/folders/{first}")).status_code == 204
    await folder(boss, general_id, "c")


async def test_two_moves_at_once_do_not_close_a_loop(
    make_user: MakeUser, client_for: ClientFor, general_id: str
) -> None:
    c = await client_for(await make_user(role="editor"))
    for turn in range(5):
        a = await folder(c, general_id, f"a{turn}")
        b = await folder(c, general_id, f"b{turn}")
        got: list[int] = []

        async def move(what: str, to: str, got: list[int] = got) -> None:
            r = await c.patch(f"{API}/folders/{what}", json={"parent_id": to})
            got.append(r.status_code)

        async with anyio.create_task_group() as tg:
            tg.start_soon(move, a, b)
            tg.start_soon(move, b, a)
        assert sorted(got) == [200, 409]


async def test_only_who_edits_shared_documents_changes_folders(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, general_id: str
) -> None:
    editor = await client_for(await make_user(role="editor"))
    fid = await folder(editor, general_id, "Team")
    everything = [
        str(p)
        for p in (
            await db_session.execute(
                text("SELECT unnest(permissions) FROM roles WHERE name = 'admin'")
            )
        ).scalars()
    ]
    await db_session.commit()
    others = [
        await make_user(role="reader"),
        await make_user(permissions=[p for p in everything if p != "documents.edit_shared"]),
    ]
    for user in others:
        c = await client_for(user)
        for r in (
            await c.post(f"{API}/collections/{general_id}/folders", json={"name": "mine"}),
            await c.patch(f"{API}/folders/{fid}", json={"name": "mine"}),
            await c.patch(f"{API}/folders/{fid}", json={"parent_id": None}),
            await c.delete(f"{API}/folders/{fid}"),
        ):
            assert code(r) == (403, "permission_denied")
        assert await shape(c, general_id) == [(1, "Team")]
    # The permission, not the name of the role.
    c = await client_for(await make_user(permissions=["documents.edit_shared"]))
    assert (await c.patch(f"{API}/folders/{fid}", json={"name": "Ours"})).status_code == 200


async def test_a_document_goes_into_a_folder_without_a_new_index(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, general_id: str
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    c = await client_for(await make_user("ed", role="editor"))
    top = await folder(c, general_id, "Top")
    sub = await folder(c, general_id, "Sub", top)
    did = await make_doc(c, general_id, "text", title="one", visibility="shared")
    await make_doc(c, general_id, "text", title="two", folder_id=sub, index=False)
    r = await c.post(
        f"{DOCUMENTS}/import",
        data={"collection_id": general_id, "folder_id": top},
        files={"file": ("three.txt", b"three", "text/plain")},
    )
    assert r.status_code == 201 and r.json()["folder_id"] == top
    (imported,) = await audit_events(db_session, "document.imported")
    assert imported.details["folder_id"] == top
    created = await audit_events(db_session, "document.created")
    assert {e.details["folder_id"] for e in created} == {None, sub}

    before = (await c.get(f"{DOCUMENTS}/{did}")).json()
    assert before["folder_id"] is None and before["index_status"] == "ready"
    r = await c.patch(f"{DOCUMENTS}/{did}", json={"folder_id": top})
    assert r.status_code == 200, r.text
    after = r.json()
    assert after["folder_id"] == top
    for same in ("index_status", "current_version_id", "current_version", "collection_id"):
        assert after[same] == before[same]
    (event,) = await audit_events(db_session, "document.metadata_updated")
    assert event.details["changed"] == ["folder_id"]
    assert event.details["before"] == {"folder_id": None}
    assert event.details["after"] == {"folder_id": top}

    assert await listed(c, folder_id=top) == ["one", "three"]  # not what is below
    assert await listed(c, folder_id=sub) == ["two"]
    assert await listed(c, collection_id=general_id, folder_id="root") == []
    assert await listed(c, collection_id=general_id) == ["one", "three", "two"]
    assert await listed(c, folder_id=str(uuid.uuid4())) == []
    assert (await c.get(DOCUMENTS, params={"folder_id": "nowhere"})).status_code == 422
    assert await counts(c, general_id) == {"": (0, 0), "Top": (2, 3), "Sub": (1, 1)}

    # Never in the folder of another collection, nor in one that is not there.
    other = await collection(boss, "Other", ["local"])
    foreign = await folder(c, other, "Foreign")
    for fid in (foreign, str(uuid.uuid4())):
        r = await c.patch(f"{DOCUMENTS}/{did}", json={"folder_id": fid})
        assert code(r) == (422, "folder_not_found")
        body = {"title": "x", "collection_id": general_id, "folder_id": fid}
        assert code(await c.post(DOCUMENTS, json=body)) == (422, "folder_not_found")
        r = await c.post(
            f"{DOCUMENTS}/import",
            data={"collection_id": general_id, "folder_id": fid},
            files={"file": ("x.txt", b"x", "text/plain")},
        )
        assert code(r) == (422, "folder_not_found")
        r = await c.patch(f"{API}/folders/{top}", json={"parent_id": fid})
        assert code(r) == (404, "folder_not_found")
    with pytest.raises(DBAPIError, match="fk_documents_folder"):
        await db_session.execute(
            text("UPDATE documents SET folder_id = :f WHERE id = :d"), {"f": foreign, "d": did}
        )
    await db_session.rollback()

    # Another collection: out of the folder, or straight into one of its own.
    r = await c.patch(f"{DOCUMENTS}/{did}", json={"collection_id": other})
    assert r.status_code == 200 and r.json()["folder_id"] is None
    changed = [
        e.details["changed"] for e in await audit_events(db_session, "document.metadata_updated")
    ]
    assert sorted(changed) == [["collection_id", "folder_id"], ["folder_id"]]
    r = await c.patch(f"{DOCUMENTS}/{did}", json={"collection_id": general_id, "folder_id": sub})
    assert r.status_code == 200 and r.json()["folder_id"] == sub
    r = await c.patch(f"{DOCUMENTS}/{did}", json={"folder_id": None})
    assert r.status_code == 200 and r.json()["folder_id"] is None


async def test_only_who_may_edit_a_document_moves_it(
    make_user: MakeUser, client_for: ClientFor, general_id: str
) -> None:
    editor = await client_for(await make_user(role="editor"))
    reader = await client_for(await make_user(role="reader"))
    fid = await folder(editor, general_id, "Team")
    shared = await make_doc(editor, general_id, "x", visibility="shared")
    r = await reader.patch(f"{DOCUMENTS}/{shared}", json={"folder_id": fid})
    assert code(r) == (403, "permission_denied")
    # Their own, a reader may put wherever the team has a place for it.
    mine = await make_doc(reader, general_id, "x")
    r = await reader.patch(f"{DOCUMENTS}/{mine}", json={"folder_id": fid})
    assert r.status_code == 200 and r.json()["folder_id"] == fid
    r = await editor.patch(f"{DOCUMENTS}/{mine}", json={"folder_id": None})
    assert code(r) == (404, "document_not_found")


async def test_a_folder_never_tells_of_somebody_elses_personal_document(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, general_id: str
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    editor = await client_for(await make_user("ed", role="editor"))
    ann = await client_for(await make_user("ann"))
    outer, bare = (
        await folder(editor, general_id, "Outer"),
        await folder(editor, general_id, "Bare"),
    )
    inner = await folder(editor, general_id, "Inner", outer)
    await make_doc(editor, general_id, "x", title="team", visibility="shared", folder_id=inner)
    did = await make_doc(ann, general_id, "x", title="hers", folder_id=inner)
    trashed = await make_doc(ann, general_id, "x", title="binned", folder_id=inner)
    assert (await ann.delete(f"{DOCUMENTS}/{trashed}")).status_code == 204

    assert await counts(ann, general_id) == {
        "": (0, 0), "Outer": (0, 2), "Inner": (2, 2), "Bare": (0, 0)
    }  # fmt: skip
    for c in (boss, editor):
        assert await counts(c, general_id) == {
            "": (0, 0), "Outer": (0, 1), "Inner": (1, 1), "Bare": (0, 0)
        }  # fmt: skip
        assert await listed(c, folder_id=inner) == ["team"]
        assert await listed(c, folder_id=inner, deleted=True) == []
        # What she did with it is not in the log for them either.
        assert did not in (await boss.get(f"{API}/audit", params={"limit": 200})).text

    # The same answer for a folder with something hidden in it and for an empty one.
    replies = [await editor.delete(f"{API}/folders/{f}") for f in (inner, bare)]
    assert [(r.status_code, r.content) for r in replies] == [(204, b"")] * 2
    events = await audit_events(db_session, "folder.deleted")
    assert [set(e.details) for e in events] == [{"collection_id", "name", "parent_id"}] * 2
    # Hers went to the parent with the rest, the one in the trash too.
    for doc, title in ((did, "hers"), (trashed, "binned")):
        shown = (await ann.get(f"{DOCUMENTS}/{doc}")).json()
        assert (shown["title"], shown["folder_id"]) == (title, outer)
    assert (await editor.delete(f"{API}/folders/{outer}")).status_code == 204
    r = await ann.post(f"{DOCUMENTS}/{trashed}/restore")
    assert r.status_code == 200 and r.json()["folder_id"] is None
    assert await listed(ann, collection_id=general_id, folder_id="root") == [
        "binned", "hers", "team"
    ]  # fmt: skip


async def test_sub_folders_of_a_deleted_folder_find_a_free_name(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, general_id: str
) -> None:
    c = await client_for(await make_user(role="editor"))
    outer = await folder(c, general_id, "Logs")
    await folder(c, general_id, "Notes")
    await folder(c, general_id, "Notes (2)")
    await folder(c, general_id, "logs", outer)  # takes the place of the one deleted
    clash = await folder(c, general_id, "NOTES", outer)
    await folder(c, general_id, "Deep", clash)
    assert (await c.delete(f"{API}/folders/{outer}")).status_code == 204
    assert await shape(c, general_id) == [
        (1, "logs"),
        (1, "Notes"),
        (1, "Notes (2)"),
        (1, "NOTES (3)"),
        (2, "Deep"),
    ]
    (renamed,) = await audit_events(db_session, "folder.renamed")
    assert renamed.target_id == clash
    assert (renamed.details["before"], renamed.details["after"]) == ("NOTES", "NOTES (3)")


async def test_a_document_put_in_a_folder_being_deleted(
    make_user: MakeUser, client_for: ClientFor, general_id: str
) -> None:
    c = await client_for(await make_user(role="editor"))
    did = await make_doc(c, general_id, "x")
    for turn in range(5):
        fid = await folder(c, general_id, f"F{turn}")
        got: dict[str, int] = {}

        async def put(fid: str = fid, got: dict[str, int] = got) -> None:
            r = await c.patch(f"{DOCUMENTS}/{did}", json={"folder_id": fid})
            got["put"] = r.status_code

        async def drop(fid: str = fid, got: dict[str, int] = got) -> None:
            got["drop"] = (await c.delete(f"{API}/folders/{fid}")).status_code

        async with anyio.create_task_group() as tg:
            tg.start_soon(put)
            tg.start_soon(drop)
        assert got["drop"] == 204 and got["put"] in (200, 422)
        assert (await c.get(f"{DOCUMENTS}/{did}")).json()["folder_id"] is None


async def test_folders_and_their_collection(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    old = await collection(boss, "Old", ["local"])
    top = await folder(boss, old, "Top")
    await folder(boss, old, "Sub", top)
    r = await boss.patch(f"{API}/collections/{old}", json={"archived": True})
    assert r.status_code == 200, r.text
    r = await boss.post(f"{API}/collections/{old}/folders", json={"name": "New"})
    assert code(r) == (409, "collection_archived")
    # Folders do not make a collection full, and go with it.
    assert (await boss.delete(f"{API}/collections/{old}")).status_code == 204
    left = await db_session.execute(text("SELECT count(*) FROM folders"))
    assert left.scalar_one() == 0
