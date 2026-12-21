"""Entities (IPs, domains, hashes, CVEs, ASNs, MITRE techniques) of documents.

Reads follow the document's visibility; corrections need ``entities.edit``.
"""

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response, status
from pydantic import BaseModel, StringConstraints
from sqlalchemy import delete, func, select

from magi.casper import audit, permissions
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.deps import AuthContext, DbSession, api_error, require, require_any
from magi.casper.routes.common import Pagination
from magi.casper.routes.documents import (
    DocumentOut,
    _build,
    _load,
    _select_out,
    _service_error,
)
from magi.casper.schemas import Page, StrictModel
from magi.melchior import access, service
from magi.melchior.models import Document, DocumentEntityOverride, DocumentVisibility

router = APIRouter(tags=["entities"])

Reader = Annotated[
    AuthContext,
    Depends(require_any(permissions.DOCUMENTS_READ_SHARED, permissions.DOCUMENTS_WRITE_OWN)),
]
Corrector = Annotated[AuthContext, Depends(require(permissions.ENTITIES_EDIT))]

EntityTypeName = Literal["ip", "domain", "hash", "cve", "asn", "mitre"]
EntityValue = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=600)]


class EntityOut(BaseModel):
    type: str
    value: str
    # "detected" by the extractor, or "manual" (added by a person).
    origin: str
    occurrences: int | None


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


@router.get("/documents/{doc_id}/entities")
async def document_entities(doc_id: uuid.UUID, ctx: Reader, db: DbSession) -> DocumentEntitiesOut:
    doc = await _load(db, ctx, doc_id, trash=True)
    result = await service.effective_entities(db, doc)
    return DocumentEntitiesOut(
        items=[
            EntityOut(type=e.type, value=e.value, origin=e.origin, occurrences=e.occurrences)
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
    if existing is None:
        db.add(
            DocumentEntityOverride(
                document_id=doc.id,
                entity_id=entity.id,
                action=body.action,
                created_by=ctx.user.id,
            )
        )
    else:
        existing.action = body.action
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
    value: Annotated[str, Query(min_length=1, max_length=600)],
) -> Response:
    doc = await _load(db, ctx, doc_id, lock=True)
    try:
        normalized = service.normalize_entity(type, value)
    except service.MelchiorError as exc:
        raise _service_error(exc) from None
    entity = await service.find_entity(db, type, normalized)
    if entity is None:
        raise _override_not_found()
    deleted = (
        await db.execute(
            delete(DocumentEntityOverride)
            .where(
                DocumentEntityOverride.document_id == doc.id,
                DocumentEntityOverride.entity_id == entity.id,
            )
            .returning(DocumentEntityOverride.entity_id)
        )
    ).first()
    if deleted is None:
        raise _override_not_found()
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
    value: Annotated[str, Query(min_length=1, max_length=600)],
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
            _select_out()
            .where(*conditions)
            .order_by(Document.updated_at.desc(), Document.id)
            .limit(page.limit)
            .offset(page.offset)
        )
    ).all()
    return Page(
        items=[_build(r[0], r[1], r[2], r[3], ctx.user.id) for r in rows],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )
