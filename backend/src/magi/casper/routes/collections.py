"""Collections: listing for any member, management for ``collections.manage``.

An archived collection receives no new documents, cannot be chosen for a session and is
left out of search and retrieval; its documents stay readable (lists, sources,
citations). At least one collection always stays active. A collection can be deleted
only when it holds no document at all, soft-deleted ones included, and no session
selects it. Every change is audited with before and after values.
"""

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Response, status
from pydantic import BaseModel, Field, StringConstraints, model_validator
from sqlalchemy import ColumnElement, and_, exists, func, not_, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import audit, live, permissions, session_access
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.deps import AuthContext, DbSession, api_error, hold_account, require, require_any
from magi.casper.models import ChatSession, User
from magi.casper.schemas import (
    Listing,
    StrictModel,
)
from magi.melchior import access, folders, review, service
from magi.melchior.models import Collection, Document
from magi.orchestrator.models import SessionCollection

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


ReviewInterval = Annotated[int, Field(ge=1, le=review.MAX_INTERVAL_DAYS)]


class CollectionOut(BaseModel):
    id: uuid.UUID
    name: str
    description: str
    allowed_providers: list[str]
    # Documents the requesting user can see; others' personal documents are not counted.
    document_count: int
    # How often its documents are to be reviewed; null: no schedule.
    review_interval_days: int | None
    archived_at: datetime | None
    created_at: datetime
    updated_at: datetime


class CollectionCreate(StrictModel):
    name: Name
    description: Description = ""
    allowed_providers: list[str]
    review_interval_days: ReviewInterval | None = None


class CollectionPatch(StrictModel):
    name: Name | None = None
    description: Description | None = None
    allowed_providers: list[str] | None = None
    archived: bool | None = None
    # Null removes the schedule. Dates already set on documents do not move.
    review_interval_days: ReviewInterval | None = None

    @model_validator(mode="after")
    def _no_nulls(self) -> "CollectionPatch":
        for field in self.model_fields_set - {"review_interval_days"}:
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
        review_interval_days=row.review_interval_days,
        archived_at=row.archived_at,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _service_error(exc: service.MelchiorError) -> Exception:
    return api_error(exc.status_code, exc.code, exc.message)


def _name_taken() -> Exception:
    return api_error(status.HTTP_409_CONFLICT, "collection_name_taken", "The name is already used")


def _not_found() -> Exception:
    return api_error(status.HTTP_404_NOT_FOUND, "collection_not_found", "Collection not found")


async def _lock_all(db: AsyncSession) -> list[Collection]:
    """Lock every collection, in id order (so concurrent managers never deadlock), and
    return them. Used before a change that must leave at least one active collection."""
    return list(
        (await db.execute(select(Collection).order_by(Collection.id).with_for_update()))
        .scalars()
        .all()
    )


def _only_active(rows: list[Collection], row: Collection) -> bool:
    return row.archived_at is None and not any(
        r.archived_at is None for r in rows if r.id != row.id
    )


def _last_active() -> Exception:
    return api_error(
        status.HTTP_409_CONFLICT,
        "last_active_collection",
        "At least one collection must stay active",
    )


def _held() -> Exception:
    return api_error(
        status.HTTP_409_CONFLICT,
        "collection_held",
        "The collection holds material you may not be able to see, or is searched by sessions "
        "you may not be able to see",
    )


async def _inheriting_documents(db: AsyncSession, collection_id: uuid.UUID) -> int:
    """How many documents (any author, deleted included) follow the collection's list
    because they have none of their own: written to the audit log as a number only. What a
    deleted user left is not among them."""
    return int(
        (
            await db.execute(
                # access: internal — a bare count for the audit log; no document leaves
                select(func.count())
                .select_from(Document)
                .where(
                    Document.collection_id == collection_id,
                    Document.allowed_providers.is_(None),
                    not_(access.left_by_deleted_user()),
                )
            )
        ).scalar_one()
    )


def _emptied() -> ColumnElement[bool]:
    return and_(
        access.emptied_document(),
        Document.author_id.in_(select(User.id).where(User.deleted_at.is_not(None))),
    )


