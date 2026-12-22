"""Hybrid search over the chunks of current document versions.

``search(db, request, user_id=..., include_shared=...)`` runs three branches and fuses
them with Reciprocal Rank Fusion:

- ``semantic``: cosine distance between the query embedding and chunk embeddings
  (HNSW index, iterative scan so filtering never starves the result).
- ``exact``: literal match of identifier-like tokens and quoted phrases (``10.0.0.1``,
  hashes, ``CVE-2024-3094``, ``srv-dc01.corp.local``) through the trigram index, with
  word boundaries; plus full-text match of the remaining words on ``tsv``.
- ``entity``: entities extracted from the query with the ingest regexes, matched through
  ``chunk_entities`` and the documents' manual corrections (``remove`` suppresses,
  ``add`` matches the document).

Every branch applies the same filter inside its SQL: visibility (``access.visible_to``),
live documents, current version only, collections not archived
(``access.collection_active``), chosen collections, provider allowed
(``access.allowed_for``), excluded documents. All user input is bound as parameters.

A chunk found by an identifier (literal or entity) always ranks above chunks found
only by meaning or by words.
"""

import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import Select, and_, case, distinct, exists, func, literal, or_, select, tuple_
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from magi.casper import instance_settings
from magi.melchior import access, entities
from magi.melchior.embedding import EmbeddingRunner, get_runner, verify_model
from magi.melchior.models import (
    Chunk,
    ChunkEntity,
    Collection,
    Document,
    DocumentEntityOverride,
    Entity,
    OverrideAction,
    VersionChunk,
)

REASON_EXACT = "exact"
REASON_SEMANTIC = "semantic"
REASON_ENTITY = "entity"
REASONS = (REASON_EXACT, REASON_SEMANTIC, REASON_ENTITY)

# What a search request of the API may ask for, and what the assembly of a context may.
MAX_LIMIT = 50
MAX_CONTEXT_LIMIT = 200
SNIPPET_CHARS = 240
MAX_LITERALS = 10
MAX_TERMS = 20
# Larger than any sum of RRF contributions (3 branches x weight / (k + 1)).
IDENTIFIER_BOOST = 10.0
_EF_SEARCH_MAX = 1000

_STOPWORDS = frozenset(
    """
    the and for are but not you all any can had her was one our out has have how what
    when where which who why with this that from they them their there then than into
    about does did your its also been were will would should could shall may might
    is a an of to in on at by or be it as do if no so we he she my me us
    il lo la le gli una uno del della dei delle degli che chi non per con come dove
    quando cosa sono sei era erano essere stato nel nella nei nelle sul sulla sui
    alla alle agli dal dalla dai tra fra suo sua suoi sue mio mia questo questa questi
    queste quello quella anche più ma se ci si ne di da in un al ed o è
    """.split()
)


@dataclass(frozen=True, slots=True)
class SearchRequest:
    query: str
    # None: every collection. An empty list matches nothing.
    collection_ids: Sequence[uuid.UUID] | None = None
    # When set, only collections (and documents) that allow this provider.
    provider_id: str | None = None
    exclude_document_ids: Sequence[uuid.UUID] = ()
    # When set, only these documents (still filtered like every other result).
    document_ids: Sequence[uuid.UUID] | None = None
    # False: the user's own personal documents are left out too (shared chat sessions).
    include_own_personal: bool = True
    # True: a reader of live shared documents only, whoever calls: nobody's personal
    # document matches, and ``user_id`` / ``include_shared`` are not consulted (the
    # evaluation runner, which acts for no user).
    shared_only: bool = False
    limit: int = 10
    # One hit per document (its best chunk) instead of one per chunk.
    group_by_document: bool = False


