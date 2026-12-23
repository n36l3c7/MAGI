"""Indexer: turns the current version of a document into embedded, searchable chunks.

Entry points:

- ``index_document(document_id)``: claim one document and index it now (tests, CLI).
- ``claim_next(db)`` / ``process(claim)``: what the worker does, one document at a time.
- ``recover_stuck(db, older_than)``: documents left ``indexing`` by a crashed worker go
  back to ``pending``.
- ``IndexerWorker``: the in-process background loop started by the application.

A claim sets ``index_status = indexing`` and ``index_started_at``, which doubles as a
fencing token: every later write checks it, so a worker whose claim was taken over
(after a stuck recovery) cannot overwrite newer work. No transaction is held open
while chunking or embedding.

Per document: chunk the current version, reuse the document's existing chunks with
the same hash (never re-embedded), embed only new ones, rewrite ``version_chunks`` for
the version, extract entities of new chunks, delete chunks no version references, and
set ``ready``. Older versions keep their ``version_chunks``, so citations to them
resolve. If the content changed while indexing, the document stays ``pending`` and is
indexed again.
"""

# access-module: internal — the background indexer reads and writes every document by
# id to build the index; nothing it reads is returned to a user.

import asyncio
import contextlib
import enum
import logging
import time
import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import and_, delete, exists, func, select, tuple_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from magi.config import get_settings
from magi.db import get_sessionmaker
from magi.melchior import access, entities
from magi.melchior.chunker import ChunkDraft, ChunkLimitExceeded, embedding_text
from magi.melchior.embedding import (
    EmbeddingModelMismatch,
    EmbeddingRunner,
    EmbeddingUnavailable,
    get_runner,
    record_model,
    verify_model,
)
from magi.melchior.models import (
    Chunk,
    ChunkEntity,
    Document,
    DocumentEntityOverride,
    DocumentVersion,
    Entity,
    IndexStatus,
    VersionChunk,
)

log = logging.getLogger(__name__)

MAX_ERROR_LENGTH = 300
MAX_BACKOFF_SECONDS = 300.0


class IndexOutcome(enum.StrEnum):
    READY = "ready"  # indexed; the document is ready
    REQUEUED = "requeued"  # indexed a version that is no longer current; still pending
    ERROR = "error"
    SUPERSEDED = "superseded"  # another worker took the claim over; nothing written
    SKIPPED = "skipped"  # not claimable (being indexed, deleted or missing)


@dataclass(frozen=True, slots=True)
class Claim:
    document_id: uuid.UUID
    version_id: uuid.UUID | None
    token: datetime


@dataclass(frozen=True, slots=True)
class IndexResult:
    outcome: IndexOutcome
    chunks: int = 0
    embedded: int = 0
    reused: int = 0


def _keep_updated_at() -> dict[str, object]:
    # Index bookkeeping is not a user-visible modification of the document.
    return {"updated_at": Document.updated_at}


def _token(value: datetime | None) -> datetime:
    if value is None:  # pragma: no cover - the claim always sets it
        raise RuntimeError("Claim without a start time")
    return value


_RETURNING = (Document.id, Document.current_version_id, Document.index_started_at)


async def claim(db: AsyncSession, document_id: uuid.UUID) -> Claim | None:
    """Claim a specific live document that is not being indexed. Commits."""
    row = (
        await db.execute(
            update(Document)
            .where(
                Document.id == document_id,
                Document.deleted_at.is_(None),
                Document.index_status != IndexStatus.INDEXING.value,
            )
            .values(
                index_status=IndexStatus.INDEXING.value,
                index_started_at=func.clock_timestamp(),
                index_heartbeat_at=func.clock_timestamp(),
                **_keep_updated_at(),
            )
            .returning(*_RETURNING)
        )
    ).first()
    await db.commit()
    return None if row is None else Claim(row[0], row[1], _token(row[2]))


