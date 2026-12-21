"""Collections: listing for any member, management for ``collections.manage``."""

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, StringConstraints, model_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from magi.casper import audit, permissions
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.deps import AuthContext, DbSession, api_error, require, require_any
from magi.casper.schemas import StrictModel
from magi.melchior import access, service
from magi.melchior.models import Collection, Document

router = APIRouter(prefix="/collections", tags=["collections"])

Member = Annotated[
    AuthContext,
    Depends(
        require_any(
            permissions.SESSIONS_USE,
            permissions.DOCUMENTS_READ_SHARED,
            permissions.DOCUMENTS_WRITE_OWN,
        )
    ),
]
Manager = Annotated[AuthContext, Depends(require(permissions.COLLECTIONS_MANAGE))]

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2000)]


class CollectionOut(BaseModel):
    id: uuid.UUID
    name: str
    description: str
    allowed_providers: list[str]
    # Documents the requesting user can see; others' personal documents are not counted.
    document_count: int
    created_at: datetime
    updated_at: datetime


class CollectionCreate(StrictModel):
    name: Name
    description: Description = ""
    allowed_providers: list[str]


class CollectionPatch(StrictModel):
    name: Name | None = None
    description: Description | None = None
    allowed_providers: list[str] | None = None

    @model_validator(mode="after")
    def _no_nulls(self) -> "CollectionPatch":
        for field in self.model_fields_set:
            if getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self


def _out(row: Collection, count: int) -> CollectionOut:
    return CollectionOut(
        id=row.id,
        name=row.name,
        description=row.description,
        allowed_providers=list(row.allowed_providers),
        document_count=count,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _service_error(exc: service.MelchiorError) -> Exception:
    return api_error(exc.status_code, exc.code, exc.message)


def _name_taken() -> Exception:
    return api_error(status.HTTP_409_CONFLICT, "collection_name_taken", "The name is already used")


async def _count(db: DbSession, ctx: AuthContext, collection_id: uuid.UUID) -> int:
    include_shared = ctx.has(permissions.DOCUMENTS_READ_SHARED)
    return (
        await db.execute(
            select(func.count())
            .select_from(Document)
            .where(
                Document.collection_id == collection_id,
                access.visible_to(ctx.user.id, include_shared=include_shared),
            )
        )
    ).scalar_one()


@router.get("")
async def list_collections(ctx: Member, db: DbSession) -> list[CollectionOut]:
    include_shared = ctx.has(permissions.DOCUMENTS_READ_SHARED)
    count_rows = await db.execute(
        select(Document.collection_id, func.count())
        .where(access.visible_to(ctx.user.id, include_shared=include_shared))
        .group_by(Document.collection_id)
    )
    counts: dict[uuid.UUID, int] = {row[0]: row[1] for row in count_rows.all()}
    rows = (await db.execute(select(Collection).order_by(Collection.name))).scalars().all()
    return [_out(r, counts.get(r.id, 0)) for r in rows]


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_collection(body: CollectionCreate, ctx: Manager, db: DbSession) -> CollectionOut:
    try:
        providers = await service.validate_provider_ids(db, body.allowed_providers)
    except service.MelchiorError as exc:
        raise _service_error(exc) from None
    row = Collection(
        name=body.name,
        description=body.description,
        allowed_providers=providers,
        created_by=ctx.user.id,
    )
    db.add(row)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise _name_taken() from None
    audit.record(
        db,
        ctx.user,
        AuditAction.COLLECTION_CREATED,
        AuditTarget.COLLECTION,
        row.id,
        {"name": row.name, "allowed_providers": providers},
        at=ctx.now,
    )
    await db.commit()
    await db.refresh(row)
    return _out(row, 0)


@router.patch("/{collection_id}")
async def update_collection(
    collection_id: uuid.UUID, body: CollectionPatch, ctx: Manager, db: DbSession
) -> CollectionOut:
    row = (
        await db.execute(select(Collection).where(Collection.id == collection_id).with_for_update())
    ).scalar_one_or_none()
    if row is None:
        raise api_error(status.HTTP_404_NOT_FOUND, "collection_not_found", "Collection not found")
    changed: list[str] = []
    details: dict[str, object] = {}
    if body.name is not None and body.name != row.name:
        details["name"] = {"before": row.name, "after": body.name}
        row.name = body.name
        changed.append("name")
    if body.description is not None and body.description != row.description:
        row.description = body.description
        changed.append("description")
    if body.allowed_providers is not None:
        try:
            providers = await service.validate_provider_ids(db, body.allowed_providers)
        except service.MelchiorError as exc:
            raise _service_error(exc) from None
        if providers != list(row.allowed_providers):
            details["allowed_providers"] = {
                "before": list(row.allowed_providers),
                "after": providers,
            }
            row.allowed_providers = providers
            changed.append("allowed_providers")
    if changed:
        audit.record(
            db,
            ctx.user,
            AuditAction.COLLECTION_UPDATED,
            AuditTarget.COLLECTION,
            row.id,
            {"changed": changed, **details},
            at=ctx.now,
        )
        try:
            await db.commit()
        except IntegrityError:
            await db.rollback()
            raise _name_taken() from None
        await db.refresh(row)
    return _out(row, await _count(db, ctx, row.id))
