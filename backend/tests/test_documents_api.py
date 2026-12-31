"""Documents: lifecycle, versions, imports, originals, permissions, audit."""

import hashlib
from typing import Any

import anyio.to_thread
import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.config import get_settings
from tests.conftest import ClientFor, MakeUser
from tests.helpers import audit_events
from tests.pdf_factory import make_encrypted_pdf, make_pdf

pytestmark = pytest.mark.integration

API = "/api/v1"


async def create(
    c: AsyncClient, general_id: str, content: str = "# Title\n\nbody", **extra: Any
) -> dict[str, Any]:
    body = {"title": "Doc", "collection_id": general_id, "content": content, **extra}
    r = await c.post(f"{API}/documents", json=body)
    assert r.status_code == 201, r.text
    out: dict[str, Any] = r.json()
    return out


async def upload(c: AsyncClient, general_id: str, name: str, data: bytes, **form: str) -> Any:
    return await c.post(
        f"{API}/documents/import",
        files={"file": (name, data, "application/octet-stream")},
        data={"collection_id": general_id, **form},
    )


# --- native documents ----------------------------------------------------------------


async def test_native_lifecycle(
    make_user: MakeUser, client_for: ClientFor, general_id: str
) -> None:
    c = await client_for(await make_user(role="editor"))
    doc = await create(c, general_id, tags=["  ioc ", "ioc", "apt"], doc_type="runbook")
    assert doc["kind"] == "native"
    assert doc["visibility"] == "personal"
    assert doc["tlp"] == "amber"
    assert doc["tags"] == ["ioc", "apt"]
    assert doc["current_version"] == 1
    assert doc["index_status"] == "pending"
    assert doc["allowed_providers"] is None
    assert doc["owned"] is True

    detail = (await c.get(f"{API}/documents/{doc['id']}")).json()
    assert detail["content"] == "# Title\n\nbody"

    listing = (await c.get(f"{API}/documents")).json()
    assert listing["total"] == 1
    assert "content" not in listing["items"][0]
    assert (await c.get(f"{API}/documents", params={"tag": "apt"})).json()["total"] == 1
    assert (await c.get(f"{API}/documents", params={"tag": "nope"})).json()["total"] == 0
    assert (await c.get(f"{API}/documents", params={"q": "do%"})).json()["total"] == 0
    assert (await c.get(f"{API}/documents", params={"q": "DOC"})).json()["total"] == 1
    assert (await c.get(f"{API}/documents", params={"doc_type": "manual"})).json()["total"] == 0


async def test_unknown_collection_and_bad_input(
    make_user: MakeUser, client_for: ClientFor, general_id: str
) -> None:
    c = await client_for(await make_user(role="editor"))
    missing = "00000000-0000-0000-0000-000000000000"
    r = await c.post(f"{API}/documents", json={"title": "x", "collection_id": missing})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "collection_not_found"
    for bad in (
        {"title": "", "collection_id": general_id},
        {"title": "x", "collection_id": general_id, "tlp": "purple"},
        {"title": "x", "collection_id": general_id, "content": "a\x00b"},
        {"title": "x", "collection_id": general_id, "tags": [f"t{i}" for i in range(31)]},
        {"title": "x", "collection_id": general_id, "unknown": 1},
    ):
        assert (await c.post(f"{API}/documents", json=bad)).status_code == 422


# --- versions ------------------------------------------------------------------------


