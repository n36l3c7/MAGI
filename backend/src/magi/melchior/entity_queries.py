"""Entity pages, entity search and correlation between documents.

Every number here is computed over the documents the caller may read, inside the SQL:
``effective`` applies ``access.visible_to`` (shared documents and the caller's own; a
personal document of someone else never, for any role; soft-deleted documents never)
before anything is counted, grouped or scored. Nothing is filtered afterwards.

The *effective* entities of a document are the entities of the chunks of its current
version (with at least one occurrence outside the repeated overlap), minus the entities a
``remove`` correction takes out, plus the ones an ``add`` correction puts in. The same
definition serves lists, counts, co-occurrences and correlation, so they always agree.
AT Field does not apply here: it limits what is sent to a provider, not what a member
may browse.
"""

import math
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Float,
    Select,
    Subquery,
    and_,
    any_,
    case,
    cast,
    desc,
    distinct,
    exists,
    func,
    literal,
    not_,
    null,
    or_,
    select,
    tuple_,
    union_all,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

from magi.casper import session_access
from magi.casper.models import ChatSession, Message, MessageStatus
from magi.melchior import access
from magi.melchior.models import (
    ChunkEntity,
    Collection,
    Document,
    DocumentEntityOverride,
    DocumentVisibility,
    Entity,
    EntityType,
    OverrideAction,
    OverrideOrigin,
    VersionChunk,
)
from magi.orchestrator.models import MessageContextItem, MessageProvenance

# Correlation: weight of a shared entity by type, divided by ln(1 + n), n = readable
# documents holding it. Entities held by more than a quarter of the readable documents
# (and by at least ``COMMON_MIN_DOCUMENTS``) are ignored.
TYPE_WEIGHTS: dict[str, float] = {
    EntityType.HASH.value: 5.0,
    EntityType.URL.value: 4.0,
    EntityType.IP.value: 4.0,
    EntityType.EMAIL.value: 3.0,
    EntityType.FILENAME.value: 2.0,
    EntityType.DOMAIN.value: 2.0,
    EntityType.CVE.value: 1.5,
    EntityType.ASN.value: 1.0,
    EntityType.MITRE.value: 0.5,
}
COMMON_SHARE_DENOMINATOR = 4  # "more than 25%": 4 * n > total
COMMON_MIN_DOCUMENTS = 20
COOCCURRING_LIMIT = 20
SESSIONS_LIMIT = 20
SHARED_PER_ITEM = 5
# Entities of one document that take part in its correlation (imports can carry
# thousands of indicators).
MAX_CORRELATION_ENTITIES = 500

SOURCE_REGEX = "regex"
SOURCE_MANUAL = "manual"
SOURCE_IMPORT = "import"


@dataclass(frozen=True, slots=True)
class Reader:
    user_id: uuid.UUID
    # Whether the caller may read shared documents (``documents.read_shared``).
    include_shared: bool
    # The caller is an API key without ``documents.read_shared``: the owner's exemption (they
    # always read the answers to their own questions) does not apply.
    narrowed: bool = False


# --- ranking, in Python (the SQL below computes the same) -----------------------------


def too_common(documents: int, total: int) -> bool:
    """Whether an entity held by ``documents`` of ``total`` readable documents is too
    common to tell documents apart."""
    return documents >= COMMON_MIN_DOCUMENTS and COMMON_SHARE_DENOMINATOR * documents > total


def contribution(entity_type: str, documents: int) -> float:
    """What one shared entity adds to the score of a pair of documents."""
    return TYPE_WEIGHTS.get(entity_type, 0.0) / math.log(1 + documents)


def pair_score(shared: Iterable[tuple[str, int]], total: int) -> float:
    """Score of two documents sharing ``(type, documents)`` entities."""
    return sum(contribution(t, n) for t, n in shared if not too_common(n, total))


# --- the effective entities of readable documents ------------------------------------


