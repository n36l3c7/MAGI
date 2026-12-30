"""Knowledge-base operations shared by the HTTP routes and the indexer.

Entry points for the indexer:

- ``current_text(db, document)``: the text of the current version.
- ``detected_entities(db, document)``: regex entities of the current version, read
  from ``chunk_entities`` once the document is indexed.
- ``save_content(...)``: the only way content changes; sets ``index_status = pending``.
- ``magi.melchior.access``: ``visible_to`` and ``allowed_for``, the SQL filters for any read.
"""

import uuid
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import anyio.to_thread
from sqlalchemy import and_, exists, func, or_, select, tuple_
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from magi.balthasar.models import ProviderRow
from magi.config import get_settings
from magi.melchior import entities, storage
from magi.melchior.models import (
    Chunk,
    ChunkEntity,
    Collection,
    Document,
    DocumentEntityOverride,
    DocumentKind,
    DocumentVersion,
    Entity,
    IndexStatus,
    OverrideAction,
    OverrideOrigin,
    VersionChunk,
)

MAX_TAGS = 30
MAX_TAG_LENGTH = 50


class MelchiorError(Exception):
    """A rule was not met. Carries the HTTP status, a machine code and a safe message."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def normalize_tags(tags: Iterable[str]) -> list[str]:
    seen: dict[str, None] = {}
    for tag in tags:
        cleaned = " ".join(tag.split())
        if cleaned:
            seen.setdefault(cleaned, None)
    result = list(seen)
    # PostgreSQL text cannot hold it.
    if any("\x00" in t for t in result):
        raise MelchiorError(422, "invalid_tags", "NUL characters are not allowed")
    if len(result) > MAX_TAGS or any(len(t) > MAX_TAG_LENGTH for t in result):
        raise MelchiorError(
            422, "invalid_tags", f"At most {MAX_TAGS} tags of {MAX_TAG_LENGTH} characters"
        )
    return result


# --- collections and providers -------------------------------------------------------


async def get_collection(db: AsyncSession, collection_id: uuid.UUID) -> Collection:
    row = (
        await db.execute(select(Collection).where(Collection.id == collection_id))
    ).scalar_one_or_none()
    if row is None:
        raise MelchiorError(422, "collection_not_found", "The collection does not exist")
    return row


async def get_open_collection(db: AsyncSession, collection_id: uuid.UUID) -> Collection:
    """The collection, if it may receive documents (it exists and is not archived).
    The row is share-locked until the caller commits, so archiving waits for it."""
    row = (
        await db.execute(
            select(Collection).where(Collection.id == collection_id).with_for_update(read=True)
        )
    ).scalar_one_or_none()
    if row is None:
        raise MelchiorError(422, "collection_not_found", "The collection does not exist")
    if row.archived_at is not None:
        raise MelchiorError(409, "collection_archived", "The collection is archived")
    return row


async def validate_provider_ids(db: AsyncSession, provider_ids: Iterable[str]) -> list[str]:
    """The ids without duplicates; 422 if one is not a configured provider."""
    unique = list(dict.fromkeys(provider_ids))
    if unique:
        known = set(
            (
                await db.execute(
                    # Share-locked until commit: a change of the provider's destination
                    # (which takes the row for update) and a list that starts allowing it
                    # cannot interleave.
                    select(ProviderRow.id)
                    .where(ProviderRow.id.in_(unique))
                    .with_for_update(read=True)
                )
            ).scalars()
        )
        if unknown := [p for p in unique if p not in known]:
            raise MelchiorError(
                422, "unknown_provider", f"Unknown provider: {', '.join(sorted(unknown))}"
            )
    return unique


def check_document_providers(allowed: list[str] | None, collection: Collection) -> None:
    """A document can only narrow its collection's provider list."""
    if allowed is None:
        return
    extra = set(allowed) - set(collection.allowed_providers)
    if extra:
        raise MelchiorError(
            422,
            "allowed_providers_not_subset",
            "A document can only allow providers its collection allows",
        )


def normalize_content(text: str) -> str:
    """Line endings as ``\n``; the form stored and hashed."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


# --- versions ------------------------------------------------------------------------


async def current_version(db: AsyncSession, document: Document) -> DocumentVersion | None:
    if document.current_version_id is None:
        return None
    # access: authorized — callers pass a document loaded through a predicate (or the
    # indexer's own claim)
    return (
        await db.execute(
            select(DocumentVersion).where(DocumentVersion.id == document.current_version_id)
        )
    ).scalar_one_or_none()


async def current_text(db: AsyncSession, document: Document) -> str:
    """The text of the document's current version ("" if it has none)."""
    version = await current_version(db, document)
    return version.content if version is not None else ""


