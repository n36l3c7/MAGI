"""Entities (IPs, domains, hashes, CVEs, ASNs, MITRE techniques, URLs, email addresses,
file names) of documents, entity pages and correlation between documents.

Reads follow the document's visibility; corrections need ``entities.edit``. Every list,
count and score is computed over the documents the caller may read, in SQL
(``melchior.entity_queries``). An entity held only by documents the caller cannot read
answers exactly like one that does not exist.
"""

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response, status
from pydantic import BaseModel, StringConstraints
from sqlalchemy import func, select

from magi.casper import audit, permissions
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.deps import AuthContext, DbSession, api_error, require, require_any
from magi.casper.routes.common import Pagination
from magi.casper.routes.documents import (
    DocumentOut,
    _from_row,
    _load,
    _select_out,
    _service_error,
    attach_reach,
)
from magi.casper.schemas import (
    Listing,
    Page,
    StrictModel,
)
from magi.melchior import access, entities, entity_queries, service
from magi.melchior.models import (
    Document,
    DocumentEntityOverride,
    DocumentVisibility,
    OverrideAction,
    OverrideOrigin,
)

router = APIRouter(tags=["entities"])

Reader = Annotated[
    AuthContext,
    Depends(require_any(permissions.DOCUMENTS_READ_SHARED, permissions.DOCUMENTS_WRITE_OWN)),
]
Corrector = Annotated[AuthContext, Depends(require(permissions.ENTITIES_EDIT))]

EntityTypeName = Literal["ip", "domain", "hash", "cve", "asn", "mitre", "url", "email", "filename"]
MAX_VALUE_LENGTH = entities.MAX_URL_LENGTH
EntityValue = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_VALUE_LENGTH)
]
ValueQuery = Annotated[str, Query(min_length=1, max_length=MAX_VALUE_LENGTH)]
RELATED_DEFAULT = 10
RELATED_MAX = 50


class EntityOut(BaseModel):
    type: str
    value: str
    # "detected" by the extractor, "manual" (added by a person) or "import" (from the
    # structured fields of an imported file).
    origin: str
    occurrences: int | None
    # Other documents the caller may read that hold the same entity.
    seen_elsewhere: int


class RemovedEntity(BaseModel):
    type: str
    value: str


class DocumentEntitiesOut(BaseModel):
    items: list[EntityOut]
    # Detected by the extractor but removed by a person.
    removed: list[RemovedEntity]
    # True when the list may be incomplete: the document is not indexed yet (computed
    # from the beginning of its text) or an entity cap was reached while indexing.
    partial: bool
    index_status: str


class EntityTypeCount(BaseModel):
    type: str
    count: int


class EntityCountOut(BaseModel):
    type: str
    value: str
    # Documents the caller may read that hold it.
    documents: int


class EntitySearchOut(BaseModel):
    items: list[EntityCountOut]
    total: int


class EntityDocumentOut(BaseModel):
    document_id: uuid.UUID
    title: str
    doc_type: str
    collection_id: uuid.UUID
    collection_name: str
    tlp: str
    visibility: str
    updated_at: datetime
    # NULL when only a correction or an import adds the entity.
    occurrences: int | None
    # "regex" (found in the text), "manual" (added by a person) or "import" (from the
    # structured fields of an imported file).
    source: str


class CitingSessionOut(BaseModel):
    session_id: uuid.UUID
    title: str
    last_cited_at: datetime


class EntityDetailOut(BaseModel):
    type: str
    value: str
    documents: int
    first_seen: datetime
    last_seen: datetime
    items: list[EntityDocumentOut]
    total: int
    cooccurring: list[EntityCountOut]
    sessions: list[CitingSessionOut]


class RelatedOut(BaseModel):
    document_id: uuid.UUID
    title: str
    doc_type: str
    collection_name: str
    tlp: str
    updated_at: datetime
    score: float
    shared: list[EntityCountOut]


class RelatedListOut(BaseModel):
    items: list[RelatedOut]


class OverrideIn(StrictModel):
    type: EntityTypeName
    value: EntityValue
    action: Literal["add", "remove"]


class OverrideOut(BaseModel):
    type: str
    value: str
    action: str


def _override_not_found() -> Exception:
    return api_error(status.HTTP_404_NOT_FOUND, "override_not_found", "No such correction")


def _entity_not_found() -> Exception:
    return api_error(status.HTTP_404_NOT_FOUND, "entity_not_found", "Entity not found")


def _reader(ctx: AuthContext) -> entity_queries.Reader:
    return entity_queries.Reader(
        ctx.user.id, ctx.has(permissions.DOCUMENTS_READ_SHARED), ctx.narrowed
    )


def _counts(found: list[entity_queries.EntityCount]) -> list[EntityCountOut]:
    return [EntityCountOut(type=e.type, value=e.value, documents=e.documents) for e in found]