async def test_version_rules(
    make_user: MakeUser, client_for: ClientFor, general_id: str, db_session: AsyncSession
) -> None:
    c = await client_for(await make_user(role="editor"))
    doc = await create(c, general_id, "one")
    url = f"{API}/documents/{doc['id']}"
    await db_session.execute(text("UPDATE documents SET index_status = 'ready'"))
    await db_session.commit()

    # Same content: 200, no new version, status untouched.
    r = await c.put(f"{url}/content", json={"content": "one"})
    assert r.status_code == 200
    assert r.json()["created"] is False and r.json()["version_number"] == 1
    assert r.json()["document"]["index_status"] == "ready"

    # CRLF is normalized before hashing, so it is the same content too.
    assert (await c.put(f"{url}/content", json={"content": "one\r\n"})).json()["created"] is True
    assert (await c.put(f"{url}/content", json={"content": "one\n"})).json()["created"] is False

    r = await c.put(f"{url}/content", json={"content": "two", "note": "edit"})
    body = r.json()
    assert body["created"] is True and body["version_number"] == 3
    assert body["document"]["index_status"] == "pending"
    assert body["document"]["current_version"] == 3

    # Metadata changes: no version, index status untouched.
    await db_session.execute(text("UPDATE documents SET index_status = 'ready'"))
    await db_session.commit()
    r = await c.patch(url, json={"title": "New", "tags": ["x"], "tlp": "red", "doc_type": "manual"})
    assert r.status_code == 200
    assert r.json()["index_status"] == "ready" and r.json()["current_version"] == 3
    versions = (await c.get(f"{url}/versions")).json()
    assert versions["total"] == 3
    assert [v["number"] for v in versions["items"]] == [3, 2, 1]
    assert (await c.get(f"{url}/versions/1")).json()["content"] == "one"
    assert (await c.get(f"{url}/versions/3")).json()["note"] == "edit"
    assert (await c.get(f"{url}/versions/9")).status_code == 404

    # Reindex marks it pending again.
    r = await c.post(f"{url}/reindex")
    assert r.status_code == 202 and r.json()["index_status"] == "pending"


# --- imports -------------------------------------------------------------------------


async def test_import_markdown_and_text(
    make_user: MakeUser, client_for: ClientFor, general_id: str
) -> None:
    c = await client_for(await make_user(role="editor"))
    r = await upload(c, general_id, "Runbook Ransomware.md", b"# Steps\r\n\r\n1. isolate\r\n")
    assert r.status_code == 201, r.text
    doc = r.json()
    assert doc["kind"] == "imported" and doc["title"] == "Runbook Ransomware"
    assert doc["original_mime"] == "text/markdown"
    assert doc["text_modified"] is False and doc["current_version"] == 1
    assert doc["original_size"] == len(b"# Steps\r\n\r\n1. isolate\r\n")
    assert "original_path" not in doc
    assert (await c.get(f"{API}/documents/{doc['id']}")).json()["content"] == (
        "# Steps\n\n1. isolate\n"
    )

    r = await upload(c, general_id, "notes.txt", "Città è già qui".encode(), title="Note", tags="a")
    assert r.status_code == 201
    assert r.json()["title"] == "Note" and r.json()["tags"] == ["a"]
    assert r.json()["original_mime"] == "text/plain"


async def test_import_pdf_and_text_modified(
    make_user: MakeUser, client_for: ClientFor, general_id: str
) -> None:
    c = await client_for(await make_user(role="editor"))
    r = await upload(c, general_id, "report.pdf", make_pdf("Beacon to 203.0.113.7"))
    assert r.status_code == 201, r.text
    doc = r.json()
    assert doc["original_mime"] == "application/pdf" and doc["import_note"] is None
    url = f"{API}/documents/{doc['id']}"
    assert "203.0.113.7" in (await c.get(url)).json()["content"]
    assert doc["text_modified"] is False

    r = await c.put(f"{url}/content", json={"content": "corrected text"})
    assert r.json()["document"]["text_modified"] is True
    # Metadata edits alone do not flag the text.
    other = (await upload(c, general_id, "b.pdf", make_pdf("x"))).json()
    await c.patch(f"{API}/documents/{other['id']}", json={"title": "t"})
    assert (await c.get(f"{API}/documents/{other['id']}")).json()["text_modified"] is False