async def claim_next(db: AsyncSession) -> Claim | None:
    """Claim the oldest pending live document, skipping rows other workers hold.

    Does not commit: the caller commits (the claim becomes visible then).
    """
    candidate = (
        select(Document.id)
        .where(
            Document.index_status == IndexStatus.PENDING.value,
            Document.deleted_at.is_(None),
        )
        .order_by(Document.updated_at, Document.id)
        .limit(1)
        .with_for_update(skip_locked=True)
        .scalar_subquery()
    )
    row = (
        await db.execute(
            update(Document)
            .where(Document.id == candidate)
            .values(
                index_status=IndexStatus.INDEXING.value,
                index_started_at=func.clock_timestamp(),
                index_heartbeat_at=func.clock_timestamp(),
                **_keep_updated_at(),
            )
            .returning(*_RETURNING)
        )
    ).first()
    return None if row is None else Claim(row[0], row[1], _token(row[2]))


async def recover_stuck(db: AsyncSession, older_than_seconds: float) -> int:
    """Queue again documents left ``indexing`` with no sign of life for too long (a
    crashed worker). A running job refreshes its heartbeat, so it is never re-queued
    while it still runs. Commits."""
    last_seen = func.coalesce(Document.index_heartbeat_at, Document.index_started_at)
    result = await db.execute(
        update(Document)
        .where(
            Document.index_status == IndexStatus.INDEXING.value,
            last_seen.is_(None)
            | (
                last_seen
                < func.clock_timestamp() - func.make_interval(0, 0, 0, 0, 0, 0, older_than_seconds)
            ),
        )
        .values(
            index_status=IndexStatus.PENDING.value,
            index_started_at=None,
            index_heartbeat_at=None,
            **_keep_updated_at(),
        )
        .returning(Document.id)
    )
    count = len(result.all())
    await db.commit()
    if count:
        log.warning("Re-queued %d document(s) stuck in indexing", count)
    return count


async def _heartbeat(maker: async_sessionmaker[AsyncSession], c: Claim, interval: float) -> None:
    """Refresh the claim's heartbeat until cancelled."""
    while True:
        await asyncio.sleep(interval)
        try:
            async with maker() as db:
                await db.execute(
                    update(Document)
                    .where(Document.id == c.document_id, Document.index_started_at == c.token)
                    .values(index_heartbeat_at=func.clock_timestamp(), **_keep_updated_at())
                )
                await db.commit()
        except Exception as exc:  # a missed beat is not fatal
            log.warning("Indexer heartbeat failed: %s", type(exc).__name__)


def _safe_error(exc: BaseException) -> str:
    if isinstance(exc, EmbeddingModelMismatch | EmbeddingUnavailable):
        message = str(exc)
    elif isinstance(exc, ChunkLimitExceeded):
        limit = get_settings().max_chunks_per_document
        message = f"The document is too large to index (more than {limit} chunks)"
    else:
        message = f"Indexing failed ({type(exc).__name__})"
    return message[:MAX_ERROR_LENGTH]


def _entity_counts(draft: ChunkDraft) -> Counter[tuple[str, str]]:
    """Entities of a chunk; occurrences inside the leading overlap count as zero, so the
    sum over a version's chunks is the document's count."""
    counts: Counter[tuple[str, str]] = Counter()
    for e in entities.extract_all(draft.content):
        counts[(e.type, e.value)] += 0 if e.start < draft.overlap_chars else 1
    return counts


class _Superseded(Exception):
    pass