@router.get("/documents/{doc_id}/entities")
async def document_entities(doc_id: uuid.UUID, ctx: Reader, db: DbSession) -> DocumentEntitiesOut:
    doc = await _load(db, ctx, doc_id, trash=True)
    result = await service.effective_entities(db, doc)
    elsewhere = await entity_queries.seen_elsewhere(
        db, _reader(ctx), doc.id, [(e.type, e.value) for e in result.items]
    )
    return DocumentEntitiesOut(
        items=[
            EntityOut(
                type=e.type,
                value=e.value,
                origin=e.origin,
                occurrences=e.occurrences,
                seen_elsewhere=elsewhere.get((e.type, e.value), 0),
            )
            for e in result.items
        ],
        removed=[RemovedEntity(type=t, value=v) for t, v in result.removed],
        partial=result.partial,
        index_status=result.index_status,
    )


@router.post("/documents/{doc_id}/entities/overrides", status_code=status.HTTP_201_CREATED)
async def set_override(
    doc_id: uuid.UUID, body: OverrideIn, ctx: Corrector, db: DbSession
) -> OverrideOut:
    doc = await _load(db, ctx, doc_id, lock=True)
    try:
        value = service.normalize_entity(body.type, body.value)
    except service.MelchiorError as exc:
        raise _service_error(exc) from None
    entity = await service.get_or_create_entity(db, body.type, value)
    existing = (
        await db.execute(
            select(DocumentEntityOverride).where(
                DocumentEntityOverride.document_id == doc.id,
                DocumentEntityOverride.entity_id == entity.id,
            )
        )
    ).scalar_one_or_none()
    untouched_import = (
        existing is not None
        and existing.origin == OverrideOrigin.IMPORT.value
        and existing.action == OverrideAction.ADD.value
    )
    if untouched_import and body.action == OverrideAction.ADD.value:
        # Already added by the import: nothing to change, and no silent relabelling.
        return OverrideOut(type=body.type, value=value, action=body.action)
    if existing is None:
        db.add(
            DocumentEntityOverride(
                document_id=doc.id,
                entity_id=entity.id,
                action=body.action,
                origin=OverrideOrigin.MANUAL.value,
                created_by=ctx.user.id,
            )
        )
    else:
        # A person's decision, on top of whatever was there; ``imported`` is kept so
        # that clearing it brings the import's indicator back.
        existing.action = body.action
        existing.origin = OverrideOrigin.MANUAL.value
        existing.created_by = ctx.user.id
    audit.record(
        db,
        ctx.user,
        AuditAction.ENTITY_OVERRIDE_ADDED,
        AuditTarget.DOCUMENT,
        doc.id,
        {"type": body.type, "action": body.action},
        at=ctx.now,
        personal=doc.visibility == DocumentVisibility.PERSONAL.value,
    )
    await db.commit()
    return OverrideOut(type=body.type, value=value, action=body.action)