async def test_import_pdf_without_text_is_accepted_with_note(
    make_user: MakeUser, client_for: ClientFor, general_id: str
) -> None:
    c = await client_for(await make_user(role="editor"))
    r = await upload(c, general_id, "scan.pdf", make_pdf(None))
    assert r.status_code == 201
    doc = r.json()
    assert doc["import_note"] and "OCR" in doc["import_note"]
    assert (await c.get(f"{API}/documents/{doc['id']}")).json()["content"] == ""


async def test_import_rejections(
    make_user: MakeUser, client_for: ClientFor, general_id: str
) -> None:
    c = await client_for(await make_user(role="editor"))

    async def code(name: str, data: bytes) -> tuple[int, str]:
        r = await upload(c, general_id, name, data)
        detail = r.json()["detail"]
        return r.status_code, detail["code"] if isinstance(detail, dict) else "validation"

    assert await code("fake.pdf", b"just text") == (422, "file_type_mismatch")
    assert await code("doc.txt", make_pdf("x")) == (422, "file_type_mismatch")
    assert await code("bin.txt", b"abc\x00def") == (422, "file_type_mismatch")
    assert await code("latin.txt", "caffè".encode("latin-1")) == (422, "invalid_encoding")
    assert await code("evil.exe", b"MZ") == (422, "unsupported_file_type")
    assert await code("noext", b"hello") == (422, "unsupported_file_type")
    assert await code("empty.txt", b"") == (422, "empty_file")
    assert await code("locked.pdf", make_encrypted_pdf()) == (422, "pdf_encrypted")
    assert await code("broken.pdf", b"%PDF-1.4\ngarbage") == (422, "pdf_invalid")
    reader = await client_for(await make_user(role="reader"))
    r = await upload(reader, general_id, "x.txt", b"hello", visibility="shared")
    assert r.status_code == 403
    assert (await upload(reader, general_id, "x.txt", b"hello")).status_code == 201


async def test_import_size_limit(
    make_user: MakeUser,
    client_for: ClientFor,
    general_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "max_upload_mb", 1)
    c = await client_for(await make_user(role="editor"))
    limit = 1024 * 1024
    assert (await upload(c, general_id, "ok.txt", b"a" * limit)).status_code == 201
    r = await upload(c, general_id, "big.txt", b"a" * (limit + 1))
    assert r.status_code == 413 and r.json()["detail"]["code"] == "file_too_large"


async def test_original_storage_is_content_addressed_and_downloadable(
    make_user: MakeUser, client_for: ClientFor, general_id: str
) -> None:
    c = await client_for(await make_user(role="editor"))
    data = make_pdf("hello")
    r = await upload(c, general_id, "../../../etc/passwd/..\\..\\evil name.pdf", data)
    assert r.status_code == 201, r.text
    doc = r.json()
    digest = hashlib.sha256(data).hexdigest()
    assert doc["original_sha256"] == digest
    stored = get_settings().data_dir / "originals" / digest[:2] / digest[2:4] / digest
    assert stored.read_bytes() == data
    # Nothing the client sent shows up in the stored path or the title.
    assert "evil" not in str(stored) and doc["title"] == "evil name"
    files = [p for p in get_settings().data_dir.rglob("*") if p.is_file()]
    assert all(".." not in str(p.relative_to(get_settings().data_dir)) for p in files)

    dl = await c.get(f"{API}/documents/{doc['id']}/original")
    assert dl.status_code == 200 and dl.content == data
    assert dl.headers["content-type"] == "application/pdf"
    assert dl.headers["x-content-type-options"] == "nosniff"
    disposition = dl.headers["content-disposition"]
    assert disposition.startswith("attachment") and ".pdf" in disposition
    assert "/" not in disposition and "\\" not in disposition

    native = await create(c, general_id)
    r = await c.get(f"{API}/documents/{native['id']}/original")
    assert r.status_code == 404 and r.json()["detail"]["code"] == "no_original"

    await anyio.to_thread.run_sync(stored.unlink)
    r = await c.get(f"{API}/documents/{doc['id']}/original")
    assert r.status_code == 404 and r.json()["detail"]["code"] == "original_missing"