@dataclass(frozen=True, slots=True)
class SearchHit:
    chunk_id: uuid.UUID
    document_id: uuid.UUID
    version_id: uuid.UUID
    title: str
    collection_id: uuid.UUID
    collection_name: str
    heading_path: str
    snippet: str
    reasons: list[str]
    # Per-branch scores in [0, 1]: semantic = cosine similarity, exact = share of
    # literals matched (or a normalized full-text rank), entity = share of the query's
    # entities matched.
    scores: dict[str, float]
    # Fused rank score; only the order is meaningful.
    score: float
    tlp: str
    doc_type: str
    tags: list[str]
    visibility: str
    # The whole chunk, for the second stage (``melchior.rerank``); never returned as such.
    text: str = field(default="", repr=False)
    # Found by an identifier (a literal or an entity): always above the others.
    identifier: bool = False
    # Set by the second stage only; ``score`` keeps the hybrid value.
    rerank_score: float | None = None
    # With grouping: chunks of this document among all candidates of every branch
    # (semantic neighbours included). Always 1 without grouping.
    matched_chunks: int = 1


@dataclass(slots=True)
class _Analysis:
    literals: list[str] = field(default_factory=list)
    terms: list[str] = field(default_factory=list)
    entities: list[tuple[str, str]] = field(default_factory=list)


_QUOTED = re.compile(r'"([^"]{3,200})"')
_IDENTIFIER = re.compile(r"[\w][\w.:\-/\\@]*[\w]")
_IDENT_PUNCT = re.compile(r"[.:\-/\\@_]")
_TERM = re.compile(r"\w+")


def analyze(query: str) -> _Analysis:
    """Split a query into literals, full-text terms and entities. Defanged indicators
    are restored first, as at ingest."""
    clean = entities.refang(query)
    result = _Analysis(entities=entities.unique(entities.extract_all(clean)))
    rest = clean
    seen: set[str] = set()

    def add_literal(value: str) -> None:
        key = value.lower()
        # A quoted run of blanks is no literal (nothing to match, no boundary to build).
        if key and key not in seen and len(result.literals) < MAX_LITERALS:
            seen.add(key)
            result.literals.append(value)

    for m in _QUOTED.finditer(clean):
        add_literal(m.group(1).strip())
    rest = _QUOTED.sub(" ", rest)
    for m in _IDENTIFIER.finditer(rest):
        token = m.group(0)
        has_digit = any(ch.isdigit() for ch in token)
        has_alpha = any(ch.isalpha() for ch in token)
        if 4 <= len(token) <= 200 and (
            (has_digit and has_alpha) or (_IDENT_PUNCT.search(token) and len(token) >= 5)
        ):
            add_literal(token)
    for literal_value in result.literals:
        rest = re.sub(re.escape(literal_value), " ", rest, flags=re.IGNORECASE)
    terms: dict[str, None] = {}
    for word in _TERM.findall(rest.lower()):
        if len(word) >= 3 and word not in _STOPWORDS and not word.isdigit():
            terms.setdefault(word, None)
    result.terms = list(terms)[:MAX_TERMS]
    return result