async def _write(
    db: AsyncSession,
    c: Claim,
    drafts: list[ChunkDraft],
    vectors: dict[str, list[float]],
    model: tuple[str, int],
) -> IndexOutcome:
    doc = (
        await db.execute(select(Document).where(Document.id == c.document_id).with_for_update())
    ).scalar_one_or_none()
    if doc is None or doc.index_started_at != c.token:
        raise _Superseded
    finish: dict[str, object] = {
        "index_started_at": None,
        "index_heartbeat_at": None,
        **_keep_updated_at(),
    }
    if doc.deleted_at is not None:
        # Left pending: indexed again if the document is restored.
        await db.execute(
            update(Document)
            .where(Document.id == doc.id)
            .values(index_status=IndexStatus.PENDING.value, **finish)
        )
        return IndexOutcome.SKIPPED

    await record_model(db, *model)
    gc_candidates: set[uuid.UUID] = set()

    if c.version_id is not None:
        if vectors:
            by_hash = {d.content_hash: d for d in drafts}
            links, truncated = await _capped_entities(db, doc.id, drafts, by_hash, list(vectors))
            rows = [
                {
                    "document_id": doc.id,
                    "content": by_hash[h].content,
                    "content_hash": h,
                    "heading_path": by_hash[h].heading_path,
                    "token_count": by_hash[h].token_count,
                    "embedding": vector,
                    "entities_truncated": h in truncated,
                }
                for h, vector in vectors.items()
            ]
            stmt = pg_insert(Chunk).values(rows)
            inserted = (
                await db.execute(
                    stmt.on_conflict_do_update(
                        index_elements=[Chunk.document_id, Chunk.content_hash],
                        set_={
                            "embedding": stmt.excluded.embedding,
                            "token_count": stmt.excluded.token_count,
                            "entities_truncated": stmt.excluded.entities_truncated,
                        },
                    ).returning(Chunk.id, Chunk.content_hash)
                )
            ).all()
            new_ids = {h: cid for cid, h in inserted}
            unlinked = (
                await db.execute(
                    delete(ChunkEntity)
                    .where(ChunkEntity.chunk_id.in_(list(new_ids.values())))
                    .returning(ChunkEntity.entity_id)
                )
            ).scalars()
            gc_candidates.update(unlinked)
            await _link_entities(db, {new_ids[h]: links[h] for h in new_ids})

        ids = dict(
            (
                await db.execute(
                    select(Chunk.content_hash, Chunk.id).where(
                        Chunk.document_id == doc.id,
                        Chunk.content_hash.in_({d.content_hash for d in drafts}),
                    )
                )
            ).all()
        )
        await db.execute(delete(VersionChunk).where(VersionChunk.version_id == c.version_id))
        if drafts:
            await db.execute(
                pg_insert(VersionChunk).values(
                    [
                        {"version_id": c.version_id, "ordinal": i, "chunk_id": ids[d.content_hash]}
                        for i, d in enumerate(drafts)
                    ]
                )
            )

    # Chunks no version references at all (old versions keep theirs), then the entity
    # rows nothing references any more.
    orphan = and_(Chunk.document_id == doc.id, ~exists().where(VersionChunk.chunk_id == Chunk.id))
    gc_candidates.update(
        (
            await db.execute(
                select(ChunkEntity.entity_id)
                .join(Chunk, Chunk.id == ChunkEntity.chunk_id)
                .where(orphan)
                .distinct()
            )
        ).scalars()
    )
    await db.execute(delete(Chunk).where(orphan))
    await collect_entities(db, gc_candidates)

    current = doc.current_version_id == c.version_id
    if current and doc.index_status == IndexStatus.INDEXING.value:
        await db.execute(
            update(Document)
            .where(Document.id == doc.id)
            .values(index_status=IndexStatus.READY.value, index_error=None, **finish)
        )
        return IndexOutcome.READY
    # Changed (or re-requested) while indexing: make sure it is indexed again.
    await db.execute(
        update(Document)
        .where(Document.id == doc.id)
        .values(index_status=IndexStatus.PENDING.value, **finish)
    )
    return IndexOutcome.REQUEUED


