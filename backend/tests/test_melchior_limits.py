"""Melchior under load and races: entity and chunk caps, the embedding queue, heartbeats,
entity cleanup and searches racing re-indexing."""

import asyncio
import threading
import time
import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.config import get_settings
from magi.melchior import entities, indexer, search
from magi.melchior.chunker import ChunkLimitExceeded, chunk_markdown, simple_token_count
from magi.melchior.embedding import EmbeddingRunner, FakeEmbedder
from magi.melchior.models import Chunk, Document, Entity
from tests.conftest import ClientFor, MakeUser

API = "/api/v1"


# --- pure: extraction cost, chunking long runs, the embedding queue ------------------


def test_entity_extraction_is_not_quadratic() -> None:
    text_ = "10.0.0.1 " * 250_000
    started = time.monotonic()
    found = entities.extract(text_)
    assert len(found) == 250_000
    assert time.monotonic() - started < 30


def test_two_million_chars_without_whitespace_chunk_in_bounded_time() -> None:
    fake = FakeEmbedder()
    content = "abc." * 500_000
    started = time.monotonic()
    drafts = chunk_markdown(content, fake.count_tokens, token_ends=fake.token_ends, max_chunks=5000)
    elapsed = time.monotonic() - started
    assert elapsed < 30
    assert 0 < len(drafts) <= 5000
    assert max(simple_token_count(d.content) for d in drafts) <= 480
    with pytest.raises(ChunkLimitExceeded):
        chunk_markdown(content, fake.count_tokens, token_ends=fake.token_ends, max_chunks=100)


class _GatedEmbedder(FakeEmbedder):
    """Passage batches block on a gate; records the order jobs actually ran in."""

    def __init__(self) -> None:
        super().__init__()
        self.gate = threading.Event()
        self.started = threading.Event()
        self.order: list[str] = []

    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        self.started.set()
        self.gate.wait(10)
        self.order.append("passages")
        return super().embed_passages(texts)

    def embed_query(self, text_: str) -> list[float]:
        self.order.append("query")
        return super().embed_query(text_)


async def test_query_embedding_runs_before_queued_passage_batches() -> None:
    embedder = _GatedEmbedder()
    runner = EmbeddingRunner(embedder, batch_size=1)
    try:
        # A long indexing job: three batches, the first one blocking the model thread.
        indexing = asyncio.create_task(runner.embed_passages(["a", "b", "c"]))
        await asyncio.to_thread(embedder.started.wait, 5)
        query = asyncio.create_task(runner.embed_query("q"))
        await asyncio.sleep(0.05)
        embedder.gate.set()
        vector = await asyncio.wait_for(query, 5)
        assert len(vector) == embedder.dimension
        await asyncio.wait_for(indexing, 5)
        # The query ran right after the batch in progress, not after the whole job.
        assert embedder.order[:2] == ["passages", "query"]
        assert embedder.order.count("passages") == 3
    finally:
        embedder.gate.set()
        runner.close()


async def test_chunking_does_not_occupy_the_model_thread() -> None:
    embedder = _GatedEmbedder()
    runner = EmbeddingRunner(embedder, batch_size=8)
    try:
        blocked = asyncio.create_task(runner.embed_passages(["x"]))
        await asyncio.to_thread(embedder.started.wait, 5)
        # The model thread is busy, chunking still completes.
        drafts = await asyncio.wait_for(runner.chunk("# T\n\nsome text here"), 5)
        assert drafts
        embedder.gate.set()
        await blocked
    finally:
        embedder.gate.set()
        runner.close()


# --- database-backed ------------------------------------------------------------------


async def make_doc(c: AsyncClient, collection_id: str, content: str, **extra: Any) -> str:
    r = await c.post(
        f"{API}/documents",
        json={"title": "doc", "collection_id": collection_id, "content": content, **extra},
    )
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


