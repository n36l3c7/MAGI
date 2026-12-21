"""Indexer: chunk reuse, versions, entities, state machine, claims and crash recovery."""

import random
import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from magi import cli
from magi.melchior import embedding, indexer
from magi.melchior.embedding import EmbeddingModelMismatch, EmbeddingRunner, FakeEmbedder
from magi.melchior.indexer import IndexOutcome
from tests.conftest import TEST_DATABASE_URL, ClientFor, MakeUser

pytestmark = pytest.mark.integration

API = "/api/v1"
WORDS = (
    "alpha beta gamma delta host server attack lateral movement credential dump "
    "firewall rule beacon payload registry persistence token session proxy"
).split()


def long_markdown(seed: int = 3, paragraphs: int = 60) -> list[str]:
    rng = random.Random(seed)
    return [
        " ".join(
            " ".join(rng.choice(WORDS) for _ in range(rng.randint(8, 18))).capitalize() + "."
            for _ in range(4)
        )
        for _ in range(paragraphs)
    ]


def as_doc(paragraphs: list[str]) -> str:
    return "# Runbook\n\n## Steps\n\n" + "\n\n".join(paragraphs)


async def make_doc(c: AsyncClient, general_id: str, content: str, **extra: Any) -> uuid.UUID:
    r = await c.post(
        f"{API}/documents",
        json={"title": "doc", "collection_id": general_id, "content": content, **extra},
    )
    assert r.status_code == 201, r.text
    return uuid.UUID(r.json()["id"])


async def status_of(db: AsyncSession, doc_id: uuid.UUID) -> tuple[str, str | None]:
    row = (
        await db.execute(
            text("SELECT index_status, index_error FROM documents WHERE id = :d"), {"d": doc_id}
        )
    ).one()
    await db.commit()
    return row[0], row[1]


async def version_chunk_ids(db: AsyncSession, doc_id: uuid.UUID, number: int) -> list[uuid.UUID]:
    rows = (
        await db.execute(
            text(
                "SELECT vc.chunk_id FROM version_chunks vc "
                "JOIN document_versions v ON v.id = vc.version_id "
                "JOIN chunks c ON c.id = vc.chunk_id "  # the chunk must still exist
                "WHERE v.document_id = :d AND v.number = :n ORDER BY vc.ordinal"
            ),
            {"d": doc_id, "n": number},
        )
    ).scalars()
    result = list(rows)
    await db.commit()
    return result


