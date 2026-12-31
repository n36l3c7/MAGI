"""One action on several documents (``POST /documents/bulk``): each one is handled as its
own route would handle it for the caller."""

import asyncio
import uuid
from typing import Any

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import delete as sql_delete
from sqlalchemy import text, update
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import live
from magi.casper.models import AuditEvent, LoginSession, Role
from magi.casper.routes import documents
from tests.conftest import ClientFor, MakeUser
from tests.helpers import (
    audit_events,
    settings_patch,
)

pytestmark = pytest.mark.integration

API = "/api/v1"


async def create(c: AsyncClient, collection_id: str, **extra: Any) -> str:
    body = {"title": "Doc", "collection_id": collection_id, "content": "body", **extra}
    r = await c.post(f"{API}/documents", json=body)
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


async def bulk(c: AsyncClient, ids: list[str], action: str, **fields: Any) -> Response:
    return await c.post(f"{API}/documents/bulk", json={"ids": ids, "action": action, **fields})


async def done(c: AsyncClient, ids: list[str], action: str, **fields: Any) -> dict[str, Any]:
    r = await bulk(c, ids, action, **fields)
    assert r.status_code == 200, r.text
    out: dict[str, Any] = r.json()
    assert [x["id"] for x in out["results"]] == ids
    return out


def statuses(out: dict[str, Any]) -> list[tuple[str, str | None]]:
    return [(x["status"], x.get("code")) for x in out["results"]]


async def doc(c: AsyncClient, doc_id: str) -> dict[str, Any]:
    r = await c.get(f"{API}/documents/{doc_id}")
    assert r.status_code == 200, r.text
    out: dict[str, Any] = r.json()
    return out


async def collection(c: AsyncClient, name: str, providers: list[str]) -> str:
    r = await c.post(f"{API}/collections", json={"name": name, "allowed_providers": providers})
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


async def folder(c: AsyncClient, collection_id: str, name: str) -> str:
    r = await c.post(f"{API}/collections/{collection_id}/folders", json={"name": name})
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


async def test_every_action_on_own_and_shared_documents(
    make_user: MakeUser, client_for: ClientFor, general_id: str, db_session: AsyncSession
) -> None:
    admin = await client_for(await make_user(role="admin"))
    editor = await client_for(await make_user(role="editor"))
    other = await collection(admin, "Other", [])
    target = await folder(admin, other, "Here")
    mine = await create(editor, general_id, tags=["a"])
    shared = await create(admin, general_id, visibility="shared", tags=["b"])
    ids = [mine, shared]

    out = await done(editor, ids, "move", collection_id=other, folder_id=target)
    assert (out["done"], out["failed"]) == (2, 0)
    assert (await doc(editor, shared))["folder_id"] == target
    out = await done(editor, ids, "move", folder_id=target)
    assert statuses(out) == [("unchanged", None)] * 2 and out["done"] == 0
    out = await done(editor, ids, "move", folder_id=None)
    assert out["done"] == 2 and (await doc(editor, mine))["folder_id"] is None

    out = await done(editor, ids, "tag", add=["new"], remove=["a", "b"])
    assert out["done"] == 2
    assert (await doc(editor, mine))["tags"] == ["new"]
    assert (await done(editor, ids, "tag", add=["new"]))["done"] == 0

    assert (await done(editor, ids, "set_tlp", tlp="green"))["done"] == 2
    assert (await doc(editor, shared))["tlp"] == "green"
    assert statuses(await done(editor, ids, "set_tlp", tlp="green")) == [("unchanged", None)] * 2

    out = await done(editor, ids, "set_visibility", visibility="shared")
    assert statuses(out) == [("done", None), ("unchanged", None)]

    out = await done(editor, ids, "delete")
    assert out["done"] == 2
    assert (await doc(editor, mine))["deleted_at"] is not None
    assert statuses(await done(editor, ids, "delete")) == [("not_found", "document_not_found")] * 2
    assert (await done(editor, ids, "restore"))["done"] == 2
    assert (await doc(editor, mine))["deleted_at"] is None
    assert statuses(await done(editor, [mine], "restore")) == [("not_found", "document_not_found")]


