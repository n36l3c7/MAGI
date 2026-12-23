"""Documents: provider widening, restore, audit of personal documents, upload and PDF limits."""

import io
import sys
import uuid
from collections.abc import MutableMapping
from typing import Any

import pytest
from httpx import AsyncClient
from pypdf import PdfReader, PdfWriter
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.upload_limit import MULTIPART_OVERHEAD, UploadLimitMiddleware
from magi.config import get_settings
from magi.melchior import extraction, indexer
from magi.melchior.embedding import FakeEmbedder
from tests.conftest import ClientFor, MakeUser
from tests.helpers import audit_events, set_locality
from tests.pdf_factory import make_pdf

pytestmark = pytest.mark.integration

API = "/api/v1"
EDIT = ["documents.read_shared", "documents.write_own", "documents.edit_shared"]


async def create(c: AsyncClient, collection_id: str, **extra: Any) -> str:
    body = {"title": "Doc", "collection_id": collection_id, "content": "Pelican 10.9.8.7", **extra}
    r = await c.post(f"{API}/documents", json=body)
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


async def make_collection(admin: AsyncClient, name: str, providers: list[str]) -> str:
    r = await admin.post(f"{API}/collections", json={"name": name, "allowed_providers": providers})
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


@pytest.fixture
async def admin(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    return await client_for(await make_user(role="admin"))


def code(r: Any) -> str:
    return str(r.json()["detail"]["code"])


# --- provider widening (AT Field) ----------------------------------------------------


async def test_widening_providers_needs_author_or_collection_manager(
    make_user: MakeUser,
    client_for: ClientFor,
    admin: AsyncClient,
    general_id: str,
    db_session: AsyncSession,
) -> None:
    author = await client_for(await make_user(role="editor"))
    other = await client_for(await make_user(role="editor"))
    manager = await client_for(await make_user(permissions=[*EDIT, "collections.manage"]))
    restricted = await make_collection(admin, "Restricted", ["local"])

    did = await create(author, general_id, visibility="shared", allowed_providers=["local"])
    url = f"{API}/documents/{did}"
    # A non-author editor may neither drop the document list nor add a provider to it.
    for patch in ({"allowed_providers": None}, {"allowed_providers": ["local", "claude"]}):
        r = await other.patch(url, json=patch)
        assert r.status_code == 403 and code(r) == "provider_widening_not_allowed"
    # Editing other metadata is unaffected.
    assert (await other.patch(url, json={"title": "Renamed"})).status_code == 200
    # The author can widen; a collection manager can too.
    assert (await author.patch(url, json={"allowed_providers": None})).status_code == 200
    assert (await other.patch(url, json={"allowed_providers": ["local"]})).status_code == 200
    assert (await manager.patch(url, json={"allowed_providers": None})).status_code == 200

    # Moving from a restricted collection to one that allows more is widening too.
    moved = await create(author, restricted, visibility="shared")
    r = await other.patch(f"{API}/documents/{moved}", json={"collection_id": general_id})
    assert r.status_code == 403 and code(r) == "provider_widening_not_allowed"
    # Same move with a document list that keeps the exposure equal: allowed.
    r = await other.patch(
        f"{API}/documents/{moved}",
        json={"collection_id": general_id, "allowed_providers": ["local"]},
    )
    assert r.status_code == 200, r.text
    # And the author may move it back and forth freely.
    assert (
        await author.patch(f"{API}/documents/{moved}", json={"allowed_providers": None})
    ).status_code == 200

    # Before/after of the exposure is audited (ids and lists only).
    events = [
        e.details
        for e in await audit_events(db_session, "document.metadata_updated")
        if "before" in e.details
    ]
    assert {
        "changed": ["collection_id", "allowed_providers"],
        "before": {"collection_id": restricted, "allowed_providers": None},
        "after": {"collection_id": general_id, "allowed_providers": ["local"]},
        "personal": False,
    } in events
    for details in events:
        assert "title" not in details["before"] and "content" not in str(details)


async def test_narrowing_is_open_to_editors_and_applies_to_search_at_once(
    make_user: MakeUser,
    client_for: ClientFor,
    general_id: str,
    fake_embedder: FakeEmbedder,
    db_session: AsyncSession,
) -> None:
    await set_locality(db_session, "claude", "trusted")  # the lists alone decide here
    author = await client_for(await make_user(role="editor"))
    other = await client_for(await make_user(role="editor"))
    did = await create(author, general_id, visibility="shared", content="Pelican 10.9.8.7")
    assert (await indexer.index_document(uuid.UUID(did))).outcome == "ready"

    async def found(provider: str) -> bool:
        r = await other.post(f"{API}/search", json={"query": "10.9.8.7", "provider_id": provider})
        return did in {i["document_id"] for i in r.json()["items"]}

    assert await found("claude")
    r = await other.patch(f"{API}/documents/{did}", json={"allowed_providers": ["local"]})
    assert r.status_code == 200, r.text
    # No re-indexing needed: the filter reads the document's metadata.
    assert not await found("claude")
    assert await found("local")


# --- restore -------------------------------------------------------------------------


async def test_restore_soft_deleted_documents(
    make_user: MakeUser,
    client_for: ClientFor,
    general_id: str,
    db_session: AsyncSession,
) -> None:
    author_user = await make_user(role="editor")
    author = await client_for(author_user)
    other = await client_for(await make_user(role="editor"))
    reader = await client_for(await make_user(role="reader"))
    own_only = await client_for(await make_user(permissions=["documents.write_own"]))

    personal = await create(author, general_id)
    shared = await create(author, general_id, visibility="shared")
    for did in (personal, shared):
        assert (await author.delete(f"{API}/documents/{did}")).status_code == 204

    # Another user's deleted personal document: invisible, not restorable.
    assert (await other.post(f"{API}/documents/{personal}/restore")).status_code == 404
    # A shared one: restorable by editors of shared documents only.
    assert (await own_only.post(f"{API}/documents/{shared}/restore")).status_code == 404
    assert (await reader.post(f"{API}/documents/{shared}/restore")).status_code == 404
    r = await other.post(f"{API}/documents/{shared}/restore")
    assert r.status_code == 200 and r.json()["deleted_at"] is None
    assert (await other.get(f"{API}/documents/{shared}")).status_code == 200
    # Restoring a live document is a 404 (nothing to restore).
    assert (await other.post(f"{API}/documents/{shared}/restore")).status_code == 404

    # The author restores their own personal document.
    assert (await author.post(f"{API}/documents/{personal}/restore")).status_code == 200
    assert (await author.get(f"{API}/documents/{personal}")).status_code == 200
    assert (await other.get(f"{API}/documents/{personal}")).status_code == 404

    events = await audit_events(db_session, "document.restored")
    assert sorted(e.details["personal"] for e in events) == [False, True]


# --- audit of personal documents -----------------------------------------------------


async def test_audit_hides_personal_document_events_from_other_auditors(
    make_user: MakeUser,
    client_for: ClientFor,
    general_id: str,
) -> None:
    owner_user = await make_user(role="editor")
    owner = await client_for(owner_user)
    auditor = await client_for(await make_user(role="admin"))
    owner_auditor = await client_for(
        await make_user(permissions=["documents.write_own", "entities.edit", "audit.read"])
    )

    personal = await create(owner, general_id)
    shared = await create(owner, general_id, visibility="shared")
    r = await owner.post(
        f"{API}/documents/{personal}/entities/overrides",
        json={"type": "ip", "value": "10.1.1.1", "action": "add"},
    )
    assert r.status_code in (200, 201), r.text

    async def events_for(c: AsyncClient, target: str) -> tuple[int, list[dict[str, Any]]]:
        r = await c.get(f"{API}/audit", params={"target_id": target, "limit": 100})
        assert r.status_code == 200, r.text
        return r.json()["total"], r.json()["items"]

    total, items = await events_for(auditor, personal)
    assert total == 0 and items == []
    total, items = await events_for(auditor, shared)
    assert total == 1 and items[0]["details"]["personal"] is False
    # Totals of an unfiltered listing do not count them either.
    everything = (await auditor.get(f"{API}/audit", params={"limit": 200})).json()
    assert all(i["target_id"] != personal for i in everything["items"])
    assert everything["total"] == len(everything["items"])

    # The actor sees their own events when they hold audit.read.
    mine = await create(owner_auditor, general_id)
    total, items = await events_for(owner_auditor, mine)
    assert total == 1 and items[0]["details"] == {
        "kind": "native",
        "visibility": "personal",
        "collection_id": general_id,
        "folder_id": None,
        "personal": True,
    }
    # No entity ids or content hashes are stored.
    for item in everything["items"]:
        assert "entity_id" not in item["details"] and "sha256" not in item["details"]


# --- upload limits and PDF extraction ------------------------------------------------


async def test_oversized_upload_is_rejected_before_parsing(
    make_user: MakeUser,
    client_for: ClientFor,
    general_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c = await client_for(await make_user(role="editor"))
    monkeypatch.setattr(get_settings(), "max_upload_mb", 1)
    called = False

    def never(*_: Any, **__: Any) -> None:
        nonlocal called
        called = True

    monkeypatch.setattr(extraction, "extract_isolated", never)
    body = b"x" * (2 * 1024 * 1024)
    r = await c.post(
        f"{API}/documents/import",
        files={"file": ("big.txt", body, "text/plain")},
        data={"collection_id": general_id},
    )
    assert r.status_code == 413 and code(r) == "file_too_large"
    assert not called


async def _run_middleware(chunks: list[bytes], limit: int) -> tuple[int, int]:
    """Drive the middleware with a streamed body (no Content-Length); returns the status
    and how many body bytes the wrapped app consumed."""
    consumed = 0

    async def app(scope: Any, receive: Any, send: Any) -> None:
        nonlocal consumed
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                raise RuntimeError("client went away")
            consumed += len(message.get("body", b""))
            if not message.get("more_body"):
                break
        await send({"type": "http.response.start", "status": 201, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    queue = [
        {"type": "http.request", "body": chunk, "more_body": i < len(chunks) - 1}
        for i, chunk in enumerate(chunks)
    ]

    async def receive() -> dict[str, Any]:
        return queue.pop(0)

    sent: list[MutableMapping[str, Any]] = []

    async def send(message: MutableMapping[str, Any]) -> None:
        sent.append(message)

    mw = UploadLimitMiddleware(app, path="/up", max_bytes=lambda: limit)
    await mw({"type": "http", "path": "/up", "headers": []}, receive, send)
    return sent[0]["status"], consumed


async def test_streamed_body_is_cut_off_at_the_limit() -> None:
    limit = 1024 * 1024
    chunk = b"y" * (256 * 1024)
    status, consumed = await _run_middleware([chunk] * 20, limit)
    assert status == 413
    assert consumed <= limit + MULTIPART_OVERHEAD
    status, consumed = await _run_middleware([chunk] * 2, limit)
    assert status == 201 and consumed == len(chunk) * 2


def _many_pages(pages: int) -> bytes:
    page = PdfReader(io.BytesIO(make_pdf("Lorem ipsum dolor sit amet " * 3))).pages[0]
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_page(page)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def test_pdf_reading_stops_at_the_text_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    from pypdf import PageObject

    data = _many_pages(300)
    calls = 0
    original = PageObject.extract_text

    def counting(self: PageObject, *args: Any, **kwargs: Any) -> str:
        nonlocal calls
        calls += 1
        return original(self, *args, **kwargs)

    monkeypatch.setattr(PageObject, "extract_text", counting)
    with pytest.raises(extraction.ExtractionError) as exc:
        extraction.extract_pdf_text(data, max_chars=1000)
    assert exc.value.code == "text_too_large"
    assert calls < 20  # stopped early, not after reading all 300 pages
    with pytest.raises(extraction.ExtractionError) as exc:
        extraction.extract_pdf_text(data, max_pages=100)
    assert exc.value.code == "pdf_too_large"


async def test_pdf_page_cap_setting_applies_to_imports(
    make_user: MakeUser,
    client_for: ClientFor,
    general_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c = await client_for(await make_user(role="editor"))
    monkeypatch.setattr(get_settings(), "pdf_max_pages", 5)
    r = await c.post(
        f"{API}/documents/import",
        files={"file": ("many.pdf", _many_pages(6), "application/pdf")},
        data={"collection_id": general_id},
    )
    assert r.status_code == 422 and code(r) == "pdf_too_large"


async def test_slow_pdf_extraction_is_killed(
    make_user: MakeUser,
    client_for: ClientFor,
    general_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    c = await client_for(await make_user(role="editor"))
    monkeypatch.setattr(get_settings(), "extraction_timeout_seconds", 1.0)
    monkeypatch.setattr(get_settings(), "ocr_enabled", False)
    monkeypatch.setattr(
        extraction,
        "worker_command",
        lambda *_: [sys.executable, "-c", "import time; time.sleep(60)"],
    )
    r = await c.post(
        f"{API}/documents/import",
        files={"file": ("slow.pdf", make_pdf("hello"), "application/pdf")},
        data={"collection_id": general_id},
    )
    assert r.status_code == 422 and code(r) == "extraction_timeout"
    # Nothing was created.
    assert (await c.get(f"{API}/documents")).json()["total"] == 0