@pytest.fixture
async def editor(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    return await client_for(await make_user(role="editor"))


async def test_index_builds_chunks_entities_and_records_the_model(
    editor: AsyncClient, general_id: str, db_session: AsyncSession, fake_embedder: FakeEmbedder
) -> None:
    content = (
        "# Incident\n\nC2 at 203.0.113.7 and evil[.]example.com.\n\n"
        "## IOC\n\nCVE-2024-0001, T1059.001. Again 203.0.113.7.\n\n"
        "```\nfixed 203.0.113.7\n```"
    )
    did = await make_doc(editor, general_id, content)
    result = await indexer.index_document(did)
    assert result.outcome == IndexOutcome.READY and result.chunks == 2
    assert result.embedded == 2 and result.reused == 0
    assert await status_of(db_session, did) == ("ready", None)
    assert len(await version_chunk_ids(db_session, did, 1)) == 2
    # Embedded with the heading path in front.
    assert fake_embedder.embedded_passages[1].startswith("Incident > IOC\n\n## IOC")

    recorded = await embedding.recorded_model(db_session)
    assert recorded == {"name": FakeEmbedder.model_name, "dimension": 768}

    # Entities now come from the chunk entities, with exact occurrence counts.
    out = (await editor.get(f"{API}/documents/{did}/entities")).json()
    assert [(i["type"], i["value"], i["occurrences"]) for i in out["items"]] == [
        ("cve", "CVE-2024-0001", 1),
        ("domain", "evil.example.com", 1),
        ("ip", "203.0.113.7", 3),
        ("mitre", "T1059.001", 1),
    ]
    rows = (
        await db_session.execute(
            text(
                "SELECT count(*) FROM chunk_entities ce JOIN chunks c ON c.id = ce.chunk_id "
                "WHERE c.document_id = :d"
            ),
            {"d": did},
        )
    ).scalar_one()
    assert rows == 5  # the IP is linked to both chunks
    lookup = await editor.get(f"{API}/entities", params={"type": "cve", "value": "CVE-2024-0001"})
    assert [d["id"] for d in lookup.json()["items"]] == [str(did)]


async def test_reindex_embeds_only_changed_chunks_and_keeps_old_versions(
    editor: AsyncClient, general_id: str, db_session: AsyncSession, fake_embedder: FakeEmbedder
) -> None:
    paragraphs = long_markdown()
    did = await make_doc(editor, general_id, as_doc(paragraphs))
    first = await indexer.index_document(did)
    assert first.outcome == IndexOutcome.READY and first.chunks >= 8
    assert len(fake_embedder.embedded_passages) == first.chunks
    v1 = await version_chunk_ids(db_session, did, 1)

    # Re-indexing the same version embeds nothing.
    await editor.post(f"{API}/documents/{did}/reindex")
    again = await indexer.index_document(did)
    assert again.outcome == IndexOutcome.READY and again.embedded == 0
    assert len(fake_embedder.embedded_passages) == first.chunks

    # Editing one paragraph in the middle re-embeds one or two chunks only.
    paragraphs[30] += " Isolate host srv-dc01 before rotating credentials."
    r = await editor.put(f"{API}/documents/{did}/content", json={"content": as_doc(paragraphs)})
    assert r.json()["version_number"] == 2
    second = await indexer.index_document(did)
    assert second.outcome == IndexOutcome.READY
    assert 1 <= second.embedded <= 2 and second.reused >= first.chunks - 3
    assert len(fake_embedder.embedded_passages) == first.chunks + second.embedded
    assert any("srv-dc01" in t for t in fake_embedder.embedded_passages[-second.embedded :])

    # Version 1 still resolves to all of its chunks (citations to it keep working).
    assert await version_chunk_ids(db_session, did, 1) == v1
    v2 = await version_chunk_ids(db_session, did, 2)
    assert len(set(v2) & set(v1)) >= len(v1) - 3

    # Appending re-embeds only the tail.
    paragraphs.append("A closing paragraph about lessons learned and follow-up actions.")
    await editor.put(f"{API}/documents/{did}/content", json={"content": as_doc(paragraphs)})
    third = await indexer.index_document(did)
    assert third.embedded == 1


async def test_chunks_no_version_references_are_deleted(
    editor: AsyncClient, general_id: str, db_session: AsyncSession, fake_embedder: FakeEmbedder
) -> None:
    did = await make_doc(editor, general_id, "hello world")
    stray = (
        await db_session.execute(
            text(
                "INSERT INTO chunks (document_id, content, content_hash) "
                "VALUES (:d, 'stray', 'stray-hash') RETURNING id"
            ),
            {"d": did},
        )
    ).scalar_one()
    await db_session.commit()
    await indexer.index_document(did)
    gone = (
        await db_session.execute(text("SELECT count(*) FROM chunks WHERE id = :c"), {"c": stray})
    ).scalar_one()
    assert gone == 0


async def test_empty_document_is_ready_without_chunks(
    editor: AsyncClient, general_id: str, db_session: AsyncSession, fake_embedder: FakeEmbedder
) -> None:
    did = await make_doc(editor, general_id, "")
    result = await indexer.index_document(did)
    assert result.outcome == IndexOutcome.READY and result.chunks == 0
    assert await status_of(db_session, did) == ("ready", None)


class _Broken(FakeEmbedder):
    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        raise RuntimeError("secret detail: /home/user/key.pem")


async def test_failure_sets_a_safe_error(
    editor: AsyncClient, general_id: str, db_session: AsyncSession, fake_embedder: FakeEmbedder
) -> None:
    did = await make_doc(editor, general_id, "some content")
    runner = EmbeddingRunner(_Broken())
    try:
        result = await indexer.index_document(did, runner=runner)
    finally:
        runner.close()
    assert result.outcome == IndexOutcome.ERROR
    state, error = await status_of(db_session, did)
    assert state == "error" and error == "Indexing failed (RuntimeError)"
    doc = (await editor.get(f"{API}/documents/{did}")).json()
    assert doc["index_status"] == "error" and "secret" not in str(doc)
    # A reindex request clears the error and the next run succeeds.
    await editor.post(f"{API}/documents/{did}/reindex")
    assert (await indexer.index_document(did)).outcome == IndexOutcome.READY
    assert await status_of(db_session, did) == ("ready", None)


async def test_change_during_indexing_requeues(
    editor: AsyncClient, general_id: str, db_session: AsyncSession, fake_embedder: FakeEmbedder
) -> None:
    did = await make_doc(editor, general_id, "first version text")
    claim = await indexer.claim(db_session, did)
    assert claim is not None
    assert await status_of(db_session, did) == ("indexing", None)
    # A second claim of the same document is refused while it is being indexed.
    assert await indexer.claim(db_session, did) is None
    assert (await indexer.index_document(did)).outcome == IndexOutcome.SKIPPED

    # The content changes while the worker is busy.
    await editor.put(f"{API}/documents/{did}/content", json={"content": "second version text"})
    result = await indexer.process(claim)
    assert result.outcome == IndexOutcome.REQUEUED
    assert (await status_of(db_session, did))[0] == "pending"
    assert len(await version_chunk_ids(db_session, did, 1)) == 1  # old version indexed

    assert (await indexer.index_document(did)).outcome == IndexOutcome.READY
    assert len(await version_chunk_ids(db_session, did, 2)) == 1
    assert await status_of(db_session, did) == ("ready", None)


async def test_stuck_documents_are_recovered_and_stale_workers_superseded(
    editor: AsyncClient, general_id: str, db_session: AsyncSession, fake_embedder: FakeEmbedder
) -> None:
    did = await make_doc(editor, general_id, "stuck content")
    stale = await indexer.claim(db_session, did)
    assert stale is not None
    # Not stuck yet.
    assert await indexer.recover_stuck(db_session, 900) == 0
    await db_session.execute(
        text(
            "UPDATE documents SET index_started_at = now() - interval '2 hours', "
            "index_heartbeat_at = now() - interval '2 hours' WHERE id = :d"
        ),
        {"d": did},
    )
    await db_session.commit()
    assert await indexer.recover_stuck(db_session, 900) == 1
    assert (await status_of(db_session, did))[0] == "pending"

    fresh = await indexer.claim(db_session, did)
    assert fresh is not None and fresh.token != stale.token
    # The crashed worker comes back: its claim is no longer valid, nothing is written.
    assert (await indexer.process(stale)).outcome == IndexOutcome.SUPERSEDED
    assert await version_chunk_ids(db_session, did, 1) == []
    assert (await indexer.process(fresh)).outcome == IndexOutcome.READY
    assert len(await version_chunk_ids(db_session, did, 1)) == 1


async def test_soft_deleted_documents_are_skipped(
    editor: AsyncClient, general_id: str, db_session: AsyncSession, fake_embedder: FakeEmbedder
) -> None:
    gone = await make_doc(editor, general_id, "deleted before indexing")
    await editor.delete(f"{API}/documents/{gone}")
    assert (await indexer.index_document(gone)).outcome == IndexOutcome.SKIPPED
    assert await indexer.claim_next(db_session) is None
    await db_session.rollback()

    # Deleted while being indexed: nothing is written, it stays pending for a restore.
    during = await make_doc(editor, general_id, "deleted during indexing")
    claim = await indexer.claim(db_session, during)
    assert claim is not None
    await db_session.execute(
        text("UPDATE documents SET deleted_at = now() WHERE id = :d"), {"d": during}
    )
    await db_session.commit()
    assert (await indexer.process(claim)).outcome == IndexOutcome.SKIPPED
    assert (await status_of(db_session, during))[0] == "pending"
    assert await version_chunk_ids(db_session, during, 1) == []
    assert fake_embedder.embedded_passages == ["deleted during indexing"]  # not stored


async def test_two_workers_never_claim_the_same_document(
    editor: AsyncClient, general_id: str, fake_embedder: FakeEmbedder
) -> None:
    first = await make_doc(editor, general_id, "one")
    second = await make_doc(editor, general_id, "two")
    engine = create_async_engine(TEST_DATABASE_URL, poolclass=NullPool)
    try:
        async with AsyncSession(engine) as a, AsyncSession(engine) as b:
            claim_a = await indexer.claim_next(a)  # transaction open, row locked
            claim_b = await indexer.claim_next(b)  # skips the locked row
            assert claim_a is not None and claim_b is not None
            assert {claim_a.document_id, claim_b.document_id} == {first, second}
            await a.commit()
            await b.commit()
        async with AsyncSession(engine) as c:
            assert await indexer.claim_next(c) is None  # nothing pending anymore
            await c.rollback()
    finally:
        await engine.dispose()


async def test_worker_run_once_and_model_mismatch(
    editor: AsyncClient, general_id: str, db_session: AsyncSession, fake_embedder: FakeEmbedder
) -> None:
    did = await make_doc(editor, general_id, "worker content")
    worker = indexer.IndexerWorker(poll_seconds=0.01, stuck_seconds=900)
    result = await worker.run_once()
    assert result is not None and result.outcome == IndexOutcome.READY
    assert await worker.run_once() is None  # idle

    await db_session.execute(
        text("UPDATE instance_settings SET value = :v WHERE key = 'embedding_model'"),
        {"v": '{"name": "intfloat/other-model", "dimension": 768}'},
    )
    await db_session.commit()
    await editor.post(f"{API}/documents/{did}/reindex")
    with pytest.raises(EmbeddingModelMismatch):
        await indexer.index_document(did)
    assert await worker.run_once() is None  # refuses, leaves the document queued
    assert (await status_of(db_session, did))[0] == "pending"
    r = await editor.post(f"{API}/search", json={"query": "worker"})
    assert r.status_code == 503 and r.json()["detail"]["code"] == "embedding_model_mismatch"


async def test_worker_loop_indexes_in_the_background(
    editor: AsyncClient, general_id: str, db_session: AsyncSession, fake_embedder: FakeEmbedder
) -> None:
    import asyncio

    did = await make_doc(editor, general_id, "background content")
    worker = indexer.IndexerWorker(poll_seconds=0.01, stuck_seconds=900)
    worker.start()
    try:
        for _ in range(200):
            if (await status_of(db_session, did))[0] == "ready":
                break
            await asyncio.sleep(0.02)
    finally:
        await worker.stop()
    assert (await status_of(db_session, did))[0] == "ready"


async def test_cli_reindex_queues_documents(
    editor: AsyncClient, general_id: str, db_session: AsyncSession, fake_embedder: FakeEmbedder
) -> None:
    a = await make_doc(editor, general_id, "a")
    b = await make_doc(editor, general_id, "b")
    for did in (a, b):
        await indexer.index_document(did)
    assert await cli.reindex(db_session, a) == 1
    assert (await status_of(db_session, a))[0] == "pending"
    assert (await status_of(db_session, b))[0] == "ready"
    assert await cli.reindex(db_session, None) == 2
    assert (await status_of(db_session, b))[0] == "pending"
    with pytest.raises(cli.CliError):
        await cli.reindex(db_session, uuid.uuid4())
    events = (
        await db_session.execute(
            text("SELECT count(*) FROM audit_events WHERE action = 'document.reindex_requested'")
        )
    ).scalar_one()
    assert events == 2