async def test_mixed_batch_and_one_bulk_id(
    make_user: MakeUser, client_for: ClientFor, general_id: str, db_session: AsyncSession
) -> None:
    author = await client_for(await make_user(role="editor"))
    editor = await client_for(await make_user(role="editor"))
    theirs = await create(author, general_id, visibility="shared")
    hidden = await create(author, general_id)
    mine = await create(editor, general_id)
    same = await create(editor, general_id, visibility="shared")

    out = await done(editor, [theirs, hidden, mine, same], "set_visibility", visibility="shared")
    assert statuses(out) == [
        ("unchanged", None),
        ("not_found", "document_not_found"),
        ("done", None),
        ("unchanged", None),
    ]
    assert (out["done"], out["failed"]) == (1, 1)
    out = await done(editor, [theirs, mine], "set_visibility", visibility="personal")
    assert statuses(out) == [("refused", "permission_denied"), ("done", None)]
    assert (await doc(author, theirs))["visibility"] == "shared"

    await done(editor, [theirs, same], "set_tlp", tlp="red")
    events = [
        e
        for e in await audit_events(db_session, "document.metadata_updated")
        if "bulk_id" in e.details
    ]
    assert sorted(str(e.target_id) for e in events if e.details["changed"] == ["tlp"]) == sorted(
        [theirs, same]
    )
    assert len({e.details["bulk_id"] for e in events}) == 1
    visibility = await audit_events(db_session, "document.visibility_changed")
    assert len({e.details["bulk_id"] for e in visibility}) == 2
    assert {e.target_id for e in visibility} == {mine}


@pytest.mark.parametrize("role", ["editor", "admin"])
async def test_another_users_personal_document_is_like_a_missing_one(
    role: str,
    make_user: MakeUser,
    client_for: ClientFor,
    general_id: str,
    db_session: AsyncSession,
) -> None:
    author = await client_for(await make_user(role="editor"))
    caller = await client_for(await make_user(role=role))
    hidden = await create(author, general_id, tags=["keep"])
    trashed = await create(author, general_id)
    assert (await author.delete(f"{API}/documents/{trashed}")).status_code == 204
    random_id = str(uuid.uuid4())
    before = await doc(author, hidden)
    events = len(await audit_events(db_session))

    actions: list[tuple[str, dict[str, Any]]] = [
        ("move", {"folder_id": None}),
        ("tag", {"add": ["x"]}),
        ("set_tlp", {"tlp": "clear"}),
        ("set_visibility", {"visibility": "shared"}),
        ("delete", {}),
        ("restore", {}),
        ("move", {"collection_id": general_id}),
        ("move", {"collection_id": str(uuid.uuid4())}),
    ]
    for action, fields in actions:
        for target in (hidden, trashed):
            real = await bulk(caller, [target], action, **fields)
            fake = await bulk(caller, [random_id], action, **fields)
            assert real.status_code == fake.status_code
            assert real.content.replace(target.encode(), random_id.encode()) == fake.content
            if real.status_code == 200:
                assert real.json()["results"][0]["status"] == "not_found"
            else:
                assert real.status_code == 422

    assert await doc(author, hidden) == before
    assert (await doc(author, trashed))["deleted_at"] is not None
    assert len(await audit_events(db_session)) == events


async def test_permissions_and_sharing_rules(
    make_user: MakeUser, client_for: ClientFor, general_id: str
) -> None:
    admin = await client_for(await make_user(role="admin"))
    reader = await client_for(await make_user(permissions=["documents.read_shared"]))
    writer = await client_for(
        await make_user(permissions=["documents.read_shared", "documents.write_own"])
    )
    shared = await create(admin, general_id, visibility="shared")
    own = await create(writer, general_id)

    # As the single route: no edit permission at all is refused as a whole.
    r = await bulk(reader, [shared], "delete")
    assert r.status_code == 403 and r.json()["detail"]["code"] == "permission_denied"

    assert statuses(await done(writer, [shared, own], "delete")) == [
        ("refused", "permission_denied"),
        ("done", None),
    ]
    assert (await done(writer, [own], "restore"))["done"] == 1
    out = await done(writer, [own], "set_visibility", visibility="shared")
    assert statuses(out) == [("refused", "permission_denied")]
    assert (await doc(writer, own))["visibility"] == "personal"

    assert (
        await admin.patch(f"{API}/settings", json=settings_patch({"sharing_review_required": True}))
    ).status_code == 200
    editor = await client_for(await make_user(role="editor"))
    draft = await create(editor, general_id)
    out = await done(editor, [draft], "set_visibility", visibility="shared")
    assert statuses(out) == [("refused", "sharing_review_required")]