def _like_pattern(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _boundary_regex(value: str) -> str:
    """PostgreSQL ARE matching ``value`` literally, not inside a longer word."""
    body = "".join(ch if (ch.isalnum() or ch == "_") else "\\" + ch for ch in value)
    before = "(^|[^[:alnum:]_])" if (value[0].isalnum() or value[0] == "_") else ""
    after = "([^[:alnum:]_]|$)" if (value[-1].isalnum() or value[-1] == "_") else ""
    return before + body + after


# --- shared filter -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Scope:
    user_id: uuid.UUID
    include_shared: bool
    request: SearchRequest

    def documents(self) -> list[ColumnElement[bool]]:
        """Conditions on ``Document`` and ``Collection`` (joined)."""
        req = self.request
        reader = (
            access.shared_live()
            if req.shared_only
            else access.visible_to(
                self.user_id,
                include_shared=self.include_shared,
                include_own_personal=req.include_own_personal,
            )
        )
        conditions = [reader, access.collection_active()]
        if req.collection_ids is not None:
            conditions.append(Document.collection_id.in_(list(req.collection_ids)))
        if req.provider_id is not None:
            conditions.append(access.allowed_for(req.provider_id))
        if req.exclude_document_ids:
            conditions.append(Document.id.not_in(list(req.exclude_document_ids)))
        if req.document_ids is not None:
            conditions.append(Document.id.in_(list(req.document_ids)))
        return conditions

    def chunks(self) -> list[ColumnElement[bool]]:
        """``documents()`` plus: the chunk belongs to the document's current version."""
        # Correlated to the outer chunk and document even when the outer query joins
        # ``VersionChunk`` itself (``_first_chunks``).
        current = exists(
            select(VersionChunk.chunk_id)
            .where(
                VersionChunk.chunk_id == Chunk.id,
                VersionChunk.version_id == Document.current_version_id,
            )
            .correlate_except(VersionChunk)
        )
        return [*self.documents(), current]

    def select_chunks(self, *columns: Any) -> Select[*tuple[Any, ...]]:
        return (
            select(*columns)
            .select_from(Chunk)
            .join(Document, Document.id == Chunk.document_id)
            .join(Collection, Collection.id == Document.collection_id)
            .where(*self.chunks())
        )


# --- branches ------------------------------------------------------------------------

_Ranked = list[tuple[uuid.UUID, float]]


async def _semantic(db: AsyncSession, scope: _Scope, vector: list[float], n: int) -> _Ranked:
    # Iterative index scans keep going until enough rows pass the filter.
    await db.execute(select(func.set_config("hnsw.iterative_scan", "strict_order", True)))
    ef = str(min(_EF_SEARCH_MAX, max(40, 2 * n)))
    await db.execute(select(func.set_config("hnsw.ef_search", ef, True)))
    distance = Chunk.embedding.cosine_distance(vector)
    rows = (
        await db.execute(
            scope.select_chunks(Chunk.id, distance.label("distance"))
            .where(Chunk.embedding.is_not(None))
            .order_by(distance, Chunk.id)
            .limit(n)
        )
    ).all()
    return [(row[0], max(0.0, 1.0 - float(row[1]))) for row in rows]


async def _literal(db: AsyncSession, scope: _Scope, literals: list[str], n: int) -> _Ranked:
    if not literals:
        return []
    matches = [
        and_(
            Chunk.content.ilike(_like_pattern(value), escape="\\"),
            Chunk.content.regexp_match(_boundary_regex(value), flags="i"),
        )
        for value in literals
    ]
    matched = sum((case((m, 1), else_=0) for m in matches), literal(0))
    rows = (
        await db.execute(
            scope.select_chunks(Chunk.id, matched.label("matched"))
            .where(or_(*matches))
            .order_by(matched.desc(), Chunk.id)
            .limit(n)
        )
    ).all()
    return [(row[0], int(row[1]) / len(literals)) for row in rows]


async def _fulltext(db: AsyncSession, scope: _Scope, terms: list[str], n: int) -> _Ranked:
    if not terms:
        return []
    # Terms are \w+ words only, so the tsquery text is always well-formed.
    tsquery = func.to_tsquery("simple", literal(" | ".join(terms)))
    rank = func.ts_rank_cd(Chunk.tsv, tsquery)
    rows = (
        await db.execute(
            scope.select_chunks(Chunk.id, rank.label("rank"))
            .where(Chunk.tsv.op("@@")(tsquery))
            .order_by(rank.desc(), Chunk.id)
            .limit(n)
        )
    ).all()
    return [(row[0], float(row[1]) / (1.0 + float(row[1]))) for row in rows]


async def _entity_ids(db: AsyncSession, pairs: list[tuple[str, str]]) -> list[uuid.UUID]:
    if not pairs:
        return []
    # access: internal — entity vocabulary lookup; the ids only feed filtered queries
    # and an unknown value runs the same queries, so existence is never revealed
    return list(
        (
            await db.execute(select(Entity.id).where(tuple_(Entity.type, Entity.value).in_(pairs)))
        ).scalars()
    )


async def _entity(
    db: AsyncSession, scope: _Scope, entity_ids: list[uuid.UUID], n: int
) -> dict[uuid.UUID, set[uuid.UUID]]:
    """Chunk id -> query entities it holds (detected, not removed by a correction)."""
    if not entity_ids:
        return {}
    removed = exists().where(
        DocumentEntityOverride.document_id == Document.id,
        DocumentEntityOverride.entity_id == ChunkEntity.entity_id,
        DocumentEntityOverride.action == OverrideAction.REMOVE.value,
    )
    found = func.count(distinct(ChunkEntity.entity_id))
    rows = (
        await db.execute(
            scope.select_chunks(
                Chunk.id,
                func.array_agg(ChunkEntity.entity_id),
            )
            .join(ChunkEntity, ChunkEntity.chunk_id == Chunk.id)
            .where(ChunkEntity.entity_id.in_(entity_ids), ~removed)
            .group_by(Chunk.id)
            .order_by(found.desc(), Chunk.id)
            .limit(n)
        )
    ).all()
    return {row[0]: set(row[1]) for row in rows}


async def _entity_added(
    db: AsyncSession, scope: _Scope, entity_ids: list[uuid.UUID], n: int
) -> dict[uuid.UUID, set[uuid.UUID]]:
    """Document id -> query entities a manual correction adds to it."""
    if not entity_ids:
        return {}
    rows = (
        await db.execute(
            select(Document.id, func.array_agg(DocumentEntityOverride.entity_id))
            .select_from(Document)
            .join(Collection, Collection.id == Document.collection_id)
            .join(DocumentEntityOverride, DocumentEntityOverride.document_id == Document.id)
            .where(
                *scope.documents(),
                DocumentEntityOverride.entity_id.in_(entity_ids),
                DocumentEntityOverride.action == OverrideAction.ADD.value,
            )
            .group_by(Document.id)
            .order_by(func.count().desc(), Document.id)
            .limit(n)
        )
    ).all()
    return {row[0]: set(row[1]) for row in rows}


async def _first_chunks(
    db: AsyncSession, scope: _Scope, document_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, uuid.UUID]:
    """Document id -> first chunk of its current version (filter applied again)."""
    if not document_ids:
        return {}
    rows = (
        await db.execute(
            scope.select_chunks(Document.id, Chunk.id)
            .join(
                VersionChunk,
                and_(
                    VersionChunk.chunk_id == Chunk.id,
                    VersionChunk.version_id == Document.current_version_id,
                ),
            )
            .where(Document.id.in_(list(document_ids)))
            .order_by(Document.id, VersionChunk.ordinal)
            .ext(distinct_on(Document.id))
        )
    ).all()
    return {row[0]: row[1] for row in rows}


# --- details and snippets ------------------------------------------------------------

_MD_NOISE = re.compile(r"^\s{0,3}(#{1,6}\s+|>\s?|[-*+]\s+|\d+[.)]\s+)|```\w*|\*\*|__|`", re.M)


def _plain(text: str) -> str:
    text = _MD_NOISE.sub("", text).replace("|", " ")
    return " ".join(text.split())


def make_snippet(content: str, needles: Sequence[str], width: int = SNIPPET_CHARS) -> str:
    """Plain-text excerpt of ``content`` centred on the first needle found."""
    plain = _plain(content)
    if len(plain) <= width:
        return plain
    lower = plain.lower()
    position = -1
    for needle in needles:
        if needle:
            position = lower.find(needle.lower())
            if position >= 0:
                centre = position + len(needle) // 2
                break
    if position < 0:
        centre = 0
    start = max(0, min(centre - width // 2, len(plain) - width))
    end = start + width
    if start > 0:
        space = plain.find(" ", start, start + 20)
        start = space + 1 if space >= 0 else start
    if end < len(plain):
        space = plain.rfind(" ", end - 20, end)
        end = space if space > start else end
    return ("…" if start > 0 else "") + plain[start:end] + ("…" if end < len(plain) else "")


# --- fusion --------------------------------------------------------------------------


@dataclass(slots=True)
class _Candidate:
    chunk_id: uuid.UUID
    scores: dict[str, float] = field(default_factory=dict)
    fused: float = 0.0
    identifier: bool = False


async def search(
    db: AsyncSession,
    request: SearchRequest,
    *,
    user_id: uuid.UUID,
    include_shared: bool,
    runner: EmbeddingRunner | None = None,
    semantic: bool = True,
    query_vector: Sequence[float] | None = None,
) -> list[SearchHit]:
    """Hybrid search. Raises ``EmbeddingModelMismatch`` if the configured embedding model
    is not the one the index was built with (fails closed).

    ``semantic=False`` skips the semantic branch (and the model check) entirely.
    ``query_vector`` is the query embedding computed beforehand, so the caller can run
    the model outside any database transaction."""
    settings = instance_settings.effective()
    limit = max(1, min(request.limit, MAX_CONTEXT_LIMIT))
    n = max(settings.search_branch_limit, limit)
    scope = _Scope(user_id, include_shared, request)
    analysis = analyze(request.query)
    runner = runner or get_runner()
    use_semantic = semantic

    semantic_hits: _Ranked = []
    # No recorded model means nothing was ever embedded: skip the branch (and do not
    # load the model for nothing).
    if use_semantic and await verify_model(db, runner.model_name, runner.dimension):
        vector = (
            list(query_vector)
            if query_vector is not None
            else await runner.embed_query(request.query)
        )
        semantic_hits = await _semantic(db, scope, vector, n)

    literal_hits = await _literal(db, scope, analysis.literals, n)
    fulltext_hits = await _fulltext(db, scope, analysis.terms, n)
    exact: dict[uuid.UUID, float] = {}
    for chunk_id, score in [*literal_hits, *fulltext_hits]:
        exact[chunk_id] = max(exact.get(chunk_id, 0.0), score)
    literal_ids = {chunk_id for chunk_id, _ in literal_hits}
    exact_ranked = sorted(
        exact.items(), key=lambda item: (item[0] not in literal_ids, -item[1], str(item[0]))
    )

    entity_ids = await _entity_ids(db, analysis.entities)
    if analysis.entities and not entity_ids:
        # Run the filtered entity queries anyway (matching nothing): response time must
        # not reveal whether a value exists in documents the caller cannot see.
        entity_ids = [uuid.uuid4()]
    total_entities = max(1, len(analysis.entities))
    entity_chunks = await _entity(db, scope, entity_ids, n)
    added_docs = await _entity_added(db, scope, entity_ids, n)

    candidates: dict[uuid.UUID, _Candidate] = {}

    def candidate(chunk_id: uuid.UUID) -> _Candidate:
        return candidates.setdefault(chunk_id, _Candidate(chunk_id))

    k = settings.search_rrf_k

    def fuse(branch: str, ranked: _Ranked, weight: float) -> None:
        for position, (chunk_id, score) in enumerate(ranked, start=1):
            c = candidate(chunk_id)
            c.scores[branch] = round(score, 6)
            c.fused += weight / (k + position)

    fuse(REASON_SEMANTIC, semantic_hits, settings.search_weight_semantic)
    fuse(REASON_EXACT, exact_ranked, settings.search_weight_exact)
    for chunk_id in literal_ids:
        candidates[chunk_id].identifier = True

    # Entity matches: chunk-level detections, plus documents a correction adds the
    # entity to (attributed to the document's best chunk so far, else its first chunk).
    doc_of: dict[uuid.UUID, uuid.UUID] = {}
    if added_docs or candidates:
        # access: internal — maps chunk ids found by the filtered branches to documents
        rows = (
            await db.execute(
                select(Chunk.id, Chunk.document_id).where(
                    Chunk.id.in_(list(set(candidates) | set(entity_chunks)))
                )
            )
        ).all()
        doc_of = {row[0]: row[1] for row in rows}
    matched_entities: dict[uuid.UUID, set[uuid.UUID]] = {
        cid: set(ids) for cid, ids in entity_chunks.items()
    }
    if added_docs:
        best_so_far: dict[uuid.UUID, uuid.UUID] = {}
        # A chunk deleted (re-indexed) since a branch saw it has no row: skip it.
        for c in sorted(candidates.values(), key=lambda c: -c.fused):
            if (doc := doc_of.get(c.chunk_id)) is not None:
                best_so_far.setdefault(doc, c.chunk_id)
        for cid in entity_chunks:
            if (doc := doc_of.get(cid)) is not None:
                best_so_far.setdefault(doc, cid)
        missing = [d for d in added_docs if d not in best_so_far]
        best_so_far.update(await _first_chunks(db, scope, missing))
        for doc_id, ids in added_docs.items():
            target = best_so_far.get(doc_id)
            if target is not None:  # a document without chunks is not searchable yet
                matched_entities.setdefault(target, set()).update(ids)
    entity_ranked = sorted(
        ((cid, len(ids) / total_entities) for cid, ids in matched_entities.items()),
        key=lambda item: (-item[1], str(item[0])),
    )
    fuse(REASON_ENTITY, entity_ranked, settings.search_weight_entity)
    for cid, _ in entity_ranked:
        candidates[cid].identifier = True

    # Weak semantic neighbours that no other branch found are noise: drop them.
    floor = settings.search_semantic_min_similarity
    kept = [
        c
        for c in candidates.values()
        if set(c.scores) != {REASON_SEMANTIC} or c.scores[REASON_SEMANTIC] >= floor
    ]
    for c in kept:
        if c.identifier:
            c.fused += IDENTIFIER_BOOST
    ordered = sorted(kept, key=lambda c: (-c.fused, str(c.chunk_id)))
    return await _hydrate(db, scope, ordered, analysis, limit, request.group_by_document)


async def _hydrate(
    db: AsyncSession,
    scope: _Scope,
    ordered: list[_Candidate],
    analysis: _Analysis,
    limit: int,
    group: bool,
) -> list[SearchHit]:
    if not ordered:
        return []
    # Details for every candidate (bounded by the branch limits), filter applied again.
    rows = (
        await db.execute(
            scope.select_chunks(
                Chunk.id,
                Chunk.content,
                Chunk.heading_path,
                Document.id,
                Document.current_version_id,
                Document.title,
                Document.collection_id,
                Collection.name,
                Document.tlp,
                Document.doc_type,
                Document.tags,
                Document.visibility,
            ).where(Chunk.id.in_([c.chunk_id for c in ordered]))
        )
    ).all()
    details = {row[0]: row for row in rows}
    needles = [*analysis.literals, *(v for _, v in analysis.entities), *analysis.terms]

    picked: list[tuple[_Candidate, int]] = []
    per_doc: dict[uuid.UUID, int] = {}
    for c in ordered:
        row = details.get(c.chunk_id)
        if row is None:
            continue
        per_doc[row[3]] = per_doc.get(row[3], 0) + 1
    seen_docs: set[uuid.UUID] = set()
    for c in ordered:
        row = details.get(c.chunk_id)
        if row is None:
            continue
        if group:
            if row[3] in seen_docs:
                continue
            seen_docs.add(row[3])
        picked.append((c, per_doc[row[3]] if group else 1))
        if len(picked) >= limit:
            break

    hits: list[SearchHit] = []
    for c, matched in picked:
        row = details[c.chunk_id]
        hits.append(
            SearchHit(
                chunk_id=c.chunk_id,
                document_id=row[3],
                version_id=row[4],
                title=row[5],
                collection_id=row[6],
                collection_name=row[7],
                heading_path=row[2],
                snippet=make_snippet(row[1], needles),
                reasons=[r for r in REASONS if r in c.scores],
                scores=dict(c.scores),
                score=round(c.fused, 6),
                tlp=row[8],
                doc_type=row[9],
                tags=list(row[10]),
                visibility=row[11],
                text=row[1],
                identifier=c.identifier,
                matched_chunks=matched,
            )
        )
    return hits