async def _capped_entities(
    db: AsyncSession,
    document_id: uuid.UUID,
    drafts: list[ChunkDraft],
    by_hash: dict[str, ChunkDraft],
    new_hashes: list[str],
) -> tuple[dict[str, Counter[tuple[str, str]]], set[str]]:
    """Entities to store for new chunks, within the per-chunk and per-document caps.
    Returns the links per chunk hash and the hashes whose entities were cut."""
    settings = get_settings()
    reused = {d.content_hash for d in drafts} - set(new_hashes)
    used = 0
    if reused:
        used = (
            await db.execute(
                select(func.count())
                .select_from(ChunkEntity)
                .join(Chunk, Chunk.id == ChunkEntity.chunk_id)
                .where(Chunk.document_id == document_id, Chunk.content_hash.in_(reused))
            )
        ).scalar_one()
    budget = max(0, settings.max_entities_per_document - used)
    links: dict[str, Counter[tuple[str, str]]] = {}
    truncated: set[str] = set()
    for h in new_hashes:
        counts = _entity_counts(by_hash[h])
        allowed = min(settings.max_entities_per_chunk, budget)
        if len(counts) > allowed:
            counts = Counter(dict(list(counts.items())[:allowed]))
            truncated.add(h)
        budget -= len(counts)
        links[h] = counts
    return links, truncated


async def collect_entities(db: AsyncSession, candidates: set[uuid.UUID]) -> None:
    """Delete entity rows no chunk or correction references. Rows another transaction is
    linking right now are locked by its foreign-key check and skipped."""
    if not candidates:
        return
    unreferenced = (
        select(Entity.id)
        .where(
            Entity.id.in_(list(candidates)),
            ~exists().where(ChunkEntity.entity_id == Entity.id),
            ~exists().where(DocumentEntityOverride.entity_id == Entity.id),
        )
        .with_for_update(skip_locked=True)
    )
    await db.execute(delete(Entity).where(Entity.id.in_(unreferenced.scalar_subquery())))


async def _link_entities(
    db: AsyncSession, per_chunk: dict[uuid.UUID, Counter[tuple[str, str]]]
) -> None:
    pairs = sorted({pair for counts in per_chunk.values() for pair in counts})
    if not pairs:
        return
    await db.execute(
        pg_insert(Entity)
        .values([{"type": t, "value": v} for t, v in pairs])
        .on_conflict_do_nothing(index_elements=["type", "value"])
    )
    entity_ids = {
        (t, v): eid
        for eid, t, v in (
            await db.execute(
                select(Entity.id, Entity.type, Entity.value).where(
                    tuple_(Entity.type, Entity.value).in_(pairs)
                )
            )
        ).all()
    }
    await db.execute(
        pg_insert(ChunkEntity).values(
            [
                {"chunk_id": chunk_id, "entity_id": entity_ids[pair], "occurrences": n}
                for chunk_id, counts in per_chunk.items()
                for pair, n in counts.items()
            ]
        )
    )


async def _fail(db: AsyncSession, c: Claim, exc: BaseException) -> None:
    from magi.casper import notify

    await db.rollback()
    author_id = (
        await db.execute(
            update(Document)
            .where(
                Document.id == c.document_id,
                Document.index_started_at == c.token,
                Document.index_status == IndexStatus.INDEXING.value,
            )
            .values(
                index_status=IndexStatus.ERROR.value,
                index_error=_safe_error(exc),
                index_started_at=None,
                index_heartbeat_at=None,
                **_keep_updated_at(),
            )
            .returning(Document.author_id)
        )
    ).scalar_one_or_none()
    if author_id is not None:
        author = author_id
        await notify.guarded(
            db,
            "document.index_failed",
            lambda: notify.document_index_failed(db, document_id=c.document_id, author_id=author),
        )
    # Changed while indexing: leave it pending for the new version, release the claim.
    await db.execute(
        update(Document)
        .where(Document.id == c.document_id, Document.index_started_at == c.token)
        .values(index_started_at=None, index_heartbeat_at=None, **_keep_updated_at())
    )
    await db.commit()


async def process(
    c: Claim,
    *,
    sessionmaker: async_sessionmaker[AsyncSession] | None = None,
    runner: EmbeddingRunner | None = None,
) -> IndexResult:
    """Index a claimed document."""
    maker = sessionmaker or get_sessionmaker()
    runner = runner or get_runner()
    settings = get_settings()
    beat = asyncio.create_task(_heartbeat(maker, c, max(1.0, settings.indexer_stuck_seconds / 3)))
    try:
        return await _process(c, maker, runner, settings.max_chunks_per_document)
    finally:
        beat.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await beat