async def test_destinations(make_user: MakeUser, client_for: ClientFor, general_id: str) -> None:
    admin = await client_for(await make_user(role="admin"))
    editor = await client_for(await make_user(role="editor"))
    narrow = await collection(admin, "Narrow", [])
    inside = await folder(admin, narrow, "Inside")
    mine = await create(editor, general_id)

    for fields, code in (
        ({"collection_id": str(uuid.uuid4())}, "collection_not_found"),
        ({"folder_id": str(uuid.uuid4())}, "folder_not_found"),
        ({"collection_id": general_id, "folder_id": inside}, "folder_not_found"),
    ):
        r = await bulk(editor, [mine], "move", **fields)
        assert r.status_code == 422 and r.json()["detail"]["code"] == code
    # A folder of another collection than the document's: refused for that document.
    assert statuses(await done(editor, [mine], "move", folder_id=inside)) == [
        ("refused", "folder_not_found")
    ]
    assert (await admin.patch(f"{API}/collections/{narrow}", json={"archived": True})).is_success
    out = await done(editor, [mine], "move", collection_id=narrow)
    assert statuses(out) == [("refused", "collection_archived")]
    assert (await doc(editor, mine))["collection_id"] == general_id


async def test_a_database_error_at_flush_leaves_the_item_untouched(
    make_user: MakeUser, client_for: ClientFor, general_id: str, db_session: AsyncSession
) -> None:
    editor = await client_for(await make_user(role="editor"))
    ids = [await create(editor, general_id, title=title) for title in ("first", "boom", "last")]
    await db_session.execute(
        text(
            "CREATE FUNCTION bulk_test_boom() RETURNS trigger LANGUAGE plpgsql "
            "AS $$ BEGIN RAISE EXCEPTION 'boom'; END $$"
        )
    )
    await db_session.execute(
        text(
            "CREATE TRIGGER bulk_test_boom BEFORE UPDATE ON documents FOR EACH ROW "
            "WHEN (OLD.title = 'boom') EXECUTE FUNCTION bulk_test_boom()"
        )
    )
    await db_session.commit()
    try:
        out = await done(editor, ids, "set_tlp", tlp="red")
    finally:
        await db_session.execute(text("DROP FUNCTION bulk_test_boom() CASCADE"))
        await db_session.commit()
    assert statuses(out) == [("done", None), ("refused", "update_failed"), ("done", None)]
    assert [(await doc(editor, i))["tlp"] for i in ids] == ["red", "amber", "red"]
    events = await audit_events(db_session, "document.metadata_updated")
    assert {e.target_id for e in events} == {ids[0], ids[2]}


