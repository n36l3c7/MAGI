"""Folders of a collection (``magi.melchior.folders``).

Whoever sees a collection sees its folders. Changing them needs ``documents.edit_shared``:
the tree is the team's, whoever wrote the documents in it. The counts are those of the
document list: a document the caller is not shown there is not counted, so a folder that
holds only somebody else's personal documents looks empty.
"""

import unicodedata
import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Response, status
from pydantic import AfterValidator, BaseModel, StringConstraints, model_validator
from sqlalchemy import func, select

from magi.casper import audit, permissions
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.deps import AuthContext, DbSession, api_error, hold_account, require
from magi.casper.routes.collections import Member
from magi.casper.schemas import StrictModel
from magi.melchior import access, folders, service
from magi.melchior.models import Collection, Document, Folder

router = APIRouter(tags=["folders"])

Editor = Annotated[AuthContext, Depends(require(permissions.DOCUMENTS_EDIT_SHARED))]


def _clean(name: str) -> str:
    name = unicodedata.normalize("NFC", name)
    if any(unicodedata.category(c) == "Cc" for c in name):
        raise ValueError("The name cannot contain control characters")
    if len(name) > folders.NAME_MAX_CHARS:
        raise ValueError(f"The name can have at most {folders.NAME_MAX_CHARS} characters")
    return name


Name = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=folders.NAME_MAX_CHARS),
    AfterValidator(_clean),
]


class FolderOut(BaseModel):
    id: uuid.UUID
    collection_id: uuid.UUID
    parent_id: uuid.UUID | None
    name: str
    # 1 at the top of the collection, ``max_depth`` at most.
    depth: int
    # Documents the caller can see: in the folder itself, and with its sub-folders.
    document_count: int
    total_document_count: int
    created_at: datetime
    updated_at: datetime


class FolderTreeOut(BaseModel):
    collection_id: uuid.UUID
    max_depth: int
    # Documents the caller can see that are in no folder.
    root_document_count: int
    # Parents before their children, siblings by name.
    items: list[FolderOut]


class FolderCreate(StrictModel):
    name: Name
    parent_id: uuid.UUID | None = None


class FolderPatch(StrictModel):
    name: Name | None = None
    # Null moves it to the top of the collection.
    parent_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _no_nulls(self) -> "FolderPatch":
        if "name" in self.model_fields_set and self.name is None:
            raise ValueError("name cannot be null")
        return self


def _service_error(exc: service.MelchiorError) -> Exception:
    return api_error(exc.status_code, exc.code, exc.message)


async def _tree_out(db: DbSession, ctx: AuthContext, collection_id: uuid.UUID) -> FolderTreeOut:
    tree = await folders.load_tree(db, collection_id)
    rows = await db.execute(
        select(Document.folder_id, func.count())
        .where(
            Document.collection_id == collection_id,
            access.visible_to(
                ctx.user.id, include_shared=ctx.has(permissions.DOCUMENTS_READ_SHARED)
            ),
        )
        .group_by(Document.folder_id)
    )
    direct: dict[uuid.UUID | None, int] = {row[0]: row[1] for row in rows.all()}
    ordered = tree.ordered()
    total = {f.id: direct.get(f.id, 0) for f in ordered}
    for folder in reversed(ordered):  # children first
        if folder.parent_id is not None:
            total[folder.parent_id] += total[folder.id]
    return FolderTreeOut(
        collection_id=collection_id,
        max_depth=folders.MAX_DEPTH,
        root_document_count=direct.get(None, 0),
        items=[
            FolderOut(
                id=f.id,
                collection_id=f.collection_id,
                parent_id=f.parent_id,
                name=f.name,
                depth=tree.depth(f.id),
                document_count=direct.get(f.id, 0),
                total_document_count=total[f.id],
                created_at=f.created_at,
                updated_at=f.updated_at,
            )
            for f in ordered
        ],
    )


async def _folder_out(db: DbSession, ctx: AuthContext, folder: Folder) -> FolderOut:
    tree = await _tree_out(db, ctx, folder.collection_id)
    return next(f for f in tree.items if f.id == folder.id)