async def _process(
    c: Claim,
    maker: async_sessionmaker[AsyncSession],
    runner: EmbeddingRunner,
    max_chunks: int,
) -> IndexResult:
    try:
        async with maker() as db:
            content = ""
            if c.version_id is not None:
                content = (
                    await db.execute(
                        select(DocumentVersion.content).where(DocumentVersion.id == c.version_id)
                    )
                ).scalar_one()
            existing = set(
                (
                    await db.execute(
                        select(Chunk.content_hash).where(
                            Chunk.document_id == c.document_id, Chunk.embedding.is_not(None)
                        )
                    )
                ).scalars()
            )
            await db.rollback()

        drafts = await runner.chunk(content, max_chunks=max_chunks)
        todo: dict[str, ChunkDraft] = {}
        for d in drafts:
            if d.content_hash not in existing:
                todo.setdefault(d.content_hash, d)
        embedded = await runner.embed_passages(
            [embedding_text(d.heading_path, d.content) for d in todo.values()]
        )
        vectors = dict(zip(todo, embedded, strict=True))
    except Exception as exc:
        log.warning("Indexing of %s failed: %s", c.document_id, type(exc).__name__)
        async with maker() as db:
            await _fail(db, c, exc)
        return IndexResult(IndexOutcome.ERROR)

    for attempt in range(2):
        async with maker() as db:
            try:
                outcome = await _write(
                    db, c, drafts, vectors, (runner.model_name, runner.dimension)
                )
                await db.commit()
                break
            except _Superseded:
                await db.rollback()
                return IndexResult(IndexOutcome.SUPERSEDED)
            except IntegrityError as exc:
                # Rare race with another document's entity cleanup: retry once.
                await db.rollback()
                if attempt == 0:
                    continue
                log.warning("Indexing of %s failed: %s", c.document_id, type(exc).__name__)
                await _fail(db, c, exc)
                return IndexResult(IndexOutcome.ERROR)
            except Exception as exc:
                log.warning("Indexing of %s failed: %s", c.document_id, type(exc).__name__)
                await _fail(db, c, exc)
                return IndexResult(IndexOutcome.ERROR)
    reused = len({d.content_hash for d in drafts} - set(todo))
    return IndexResult(outcome, chunks=len(drafts), embedded=len(todo), reused=reused)


async def ensure_model(db: AsyncSession, runner: EmbeddingRunner) -> None:
    """Raise ``EmbeddingModelMismatch`` if the recorded model is not the configured one."""
    await verify_model(db, runner.model_name, runner.dimension)
    await db.rollback()


async def index_document(
    document_id: uuid.UUID,
    *,
    sessionmaker: async_sessionmaker[AsyncSession] | None = None,
    runner: EmbeddingRunner | None = None,
) -> IndexResult:
    """Claim and index one document now. Refuses (raises) on a model mismatch."""
    maker = sessionmaker or get_sessionmaker()
    runner = runner or get_runner()
    async with maker() as db:
        await ensure_model(db, runner)
        c = await claim(db, document_id)
    if c is None:
        return IndexResult(IndexOutcome.SKIPPED)
    return await process(c, sessionmaker=maker, runner=runner)


async def queue_reindex(db: AsyncSession, document_id: uuid.UUID | None = None) -> int:
    """Mark live documents (all, or one) ``pending``. Does not commit. Returns how many;
    of all, without those a deleted user left, which are indexed again like the others (they
    may come back) but are nobody's to count."""
    stmt = (
        update(Document)
        .where(
            Document.deleted_at.is_(None),
            Document.index_status != IndexStatus.INDEXING.value,
        )
        .values(index_status=IndexStatus.PENDING.value, index_error=None, **_keep_updated_at())
        .returning(Document.id, access.left_by_deleted_user())
    )
    if document_id is not None:
        stmt = stmt.where(Document.id == document_id)
    rows = (await db.execute(stmt)).all()
    return len(rows) if document_id is not None else sum(1 for _, left in rows if not left)


