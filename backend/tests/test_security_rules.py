"""Collection lifecycle, provider narrowing, sharing, soft delete, entities and the admin
role flag: the behaviour behind the access predicates, with the negative cases."""

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.models import Role, User
from magi.orchestrator.queries import personal_source_count
from tests.conftest import DEFAULT_PASSWORD, ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.helpers import audit_events
from tests.test_orchestrator_api import (
    KERBEROS,
    ask,
    collection,
    contexts,
    items_of,
    new_session,
    phases,
    sent_turn,
    shared_doc,
)
from tests.test_search import make_doc

pytestmark = pytest.mark.integration

API = "/api/v1"


@pytest.fixture
async def boss(make_user: MakeUser, client_for: ClientFor, fake_embedder: Any) -> AsyncClient:
    return await client_for(await make_user("boss", role="admin"))


@pytest.fixture
async def alice(make_user: MakeUser, client_for: ClientFor, fake_embedder: Any) -> AsyncClient:
    return await client_for(await make_user("alice", role="editor"))


@pytest.fixture
async def bob(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    return await client_for(await make_user("bob", role="editor"))


async def search_titles(c: AsyncClient, query: str) -> set[str]:
    r = await c.post(f"{API}/search", json={"query": query})
    assert r.status_code == 200, r.text
    return {h["title"] for h in r.json()["items"]}


def code(r: Any) -> str:
    return str(r.json()["detail"]["code"])


# --- collections ---------------------------------------------------------------------


async def test_archive_keeps_documents_readable_but_out_of_retrieval(
    boss: AsyncClient,
    general_id: str,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    old = await collection(boss, "Old intel", ["local", "claude"])
    did = await shared_doc(boss, old, KERBEROS + " OLDMARKER", title="Old doc")
    await shared_doc(boss, general_id, KERBEROS + " LIVEMARKER", title="Live doc")
    cloud = await collection(boss, "Cloud archive", ["claude"])
    await shared_doc(boss, cloud, KERBEROS, title="Cloud doc")
    sid = await new_session(boss)
    put = await boss.put(f"{API}/sessions/{sid}/collections", json={"collection_ids": [old]})
    assert put.status_code == 200

    r = await boss.patch(f"{API}/collections/{old}", json={"archived": True})
    assert r.status_code == 200 and r.json()["archived_at"] is not None
    await boss.patch(f"{API}/collections/{cloud}", json={"archived": True})

    # Out of search and of the chat context, chosen or not; not an AT FIELD exclusion.
    assert await search_titles(boss, "kerberoasting detection") == {"Live doc"}
    events = await ask(boss, sid, "kerberoasting detection")
    assert phases(events)[1]["excluded"] == []
    assert "OLDMARKER" not in sent_turn(fake_provider)
    await boss.put(f"{API}/sessions/{sid}/collections", json={"collection_ids": []})
    events = await ask(boss, sid, "kerberoasting detection please")
    assert phases(events)[1]["excluded"] == []  # the archived cloud-only one is not listed
    assert "LIVEMARKER" in sent_turn(fake_provider)
    assert "OLDMARKER" not in sent_turn(fake_provider)

    # Still readable and listed.
    assert (await boss.get(f"{API}/documents/{did}")).status_code == 200
    listed = (await boss.get(f"{API}/documents", params={"collection_id": old})).json()
    assert [d["id"] for d in listed["items"]] == [did]
    by_id = {c["id"]: c for c in (await boss.get(f"{API}/collections")).json()["items"]}
    assert by_id[old]["archived_at"] is not None and by_id[old]["document_count"] == 1

    # Unarchived: back in search at once.
    r = await boss.patch(f"{API}/collections/{old}", json={"archived": False})
    assert r.status_code == 200 and r.json()["archived_at"] is None
    assert "Old doc" in await search_titles(boss, "kerberoasting detection")

    events_logged = [
        e
        for e in await audit_events(db_session, "collection.updated")
        if e.target_id == old and "archived" in e.details
    ]
    assert sorted(
        (e.details["archived"]["before"], e.details["archived"]["after"]) for e in events_logged
    ) == [
        (False, True),
        (True, False),
    ]


async def test_archived_collection_receives_nothing_new(
    boss: AsyncClient, general_id: str, fake_provider: FakeProvider
) -> None:
    old = await collection(boss, "Old", ["local"])
    did = await make_doc(boss, general_id, "plain text", title="Mover")
    in_old = await shared_doc(boss, old, "zebra", title="In old")
    sid = await new_session(boss)
    await boss.patch(f"{API}/collections/{old}", json={"archived": True})

    r = await boss.post(
        f"{API}/documents", json={"title": "x", "collection_id": old, "content": "y"}
    )
    assert r.status_code == 409 and code(r) == "collection_archived"
    r = await boss.post(
        f"{API}/documents/import",
        files={"file": ("n.md", b"# N\n\ntext", "application/octet-stream")},
        data={"collection_id": old},
    )
    assert r.status_code == 409 and code(r) == "collection_archived"
    r = await boss.patch(f"{API}/documents/{did}", json={"collection_id": old})
    assert r.status_code == 409 and code(r) == "collection_archived"
    r = await boss.put(f"{API}/sessions/{sid}/collections", json={"collection_ids": [old]})
    assert r.status_code == 409 and code(r) == "collection_archived"
    r = await boss.put(f"{API}/sessions/{sid}/sources/{in_old}", json={"state": "pinned"})
    assert r.status_code == 409 and code(r) == "collection_archived"
    r = await boss.post(
        f"{API}/sessions/{sid}/save-as-document", json={"title": "T", "collection_id": old}
    )
    assert r.status_code == 409 and code(r) == "collection_archived"
    # Excluding a document of an archived collection is harmless and allowed.
    r = await boss.put(f"{API}/sessions/{sid}/sources/{in_old}", json={"state": "excluded"})
    assert r.status_code == 200
    # Editing a document that lives in an archived collection still works.
    r = await boss.put(f"{API}/documents/{in_old}/content", json={"content": "new"})
    assert r.status_code == 200


async def test_last_active_collection_and_deletion_rules(
    boss: AsyncClient, alice: AsyncClient, general_id: str, db_session: AsyncSession
) -> None:
    r = await boss.patch(f"{API}/collections/{general_id}", json={"archived": True})
    assert r.status_code == 409 and code(r) == "last_active_collection"
    r = await boss.delete(f"{API}/collections/{general_id}")
    assert r.status_code == 409  # not empty or last active: never deletable here

    spare = await collection(boss, "Spare", ["local"])
    assert (await boss.patch(f"{API}/collections/{general_id}", json={"archived": True})).is_success
    # Now ``Spare`` is the only active one.
    r = await boss.patch(f"{API}/collections/{spare}", json={"archived": True})
    assert r.status_code == 409 and code(r) == "last_active_collection"
    r = await boss.delete(f"{API}/collections/{spare}")
    assert r.status_code == 409 and code(r) == "last_active_collection"
    await boss.patch(f"{API}/collections/{general_id}", json={"archived": False})

    # A soft-deleted document (even someone else's personal one) still blocks deletion.
    did = await make_doc(alice, spare, "personal leftovers", title="Leftover")
    await alice.delete(f"{API}/documents/{did}")
    r = await boss.delete(f"{API}/collections/{spare}")
    assert r.status_code == 409 and code(r) == "collection_held"
    assert "Leftover" not in r.text
    # One she can see is named as the cause, in the trash too.
    mine = await make_doc(boss, spare, "team text", title="Mine", visibility="shared")
    for _ in range(2):
        r = await boss.delete(f"{API}/collections/{spare}")
        assert r.status_code == 409 and code(r) == "collection_not_empty"
        await boss.delete(f"{API}/documents/{mine}")

    empty = await collection(boss, "Empty", ["claude"])
    assert (await alice.delete(f"{API}/collections/{empty}")).status_code == 403
    assert (await boss.delete(f"{API}/collections/{empty}")).status_code == 204
    assert (await boss.delete(f"{API}/collections/{empty}")).status_code == 404
    assert empty not in {c["id"] for c in (await boss.get(f"{API}/collections")).json()["items"]}
    (deleted,) = await audit_events(db_session, "collection.deleted")
    assert deleted.target_id == empty and deleted.details["allowed_providers"] == ["claude"]
    assert deleted.details["name"] == "Empty" and deleted.at is not None


async def test_narrowing_collection_providers_applies_to_the_next_request(
    boss: AsyncClient, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    coll = await collection(boss, "Narrowed", ["local"])
    retrieved = await shared_doc(boss, coll, "Zebra protocol RETRIEVEDMARKER.", title="R")
    pinned = await shared_doc(boss, coll, "Escalation contacts PINNEDMARKER.", title="P")
    sid = await new_session(boss)
    r = await boss.put(f"{API}/sessions/{sid}/sources/{pinned}", json={"state": "pinned"})
    assert r.status_code == 200
    await ask(boss, sid, "please describe the zebra protocol RETRIEVEDMARKER now")
    turn = sent_turn(fake_provider)
    assert "RETRIEVEDMARKER" in turn and "PINNEDMARKER" in turn
    (first,) = await contexts(db_session, sid)
    assert {str(i.document_id) for i in await items_of(db_session, first.message_id)} == {
        retrieved,
        pinned,
    }

    r = await boss.patch(f"{API}/collections/{coll}", json={"allowed_providers": []})
    assert r.status_code == 200
    events = await ask(boss, sid, "please describe the zebra protocol again")
    request = fake_provider.requests[-1]
    sent = "\n".join(m.content for m in request.messages)
    # Retrieval, the pinned document and the history pair built from them: all gone.
    assert "RETRIEVEDMARKER" not in sent and "PINNEDMARKER" not in sent
    assert [m.role for m in request.messages] == ["user"]
    assert phases(events)[1]["excluded"] == [
        {"id": coll, "name": "Narrowed", "reason": "collection"}
    ]
    last = (await contexts(db_session, sid))[-1]
    assert last.composition["dropped"]["history_at_field"] == 1
    assert last.composition["dropped"]["pinned_unavailable"] == 1
    (updated,) = [
        e
        for e in await audit_events(db_session, "collection.updated")
        if "allowed_providers" in e.details
    ]
    assert updated.details["allowed_providers"] == {"before": ["local"], "after": []}


async def test_collection_providers_are_validated(boss: AsyncClient, general_id: str) -> None:
    r = await boss.patch(f"{API}/collections/{general_id}", json={"allowed_providers": ["nope"]})
    assert r.status_code == 422 and code(r) == "unknown_provider"
    # A disabled provider exists, so it may stay listed (the registry refuses to use it).
    await boss.patch(f"{API}/providers/claude", json={"enabled": False})
    r = await boss.patch(f"{API}/collections/{general_id}", json={"allowed_providers": ["claude"]})
    assert r.status_code == 200 and r.json()["allowed_providers"] == ["claude"]
    # There is no way to delete a provider.
    assert (await boss.delete(f"{API}/providers/claude")).status_code == 405


# --- document sharing ----------------------------------------------------------------


async def test_sharing_rules_and_audit(
    make_user: MakeUser,
    client_for: ClientFor,
    alice: AsyncClient,
    boss: AsyncClient,
    general_id: str,
    db_session: AsyncSession,
) -> None:
    did = await make_doc(alice, general_id, "notes", title="Notes")
    no_share = await client_for(await make_user(permissions=["documents.write_own"]))
    own = await make_doc(no_share, general_id, "mine", title="Mine")
    r = await no_share.patch(f"{API}/documents/{own}", json={"visibility": "shared"})
    assert r.status_code == 403

    assert (await alice.patch(f"{API}/documents/{did}", json={"visibility": "shared"})).is_success
    # Not the author: neither an admin (edit_shared) nor anyone else may make it personal.
    r = await boss.patch(f"{API}/documents/{did}", json={"visibility": "personal"})
    assert r.status_code == 403
    assert (await alice.patch(f"{API}/documents/{did}", json={"visibility": "personal"})).is_success
    changes = await audit_events(db_session, "document.visibility_changed")
    # Same clock tick: compare without relying on the order.
    assert {(e.details["from"], e.details["to"]) for e in changes} == {
        ("personal", "shared"),
        ("shared", "personal"),
    }
    assert all(e.actor_username == "alice" and e.at is not None for e in changes)


async def test_unsharing_hides_the_document_from_others_sessions(
    alice: AsyncClient,
    bob: AsyncClient,
    general_id: str,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    did = await shared_doc(alice, general_id, KERBEROS + " ALICEMARKER", title="Alice runbook")
    sid = await new_session(bob)
    fake_provider.deltas = ["See [S1]."]
    await ask(bob, sid, "kerberoasting detection")
    r = await bob.put(f"{API}/sessions/{sid}/sources/{did}", json={"state": "pinned"})
    assert r.status_code == 200
    mid = str((await contexts(db_session, sid))[0].message_id)

    assert (await alice.patch(f"{API}/documents/{did}", json={"visibility": "personal"})).is_success

    # Bob's pin no longer has any effect and is invisible; past citations are hidden.
    await ask(bob, sid, "kerberoasting detection again")
    assert "ALICEMARKER" not in sent_turn(fake_provider)
    assert (await bob.get(f"{API}/sessions/{sid}/sources")).json()["items"] == []
    messages = (await bob.get(f"{API}/sessions/{sid}/messages")).json()["items"]
    answer = next(m for m in messages if m["id"] == mid)
    assert answer["citations"] == [] and "[S1]" in answer["content"]  # the text stays
    ctx = (await bob.get(f"{API}/sessions/{sid}/messages/{mid}/context")).json()
    assert ctx["items"] == []
    r = await bob.get(f"{API}/sessions/{sid}/sources/{did}/versions/1")
    assert r.status_code == 404
    assert (await bob.get(f"{API}/documents/{did}")).status_code == 404
    # Bob can still clear his own row, with the same answer as for any document.
    r = await bob.put(f"{API}/sessions/{sid}/sources/{did}", json={"state": "none"})
    assert r.status_code == 200 and r.json()["state"] is None


async def test_share_warning_counts_only_the_owners_personal_documents(
    alice: AsyncClient,
    bob: AsyncClient,
    general_id: str,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    did = await shared_doc(alice, general_id, KERBEROS, title="Alice runbook")
    sid = await new_session(bob)
    await ask(bob, sid, "kerberoasting detection")
    await alice.patch(f"{API}/documents/{did}", json={"visibility": "personal"})
    bob_id = (await db_session.execute(select(User.id).where(User.username == "bob"))).scalar_one()
    assert await personal_source_count(db_session, uuid.UUID(sid), bob_id) == 0
    r = await bob.patch(f"{API}/sessions/{sid}", json={"team_access": "read"})
    assert r.status_code == 200  # nothing of Bob's own is personal: no acknowledgement


# --- soft delete ---------------------------------------------------------------------


async def test_soft_delete_leaves_everything_at_once_but_citations_stay(
    alice: AsyncClient,
    bob: AsyncClient,
    general_id: str,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    did = await shared_doc(
        alice, general_id, KERBEROS + " 198.51.100.23 DELETEDMARKER", title="Gone soon"
    )
    sid = await new_session(bob)
    fake_provider.deltas = ["See [S1]."]
    await ask(bob, sid, "kerberoasting detection")
    await bob.put(f"{API}/sessions/{sid}/sources/{did}", json={"state": "pinned"})

    assert (await alice.delete(f"{API}/documents/{did}")).status_code == 204
    for viewer in (alice, bob):
        assert "Gone soon" not in await search_titles(viewer, "kerberoasting 198.51.100.23")
        assert (await viewer.get(f"{API}/documents")).json()["total"] == 0
        found = await viewer.get(f"{API}/entities", params={"type": "ip", "value": "198.51.100.23"})
        assert found.json()["total"] == 0
        counts = {
            c["id"]: c["document_count"]
            for c in (await viewer.get(f"{API}/collections")).json()["items"]
        }
        assert counts[general_id] == 0
    await ask(bob, sid, "kerberoasting detection again")
    assert "DELETEDMARKER" not in "\n".join(m.content for m in fake_provider.requests[-1].messages)

    # Still readable where Bob's session cited it.
    used = await bob.get(f"{API}/sessions/{sid}/sources/{did}/versions/1")
    assert used.status_code == 200 and used.json()["deleted"] is True
    sources = (await bob.get(f"{API}/sessions/{sid}/sources")).json()["items"]
    assert [(s["document_id"], s["deleted"]) for s in sources] == [(did, True)]

    # Bob (editor: edit_shared) may restore a shared document; Alice's trash shows it.
    assert (await bob.post(f"{API}/documents/{did}/restore")).status_code == 200
    assert "Gone soon" in await search_titles(bob, "kerberoasting detection")


async def test_deleted_personal_document_of_another_user_cannot_be_restored(
    alice: AsyncClient, boss: AsyncClient, general_id: str
) -> None:
    did = await make_doc(alice, general_id, "private", title="Private")
    await alice.delete(f"{API}/documents/{did}")
    r = await boss.post(f"{API}/documents/{did}/restore")
    assert r.status_code == 404
    unknown = await boss.post(f"{API}/documents/{uuid.uuid4()}/restore")
    assert unknown.status_code == 404 and unknown.json() == r.json()
    trash = (await boss.get(f"{API}/documents", params={"deleted": True})).json()
    assert trash["total"] == 0


# --- entities ------------------------------------------------------------------------


async def test_entity_only_in_invisible_documents_looks_unknown(
    alice: AsyncClient, bob: AsyncClient, general_id: str
) -> None:
    await make_doc(alice, general_id, "Seen at 203.0.113.99 and CVE-2024-3094.", title="Private")

    async def lookup(c: AsyncClient, value: str) -> Any:
        r = await c.get(f"{API}/entities", params={"type": "ip", "value": value})
        return r.status_code, r.json()

    hidden = await lookup(bob, "203.0.113.99")
    unknown = await lookup(bob, "203.0.113.100")
    assert hidden == unknown == (200, {"items": [], "total": 0, "limit": 50, "offset": 0})
    assert (await lookup(alice, "203.0.113.99"))[1]["total"] == 1
    assert await search_titles(bob, "203.0.113.99 CVE-2024-3094") == set()


# --- the admin role flag -------------------------------------------------------------


async def test_admin_role_is_identified_by_its_flag(
    boss: AsyncClient, db_session: AsyncSession
) -> None:
    flagged = (await db_session.execute(select(Role).where(Role.is_admin_role))).scalars().all()
    assert [(r.name, r.is_system) for r in flagged] == [("admin", True)]
    admin_id = str(flagged[0].id)
    r = await boss.patch(f"{API}/roles/{admin_id}", json={"permissions": ["sessions.use"]})
    assert r.status_code == 422 and code(r) == "admin_permissions_locked"
    # A custom role holding the same permissions is not locked: the flag decides.
    custom = await boss.post(
        f"{API}/roles",
        json={
            "name": "deputy",
            "permissions": ["users.manage", "roles.manage"],
            "current_password": DEFAULT_PASSWORD,
        },
    )
    r = await boss.patch(f"{API}/roles/{custom.json()['id']}", json={"permissions": []})
    assert r.status_code == 200
    # At most one admin role can exist.
    with pytest.raises(Exception, match="uq_roles_admin_role"):
        await db_session.execute(
            text("UPDATE roles SET is_admin_role = true WHERE name = 'deputy'")
        )
    await db_session.rollback()