async def test_markdown_download_is_attachment(
    make_user: MakeUser, client_for: ClientFor, general_id: str
) -> None:
    c = await client_for(await make_user(role="editor"))
    doc = (await upload(c, general_id, "<script>.md", b"# x")).json()
    r = await c.get(f"{API}/documents/{doc['id']}/original")
    assert r.headers["content-disposition"].startswith("attachment")
    assert "<" not in r.headers["content-disposition"]
    assert r.headers["x-content-type-options"] == "nosniff"


# --- provider lists ------------------------------------------------------------------


async def test_document_allowed_providers_must_narrow_the_collection(
    make_user: MakeUser,
    client_for: ClientFor,
    general_id: str,
    db_session: AsyncSession,
) -> None:
    c = await client_for(await make_user(role="editor"))
    await db_session.execute(
        text("UPDATE collections SET allowed_providers = ARRAY['local'] WHERE name = 'General'")
    )
    await db_session.commit()

    r = await c.post(
        f"{API}/documents",
        json={"title": "x", "collection_id": general_id, "allowed_providers": ["claude"]},
    )
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "allowed_providers_not_subset"
    r = await c.post(
        f"{API}/documents",
        json={"title": "x", "collection_id": general_id, "allowed_providers": ["nope"]},
    )
    assert r.json()["detail"]["code"] == "unknown_provider"

    doc = await create(c, general_id, allowed_providers=["local"])
    url = f"{API}/documents/{doc['id']}"
    r = await c.patch(url, json={"allowed_providers": ["claude"]})
    assert r.status_code == 422
    assert (await c.patch(url, json={"allowed_providers": []})).json()["allowed_providers"] == []
    assert (await c.patch(url, json={"allowed_providers": None})).json()[
        "allowed_providers"
    ] is None

    # Moving to a collection that does not allow the document's providers fails.
    other = (await c.get(f"{API}/collections")).json()["items"]
    assert len(other) == 1
    admin = await client_for(await make_user(role="admin"))
    r = await admin.post(
        f"{API}/collections", json={"name": "Narrow", "allowed_providers": ["claude"]}
    )
    narrow = r.json()["id"]
    await c.patch(url, json={"allowed_providers": ["local"]})
    r = await c.patch(url, json={"collection_id": narrow})
    assert r.status_code == 422
    assert (
        await c.patch(url, json={"collection_id": narrow, "allowed_providers": None})
    ).status_code == 200
    assert (await c.get(url)).json()["collection_id"] == narrow


# --- soft delete ---------------------------------------------------------------------


async def test_soft_delete(make_user: MakeUser, client_for: ClientFor, general_id: str) -> None:
    author = await make_user(role="editor")
    c = await client_for(author)
    doc = await create(c, general_id)
    url = f"{API}/documents/{doc['id']}"
    assert (await c.delete(url)).status_code == 204

    assert (await c.get(f"{API}/documents")).json()["total"] == 0
    trash = (await c.get(f"{API}/documents", params={"deleted": "true"})).json()
    assert trash["total"] == 1 and trash["items"][0]["deleted_at"] is not None
    # The author can still read it; nobody can change it any more.
    assert (await c.get(url)).status_code == 200
    assert (await c.get(f"{url}/versions")).status_code == 200
    assert (await c.put(f"{url}/content", json={"content": "x"})).status_code == 404
    assert (await c.patch(url, json={"title": "x"})).status_code == 404
    assert (await c.delete(url)).status_code == 404

    # Others never read it. Editors of shared documents see a deleted SHARED document in
    # their trash view (to restore it), never someone else's deleted personal document.
    shared = await create(c, general_id, visibility="shared")
    assert (await c.delete(f"{API}/documents/{shared['id']}")).status_code == 204
    other = await client_for(await make_user(role="editor"))
    assert (await other.get(f"{API}/documents/{shared['id']}")).status_code == 404
    other_trash = (await other.get(f"{API}/documents", params={"deleted": "true"})).json()
    assert [d["id"] for d in other_trash["items"]] == [shared["id"]]
    assert (await other.get(f"{API}/documents")).json()["total"] == 0
    reader = await client_for(await make_user(role="reader"))
    assert (await reader.get(f"{API}/documents", params={"deleted": "true"})).json()["total"] == 0