async def pending_exists(db: AsyncSession) -> bool:
    found = (
        await db.execute(
            select(
                exists().where(
                    Document.index_status == IndexStatus.PENDING.value,
                    Document.deleted_at.is_(None),
                )
            )
        )
    ).scalar_one()
    await db.rollback()
    return bool(found)


class IndexerWorker:
    """In-process background indexer: one document at a time, polling for work."""

    def __init__(
        self,
        *,
        sessionmaker: async_sessionmaker[AsyncSession] | None = None,
        runner: EmbeddingRunner | None = None,
        poll_seconds: float | None = None,
        stuck_seconds: float | None = None,
    ) -> None:
        settings = get_settings()
        self._maker = sessionmaker
        self._runner = runner
        self.poll_seconds = poll_seconds or settings.indexer_poll_seconds
        self.stuck_seconds = stuck_seconds or settings.indexer_stuck_seconds
        self._task: asyncio.Task[None] | None = None
        self._wake = asyncio.Event()
        self._warm = False
        self._mismatch_logged = False
        self._last_beat: float | None = None
        self._busy = False

    @property
    def maker(self) -> async_sessionmaker[AsyncSession]:
        return self._maker or get_sessionmaker()

    @property
    def runner(self) -> EmbeddingRunner:
        return self._runner or get_runner()

    def notify(self) -> None:
        self._wake.set()

    # --- liveness (read by the status endpoint) ---

    def heartbeat_age(self) -> float | None:
        """Seconds since the loop last showed a sign of life (None: never ran)."""
        return None if self._last_beat is None else time.monotonic() - self._last_beat

    def is_alive(self) -> bool:
        """The loop task runs, and either is working on a document or has gone through its
        loop recently (an idle or failing loop waits at most ``MAX_BACKOFF_SECONDS``)."""
        if self._task is None or self._task.done():
            return False
        if self._busy:
            return True
        age = self.heartbeat_age()
        return age is not None and age < MAX_BACKOFF_SECONDS + self.poll_seconds + 30

    async def run_once(self) -> IndexResult | None:
        """Recover stuck work, then claim and index one document. None if idle."""
        async with self.maker() as db:
            await recover_stuck(db, self.stuck_seconds)
            try:
                await ensure_model(db, self.runner)
            except EmbeddingModelMismatch as exc:
                if not self._mismatch_logged:
                    log.error("Indexer refuses to run: %s", exc)
                    self._mismatch_logged = True
                return None
            if not self._warm:
                if not await pending_exists(db):
                    return None
                # Download/load the model before claiming, so a slow first download
                # never counts against the stuck timeout.
                self._busy = True
                try:
                    await self.runner.warm_up()
                finally:
                    self._busy = False
                    self._last_beat = time.monotonic()
                self._warm = True
            c = await claim_next(db)
            await db.commit()
        if c is None:
            return None
        self._busy = True
        try:
            return await process(c, sessionmaker=self.maker, runner=self.runner)
        finally:
            self._busy = False
            self._last_beat = time.monotonic()

    async def _loop(self) -> None:
        failures = 0
        while True:
            self._last_beat = time.monotonic()
            try:
                result = await self.run_once()
                failures = 0
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # database down, model download failure, ...
                failures += 1
                log.warning("Indexer iteration failed: %s", type(exc).__name__)
                result = None
            if result is not None:
                continue  # more work may be waiting
            # Back off on repeated failures (up to 5 minutes) instead of hammering.
            delay = min(MAX_BACKOFF_SECONDS, self.poll_seconds * 2 ** min(failures, 10))
            self._wake.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), delay)

    def start(self) -> None:
        global _current_worker
        if self._task is None:
            self._last_beat = time.monotonic()
            self._task = asyncio.create_task(self._loop(), name="magi-indexer")
            _current_worker = self

    async def stop(self) -> None:
        global _current_worker
        if _current_worker is self:
            _current_worker = None
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None


_current_worker: IndexerWorker | None = None


def current_worker() -> IndexerWorker | None:
    """The background worker started by this process, if any."""
    return _current_worker


