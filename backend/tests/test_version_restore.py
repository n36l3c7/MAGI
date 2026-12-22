"""Restoring a version: a new version with old content, by the rules of a content save.
Negative cases: no edit permission, someone else's personal document, a version that is
not there, the current content."""

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.melchior import indexer
from tests.conftest import ClientFor, MakeUser
from tests.helpers import audit_events
from tests.test_documents_api import upload
from tests.test_search import make_doc

pytestmark = pytest.mark.integration

API = "/api/v1"
FIRST = "The first text, about kerberoasting."


@pytest.fixture
async def alice(make_user: MakeUser, client_for: ClientFor, fake_embedder: Any) -> AsyncClient:
    return await client_for(await make_user("alice", role="editor"))


async def put(c: AsyncClient, did: str, content: str) -> None:
    r = await c.put(f"{API}/documents/{did}/content", json={"content": content})
    assert r.status_code == 200, r.text


async def restore(c: AsyncClient, did: str, number: object) -> Any:
    return await c.post(f"{API}/documents/{did}/versions/{number}/restore")


async def numbers(c: AsyncClient, did: str) -> list[int]:
    return [v["number"] for v in (await c.get(f"{API}/documents/{did}/versions")).json()["items"]]


async def test_restore_makes_a_new_version(
    alice: AsyncClient, general_id: str, db_session: AsyncSession
) -> None:
    did = await make_doc(alice, general_id, FIRST, visibility="shared")
    await put(alice, did, "Something else entirely.")
    r = await restore(alice, did, 1)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["created"] is True and body["version_number"] == 3
    assert body["document"]["current_version"] == 3
    assert body["document"]["index_status"] == "pending"
    assert (await alice.get(f"{API}/documents/{did}")).json()["content"] == FIRST
    assert await numbers(alice, did) == [3, 2, 1]
    assert (await indexer.index_document(uuid.UUID(did))).outcome == "ready"
    (event,) = await audit_events(db_session, "document.version_restored")
    assert event.details == {"from": 1, "to": 3, "personal": False} and str(event.target_id) == did
    # The very same content is not saved again, through either number that holds it.
    for number in (1, 3):
        r = await restore(alice, did, number)
        assert r.status_code == 409 and r.json()["detail"]["code"] == "already_current"
    assert await numbers(alice, did) == [3, 2, 1]
    assert len(await audit_events(db_session, "document.version_restored")) == 1


async def test_restore_reuses_the_chunks_of_the_old_version(
    alice: AsyncClient, general_id: str, db_session: AsyncSession
) -> None:
    did = await make_doc(alice, general_id, FIRST)

    async def chunks() -> set[str]:
        found = await db_session.execute(
            text("SELECT id FROM chunks WHERE document_id = :d"), {"d": did}
        )
        ids = {str(i) for i in found.scalars()}
        await db_session.commit()
        return ids

    await put(alice, did, "Something else entirely.")
    await indexer.index_document(uuid.UUID(did))
    before = await chunks()
    assert (await restore(alice, did, 1)).status_code == 200
    await indexer.index_document(uuid.UUID(did))
    assert await chunks() <= before


async def test_an_imported_document_back_to_its_extracted_text_is_not_modified(
    alice: AsyncClient, general_id: str
) -> None:
    did = (await upload(alice, general_id, "notes.txt", b"As extracted.")).json()["id"]
    await put(alice, did, "Edited once.")
    await put(alice, did, "Edited twice.")
    r = await restore(alice, did, 2)
    assert r.json()["document"]["text_modified"] is True
    r = await restore(alice, did, 1)
    assert r.json()["document"]["text_modified"] is False
    assert (await alice.get(f"{API}/documents/{did}/original")).content == b"As extracted."


async def test_restore_is_refused_like_an_edit(
    alice: AsyncClient,
    general_id: str,
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
) -> None:
    shared = await make_doc(alice, general_id, FIRST, visibility="shared")
    personal = await make_doc(alice, general_id, FIRST, visibility="personal")
    for did in (shared, personal):
        await put(alice, did, "Second text.")
    reader = await client_for(await make_user("reader1", role="reader"))
    admin = await client_for(await make_user("boss", role="admin"))
    # A reader sees the shared document and may not touch it.
    r = await restore(reader, shared, 1)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "permission_denied"
    # Someone's personal document is not there for anybody else, admins included.
    for c in (reader, admin):
        r = await restore(c, personal, 1)
        assert r.status_code == 404 and r.json()["detail"]["code"] == "document_not_found"
        missing = await restore(c, personal, 99)
        assert missing.json() == r.json()
    # An editor of shared documents may.
    assert (await restore(admin, shared, 1)).status_code == 200
    # Versions that do not exist; a version of another document is not reachable.
    for number in (99, 2_147_483_647):
        r = await restore(alice, personal, number)
        assert r.status_code == 404 and r.json()["detail"]["code"] == "version_not_found"
    for bad in (0, -1, 2_147_483_648, "x"):
        assert (await restore(alice, personal, bad)).status_code == 422
    # Deleted: gone for a restore of content too.
    assert (await alice.delete(f"{API}/documents/{personal}")).status_code == 204
    assert (await restore(alice, personal, 1)).status_code == 404
    events = await audit_events(db_session, "document.version_restored")
    assert [str(e.target_id) for e in events] == [shared]