def effective(
    reader: Reader,
    *,
    entity_ids: Sequence[uuid.UUID] | Select[Any] | None = None,
    document_ids: Sequence[uuid.UUID] | Select[Any] | None = None,
    name: str = "effective",
) -> Subquery:
    """``(document_id, entity_id, occurrences, source)`` for every document ``reader``
    may read and every effective entity of it. ``occurrences`` is NULL for an entity a
    correction adds; ``source`` is ``regex``, ``manual`` or ``import`` (the correction's
    ``origin``: an indicator from the structured fields of an import).
    ``entity_ids`` and ``document_ids`` narrow the rows early (indexes)."""
    visible = access.visible_to(reader.user_id, include_shared=reader.include_shared)
    detected_filters: list[ColumnElement[bool]] = [ChunkEntity.occurrences > 0]
    added_filters: list[ColumnElement[bool]] = [
        DocumentEntityOverride.action == OverrideAction.ADD.value
    ]
    if entity_ids is not None:
        detected_filters.append(ChunkEntity.entity_id.in_(entity_ids))
        added_filters.append(DocumentEntityOverride.entity_id.in_(entity_ids))
    if document_ids is not None:
        detected_filters.append(Document.id.in_(document_ids))
        added_filters.append(DocumentEntityOverride.document_id.in_(document_ids))
    removed = aliased(DocumentEntityOverride)
    in_chunks = aliased(ChunkEntity)
    in_version = aliased(VersionChunk)
    detected = (
        select(
            Document.id.label("document_id"),
            ChunkEntity.entity_id.label("entity_id"),
            func.sum(ChunkEntity.occurrences).label("occurrences"),
            literal(SOURCE_REGEX).label("source"),
        )
        .select_from(Document)
        .join(VersionChunk, VersionChunk.version_id == Document.current_version_id)
        .join(ChunkEntity, ChunkEntity.chunk_id == VersionChunk.chunk_id)
        .where(
            visible,
            *detected_filters,
            ~exists().where(
                removed.document_id == Document.id,
                removed.entity_id == ChunkEntity.entity_id,
                removed.action == OverrideAction.REMOVE.value,
            ),
        )
        .group_by(Document.id, ChunkEntity.entity_id)
    )
    added = (
        select(
            DocumentEntityOverride.document_id.label("document_id"),
            DocumentEntityOverride.entity_id.label("entity_id"),
            cast(null(), detected.selected_columns.occurrences.type).label("occurrences"),
            case(
                (
                    DocumentEntityOverride.origin == OverrideOrigin.IMPORT.value,
                    literal(SOURCE_IMPORT),
                ),
                else_=literal(SOURCE_MANUAL),
            ).label("source"),
        )
        .join(Document, Document.id == DocumentEntityOverride.document_id)
        .where(
            visible,
            *added_filters,
            ~exists().where(
                in_version.version_id == Document.current_version_id,
                in_chunks.chunk_id == in_version.chunk_id,
                in_chunks.entity_id == DocumentEntityOverride.entity_id,
                in_chunks.occurrences > 0,
            ),
        )
    )
    return union_all(detected, added).subquery(name)


async def among_documents(
    db: AsyncSession,
    reader: Reader,
    document_ids: Sequence[uuid.UUID],
    pairs: Sequence[tuple[str, str]],
) -> dict[tuple[str, str], uuid.UUID]:
    """Of ``(type, value)`` ``pairs``, the ones that are effective entities of at least
    one of ``document_ids`` the reader may read, with their entity id."""
    if not document_ids or not pairs:
        return {}
    wanted = select(Entity.id).where(tuple_(Entity.type, Entity.value).in_(list(pairs)))
    eff = effective(reader, entity_ids=wanted, document_ids=document_ids)
    rows = await db.execute(
        select(Entity.type, Entity.value, Entity.id)
        .join(eff, eff.c.entity_id == Entity.id)
        .distinct()
    )
    return {(kind, value): entity_id for kind, value, entity_id in rows}