__all__ = [
    "Claim",
    "IndexOutcome",
    "IndexResult",
    "IndexerWorker",
    "claim",
    "claim_next",
    "current_worker",
    "ensure_model",
    "index_document",
    "process",
    "queue_reindex",
    "recover_stuck",
]


# --- entities only -------------------------------------------------------------------


class ReextractOutcome(enum.StrEnum):
    UPDATED = "updated"
    # Not indexed (pending, indexing, error), deleted, or changed meanwhile: the indexer
    # will extract its entities anyway.
    SKIPPED = "skipped"
    # The text no longer chunks into the stored chunks (another tokenizer): reindex it.
    MISMATCH = "mismatch"


async def reextract_entities(
    document_id: uuid.UUID,
    *,
    sessionmaker: async_sessionmaker[AsyncSession] | None = None,
    runner: EmbeddingRunner | None = None,
) -> ReextractOutcome:
    """Run entity extraction again over the chunks of the current version of an indexed
    document, without embedding anything: the text is chunked again (as the indexer
    does, for the overlap of each chunk) and matched to the stored chunks by hash.
    Idempotent. Used after an upgrade that adds entity types."""
    maker = sessionmaker or get_sessionmaker()
    runner = runner or get_runner()
    async with maker() as db:
        row = (
            await db.execute(
                select(Document.current_version_id, DocumentVersion.content)
                .join(DocumentVersion, DocumentVersion.id == Document.current_version_id)
                .where(
                    Document.id == document_id,
                    Document.deleted_at.is_(None),
                    Document.index_status == IndexStatus.READY.value,
                )
            )
        ).one_or_none()
        await db.rollback()
    if row is None:
        return ReextractOutcome.SKIPPED
    version_id, content = row
    try:
        drafts = await runner.chunk(content, max_chunks=get_settings().max_chunks_per_document)
    except ChunkLimitExceeded:
        return ReextractOutcome.MISMATCH
    by_hash = {d.content_hash: d for d in drafts}
    hashes = list(by_hash)

    async with maker() as db:
        doc = (
            await db.execute(select(Document).where(Document.id == document_id).with_for_update())
        ).scalar_one_or_none()
        if (
            doc is None
            or doc.deleted_at is not None
            or doc.current_version_id != version_id
            or doc.index_status != IndexStatus.READY.value
            or doc.index_started_at is not None
        ):
            await db.rollback()
            return ReextractOutcome.SKIPPED
        stored = dict(
            (
                await db.execute(
                    select(Chunk.content_hash, Chunk.id)
                    .join(VersionChunk, VersionChunk.chunk_id == Chunk.id)
                    .where(VersionChunk.version_id == version_id)
                )
            ).all()
        )
        if set(stored) != set(hashes):
            await db.rollback()
            return ReextractOutcome.MISMATCH
        links, truncated = await _capped_entities(db, doc.id, drafts, by_hash, hashes)
        chunk_ids = [stored[h] for h in hashes]
        unlinked = set(
            (
                await db.execute(
                    delete(ChunkEntity)
                    .where(ChunkEntity.chunk_id.in_(chunk_ids))
                    .returning(ChunkEntity.entity_id)
                )
            ).scalars()
        )
        for h in hashes:
            await db.execute(
                update(Chunk).where(Chunk.id == stored[h]).values(entities_truncated=h in truncated)
            )
        await _link_entities(db, {stored[h]: links[h] for h in hashes})
        await collect_entities(db, unlinked)
        await db.commit()
    return ReextractOutcome.UPDATED


async def reextract_candidates(
    db: AsyncSession, *, after: uuid.UUID | None, limit: int
) -> list[uuid.UUID]:
    """Ids of live indexed documents, in id order, after ``after`` (keyset batches)."""
    stmt = (
        select(Document.id)
        .where(Document.deleted_at.is_(None), Document.index_status == IndexStatus.READY.value)
        .order_by(Document.id)
        .limit(limit)
    )
    if after is not None:
        stmt = stmt.where(Document.id > after)
    return list((await db.execute(stmt)).scalars())