# --- permissions ---------------------------------------------------------------------


async def test_permission_matrix(
    make_user: MakeUser, client_for: ClientFor, general_id: str
) -> None:
    editor = await client_for(await make_user(role="editor"))
    shared = await create(editor, general_id, visibility="shared")
    sid = shared["id"]

    def denied(r: Any) -> bool:
        return bool(r.status_code == 403 and r.json()["detail"]["code"] == "permission_denied")

    # No document permission at all: every route is closed.
    nobody = await client_for(await make_user(permissions=["sessions.use"]))
    for r in (
        await nobody.get(f"{API}/documents"),
        await nobody.get(f"{API}/documents/{sid}"),
        await nobody.post(f"{API}/documents", json={"title": "x", "collection_id": general_id}),
        await nobody.put(f"{API}/documents/{sid}/content", json={"content": "x"}),
        await nobody.delete(f"{API}/documents/{sid}"),
        await nobody.get(f"{API}/entities", params={"type": "ip", "value": "1.2.3.4"}),
    ):
        assert denied(r)

    # read_shared only: reads shared, cannot create or edit.
    reader_only = await client_for(await make_user(permissions=["documents.read_shared"]))
    assert (await reader_only.get(f"{API}/documents/{sid}")).status_code == 200
    assert denied(
        await reader_only.post(f"{API}/documents", json={"title": "x", "collection_id": general_id})
    )
    assert denied(await reader_only.put(f"{API}/documents/{sid}/content", json={"content": "x"}))
    assert denied(await reader_only.patch(f"{API}/documents/{sid}", json={"title": "x"}))
    assert denied(await reader_only.delete(f"{API}/documents/{sid}"))
    assert denied(await reader_only.post(f"{API}/documents/{sid}/reindex"))

    # write_own only: creates and edits own documents, cannot see or edit others' shared.
    writer = await client_for(await make_user(permissions=["documents.write_own"]))
    assert (await writer.get(f"{API}/documents/{sid}")).status_code == 404
    mine = await create(writer, general_id)
    assert (await writer.get(f"{API}/documents/{mine['id']}")).status_code == 200
    assert (
        await writer.patch(f"{API}/documents/{mine['id']}", json={"title": "t"})
    ).status_code == 200
    assert (await writer.get(f"{API}/documents")).json()["total"] == 1
    assert denied(
        await writer.post(
            f"{API}/documents",
            json={"title": "x", "collection_id": general_id, "visibility": "shared"},
        )
    )
    assert denied(
        await writer.patch(f"{API}/documents/{mine['id']}", json={"visibility": "shared"})
    )

    # read_shared + write_own (reader role): edits own, not others' shared documents.
    reader = await client_for(await make_user(role="reader"))
    assert (await reader.get(f"{API}/documents/{sid}")).status_code == 200
    assert denied(await reader.put(f"{API}/documents/{sid}/content", json={"content": "x"}))
    assert denied(await reader.patch(f"{API}/documents/{sid}", json={"title": "x"}))
    assert denied(await reader.delete(f"{API}/documents/{sid}"))
    assert denied(await reader.patch(f"{API}/documents/{sid}", json={"visibility": "personal"}))
    assert denied(
        await reader.post(
            f"{API}/documents",
            json={"title": "x", "collection_id": general_id, "visibility": "shared"},
        )
    )
    reader_doc = await create(reader, general_id)
    assert denied(
        await reader.patch(f"{API}/documents/{reader_doc['id']}", json={"visibility": "shared"})
    )

    # edit_shared (with read_shared): edits a shared document of someone else, but cannot
    # change its visibility, which only the author can.
    shared_editor = await client_for(
        await make_user(permissions=["documents.read_shared", "documents.edit_shared"])
    )
    r = await shared_editor.put(f"{API}/documents/{sid}/content", json={"content": "changed"})
    assert r.status_code == 200 and r.json()["created"] is True
    assert (
        await shared_editor.patch(f"{API}/documents/{sid}", json={"title": "T2"})
    ).status_code == 200
    assert denied(
        await shared_editor.patch(f"{API}/documents/{sid}", json={"visibility": "personal"})
    )
    assert (await shared_editor.delete(f"{API}/documents/{sid}")).status_code == 204