@pytest.mark.parametrize(
    ("loses", "expected"),
    [
        # Only the right on shared documents of others: the own one is still theirs.
        ("edit_shared", [("done", None), ("refused", "permission_denied"), ("done", None)]),
        ("all", [("done", None)] + [("refused", "permission_denied")] * 2),
        ("login", [("done", None)] + [("refused", "not_authenticated")] * 2),
    ],
)
async def test_rights_lost_during_the_batch(
    loses: str,
    expected: list[tuple[str, str | None]],
    make_user: MakeUser,
    client_for: ClientFor,
    general_id: str,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    admin = await client_for(await make_user(role="admin"))
    rights = ["documents.read_shared", "documents.write_own", "documents.edit_shared"]
    user = await make_user(permissions=rights)
    caller = await client_for(user)
    ids = [
        await create(caller, general_id),
        await create(admin, general_id, visibility="shared"),
        await create(caller, general_id),
    ]
    delete = documents._delete

    async def revoke_then_delete(db: AsyncSession, ctx: Any, document: Any) -> None:
        if str(document.id) == ids[0]:
            if loses == "login":
                await db_session.execute(
                    sql_delete(LoginSession).where(LoginSession.user_id == user.id)
                )
            else:
                kept = rights[:2] if loses == "edit_shared" else rights[:1]
                await db_session.execute(
                    update(Role).where(Role.id == user.role_id).values(permissions=kept)
                )
            await db_session.commit()
        await delete(db, ctx, document)

    monkeypatch.setattr(documents, "_delete", revoke_then_delete)
    out = await done(caller, ids, "delete")
    assert statuses(out) == expected
    deleted = await audit_events(db_session, "document.deleted")
    assert {e.target_id for e in deleted} == {
        i for i, (status, _) in zip(ids, expected, strict=True) if status == "done"
    }


@pytest.mark.parametrize(
    ("action", "fields", "rechecks"),
    [("tag", {"add": ["x"]}, 1), ("set_tlp", {"tlp": "red"}, 1), ("delete", {}, 0)],
)
async def test_running_answers_are_checked_once_for_a_batch(
    action: str,
    fields: dict[str, Any],
    rechecks: int,
    make_user: MakeUser,
    client_for: ClientFor,
    general_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    editor = await client_for(await make_user(role="editor"))
    ids = [await create(editor, general_id) for _ in range(50)]
    calls: list[None] = []
    monkeypatch.setattr(live.hub, "recheck_answers", lambda **_: calls.append(None))
    assert (await done(editor, ids, action, **fields))["done"] == 50
    assert len(calls) == rechecks


async def test_nul_in_a_tag_is_refused_by_both_routes(
    make_user: MakeUser, client_for: ClientFor, general_id: str
) -> None:
    editor = await client_for(await make_user(role="editor"))
    did = await create(editor, general_id)
    assert (
        await editor.patch(f"{API}/documents/{did}", json={"tags": ["a\x00b"]})
    ).status_code == 422
    for field in ("add", "remove"):
        r = await bulk(editor, [did], "tag", **{field: ["a\x00b"]})
        assert r.status_code == 422, r.text
    assert (await doc(editor, did))["tags"] == []


async def test_a_tag_change_starts_from_what_was_committed_meanwhile(
    make_user: MakeUser, client_for: ClientFor, general_id: str, db_session: AsyncSession
) -> None:
    editor = await client_for(await make_user(role="editor"))
    did = await create(editor, general_id)
    # Somebody else holds the document and is about to tag it.
    await db_session.execute(
        text("UPDATE documents SET tags = ARRAY['theirs'] WHERE id = :id"), {"id": did}
    )
    waiting = asyncio.create_task(done(editor, [did], "tag", add=["mine"]))
    await asyncio.sleep(0.5)
    assert not waiting.done()
    await db_session.commit()
    assert (await waiting)["done"] == 1
    assert (await doc(editor, did))["tags"] == ["theirs", "mine"]


async def test_concurrent_changes_of_one_document_lose_nothing(
    make_user: MakeUser, client_for: ClientFor, general_id: str
) -> None:
    editor = await client_for(await make_user(role="editor"))
    did = await create(editor, general_id)
    await asyncio.gather(*(done(editor, [did], "tag", add=[f"t{n}"]) for n in range(5)))
    assert sorted((await doc(editor, did))["tags"]) == [f"t{n}" for n in range(5)]
    _, patched = await asyncio.gather(
        done(editor, [did], "tag", add=["late"]),
        editor.patch(f"{API}/documents/{did}", json={"title": "Renamed"}),
    )
    assert patched.status_code == 200
    after = await doc(editor, did)
    assert after["title"] == "Renamed" and "late" in after["tags"] and len(after["tags"]) == 6


@pytest.mark.parametrize("may_edit_shared", [True, False])
async def test_restoring_another_users_shared_document(
    may_edit_shared: bool, make_user: MakeUser, client_for: ClientFor, general_id: str
) -> None:
    author = await client_for(await make_user(role="editor"))
    rights = ["documents.read_shared", "documents.write_own"]
    if may_edit_shared:
        rights.append("documents.edit_shared")
    caller = await client_for(await make_user(permissions=rights))
    ids = [await create(author, general_id, visibility="shared") for _ in range(2)]
    for did in ids:
        assert (await author.delete(f"{API}/documents/{did}")).status_code == 204
    single = await caller.post(f"{API}/documents/{ids[0]}/restore")
    out = await done(caller, [ids[1]], "restore")
    if may_edit_shared:
        assert single.status_code == 200 and statuses(out) == [("done", None)]
    else:
        assert single.status_code == 404
        assert statuses(out) == [("not_found", "document_not_found")]
    for did in ids:
        assert ((await doc(author, did))["deleted_at"] is None) is may_edit_shared


async def test_audit_details_are_those_of_the_single_route(
    make_user: MakeUser, client_for: ClientFor, general_id: str, db_session: AsyncSession
) -> None:
    admin = await client_for(await make_user(role="admin"))
    other = await collection(admin, "Other", [])
    editor = await client_for(await make_user(role="editor"))
    single, many = await create(editor, general_id), await create(editor, general_id)
    url = f"{API}/documents/{single}"
    steps: list[tuple[str, dict[str, Any], dict[str, Any]]] = [
        ("move", {"collection_id": other}, {"collection_id": other}),
        ("tag", {"add": ["a"]}, {"tags": ["a"]}),
        ("set_tlp", {"tlp": "red"}, {"tlp": "red"}),
        ("set_visibility", {"visibility": "shared"}, {"visibility": "shared"}),
        ("delete", {}, {}),
        ("restore", {}, {}),
    ]
    for action, fields, patch in steps:
        if action == "delete":
            assert (await editor.delete(url)).status_code == 204
        elif action == "restore":
            assert (await editor.post(f"{url}/restore")).status_code == 200
        else:
            assert (await editor.patch(url, json=patch)).status_code == 200
        assert (await done(editor, [many], action, **fields))["done"] == 1

    def trail(events: list[AuditEvent], target: str) -> list[tuple[str, dict[str, Any]]]:
        return sorted(
            (
                (e.action, {k: v for k, v in e.details.items() if k != "bulk_id"})
                for e in events
                if e.target_id == target and e.action != "document.created"
            ),
            key=repr,
        )

    events = await audit_events(db_session)
    assert trail(events, single) == trail(events, many) and len(trail(events, many)) == 6
    assert all(
        "bulk_id" in e.details
        for e in events
        if e.target_id == many and e.action != "document.created"
    )
    assert not any("bulk_id" in e.details for e in events if e.target_id == single)


@pytest.mark.parametrize(
    "body",
    [
        {"ids": [], "action": "delete"},
        {"ids": ["00000000-0000-0000-0000-000000000001"] * 2, "action": "delete"},
        {"ids": [str(uuid.UUID(int=n)) for n in range(201)], "action": "delete"},
        {"ids": [str(uuid.UUID(int=1))], "action": "delete", "tlp": "red"},
        {"ids": [str(uuid.UUID(int=1))], "action": "purge"},
        {"ids": [str(uuid.UUID(int=1))], "action": "move"},
        {"ids": [str(uuid.UUID(int=1))], "action": "move", "collection_id": None},
        {"ids": [str(uuid.UUID(int=1))], "action": "tag", "add": [" "]},
        {"ids": [str(uuid.UUID(int=1))], "action": "tag", "add": ["x" * 200]},
        {"ids": [str(uuid.UUID(int=1))], "action": "set_tlp"},
    ],
)
async def test_bad_bodies(body: dict[str, Any], make_user: MakeUser, client_for: ClientFor) -> None:
    editor = await client_for(await make_user(role="editor"))
    r = await editor.post(f"{API}/documents/bulk", json=body)
    assert r.status_code == 422, r.text


# Who the document belongs to, whether it is shared, what is asked: alone or in bulk, the
# same answer and the same end state.
@pytest.mark.parametrize(
    ("owner", "visibility", "action", "fields"),
    [
        ("self", "personal", "set_tlp", {"tlp": "red"}),
        ("self", "personal", "set_visibility", {"visibility": "shared"}),
        ("other", "shared", "set_visibility", {"visibility": "personal"}),
        ("other", "shared", "set_tlp", {"tlp": "clear"}),
        ("other", "shared", "move", {"collection_id": "wide"}),
        ("self", "personal", "move", {"collection_id": "wide"}),
        ("other", "personal", "set_tlp", {"tlp": "clear"}),
        ("other", "shared", "delete", {}),
        ("other", "personal", "delete", {}),
    ],
)
async def test_bulk_equals_the_single_route(
    owner: str,
    visibility: str,
    action: str,
    fields: dict[str, str],
    make_user: MakeUser,
    client_for: ClientFor,
    general_id: str,
) -> None:
    admin = await client_for(await make_user(role="admin"))
    narrow = await collection(admin, "Narrow", [])
    wide = await collection(admin, "Wide", ["claude"])
    caller = await client_for(await make_user(role="editor"))
    author = caller if owner == "self" else await client_for(await make_user(role="editor"))
    fields = {k: wide if v == "wide" else v for k, v in fields.items()}
    single_id = await create(author, narrow, visibility=visibility)
    bulk_id = await create(author, narrow, visibility=visibility)

    url = f"{API}/documents/{single_id}"
    if action == "delete":
        single = await caller.delete(url)
    else:
        single = await caller.patch(url, json=fields)
    result = (await done(caller, [bulk_id], action, **fields))["results"][0]

    expected = {200: "done", 204: "done", 403: "refused", 404: "not_found"}[single.status_code]
    assert result["status"] == expected, (single.text, result)
    if not single.is_success:
        assert result["code"] == single.json()["detail"]["code"]

    def state(d: dict[str, Any]) -> tuple[Any, ...]:
        return (d["collection_id"], d["tlp"], d["visibility"], d["deleted_at"] is None)

    if action == "delete" and single.is_success:
        listed = await author.get(f"{API}/documents", params={"deleted": True})
        assert {d["id"] for d in listed.json()["items"]} == {single_id, bulk_id}
    else:
        assert state(await doc(author, single_id)) == state(await doc(author, bulk_id))