@pytest.fixture
async def editor(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    return await client_for(await make_user(role="editor"))


def ips(n: int, base: int = 1) -> str:
    return " ".join(f"10.{base}.{i // 250}.{i % 250 + 1}" for i in range(n))


@pytest.mark.integration
async def test_entities_of_unindexed_documents_are_a_bounded_partial_preview(
    editor: AsyncClient,
    general_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    content = "10.0.0.1 " * 220_000  # ~2M characters, mostly the same IP
    did = await make_doc(editor, general_id, content)
    started = time.monotonic()
    r = await editor.get(f"{API}/documents/{did}/entities")
    assert time.monotonic() - started < 30
    assert r.status_code == 200
    body = r.json()
    assert body["partial"] is True and body["index_status"] == "pending"
    (item,) = body["items"]
    # Only the first MAGI_ENTITIES_PREVIEW_CHARS characters were read.
    assert item["occurrences"] == get_settings().entities_preview_chars // len("10.0.0.1 ")

    assert (await indexer.index_document(uuid.UUID(did))).outcome == "ready"
    body = (await editor.get(f"{API}/documents/{did}/entities")).json()
    assert body["partial"] is False and body["index_status"] == "ready"
    assert body["items"][0]["occurrences"] == 220_000


@pytest.mark.integration
async def test_entity_caps_truncate_and_flag_partial(
    editor: AsyncClient,
    general_id: str,
    db_session: AsyncSession,
    fake_embedder: FakeEmbedder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "max_entities_per_chunk", 5)
    capped = await make_doc(editor, general_id, ips(12))
    assert (await indexer.index_document(uuid.UUID(capped))).outcome == "ready"
    body = (await editor.get(f"{API}/documents/{capped}/entities")).json()
    assert body["partial"] is True and len(body["items"]) == 5
    flags = (
        await db_session.execute(
            select(Chunk.entities_truncated).where(Chunk.document_id == uuid.UUID(capped))
        )
    ).scalars()
    assert any(flags)

    # Per-document cap: several chunks, the budget runs out across them.
    monkeypatch.setattr(get_settings(), "max_entities_per_chunk", 500)
    monkeypatch.setattr(get_settings(), "max_entities_per_document", 7)
    sections = "\n\n".join(f"# Part {p}\n\n{ips(5, base=p + 10)}" for p in range(4))
    doc_capped = await make_doc(editor, general_id, sections)
    assert (await indexer.index_document(uuid.UUID(doc_capped))).outcome == "ready"
    body = (await editor.get(f"{API}/documents/{doc_capped}/entities")).json()
    assert body["partial"] is True and len(body["items"]) <= 7

    # Under the caps nothing is flagged.
    fine = await make_doc(editor, general_id, ips(3, base=50))
    assert (await indexer.index_document(uuid.UUID(fine))).outcome == "ready"
    body = (await editor.get(f"{API}/documents/{fine}/entities")).json()
    assert body["partial"] is False and len(body["items"]) == 3


@pytest.mark.integration
async def test_too_many_chunks_is_a_safe_indexing_error(
    editor: AsyncClient,
    general_id: str,
    db_session: AsyncSession,
    fake_embedder: FakeEmbedder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "max_chunks_per_document", 3)
    did = await make_doc(editor, general_id, "word " * 5000)
    assert (await indexer.index_document(uuid.UUID(did))).outcome == "error"
    doc = await db_session.get(Document, uuid.UUID(did))
    assert doc is not None
    await db_session.refresh(doc)
    assert doc.index_status == "error"
    assert doc.index_error == "The document is too large to index (more than 3 chunks)"
    assert fake_embedder.passage_calls == []


@pytest.mark.integration
async def test_a_live_job_is_not_recovered_as_stuck(
    editor: AsyncClient,
    general_id: str,
    db_session: AsyncSession,
) -> None:
    did = uuid.UUID(await make_doc(editor, general_id, "Heron"))
    claim = await indexer.claim(db_session, did)
    assert claim is not None
    # Started long ago but still beating: left alone.
    await db_session.execute(
        text(
            "UPDATE documents SET index_started_at = now() - interval '2 hours', "
            "index_heartbeat_at = now() WHERE id = :d"
        ),
        {"d": did},
    )
    await db_session.commit()
    assert await indexer.recover_stuck(db_session, 900) == 0


@pytest.mark.integration
async def test_heartbeat_refreshes_the_claim(
    editor: AsyncClient,
    general_id: str,
    db_session: AsyncSession,
) -> None:
    from magi.db import get_sessionmaker

    did = uuid.UUID(await make_doc(editor, general_id, "Egret"))
    claim = await indexer.claim(db_session, did)
    assert claim is not None
    await db_session.execute(
        text("UPDATE documents SET index_heartbeat_at = now() - interval '1 hour' WHERE id = :d"),
        {"d": did},
    )
    await db_session.commit()
    beat = asyncio.create_task(indexer._heartbeat(get_sessionmaker(), claim, 0.05))
    await asyncio.sleep(0.4)
    beat.cancel()
    age = (
        await db_session.execute(
            text(
                "SELECT extract(epoch FROM now() - index_heartbeat_at) FROM documents WHERE id = :d"
            ),
            {"d": did},
        )
    ).scalar_one()
    assert age < 60


@pytest.mark.integration
async def test_unreferenced_entities_are_collected(
    editor: AsyncClient,
    general_id: str,
    db_session: AsyncSession,
    fake_embedder: FakeEmbedder,
) -> None:
    did = await make_doc(editor, general_id, "Seen at 198.51.100.77 and 198.51.100.78")
    assert (await indexer.index_document(uuid.UUID(did))).outcome == "ready"
    # A correction keeps .78 alive even when no chunk mentions it any more.
    r = await editor.post(
        f"{API}/documents/{did}/entities/overrides",
        json={"type": "ip", "value": "198.51.100.78", "action": "remove"},
    )
    assert r.status_code == 201, r.text
    r = await editor.put(f"{API}/documents/{did}/content", json={"content": "Nothing left here"})
    assert r.status_code == 200, r.text
    assert (await indexer.index_document(uuid.UUID(did))).outcome == "ready"

    values = set(
        (
            await db_session.execute(select(Entity.value).where(Entity.value.like("198.51.100.%")))
        ).scalars()
    )
    # .77 is still referenced by the chunks of version 1 (kept for citations).
    assert "198.51.100.78" in values

    # Once no version references a chunk with .77, it goes away.
    await db_session.execute(
        text(
            "DELETE FROM version_chunks WHERE version_id IN "
            "(SELECT id FROM document_versions WHERE document_id = :d AND number = 1)"
        ),
        {"d": uuid.UUID(did)},
    )
    await db_session.commit()
    assert (await indexer.index_document(uuid.UUID(did))).outcome == "ready"
    values = set(
        (
            await db_session.execute(select(Entity.value).where(Entity.value.like("198.51.100.%")))
        ).scalars()
    )
    assert "198.51.100.77" not in values and "198.51.100.78" in values


@pytest.mark.integration
async def test_entity_queries_run_even_for_unknown_values(
    editor: AsyncClient,
    general_id: str,
    fake_embedder: FakeEmbedder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[list[uuid.UUID]] = []
    original = search._entity

    async def spy(db: AsyncSession, scope: Any, ids: list[uuid.UUID], n: int) -> Any:
        calls.append(list(ids))
        return await original(db, scope, ids, n)

    monkeypatch.setattr(search, "_entity", spy)
    r = await editor.post(f"{API}/search", json={"query": "203.0.113.250"})
    assert r.status_code == 200 and r.json()["items"] == []
    assert len(calls) == 1 and len(calls[0]) == 1  # a placeholder id, matching nothing

    r = await editor.get(f"{API}/entities", params={"type": "ip", "value": "203.0.113.251"})
    assert r.status_code == 200 and r.json()["total"] == 0


@pytest.mark.integration
async def test_search_tolerates_chunks_deleted_mid_query(
    editor: AsyncClient,
    general_id: str,
    db_session: AsyncSession,
    fake_embedder: FakeEmbedder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gone = await make_doc(editor, general_id, "Kestrel incident on 192.0.2.99")
    kept = await make_doc(editor, general_id, "Kestrel follow-up")
    for did in (gone, kept):
        assert (await indexer.index_document(uuid.UUID(did))).outcome == "ready"
    # A correction adds the entity to ``kept``, so the document-attribution path runs.
    r = await editor.post(
        f"{API}/documents/{kept}/entities/overrides",
        json={"type": "ip", "value": "192.0.2.99", "action": "add"},
    )
    assert r.status_code == 201, r.text
    original = search._entity_added

    async def delete_then_continue(db: AsyncSession, *args: Any) -> Any:
        result = await original(db, *args)
        await db.execute(
            text(
                "DELETE FROM version_chunks WHERE chunk_id IN "
                "(SELECT id FROM chunks WHERE document_id = :d)"
            ),
            {"d": uuid.UUID(gone)},
        )
        await db.execute(text("DELETE FROM chunks WHERE document_id = :d"), {"d": uuid.UUID(gone)})
        return result

    monkeypatch.setattr(search, "_entity_added", delete_then_continue)
    r = await editor.post(f"{API}/search", json={"query": "Kestrel 192.0.2.99"})
    assert r.status_code == 200, r.text
    found = {i["document_id"] for i in r.json()["items"]}
    assert kept in found and gone not in found