async def test_share_and_unshare_rules(
    make_user: MakeUser, client_for: ClientFor, general_id: str
) -> None:
    author = await client_for(await make_user(role="editor"))
    other_editor = await client_for(await make_user(role="editor"))
    doc = await create(author, general_id)
    url = f"{API}/documents/{doc['id']}"
    assert (await author.patch(url, json={"visibility": "shared"})).json()["visibility"] == "shared"
    # Another editor cannot make it personal, even though they can edit it.
    r = await other_editor.patch(url, json={"visibility": "personal"})
    assert r.status_code == 403
    assert (await author.patch(url, json={"visibility": "personal"})).json()[
        "visibility"
    ] == "personal"


# --- audit ---------------------------------------------------------------------------


async def test_audit_events_are_recorded_without_content(
    make_user: MakeUser,
    client_for: ClientFor,
    general_id: str,
    db_session: AsyncSession,
) -> None:
    c = await client_for(await make_user(role="editor"))
    marker = "TOP-SECRET-CONTENT-9f3a"
    doc = await create(c, general_id, marker)
    url = f"{API}/documents/{doc['id']}"
    await c.put(f"{url}/content", json={"content": marker + " v2", "note": "n"})
    await c.patch(url, json={"title": "Renamed " + marker, "tags": ["a"]})
    await c.patch(url, json={"visibility": "shared"})
    await c.post(f"{url}/reindex")
    await c.delete(url)
    imported = (await upload(c, general_id, "i.txt", marker.encode())).json()

    events = await audit_events(db_session)
    by_action = {e.action: e for e in events}
    for action in (
        "document.created",
        "document.content_updated",
        "document.metadata_updated",
        "document.visibility_changed",
        "document.reindex_requested",
        "document.deleted",
        "document.imported",
    ):
        assert action in by_action, action
    assert by_action["document.content_updated"].details == {"version": 2, "personal": True}
    assert by_action["document.metadata_updated"].details == {
        "changed": ["title", "tags"],
        "personal": True,
    }
    # Visible to auditors once the document is shared: the event names the new state.
    assert by_action["document.visibility_changed"].details == {
        "from": "personal",
        "to": "shared",
        "personal": False,
    }
    assert by_action["document.deleted"].details == {"personal": False}  # shared by then
    assert "sha256" not in by_action["document.imported"].details
    assert by_action["document.imported"].details["mime"] == "text/plain"
    assert by_action["document.created"].target_id == doc["id"]
    assert by_action["document.imported"].target_id == imported["id"]
    assert by_action["document.deleted"].actor_username is not None
    blob = " ".join(str(e.details) for e in events) + " ".join(e.target_id or "" for e in events)
    assert marker not in blob and "Renamed" not in blob

    # No-op requests leave no event.
    before = len(await audit_events(db_session))
    doc2 = await create(c, general_id, "same")
    await c.put(f"{API}/documents/{doc2['id']}/content", json={"content": "same"})
    await c.patch(f"{API}/documents/{doc2['id']}", json={"title": "Doc"})
    assert len(await audit_events(db_session)) == before + 1