async def _move_emptied(db: AsyncSession, row: Collection, target: Collection) -> None:
    """The emptied documents of deleted users exist only so that the answers made from them
    stay withheld from whom they are: they move to ``target``, and keep the providers they
    had, so that nothing reaches a provider it could not reach before. Their folder goes with
    the collection."""
    # access: internal — ids and provider lists of emptied documents; nothing leaves
    found = await db.execute(
        select(Document.id, Document.allowed_providers).where(
            Document.collection_id == row.id, _emptied()
        )
    )
    for doc_id, own in found.all():
        kept = [p for p in row.allowed_providers if own is None or p in own]
        # access: internal — moves an emptied document
        await db.execute(
            update(Document)
            .where(Document.id == doc_id)
            .values(
                collection_id=target.id,
                folder_id=None,
                allowed_providers=[] if row.archived_at is not None else kept,
                updated_at=Document.updated_at,
            )
        )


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
async def list_collections(ctx: Member, db: DbSession) -> Listing[CollectionOut]:
    include_shared = ctx.has(permissions.DOCUMENTS_READ_SHARED)
    count_rows = await db.execute(
        select(Document.collection_id, func.count())
        .where(access.visible_to(ctx.user.id, include_shared=include_shared))
        .group_by(Document.collection_id)
    )
    counts: dict[uuid.UUID, int] = {row[0]: row[1] for row in count_rows.all()}
    rows = (await db.execute(select(Collection).order_by(Collection.name))).scalars().all()
    return Listing.of([_out(r, counts.get(r.id, 0)) for r in rows])


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_collection(body: CollectionCreate, ctx: Manager, db: DbSession) -> CollectionOut:
    await hold_account(db, ctx)
    try:
        providers = await service.validate_provider_ids(db, body.allowed_providers)
    except service.MelchiorError as exc:
        raise _service_error(exc) from None
    row = Collection(
        name=body.name,
        description=body.description,
        allowed_providers=providers,
        review_interval_days=body.review_interval_days,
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
    await hold_account(db, ctx)
    if body.archived:
        rows = await _lock_all(db)
        row = next((r for r in rows if r.id == collection_id), None)
    else:
        rows = []
        row = (
            await db.execute(
                select(Collection).where(Collection.id == collection_id).with_for_update()
            )
        ).scalar_one_or_none()
    if row is None:
        raise _not_found()
    changed: list[str] = []
    details: dict[str, object] = {}
    if body.name is not None and body.name != row.name:
        details["name"] = {"before": row.name, "after": body.name}
        row.name = body.name
        changed.append("name")
    if body.description is not None and body.description != row.description:
        details["description"] = {"before": row.description, "after": body.description}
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
            details["documents_affected"] = await _inheriting_documents(db, row.id)
            row.allowed_providers = providers
            changed.append("allowed_providers")
    if (
        "review_interval_days" in body.model_fields_set
        and body.review_interval_days != row.review_interval_days
    ):
        details["review_interval_days"] = {
            "before": row.review_interval_days,
            "after": body.review_interval_days,
        }
        row.review_interval_days = body.review_interval_days
        changed.append("review_interval_days")
    if body.archived is not None and body.archived != (row.archived_at is not None):
        if body.archived and _only_active(rows, row):
            raise _last_active()
        details["archived"] = {"before": not body.archived, "after": body.archived}
        row.archived_at = ctx.now if body.archived else None
        changed.append("archived")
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
        # Running answers are checked again against the collection's new state.
        live.hub.recheck_answers()
        await db.refresh(row)
    return _out(row, await _count(db, ctx, row.id))


@router.delete("/{collection_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_collection(collection_id: uuid.UUID, ctx: Manager, db: DbSession) -> Response:
    """Only an empty collection (no document at all, soft-deleted ones included) that no
    session searches can be deleted, and never the last active one. What is left of the
    documents of deleted users does not count: see ``_move_emptied``. Its folders go with it.

    A refusal names its cause only when the caller can see it; otherwise one answer for
    everything (``_held``), so that it tells nothing of what is somebody else's."""
    await hold_account(db, ctx)
    await folders.lock_tree(db, collection_id)
    rows = await _lock_all(db)
    row = next((r for r in rows if r.id == collection_id), None)
    if row is None:
        raise _not_found()
    seen = or_(
        access.visible_to(ctx.user.id, include_shared=ctx.has(permissions.DOCUMENTS_READ_SHARED)),
        access.deleted_for(ctx.user.id, edit_shared=ctx.has(permissions.DOCUMENTS_EDIT_SHARED)),
    )
    holds_seen = (
        await db.execute(select(exists().where(Document.collection_id == row.id, seen)))
    ).scalar_one()
    if holds_seen:
        raise api_error(
            status.HTTP_409_CONFLICT,
            "collection_not_empty",
            "Only a collection without documents can be deleted",
        )
    if _only_active(rows, row):
        raise _last_active()
    selecting = (
        select(ChatSession.id)
        .join(SessionCollection, SessionCollection.session_id == ChatSession.id)
        .where(SessionCollection.collection_id == row.id)
    )
    in_use = (
        await db.execute(select(selecting.where(session_access.readable_by(ctx.user.id)).exists()))
    ).scalar_one()
    if in_use:
        raise api_error(
            status.HTTP_409_CONFLICT,
            "collection_in_use",
            "Sessions still search this collection; remove it from their selection first",
        )
    # The private sessions kept of a deleted user do not hold a collection: their selection
    # of it goes with it (the foreign key).
    # access: internal — an emptiness check over every document; only a yes/no leaves, in an
    # answer that does not say what it was
    held = (
        await db.execute(
            select(
                or_(
                    exists().where(Document.collection_id == row.id, not_(_emptied())),
                    selecting.where(not_(session_access.retained())).exists(),
                )
            )
        )
    ).scalar_one()
    if held:
        raise _held()
    await _move_emptied(db, row, next(r for r in rows if r is not row and r.archived_at is None))
    audit.record(
        db,
        ctx.user,
        AuditAction.COLLECTION_DELETED,
        AuditTarget.COLLECTION,
        row.id,
        {
            "name": row.name,
            "allowed_providers": list(row.allowed_providers),
            "archived": row.archived_at is not None,
        },
        at=ctx.now,
    )
    await db.delete(row)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