async def _load(db: DbSession, ctx: AuthContext, folder_id: uuid.UUID) -> Folder:
    """The folder, for a change: the caller's account and the tree of its collection are held
    until the commit."""
    await hold_account(db, ctx)
    collection_id = (
        await db.execute(select(Folder.collection_id).where(Folder.id == folder_id))
    ).scalar_one_or_none()
    if collection_id is None:
        raise _service_error(folders.not_found())
    await folders.lock_tree(db, collection_id)
    # Read again: it may have been changed or deleted while the lock was awaited.
    folder = await db.get(Folder, folder_id, populate_existing=True)
    if folder is None:
        raise _service_error(folders.not_found())
    return folder


def _record(
    db: DbSession, ctx: AuthContext, action: AuditAction, folder: Folder, details: dict[str, object]
) -> None:
    audit.record(
        db,
        ctx.user,
        action,
        AuditTarget.FOLDER,
        folder.id,
        {"collection_id": str(folder.collection_id), **details},
        at=ctx.now,
    )


def _id(value: uuid.UUID | None) -> str | None:
    return None if value is None else str(value)


@router.get("/collections/{collection_id}/folders")
async def list_folders(collection_id: uuid.UUID, ctx: Member, db: DbSession) -> FolderTreeOut:
    if await db.get(Collection, collection_id) is None:
        raise api_error(status.HTTP_404_NOT_FOUND, "collection_not_found", "Collection not found")
    return await _tree_out(db, ctx, collection_id)


@router.post("/collections/{collection_id}/folders", status_code=status.HTTP_201_CREATED)
async def create_folder(
    collection_id: uuid.UUID, body: FolderCreate, ctx: Editor, db: DbSession
) -> FolderOut:
    await hold_account(db, ctx)
    await folders.lock_tree(db, collection_id)
    try:
        await service.get_open_collection(db, collection_id)
    except service.MelchiorError as exc:
        # The collection is in the path here, not in the body.
        code = 404 if exc.code == "collection_not_found" else exc.status_code
        raise api_error(code, exc.code, exc.message) from None
    try:
        folder = await folders.create(db, collection_id, body.parent_id, body.name, ctx.user.id)
    except service.MelchiorError as exc:
        raise _service_error(exc) from None
    _record(
        db,
        ctx,
        AuditAction.FOLDER_CREATED,
        folder,
        {"name": folder.name, "parent_id": _id(folder.parent_id)},
    )
    await db.commit()
    return await _folder_out(db, ctx, folder)


@router.patch("/folders/{folder_id}")
async def update_folder(
    folder_id: uuid.UUID, body: FolderPatch, ctx: Editor, db: DbSession
) -> FolderOut:
    """Rename, move, or both. A folder never leaves its collection."""
    folder = await _load(db, ctx, folder_id)
    old_name, old_parent = folder.name, folder.parent_id
    name = old_name if body.name is None else body.name
    parent_id = body.parent_id if "parent_id" in body.model_fields_set else old_parent
    if (name, parent_id) != (old_name, old_parent):
        try:
            await folders.change(db, folder, name=name, parent_id=parent_id)
        except service.MelchiorError as exc:
            raise _service_error(exc) from None
        if name != old_name:
            details: dict[str, object] = {"before": old_name, "after": name}
            _record(db, ctx, AuditAction.FOLDER_RENAMED, folder, details)
        if parent_id != old_parent:
            details = {"name": name, "before": _id(old_parent), "after": _id(parent_id)}
            _record(db, ctx, AuditAction.FOLDER_MOVED, folder, details)
        await db.commit()
        await db.refresh(folder)
    return await _folder_out(db, ctx, folder)


@router.delete("/folders/{folder_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_folder(folder_id: uuid.UUID, ctx: Editor, db: DbSession) -> Response:
    """What the folder holds moves to its parent; no document is deleted. Neither the answer
    nor the audit event says whether there was anything the caller cannot see."""
    folder = await _load(db, ctx, folder_id)
    details: dict[str, object] = {"name": folder.name, "parent_id": _id(folder.parent_id)}
    _record(db, ctx, AuditAction.FOLDER_DELETED, folder, details)
    collection_id = folder.collection_id
    for child_id, before, after in await folders.delete(db, folder):
        audit.record(
            db,
            ctx.user,
            AuditAction.FOLDER_RENAMED,
            AuditTarget.FOLDER,
            child_id,
            {"collection_id": str(collection_id), "before": before, "after": after},
            at=ctx.now,
        )
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