@router.delete("/documents/{doc_id}/entities/overrides", status_code=status.HTTP_204_NO_CONTENT)
async def clear_override(
    doc_id: uuid.UUID,
    ctx: Corrector,
    db: DbSession,
    type: EntityTypeName,  # noqa: A002  (query parameter name)
    value: ValueQuery,
) -> Response:
    doc = await _load(db, ctx, doc_id, lock=True)
    try:
        normalized = service.normalize_entity(type, value)
    except service.MelchiorError as exc:
        raise _service_error(exc) from None
    entity = await service.find_entity(db, type, normalized)
    if entity is None:
        raise _override_not_found()
    existing = (
        await db.execute(
            select(DocumentEntityOverride)
            .where(
                DocumentEntityOverride.document_id == doc.id,
                DocumentEntityOverride.entity_id == entity.id,
            )
            .with_for_update()
        )
    ).scalar_one_or_none()
    # Only a person's correction can be cleared; an indicator of the import is taken
    # out with a ``remove`` correction instead.
    if existing is None or existing.origin != OverrideOrigin.MANUAL.value:
        raise _override_not_found()
    if existing.imported:
        # Back to what the import said.
        existing.action = OverrideAction.ADD.value
        existing.origin = OverrideOrigin.IMPORT.value
        existing.created_by = None
    else:
        await db.delete(existing)
    audit.record(
        db,
        ctx.user,
        AuditAction.ENTITY_OVERRIDE_REMOVED,
        AuditTarget.DOCUMENT,
        doc.id,
        {"type": type},
        at=ctx.now,
        personal=doc.visibility == DocumentVisibility.PERSONAL.value,
    )
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/entities")
async def find_documents_with_entity(
    ctx: Reader,
    db: DbSession,
    page: Pagination,
    type: EntityTypeName,  # noqa: A002  (query parameter name)
    value: ValueQuery,
) -> Page[DocumentOut]:
    """Visible documents whose current version contains the entity."""
    try:
        normalized = service.normalize_entity(type, value)
    except service.MelchiorError as exc:
        raise _service_error(exc) from None
    entity = await service.find_entity(db, type, normalized)
    # The filtered queries run even for an unknown entity, so response time does not
    # reveal whether the value exists anywhere (in documents the caller cannot see).
    entity_id = entity.id if entity is not None else uuid.uuid4()
    conditions = [
        access.visible_to(ctx.user.id, include_shared=ctx.has(permissions.DOCUMENTS_READ_SHARED)),
        service.contains_entity(entity_id),
    ]
    total = (
        await db.execute(select(func.count()).select_from(Document).where(*conditions))
    ).scalar_one()
    rows = (
        await db.execute(
            _select_out(ctx.user.id)
            .where(*conditions)
            .order_by(Document.updated_at.desc(), Document.id)
            .limit(page.limit)
            .offset(page.offset)
        )
    ).all()
    return Page(
        items=await attach_reach(db, [_from_row(r, ctx) for r in rows]),
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


@router.get("/entities/types")
async def entity_types(ctx: Reader, db: DbSession) -> Listing[EntityTypeCount]:
    """Distinct entities per type held by at least one document the caller may read."""
    counts = await entity_queries.type_counts(db, _reader(ctx))
    return Listing.of([EntityTypeCount(type=t, count=n) for t, n in counts.items()])


@router.get("/entities/search")
async def search_entities(
    ctx: Reader,
    db: DbSession,
    page: Pagination,
    q: Annotated[str | None, Query(max_length=200)] = None,
    type: EntityTypeName | None = None,  # noqa: A002  (query parameter name)
) -> EntitySearchOut:
    """Entities whose value contains ``q`` (defanged forms accepted), most widespread
    first, with the number of readable documents holding each."""
    needle = entities.refang(q).strip() if q else None
    items, total = await entity_queries.search(
        db, _reader(ctx), q=needle or None, entity_type=type, limit=page.limit, offset=page.offset
    )
    return EntitySearchOut(items=_counts(items), total=total)


@router.get("/entities/{type}/detail")
async def entity_detail(
    type: EntityTypeName,  # noqa: A002  (path parameter name)
    ctx: Reader,
    db: DbSession,
    page: Pagination,
    value: ValueQuery,
) -> EntityDetailOut:
    """One entity: the readable documents holding it, first and last seen, co-occurring
    entities and the sessions the caller may read that cited those documents. 404 when
    no readable document holds it, the same answer as for a value never seen."""
    try:
        normalized = service.normalize_entity(type, value)
    except service.MelchiorError as exc:
        raise _service_error(exc) from None
    reader = _reader(ctx)
    entity_id = await entity_queries.entity_id_of(db, type, normalized)
    found = await entity_queries.entity_detail(
        db,
        reader,
        entity_id,
        limit=page.limit,
        offset=page.offset,
        with_sessions=ctx.has(permissions.SESSIONS_USE),
    )
    if found is None:
        raise _entity_not_found()
    return EntityDetailOut(
        type=type,
        value=normalized,
        documents=found.documents,
        first_seen=found.first_seen,
        last_seen=found.last_seen,
        items=[
            EntityDocumentOut(
                document_id=d.document_id,
                title=d.title,
                doc_type=d.doc_type,
                collection_id=d.collection_id,
                collection_name=d.collection_name,
                tlp=d.tlp,
                visibility=d.visibility,
                updated_at=d.updated_at,
                occurrences=d.occurrences,
                source=d.source,
            )
            for d in found.items
        ],
        total=found.documents,
        cooccurring=_counts(found.cooccurring),
        sessions=[
            CitingSessionOut(session_id=s.session_id, title=s.title, last_cited_at=s.last_cited_at)
            for s in found.sessions
        ],
    )


@router.get("/documents/{doc_id}/related")
async def related_documents(
    doc_id: uuid.UUID,
    ctx: Reader,
    db: DbSession,
    limit: Annotated[int, Query(ge=1, le=RELATED_MAX)] = RELATED_DEFAULT,
) -> RelatedListOut:
    """Readable documents sharing entities with this one, ranked by the rarity and type
    of the shared entities."""
    doc = await _load(db, ctx, doc_id, trash=True)
    found = await entity_queries.related(db, _reader(ctx), doc.id, limit=limit)
    return RelatedListOut(
        items=[
            RelatedOut(
                document_id=r.document_id,
                title=r.title,
                doc_type=r.doc_type,
                collection_name=r.collection_name,
                tlp=r.tlp,
                updated_at=r.updated_at,
                score=round(r.score, 6),
                shared=_counts(r.shared),
            )
            for r in found
        ]
    )