# --- types and search ----------------------------------------------------------------


async def type_counts(db: AsyncSession, reader: Reader) -> dict[str, int]:
    """Distinct entities per type with at least one readable document (every type)."""
    eff = effective(reader)
    rows = (
        await db.execute(
            select(Entity.type, func.count(distinct(eff.c.entity_id)))
            .join(eff, eff.c.entity_id == Entity.id)
            .group_by(Entity.type)
        )
    ).all()
    found = {t: int(n) for t, n in rows}
    return {t.value: found.get(t.value, 0) for t in EntityType}


@dataclass(frozen=True, slots=True)
class EntityCount:
    type: str
    value: str
    documents: int


def _like(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


async def search(
    db: AsyncSession,
    reader: Reader,
    *,
    q: str | None,
    entity_type: str | None,
    limit: int,
    offset: int,
) -> tuple[list[EntityCount], int]:
    """Entities whose value contains ``q`` (case-insensitive), with how many readable
    documents hold each. Most widespread first."""
    conditions: list[ColumnElement[bool]] = []
    if entity_type is not None:
        conditions.append(Entity.type == entity_type)
    if q:
        conditions.append(Entity.value.ilike(_like(q), escape="\\"))
    # access: internal — vocabulary ids; they only narrow the filtered query below
    matching = select(Entity.id).where(*conditions) if conditions else None
    eff = effective(reader, entity_ids=matching)
    counts = (
        select(
            eff.c.entity_id.label("entity_id"),
            func.count(distinct(eff.c.document_id)).label("documents"),
        )
        .group_by(eff.c.entity_id)
        .subquery("counts")
    )
    total = (await db.execute(select(func.count()).select_from(counts))).scalar_one()
    rows = (
        await db.execute(
            select(Entity.type, Entity.value, counts.c.documents)
            .join(counts, counts.c.entity_id == Entity.id)
            .order_by(desc(counts.c.documents), Entity.type, Entity.value)
            .limit(limit)
            .offset(offset)
        )
    ).all()
    return [EntityCount(t, v, int(n)) for t, v, n in rows], int(total)


# --- one entity ----------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class EntityDocument:
    document_id: uuid.UUID
    title: str
    doc_type: str
    collection_id: uuid.UUID
    collection_name: str
    tlp: str
    visibility: str
    updated_at: datetime
    occurrences: int | None
    source: str


@dataclass(frozen=True, slots=True)
class CitingSession:
    session_id: uuid.UUID
    title: str
    last_cited_at: datetime


@dataclass(frozen=True, slots=True)
class EntityDetail:
    documents: int
    first_seen: datetime
    last_seen: datetime
    items: list[EntityDocument]
    cooccurring: list[EntityCount]
    sessions: list[CitingSession]


async def entity_id_of(db: AsyncSession, entity_type: str, value: str) -> uuid.UUID:
    """The id of the entity, or a random one: callers run the same filtered queries
    either way, so the answer (status and body) never tells whether the value exists in
    documents the caller cannot read.

    What is not guaranteed: constant time. The filtered queries start from the entity's
    links (index lookups on ``chunk_entities.entity_id`` and on the corrections), and the
    visibility filter is applied to the documents those links lead to, inside the same
    statement. Their cost therefore grows with the number of links of the value across
    all documents, readable or not (bounded per document by the indexer's entity caps).
    Starting from the caller's visible documents instead cannot be imposed on the
    PostgreSQL planner (it picks the entity index whenever the value is rare) and would
    cost a probe per chunk of every visible document on each page view."""
    # access: internal — vocabulary lookup; the id only feeds filtered queries
    found = (
        await db.execute(select(Entity.id).where(Entity.type == entity_type, Entity.value == value))
    ).scalar_one_or_none()
    return found if found is not None else uuid.uuid4()


async def entity_detail(
    db: AsyncSession,
    reader: Reader,
    entity_id: uuid.UUID,
    *,
    limit: int,
    offset: int,
    with_sessions: bool,
) -> EntityDetail | None:
    """Readable documents holding the entity, with first and last seen, co-occurring
    entities and the readable sessions that cited those documents. None when no
    readable document holds it."""
    eff = effective(reader, entity_ids=[entity_id], name="holders")
    summary = (
        await db.execute(
            select(
                func.count(distinct(eff.c.document_id)),
                func.min(Document.created_at),
                func.max(Document.updated_at),
            ).join(eff, eff.c.document_id == Document.id)
        )
    ).one()
    count, first_seen, last_seen = int(summary[0]), summary[1], summary[2]
    if count == 0 or first_seen is None or last_seen is None:
        return None
    rows = (
        await db.execute(
            select(
                Document.id,
                Document.title,
                Document.doc_type,
                Document.collection_id,
                Collection.name,
                Document.tlp,
                Document.visibility,
                Document.updated_at,
                eff.c.occurrences,
                eff.c.source,
            )
            .join(eff, eff.c.document_id == Document.id)
            .join(Collection, Collection.id == Document.collection_id)
            .order_by(Document.updated_at.desc(), Document.id)
            .limit(limit)
            .offset(offset)
        )
    ).all()
    items = [
        EntityDocument(
            document_id=r[0],
            title=r[1],
            doc_type=r[2],
            collection_id=r[3],
            collection_name=r[4],
            tlp=r[5],
            visibility=r[6],
            updated_at=r[7],
            occurrences=None if r[8] is None else int(r[8]),
            source=r[9],
        )
        for r in rows
    ]
    return EntityDetail(
        documents=count,
        first_seen=first_seen,
        last_seen=last_seen,
        items=items,
        cooccurring=await _cooccurring(db, reader, entity_id),
        sessions=await _citing_sessions(db, reader, entity_id) if with_sessions else [],
    )


async def _cooccurring(db: AsyncSession, reader: Reader, entity_id: uuid.UUID) -> list[EntityCount]:
    """Other entities of the readable documents holding ``entity_id``, by how many of
    those documents hold them."""
    holders = effective(reader, entity_ids=[entity_id], name="holders")
    others = effective(reader, document_ids=select(holders.c.document_id), name="others")
    together = func.count(distinct(others.c.document_id))
    rows = (
        await db.execute(
            select(Entity.type, Entity.value, together)
            .join(others, others.c.entity_id == Entity.id)
            .where(Entity.id != entity_id)
            .group_by(Entity.id, Entity.type, Entity.value)
            .order_by(desc(together), Entity.type, Entity.value)
            .limit(COOCCURRING_LIMIT)
        )
    ).all()
    return [EntityCount(t, v, int(n)) for t, v, n in rows]


async def _citing_sessions(
    db: AsyncSession, reader: Reader, entity_id: uuid.UUID
) -> list[CitingSession]:
    """Sessions the reader may read whose answers cited a readable document holding the
    entity. An answer the message list withholds from the reader does not count: the
    link would be news to them."""
    holders = effective(reader, entity_ids=[entity_id], name="holders")
    readable = access.readable_in_sessions(reader.user_id, include_shared=reader.include_shared)
    is_owner = ChatSession.owner_id == reader.user_id
    # The rules of the message list (``casper/routes/messages.py``), in SQL:
    # - another reader: an answer is withheld when its provenance holds a document they
    #   may not read, except personal documents acknowledged when the session was shared
    #   (``ChatSession.acknowledged_authors``: its owner's) or kept by the answer
    #   (``Message.acknowledged_author_ids``);
    # - the owner: their own answers are never withheld; an answer someone else asked
    #   (or whose asker is unknown), or from before they took the session over, is withheld
    #   when its provenance holds a document the owner may not read.
    acknowledged = and_(
        or_(
            Document.author_id == any_(ChatSession.acknowledged_authors),
            Message.acknowledges(Document.author_id),
        ),
        Document.visibility == DocumentVisibility.PERSONAL.value,
    )
    hidden = and_(not_(readable), not_(acknowledged))

    item = aliased(MessageContextItem)
    unreadable_provenance = or_(
        exists(
            select(MessageProvenance.document_id)
            .join(Document, Document.id == MessageProvenance.document_id)
            .where(MessageProvenance.message_id == Message.id, hidden)
        ),
        exists(
            select(item.document_id)
            .join(Document, Document.id == item.document_id)
            .where(item.message_id == Message.id, hidden)
        ),
    )

    question = aliased(Message)
    asked_by_owner = exists(
        select(question.id).where(
            question.session_id == Message.session_id,
            question.seq == Message.seq - 1,
            func.coalesce(Message.run_by_id, question.author_id) == ChatSession.owner_id,
        )
    )
    withheld = (
        unreadable_provenance
        if reader.narrowed
        else and_(
            not_(and_(is_owner, asked_by_owner, ChatSession.owned_at_sql(Message.created_at))),
            unreadable_provenance,
        )
    )
    last = func.max(Message.created_at)
    rows = (
        await db.execute(
            select(ChatSession.id, ChatSession.title, last)
            .select_from(MessageContextItem)
            .join(Message, Message.id == MessageContextItem.message_id)
            .join(ChatSession, ChatSession.id == Message.session_id)
            .where(
                MessageContextItem.cited.is_(True),
                MessageContextItem.document_id.in_(select(holders.c.document_id)),
                Message.role == "assistant",
                Message.active,
                Message.status != MessageStatus.STREAMING.value,
                session_access.readable_by(reader.user_id),
                ~withheld,
            )
            .group_by(ChatSession.id, ChatSession.title)
            .order_by(desc(last), ChatSession.id)
            .limit(SESSIONS_LIMIT)
        )
    ).all()
    return [CitingSession(sid, title, at) for sid, title, at in rows]


# --- one document --------------------------------------------------------------------


async def seen_elsewhere(
    db: AsyncSession, reader: Reader, document_id: uuid.UUID, pairs: Sequence[tuple[str, str]]
) -> dict[tuple[str, str], int]:
    """For each ``(type, value)``, how many other readable documents hold it."""
    if not pairs:
        return {}
    # access: internal — vocabulary ids; they only narrow the filtered query below
    known = select(Entity.id).where(tuple_(Entity.type, Entity.value).in_(list(pairs)))
    eff = effective(reader, entity_ids=known, name="elsewhere")
    rows = (
        await db.execute(
            select(Entity.type, Entity.value, func.count(distinct(eff.c.document_id)))
            .join(eff, eff.c.entity_id == Entity.id)
            .where(eff.c.document_id != document_id)
            .group_by(Entity.type, Entity.value)
        )
    ).all()
    return {(t, v): int(n) for t, v, n in rows}


@dataclass(frozen=True, slots=True)
class RelatedDocument:
    document_id: uuid.UUID
    title: str
    doc_type: str
    collection_name: str
    tlp: str
    updated_at: datetime
    score: float
    shared: list[EntityCount]


def _weight() -> ColumnElement[float]:
    return case(
        *((Entity.type == t, literal(w, Float)) for t, w in TYPE_WEIGHTS.items()),
        else_=literal(0.0, Float),
    )


def _related_statement(
    reader: Reader, document_id: uuid.UUID, limit: int
) -> Select[*tuple[Any, ...]]:
    """One statement: the best ``limit`` readable documents sharing entities with
    ``document_id``, one row per (document, shared entity), best documents first.

    Entities of the document that no other readable document holds, or that are too
    common, are left out; of the rest, at most ``MAX_CORRELATION_ENTITIES`` count, the
    heaviest type first, then the rarest. Every count is over readable documents."""
    visible = access.visible_to(reader.user_id, include_shared=reader.include_shared)
    mine = effective(reader, document_ids=[document_id], name="mine")
    # Every readable document holding one of those entities: the heavy part, once.
    sharing = select(
        effective(reader, entity_ids=select(mine.c.entity_id), name="sharing_rows")
    ).cte("sharing")
    total = select(func.count()).select_from(Document).where(visible).scalar_subquery()
    freq = (
        select(
            sharing.c.entity_id.label("entity_id"),
            func.count(distinct(sharing.c.document_id)).label("documents"),
        )
        .group_by(sharing.c.entity_id)
        .cte("freq")
    )
    common = and_(
        freq.c.documents >= COMMON_MIN_DOCUMENTS,
        COMMON_SHARE_DENOMINATOR * freq.c.documents > total,
    )
    weight = _weight()
    kept = (
        select(freq.c.entity_id, freq.c.documents, weight.label("weight"))
        .join(Entity, Entity.id == freq.c.entity_id)
        .where(freq.c.documents >= 2, not_(common))
        .order_by(desc(weight), freq.c.documents, freq.c.entity_id)
        .limit(MAX_CORRELATION_ENTITIES)
        .cte("kept")
    )
    contrib = (
        select(
            sharing.c.document_id.label("document_id"),
            sharing.c.entity_id.label("entity_id"),
            kept.c.documents.label("documents"),
            (kept.c.weight / func.ln(1 + cast(kept.c.documents, Float))).label("contribution"),
        )
        .join(kept, kept.c.entity_id == sharing.c.entity_id)
        .where(sharing.c.document_id != document_id)
        .cte("contributions")
    )
    scores = (
        select(
            contrib.c.document_id.label("document_id"),
            func.sum(contrib.c.contribution).label("score"),
        )
        .group_by(contrib.c.document_id)
        .cte("scores")
    )
    ordering = (desc(scores.c.score), Document.updated_at.desc(), Document.id)
    top = (
        select(
            Document.id.label("id"),
            Document.title.label("title"),
            Document.doc_type.label("doc_type"),
            Collection.name.label("collection_name"),
            Document.tlp.label("tlp"),
            Document.updated_at.label("updated_at"),
            scores.c.score.label("score"),
            func.row_number().over(order_by=ordering).label("rank"),
        )
        .join(scores, scores.c.document_id == Document.id)
        .join(Collection, Collection.id == Document.collection_id)
        .where(visible)
        .order_by(*ordering)
        .limit(limit)
        .cte("top")
    )
    return (
        select(
            top.c.id,
            top.c.title,
            top.c.doc_type,
            top.c.collection_name,
            top.c.tlp,
            top.c.updated_at,
            top.c.score,
            Entity.type,
            Entity.value,
            contrib.c.documents,
            contrib.c.contribution,
        )
        .join(contrib, contrib.c.document_id == top.c.id)
        .join(Entity, Entity.id == contrib.c.entity_id)
        .order_by(top.c.rank, desc(contrib.c.contribution), Entity.type, Entity.value)
    )


async def related(
    db: AsyncSession, reader: Reader, document_id: uuid.UUID, *, limit: int
) -> list[RelatedDocument]:
    """Readable documents sharing entities with ``document_id``, best first (score, then
    most recently updated, then id), each with its top shared entities."""
    rows = (await db.execute(_related_statement(reader, document_id, limit))).all()
    found: dict[uuid.UUID, RelatedDocument] = {}
    for r in rows:
        item = found.get(r[0])
        if item is None:
            item = RelatedDocument(
                document_id=r[0],
                title=r[1],
                doc_type=r[2],
                collection_name=r[3],
                tlp=r[4],
                updated_at=r[5],
                score=float(r[6]),
                shared=[],
            )
            found[r[0]] = item
        if len(item.shared) < SHARED_PER_ITEM:
            item.shared.append(EntityCount(r[7], r[8], int(r[9])))
    return list(found.values())