@dataclass(frozen=True, slots=True)
class SavedContent:
    version: DocumentVersion
    created: bool


async def save_content(
    db: AsyncSession,
    document: Document,
    *,
    content: str,
    user_id: uuid.UUID,
    note: str | None = None,
    initial: bool = False,
    ocr: dict[str, Any] | None = None,
) -> SavedContent:
    """Store ``content`` as the next version if it differs from the current one.

    The caller holds a row lock on ``document`` (``SELECT ... FOR UPDATE``) and commits.
    A new version marks the document ``pending`` for the indexer, clears any index
    error and, for imported documents, flags the text as edited (unless ``initial``).
    Identical content changes nothing.
    """
    digest = storage.sha256_hex(content.encode("utf-8"))
    current = await current_version(db, document)
    if current is not None and current.content_hash == digest:
        return SavedContent(current, created=False)
    # access: authorized — the caller holds a row lock taken through a predicate
    last = (
        await db.execute(
            select(DocumentVersion.number)
            .where(DocumentVersion.document_id == document.id)
            .order_by(DocumentVersion.number.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    version = DocumentVersion(
        document_id=document.id,
        number=(last or 0) + 1,
        content=content,
        content_hash=digest,
        created_by=user_id,
        note=note,
        ocr=ocr,
    )
    db.add(version)
    await db.flush()
    document.current_version_id = version.id
    document.index_status = IndexStatus.PENDING.value
    document.index_error = None
    if document.kind == DocumentKind.IMPORTED.value and not initial:
        document.text_modified = True
    if not initial:
        from magi.casper import notify

        # Readers who pinned or cited it hear of the new version (shared documents only).
        await notify.document_changed(db, document_id=document.id, actor_id=user_id)
    return SavedContent(version, created=True)


def request_reindex(document: Document) -> None:
    document.index_status = IndexStatus.PENDING.value
    document.index_error = None


# --- entities ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DetectedEntity:
    type: str
    value: str
    occurrences: int


@dataclass(frozen=True, slots=True)
class DetectedEntities:
    items: list[DetectedEntity]
    # True when the list may be incomplete: the document is not indexed yet (entities
    # come from a bounded prefix of its text) or the indexer hit an entity cap.
    partial: bool


def _count_entities(text: str) -> list[DetectedEntity]:
    counts = Counter((e.type, e.value) for e in entities.extract_all(text))
    return [DetectedEntity(t, v, n) for (t, v), n in counts.items()]


async def detected_entities(db: AsyncSession, document: Document) -> DetectedEntities:
    """Regex entities of the current version.

    Read from the chunk entities of the current version once it is indexed. Before
    that they are computed, in a worker thread, from the first
    ``MAGI_ENTITIES_PREVIEW_CHARS`` characters of the text, and marked partial.
    """
    if document.index_status == IndexStatus.READY.value and document.current_version_id:
        current = VersionChunk.version_id == document.current_version_id
        # access: authorized — callers pass a document loaded through a predicate
        rows = (
            await db.execute(
                select(Entity.type, Entity.value, func.sum(ChunkEntity.occurrences))
                .select_from(VersionChunk)
                .join(ChunkEntity, ChunkEntity.chunk_id == VersionChunk.chunk_id)
                .join(Entity, Entity.id == ChunkEntity.entity_id)
                .where(current)
                .group_by(Entity.type, Entity.value)
                .having(func.sum(ChunkEntity.occurrences) > 0)
            )
        ).all()
        # access: authorized — callers pass a document loaded through a predicate
        truncated = (
            await db.execute(
                select(
                    exists()
                    .where(current, Chunk.id == VersionChunk.chunk_id)
                    .where(Chunk.entities_truncated)
                )
            )
        ).scalar_one()
        return DetectedEntities(
            [DetectedEntity(t, v, int(n)) for t, v, n in rows], partial=bool(truncated)
        )
    text = (await current_text(db, document))[: get_settings().entities_preview_chars]
    items = await anyio.to_thread.run_sync(_count_entities, text)
    return DetectedEntities(items, partial=True)


@dataclass(frozen=True, slots=True)
class EffectiveEntity:
    type: str
    value: str
    origin: str  # "detected", "manual" or "import"
    occurrences: int | None


@dataclass(frozen=True, slots=True)
class EffectiveEntities:
    items: list[EffectiveEntity]
    removed: list[tuple[str, str]]
    partial: bool
    index_status: str


async def effective_entities(db: AsyncSession, document: Document) -> EffectiveEntities:
    """Detected entities with the manual corrections applied."""
    found = await detected_entities(db, document)
    detected = {(d.type, d.value): d for d in found.items}
    # access: authorized — callers pass a document loaded through a predicate
    rows = (
        await db.execute(
            select(
                Entity.type,
                Entity.value,
                DocumentEntityOverride.action,
                DocumentEntityOverride.origin,
            )
            .join(DocumentEntityOverride, DocumentEntityOverride.entity_id == Entity.id)
            .where(DocumentEntityOverride.document_id == document.id)
        )
    ).all()
    removed: list[tuple[str, str]] = []
    items: dict[tuple[str, str], EffectiveEntity] = {
        k: EffectiveEntity(d.type, d.value, "detected", d.occurrences) for k, d in detected.items()
    }
    for etype, value, action, origin in rows:
        if action == OverrideAction.REMOVE.value:
            items.pop((etype, value), None)
            removed.append((etype, value))
        elif (etype, value) not in items:
            items[(etype, value)] = EffectiveEntity(etype, value, origin, None)
    return EffectiveEntities(
        items=sorted(items.values(), key=lambda e: (e.type, e.value)),
        removed=sorted(removed),
        partial=found.partial,
        index_status=document.index_status,
    )


def normalize_entity(entity_type: str, raw: str) -> str:
    value = entities.normalize(entity_type, raw)
    if value is None:
        raise MelchiorError(422, "invalid_entity_value", f"Not a valid {entity_type} value")
    return value


async def get_or_create_entity(db: AsyncSession, entity_type: str, value: str) -> Entity:
    # access: internal — entity vocabulary row for a correction on an authorized document
    await db.execute(
        pg_insert(Entity)
        .values(type=entity_type, value=value)
        .on_conflict_do_nothing(index_elements=["type", "value"])
    )
    # access: internal — the vocabulary row just ensured above
    return (
        await db.execute(select(Entity).where(Entity.type == entity_type, Entity.value == value))
    ).scalar_one()


async def find_entity(db: AsyncSession, entity_type: str, value: str) -> Entity | None:
    # access: internal — vocabulary lookup; callers answer the same whether it exists
    return (
        await db.execute(select(Entity).where(Entity.type == entity_type, Entity.value == value))
    ).scalar_one_or_none()


def contains_entity(entity_id: uuid.UUID) -> ColumnElement[bool]:
    """Condition on ``Document``: its current version holds the entity (through chunk
    entities), or a manual override adds it, and no override removes it. Combine with
    ``access.visible_to`` in the same query."""
    # access: fragment — a condition on Document; callers add access.visible_to
    in_chunks = exists(
        select(1)
        .select_from(ChunkEntity)
        .join(VersionChunk, VersionChunk.chunk_id == ChunkEntity.chunk_id)
        .where(
            ChunkEntity.entity_id == entity_id,
            VersionChunk.version_id == Document.current_version_id,
        )
    )
    # access: fragment — a condition on Document; callers add access.visible_to
    override = (
        select(DocumentEntityOverride.action)
        .where(
            DocumentEntityOverride.document_id == Document.id,
            DocumentEntityOverride.entity_id == entity_id,
        )
        .scalar_subquery()
    )
    return or_(
        and_(in_chunks, or_(override.is_(None), override != OverrideAction.REMOVE.value)),
        override == OverrideAction.ADD.value,
    )


_IMPORT_BATCH = 1000


async def add_import_entities(
    db: AsyncSession, document: Document, items: Iterable[tuple[str, str]]
) -> int:
    """Store indicators taken from the structured fields of an import as ``add`` overrides
    with origin ``import`` and no author. Values must already be normalised. The caller
    owns the transaction. Safe to repeat."""
    unique = list(dict.fromkeys(items))
    for start in range(0, len(unique), _IMPORT_BATCH):
        batch = unique[start : start + _IMPORT_BATCH]
        # access: internal — entity vocabulary rows for a document the caller just created
        await db.execute(
            pg_insert(Entity)
            .values([{"type": t, "value": v} for t, v in batch])
            .on_conflict_do_nothing(index_elements=["type", "value"])
        )
        # access: internal — the vocabulary rows just ensured above
        ids = (
            await db.execute(
                select(Entity.id).where(
                    tuple_(Entity.type, Entity.value).in_([(t, v) for t, v in batch])
                )
            )
        ).scalars()
        # access: internal — overrides of the document the caller has just created
        stmt = pg_insert(DocumentEntityOverride).values(
            [
                {
                    "document_id": document.id,
                    "entity_id": entity_id,
                    "action": OverrideAction.ADD.value,
                    "origin": OverrideOrigin.IMPORT.value,
                    "imported": True,
                    "created_by": None,
                }
                for entity_id in ids
            ]
        )
        # A person's correction already there keeps its action and origin; it only
        # learns that the import supplied the entity.
        await db.execute(
            stmt.on_conflict_do_update(
                index_elements=["document_id", "entity_id"], set_={"imported": True}
            )
        )
    return len(unique)
