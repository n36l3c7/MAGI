"""Documents: metadata, content versions, imports, originals.

Visibility is enforced in every query (``access.visible_to``): a personal document of
another user answers 404 everywhere, for every role. Gates are the minimal permission;
the finer rules (own vs shared, sharing) are checked against the loaded document.
"""

import logging
import re
import uuid
from collections.abc import Callable
from datetime import date, datetime
from typing import Annotated, Any, Literal, Protocol

import anyio.to_thread
from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Path,
    Query,
    Request,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field, StringConstraints, field_validator, model_validator
from sqlalchemy import Select, any_, case, func, literal, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

from magi.balthasar import tlp_policy
from magi.balthasar.models import ProviderRow
from magi.casper import audit, instance_settings, live, permissions, share_requests
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.deps import (
    AuthContext,
    ClockDep,
    DbSession,
    api_error,
    current_login,
    current_self_service,
    current_user,
    hold_account,
    require,
    require_any,
)
from magi.casper.models import Role, User
from magi.casper.routes.common import Pagination
from magi.casper.schemas import Page, StrictModel, no_nul
from magi.melchior import access, extraction, folders, review, service, storage
from magi.melchior.chunker import headings
from magi.melchior.formats import base as base_formats
from magi.melchior.models import (
    Collection,
    Document,
    DocumentComment,
    DocumentKind,
    DocumentVersion,
    DocumentVisibility,
    Folder,
    ShareRequest,
    ShareRequestStatus,
    Tlp,
)

router = APIRouter(prefix="/documents", tags=["documents"])
logger = logging.getLogger(__name__)

Reader = Annotated[
    AuthContext,
    Depends(require_any(permissions.DOCUMENTS_READ_SHARED, permissions.DOCUMENTS_WRITE_OWN)),
]
Creator = Annotated[AuthContext, Depends(require(permissions.DOCUMENTS_WRITE_OWN))]
_require_editor = require_any(permissions.DOCUMENTS_WRITE_OWN, permissions.DOCUMENTS_EDIT_SHARED)
Editor = Annotated[AuthContext, Depends(_require_editor)]

Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
DocTypeName = Literal["manual", "runbook", "technology", "incident_report", "research", "other"]
TlpName = Literal["clear", "green", "amber", "amber_strict", "red"]
VisibilityName = Literal["personal", "shared"]
Note = Annotated[str, StringConstraints(max_length=500)]


# --- schemas -------------------------------------------------------------------------


class OcrOut(BaseModel):
    pages: int
    ocr_pages: int
    # 0..100, NULL when the engine reported none.
    mean_confidence: float | None


def _ocr_out(raw: Any) -> OcrOut | None:
    """The summary of a version's OCR record; None when absent or malformed."""
    if not isinstance(raw, dict):
        return None
    pages, ocr_pages, mean = raw.get("pages"), raw.get("ocr_pages"), raw.get("mean_confidence")
    if not isinstance(pages, int) or not isinstance(ocr_pages, int):
        return None
    confidence = float(mean) if isinstance(mean, int | float) else None
    if confidence is not None:
        confidence = min(100.0, max(0.0, confidence))
    return OcrOut(pages=pages, ocr_pages=ocr_pages, mean_confidence=confidence)


class ProviderReach(BaseModel):
    """A provider that may read the document (collection list narrowed by the document's
    own list) and whether the TLP policy keeps it from the document all the same."""

    provider_id: str
    tlp_excluded: bool


class DocumentOut(BaseModel):
    id: uuid.UUID
    collection_id: uuid.UUID
    # Null: at the top of the collection.
    folder_id: uuid.UUID | None
    author_id: uuid.UUID
    author_display_name: str
    author_deleted: bool
    owned: bool
    title: str
    kind: str
    doc_type: str
    tags: list[str]
    tlp: str
    visibility: str
    allowed_providers: list[str] | None
    # Providers allowed by the collection and the document, each with the TLP verdict.
    providers: list[ProviderReach] = Field(default_factory=list)
    current_version_id: uuid.UUID | None
    current_version: int | None
    index_status: str
    index_error: str | None
    original_mime: str | None
    original_size: int | None
    original_sha256: str | None
    text_modified: bool
    # Set when an import produced no text (for example a scanned PDF).
    import_note: str | None
    # Where the searchable text comes from: native, extracted, ocr, mixed, structured.
    text_source: str
    # OCR summary of the current version, when some pages went through OCR.
    ocr: OcrOut | None
    # Structured imports: stix, misp, ioc_list.
    import_format: str | None
    # Comments (replies included) and threads still open; zero while deleted.
    comment_count: int
    open_threads: int
    # Review schedule. ``review_owner_id`` null: the author is told.
    review_by: date | None
    review_overdue: bool
    review_owner_id: uuid.UUID | None
    review_owner_name: str | None
    last_reviewed_at: datetime | None
    last_reviewed_by: uuid.UUID | None
    last_reviewed_by_name: str | None
    last_reviewed_by_deleted: bool
    # The author's request to share it that waits for a decision.
    pending_share_request_id: uuid.UUID | None
    deleted_at: datetime | None
    created_at: datetime
    updated_at: datetime


class ReviewCountsOut(BaseModel):
    """Live documents the caller may read, by review state: ``due`` within a week (today
    included), ``overdue`` past their date, ``none`` without one."""

    due: int
    overdue: int
    none: int


class ReviewedBody(StrictModel):
    # The next date; omitted: today plus the collection's interval, or no date without one.
    review_by: date | None = None


class ImportWarningOut(BaseModel):
    # One of ``formats.base.WARNINGS``.
    code: str
    params: dict[str, str | int]
    message: str


class ImportOut(DocumentOut):
    # Things worth knowing about the import (a TLP raised by the file, patterns left as text).
    warnings: list[ImportWarningOut] = Field(default_factory=list)
    # Why ``tlp`` is what it is: the level asked for, the marking in the file (alone, or
    # because it is stricter than the one asked for), or the default.
    tlp_source: Literal["requested", "file", "file_stricter", "default"]


class HeadingOut(BaseModel):
    id: str
    level: int
    title: str
    path: str
    # 1-based line of the content.
    line: int


class DocumentDetail(DocumentOut):
    content: str
    headings: list[HeadingOut]


class VersionOut(BaseModel):
    id: uuid.UUID
    number: int
    content_hash: str
    size: int
    created_by: uuid.UUID | None
    created_at: datetime
    note: str | None


class VersionDetail(VersionOut):
    content: str


class ContentSavedOut(BaseModel):
    # False when the content was identical to the current version.
    created: bool
    version_number: int
    document: DocumentOut


class _Fields(StrictModel):
    tags: list[str] | None = None

    @field_validator("tags")
    @classmethod
    def _tags(cls, value: list[str] | None) -> list[str] | None:
        return None if value is None else _tags_or_422(value)


def _tags_or_422(tags: list[str]) -> list[str]:
    try:
        return service.normalize_tags(tags)
    except service.MelchiorError as exc:
        raise ValueError(exc.message) from None


_no_nul = no_nul


class DocumentCreate(_Fields):
    title: Title
    collection_id: uuid.UUID
    folder_id: uuid.UUID | None = None
    content: Annotated[str, Field(max_length=extraction.MAX_TEXT_CHARS)] = ""
    doc_type: DocTypeName = "other"
    tlp: TlpName = "amber"
    visibility: VisibilityName = "personal"
    allowed_providers: list[str] | None = None

    _content = field_validator("content")(_no_nul)


class DocumentPatch(_Fields):
    title: Title | None = None
    collection_id: uuid.UUID | None = None
    # Null: the top of the collection. A folder of ``collection_id`` when both are given;
    # with another collection alone, the document goes to its top.
    folder_id: uuid.UUID | None = None
    doc_type: DocTypeName | None = None
    tlp: TlpName | None = None
    visibility: VisibilityName | None = None
    allowed_providers: list[str] | None = None
    review_by: date | None = None
    review_owner_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _no_nulls(self) -> "DocumentPatch":
        nullable = {"allowed_providers", "folder_id", "review_by", "review_owner_id"}
        for field in self.model_fields_set - nullable:
            if getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self


class ContentBody(StrictModel):
    content: Annotated[str, Field(max_length=extraction.MAX_TEXT_CHARS)]
    note: Note | None = None

    _content = field_validator("content")(_no_nul)


BULK_MAX_IDS = 200


class _Bulk(StrictModel):
    ids: Annotated[list[uuid.UUID], Field(min_length=1, max_length=BULK_MAX_IDS)]

    @field_validator("ids")
    @classmethod
    def _unique(cls, value: list[uuid.UUID]) -> list[uuid.UUID]:
        if len(set(value)) != len(value):
            raise ValueError("ids must be unique")
        return value


class BulkMove(_Bulk):
    action: Literal["move"]
    collection_id: uuid.UUID | None = None
    # Null: the top of the collection, as in ``DocumentPatch``.
    folder_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _destination(self) -> "BulkMove":
        if not self.model_fields_set & {"collection_id", "folder_id"}:
            raise ValueError("collection_id or folder_id is required")
        if "collection_id" in self.model_fields_set and self.collection_id is None:
            raise ValueError("collection_id cannot be null")
        return self


class BulkTag(_Bulk):
    action: Literal["tag"]
    add: list[str] = Field(default_factory=list)
    remove: list[str] = Field(default_factory=list)

    @field_validator("add", "remove")
    @classmethod
    def _tags(cls, value: list[str]) -> list[str]:
        return _tags_or_422(value)

    @model_validator(mode="after")
    def _something(self) -> "BulkTag":
        if not (self.add or self.remove):
            raise ValueError("add or remove is required")
        return self


class BulkSetTlp(_Bulk):
    action: Literal["set_tlp"]
    tlp: TlpName


class BulkSetVisibility(_Bulk):
    action: Literal["set_visibility"]
    visibility: VisibilityName


class BulkDelete(_Bulk):
    action: Literal["delete"]


class BulkRestore(_Bulk):
    action: Literal["restore"]


BulkBody = Annotated[
    BulkMove | BulkTag | BulkSetTlp | BulkSetVisibility | BulkDelete | BulkRestore,
    Field(discriminator="action"),
]


class BulkResult(BaseModel):
    id: uuid.UUID
    status: Literal["done", "unchanged", "refused", "not_found"]
    # Only for ``refused`` and ``not_found``.
    code: str | None = None
    message: str | None = None


class DocumentBulkOut(BaseModel):
    results: list[BulkResult]
    done: int
    # Refused or not found.
    failed: int


# --- helpers -------------------------------------------------------------------------


def _not_found() -> Exception:
    return api_error(status.HTTP_404_NOT_FOUND, "document_not_found", "Document not found")


def _denied(message: str = "Permission denied") -> Exception:
    return api_error(status.HTTP_403_FORBIDDEN, "permission_denied", message)


def _service_error(exc: service.MelchiorError) -> Exception:
    return api_error(exc.status_code, exc.code, exc.message)


def _include_shared(ctx: AuthContext) -> bool:
    return ctx.has(permissions.DOCUMENTS_READ_SHARED)


def _can_edit(ctx: AuthContext, doc: Document) -> bool:
    """Own documents need ``write_own`` (or ``edit_shared`` once shared); documents of
    others are only reachable when shared and need ``edit_shared``."""
    shared_edit = doc.visibility == DocumentVisibility.SHARED.value and ctx.has(
        permissions.DOCUMENTS_EDIT_SHARED
    )
    if doc.author_id == ctx.user.id:
        return ctx.has(permissions.DOCUMENTS_WRITE_OWN) or shared_edit
    return shared_edit


async def _load(
    db: DbSession,
    ctx: AuthContext,
    doc_id: uuid.UUID,
    *,
    trash: bool = False,
    lock: bool = False,
) -> Document:
    """The document if the user may see it, else 404. ``trash`` includes the user's own
    soft-deleted documents."""
    visible = (
        access.visible_or_own_deleted(ctx.user.id, include_shared=_include_shared(ctx))
        if trash
        else access.visible_to(ctx.user.id, include_shared=_include_shared(ctx))
    )
    stmt = select(Document).where(Document.id == doc_id, visible)
    if lock:
        await hold_account(db, ctx)
        stmt = stmt.with_for_update()
    doc = (await db.execute(stmt)).scalar_one_or_none()
    if doc is None:
        raise _not_found()
    return doc


async def _load_for_edit(db: DbSession, ctx: AuthContext, doc_id: uuid.UUID) -> Document:
    doc = await _load(db, ctx, doc_id, lock=True)
    if not _can_edit(ctx, doc):
        raise _denied()
    return doc


def _select_out(user_id: uuid.UUID) -> Select[*tuple[Any, ...]]:
    """Statement whose rows ``_from_row`` serializes, for the user ``user_id``."""
    first = aliased(DocumentVersion)
    comment = aliased(DocumentComment)
    review_owner, reviewer = aliased(User), aliased(User)
    # access: fragment — callers add access.visible_to or load an authorized id first
    first_note = (
        select(first.note)
        .where(first.document_id == Document.id, first.number == 1)
        .scalar_subquery()
    )
    comments = select(func.count()).where(
        comment.document_id == Document.id,
        comment.deleted_at.is_(None),
        access.comment_open_to(user_id, comment=comment),
    )
    open_threads = comments.where(comment.parent_id.is_(None), comment.resolved_at.is_(None))
    # access: fragment — callers add access.visible_to or load an authorized id first
    pending = (
        select(ShareRequest.id)
        .where(
            ShareRequest.document_id == Document.id,
            ShareRequest.status == ShareRequestStatus.PENDING.value,
        )
        .scalar_subquery()
    )
    # access: fragment — callers add access.visible_to or load an authorized id first
    return (
        select(
            Document,
            User.display_name.label("author_name"),
            User.deleted_at.is_not(None).label("author_deleted"),
            DocumentVersion.number.label("version"),
            first_note.label("note"),
            DocumentVersion.ocr.label("ocr"),
            comments.correlate(Document).scalar_subquery().label("comment_count"),
            open_threads.correlate(Document).scalar_subquery().label("open_threads"),
            pending.label("pending_request"),
            review_owner.display_name.label("review_owner_name"),
            reviewer.display_name.label("reviewer_name"),
            reviewer.deleted_at.is_not(None).label("reviewer_deleted"),
        )
        .join(User, User.id == Document.author_id)
        .outerjoin(DocumentVersion, DocumentVersion.id == Document.current_version_id)
        .outerjoin(review_owner, review_owner.id == Document.review_owner_id)
        .outerjoin(reviewer, reviewer.id == Document.last_reviewed_by)
    )


def _from_row(row: Any, ctx: AuthContext) -> DocumentOut:
    """One row of ``_select_out``, for the caller."""
    doc: Document = row[0]
    owned = doc.author_id == ctx.user.id
    return DocumentOut(
        id=doc.id,
        collection_id=doc.collection_id,
        folder_id=doc.folder_id,
        author_id=doc.author_id,
        author_display_name=row.author_name,
        author_deleted=row.author_deleted,
        owned=owned,
        title=doc.title,
        kind=doc.kind,
        doc_type=doc.doc_type,
        tags=list(doc.tags),
        tlp=doc.tlp,
        visibility=doc.visibility,
        allowed_providers=None if doc.allowed_providers is None else list(doc.allowed_providers),
        current_version_id=doc.current_version_id,
        current_version=row.version,
        index_status=doc.index_status,
        index_error=doc.index_error,
        original_mime=doc.original_mime,
        original_size=doc.original_size,
        original_sha256=doc.original_sha256,
        text_modified=doc.text_modified,
        import_note=row.note,
        text_source=doc.text_source,
        ocr=_ocr_out(row.ocr),
        import_format=doc.import_format,
        comment_count=row.comment_count,
        open_threads=row.open_threads,
        review_by=doc.review_by,
        review_overdue=review.is_overdue(doc.review_by, ctx.now.date()),
        review_owner_id=doc.review_owner_id,
        review_owner_name=row.review_owner_name,
        last_reviewed_at=doc.last_reviewed_at,
        last_reviewed_by=doc.last_reviewed_by,
        last_reviewed_by_name=row.reviewer_name,
        last_reviewed_by_deleted=bool(row.reviewer_deleted),
        pending_share_request_id=row.pending_request if owned else None,
        deleted_at=doc.deleted_at,
        created_at=doc.created_at,
        updated_at=doc.updated_at,
    )


class Reaching(Protocol):
    collection_id: uuid.UUID
    allowed_providers: list[str] | None
    tlp: str
    providers: list[ProviderReach]


async def attach_reach[T: Reaching](db: DbSession, items: list[T]) -> list[T]:
    """Fill ``providers`` of each item: the collection's providers narrowed by the
    document's own list, each with whether the TLP policy excludes it (one query for the
    collections, one for the localities, the policy from its cache)."""
    if not items:
        return items
    collections = {
        cid: list(allowed)
        for cid, allowed in (
            await db.execute(
                select(Collection.id, Collection.allowed_providers).where(
                    Collection.id.in_({i.collection_id for i in items})
                )
            )
        ).all()
    }
    localities = dict((await db.execute(select(ProviderRow.id, ProviderRow.locality))).all())
    policy = await tlp_policy.get_policy(db)
    for item in items:
        providers = set(collections.get(item.collection_id, []))
        if item.allowed_providers is not None:
            providers &= set(item.allowed_providers)
        item.providers = [
            ProviderReach(
                provider_id=p,
                tlp_excluded=not policy.permits(item.tlp, localities.get(p, "external")),
            )
            for p in sorted(providers)
        ]
    return items


async def document_out(db: DbSession, ctx: AuthContext, doc_id: uuid.UUID) -> DocumentOut:
    """Serialize a document the caller has already been authorized for."""
    # access: authorized — every caller loaded or created this id through a predicate
    stmt = _select_out(ctx.user.id).where(Document.id == doc_id)
    row = (await db.execute(stmt)).one()
    return (await attach_reach(db, [_from_row(row, ctx)]))[0]


def _filename(title: str, mime: str | None) -> str:
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", title).strip("._")[:100] or "document"
    return stem + extraction.FILE_EXTENSION_FOR_MIME.get(mime or "", "")


def _personal(doc: Document) -> bool:
    return doc.visibility == DocumentVisibility.PERSONAL.value


def _effective_providers(collection: Collection, allowed: list[str] | None) -> set[str]:
    """Providers that may read the document: the collection's list, narrowed by the
    document's own list when it has one."""
    providers = set(collection.allowed_providers)
    return providers if allowed is None else providers & set(allowed)


def _check_share_rights(ctx: AuthContext) -> None:
    """Every way of making a document shared directly passes here. While sharing needs a
    review, only who could decide one shares their own documents without it."""
    if not ctx.has(permissions.DOCUMENTS_SHARE_OWN):
        raise _denied("Sharing a document needs the documents.share_own permission")
    if instance_settings.effective().sharing_review_required and not ctx.has(
        permissions.DOCUMENTS_REVIEW
    ):
        raise api_error(
            status.HTTP_403_FORBIDDEN,
            "sharing_review_required",
            "Sharing a document needs a review: send a share request",
        )


async def _check_review_owner(db: DbSession, doc: Document, user_id: uuid.UUID) -> None:
    """422 unless ``user_id`` is an active user who may read the document. The same answer
    for an unknown user, so a refusal says nothing about anybody."""
    found = await db.execute(
        select(User.id)
        .join(Role, Role.id == User.role_id)
        .join(Document, Document.id == doc.id)
        .where(User.id == user_id, access.readable_by_account())
    )
    if found.scalar_one_or_none() is None:
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "review_owner_not_allowed",
            "The review owner must be an active user who can read the document",
        )


# --- listing, creation, import -------------------------------------------------------

# TLP sorts by strictness (clear < green < amber < amber+strict < red), titles without
# regard to case.
_SORT_KEYS: dict[str, Any] = {
    "updated_at": Document.updated_at,
    "created_at": Document.created_at,
    "title": func.lower(Document.title),
    "doc_type": Document.doc_type,
    "tlp": case({t.value: i for i, t in enumerate(Tlp)}, value=Document.tlp),
    "review_by": Document.review_by,
}


@router.get("")
async def list_documents(
    ctx: Reader,
    db: DbSession,
    page: Pagination,
    collection_id: uuid.UUID | None = None,
    # ``root``: only documents in no folder. A folder does not include its sub-folders.
    # Omitted: every document, wherever it is.
    folder_id: uuid.UUID | Literal["root"] | None = None,
    kind: Literal["native", "imported"] | None = None,
    doc_type: DocTypeName | None = None,
    tag: Annotated[str | None, Query(max_length=50)] = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
    scope: Literal["all", "mine", "shared"] = "all",
    deleted: bool = False,
    tlp: TlpName | None = None,
    visibility: VisibilityName | None = None,
    sort: Literal[
        "updated_at", "title", "created_at", "doc_type", "tlp", "review_by"
    ] = "updated_at",
    order: Literal["asc", "desc"] = "desc",
    review_state: Annotated[review.ReviewState | None, Query(alias="review")] = None,
) -> Page[DocumentOut]:
    conditions: list[ColumnElement[bool]] = [
        access.deleted_for(ctx.user.id, edit_shared=ctx.has(permissions.DOCUMENTS_EDIT_SHARED))
        if deleted
        else access.visible_to(ctx.user.id, include_shared=_include_shared(ctx))
    ]
    if collection_id is not None:
        conditions.append(Document.collection_id == collection_id)
    if folder_id == "root":
        conditions.append(Document.folder_id.is_(None))
    elif folder_id is not None:
        conditions.append(Document.folder_id == folder_id)
    if kind is not None:
        conditions.append(Document.kind == kind)
    if doc_type is not None:
        conditions.append(Document.doc_type == doc_type)
    if tag is not None:
        conditions.append(literal(tag) == any_(Document.tags))
    if q:
        escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        conditions.append(Document.title.ilike(f"%{escaped}%", escape="\\"))
    if scope == "mine":
        conditions.append(Document.author_id == ctx.user.id)
    elif scope == "shared":
        conditions.append(Document.visibility == DocumentVisibility.SHARED.value)
    if tlp is not None:
        conditions.append(Document.tlp == tlp)
    if visibility is not None:
        conditions.append(Document.visibility == visibility)
    if review_state is not None:
        conditions.append(review.condition(review_state, ctx.now.date()))
    key = _SORT_KEYS[sort]
    ordering = (key.asc() if order == "asc" else key.desc()).nulls_last()
    total = (
        await db.execute(select(func.count()).select_from(Document).where(*conditions))
    ).scalar_one()
    rows = (
        await db.execute(
            _select_out(ctx.user.id)
            .where(*conditions)
            .order_by(ordering, Document.id)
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


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_document(body: DocumentCreate, ctx: Creator, db: DbSession) -> DocumentOut:
    if body.visibility == DocumentVisibility.SHARED.value:
        _check_share_rights(ctx)
    await hold_account(db, ctx)
    try:
        collection = await service.get_open_collection(db, body.collection_id)
        providers = (
            None
            if body.allowed_providers is None
            else await service.validate_provider_ids(db, body.allowed_providers)
        )
        service.check_document_providers(providers, collection)
        if body.folder_id is not None:
            await folders.get_folder(db, body.folder_id, collection.id, hold=True)
    except service.MelchiorError as exc:
        raise _service_error(exc) from None
    doc = Document(
        collection_id=collection.id,
        folder_id=body.folder_id,
        author_id=ctx.user.id,
        title=body.title,
        kind=DocumentKind.NATIVE.value,
        doc_type=body.doc_type,
        tags=body.tags or [],
        tlp=body.tlp,
        visibility=body.visibility,
        allowed_providers=providers,
    )
    db.add(doc)
    await db.flush()
    await service.save_content(
        db, doc, content=service.normalize_content(body.content), user_id=ctx.user.id, initial=True
    )
    audit.record(
        db,
        ctx.user,
        AuditAction.DOCUMENT_CREATED,
        AuditTarget.DOCUMENT,
        doc.id,
        {
            "kind": doc.kind,
            "visibility": doc.visibility,
            "collection_id": str(doc.collection_id),
            "folder_id": None if doc.folder_id is None else str(doc.folder_id),
        },
        at=ctx.now,
        personal=_personal(doc),
    )
    await db.commit()
    return await document_out(db, ctx, doc.id)


@router.post("/import", status_code=status.HTTP_201_CREATED)
async def import_document(
    ctx: Creator,
    db: DbSession,
    file: Annotated[UploadFile, File()],
    collection_id: Annotated[uuid.UUID, Form()],
    title: Annotated[Title | None, Form()] = None,
    doc_type: Annotated[DocTypeName, Form()] = "other",
    tlp: Annotated[TlpName | Literal["as_stated"] | None, Form()] = None,
    visibility: Annotated[VisibilityName, Form()] = "personal",
    tags: Annotated[list[str] | None, Form()] = None,
    folder_id: Annotated[uuid.UUID | None, Form()] = None,
) -> ImportOut:
    limit = instance_settings.effective().max_upload_mb
    _check_import(ctx, visibility, tags)
    data = await file.read(limit * 1024 * 1024 + 1)
    if len(data) > limit * 1024 * 1024:
        raise too_large(limit)
    return await import_bytes(
        db,
        ctx,
        data,
        filename=file.filename,
        collection_id=collection_id,
        title=title,
        doc_type=doc_type,
        tlp=tlp,
        visibility=visibility,
        tags=tags,
        folder_id=folder_id,
    )


def too_large(limit_mb: int) -> Exception:
    return api_error(
        status.HTTP_413_CONTENT_TOO_LARGE,
        "file_too_large",
        f"The file exceeds the {limit_mb} MB limit",
    )


def _check_import(ctx: AuthContext, visibility: str, tags: list[str] | None) -> list[str]:
    if visibility == DocumentVisibility.SHARED.value:
        _check_share_rights(ctx)
    try:
        return service.normalize_tags(tags or [])
    except service.MelchiorError as exc:
        raise _service_error(exc) from None


async def import_bytes(
    db: DbSession,
    ctx: AuthContext,
    data: bytes,
    *,
    filename: str | None,
    collection_id: uuid.UUID,
    title: str | None,
    doc_type: DocTypeName,
    tlp: TlpName | Literal["as_stated"] | None,
    visibility: VisibilityName,
    tags: list[str] | None,
    folder_id: uuid.UUID | None = None,
    saved: Callable[[uuid.UUID], None] | None = None,
) -> ImportOut:
    """The import of a file already read, within the size limit. The caller checked that
    ``ctx`` may write documents of their own. ``saved`` is called with the id of the
    document, in its transaction."""
    clean_tags = _check_import(ctx, visibility, tags)
    # Extracting takes time: no database lock is held meanwhile. The collection is checked
    # (and share-locked) right before the insert.
    if not data:
        raise api_error(status.HTTP_422_UNPROCESSABLE_CONTENT, "empty_file", "The file is empty")
    name = extraction.clean_filename(filename)
    try:
        settings = instance_settings.effective()
        extracted = await extraction.extract_isolated(
            name,
            data,
            max_pages=settings.pdf_max_pages,
            time_limit=settings.extraction_timeout_seconds,
            concurrency=settings.extraction_concurrency,
            ocr=extraction.OcrOptions(
                enabled=settings.ocr_enabled,
                max_pages=settings.ocr_max_pages,
                timeout=settings.ocr_timeout_seconds,
                memory_mb=settings.ocr_memory_mb,
            ),
            memory_mb=settings.extraction_memory_mb,
        )
    except extraction.ExtractionError as exc:
        raise api_error(status.HTTP_422_UNPROCESSABLE_CONTENT, exc.code, exc.message) from None
    structured = extracted.structured
    warnings = list(extracted.warnings)
    # The strictest marking in the file wins, and always over a looser request. A level
    # mentioned in a sentence is no marking. Marking
    # fields of a structured format may set any level when the uploader names none;
    # ``TLP:...`` in free text is untrusted content: it can raise the level, never lower
    # it below the default.
    field_tlp = structured.tlp if structured is not None else None
    marked = base_formats.stricter(field_tlp, extracted.text_tlp)
    final_tlp: str = Tlp.AMBER.value
    tlp_source: Literal["requested", "file", "file_stricter", "default"] = "default"
    if tlp is not None and tlp != "as_stated":
        final_tlp, tlp_source = tlp, "requested"
        if marked is not None and base_formats.is_stricter(marked, tlp):
            final_tlp, tlp_source = marked, "file_stricter"
            warnings.append(
                base_formats.notice(
                    "tlp_raised",
                    file=base_formats.tlp_label(marked),
                    requested=base_formats.tlp_label(tlp),
                )
            )
    elif marked is not None:
        if field_tlp is not None or base_formats.is_stricter(marked, final_tlp):
            final_tlp, tlp_source = marked, "file"
        elif marked != final_tlp:
            warnings.append(
                base_formats.notice("tlp_marking_ignored", file=base_formats.tlp_label(marked))
            )
    if extracted.tlp_mention is not None:
        # Reported, never applied.
        warnings.append(
            base_formats.notice(
                "tlp_mention_found",
                level=base_formats.tlp_label(extracted.tlp_mention),
                passage=extracted.tlp_passage,
            )
        )
    # Extracting took a while: the account may be gone. Nothing is stored before this.
    await hold_account(db, ctx)
    try:
        collection = await service.get_open_collection(db, collection_id)
        if folder_id is not None:
            await folders.get_folder(db, folder_id, collection.id, hold=True)
    except service.MelchiorError as exc:
        raise _service_error(exc) from None
    # Until the document is committed, nobody removes the file as unused.
    wanted_path = storage.relative_path(storage.sha256_hex(data))
    await storage.lock_path(db, wanted_path)
    try:
        digest, stored_path = await anyio.to_thread.run_sync(storage.store, data)

        stem = name.rsplit(".", 1)[0].strip() if "." in name else name
        doc = Document(
            collection_id=collection.id,
            folder_id=folder_id,
            author_id=ctx.user.id,
            title=title or (structured.title if structured else None) or stem[:300] or "Untitled",
            kind=DocumentKind.IMPORTED.value,
            doc_type=doc_type,
            tags=clean_tags,
            tlp=final_tlp,
            visibility=visibility,
            original_path=stored_path,
            original_mime=extracted.mime,
            original_sha256=digest,
            original_size=len(data),
            text_source=extracted.text_source,
            import_format=structured.format if structured else None,
        )
        db.add(doc)
        await db.flush()
        await service.save_content(
            db,
            doc,
            content=extracted.text,
            user_id=ctx.user.id,
            note=extracted.note,
            initial=True,
            ocr=extracted.ocr,
        )
        if structured is not None:
            await service.add_import_entities(db, doc, structured.entities)
        audit.record(
            db,
            ctx.user,
            AuditAction.DOCUMENT_IMPORTED,
            AuditTarget.DOCUMENT,
            doc.id,
            {
                "mime": extracted.mime,
                "size": len(data),
                "visibility": doc.visibility,
                "collection_id": str(doc.collection_id),
                "folder_id": None if doc.folder_id is None else str(doc.folder_id),
                "text_source": doc.text_source,
                "tlp": doc.tlp,
                "tlp_source": tlp_source,
                **({"format": doc.import_format} if doc.import_format else {}),
            },
            at=ctx.now,
            personal=_personal(doc),
        )
        if saved is not None:
            saved(doc.id)
        await db.commit()
    except BaseException:
        # Also when the request is cancelled: the file must not stay without a document.
        with anyio.CancelScope(shield=True):
            await storage.abandon(db, wanted_path)
        raise
    out = await document_out(db, ctx, doc.id)
    return ImportOut(
        **out.model_dump(),
        warnings=[
            ImportWarningOut(code=w.code, params=w.params, message=w.message) for w in warnings
        ],
        tlp_source=tlp_source,
    )


# Declared before ``/{doc_id}``: it must not be taken for a document id.
@router.get("/review-counts")
async def review_counts(
    ctx: Reader, db: DbSession, collection_id: uuid.UUID | None = None
) -> ReviewCountsOut:
    conditions = [access.visible_to(ctx.user.id, include_shared=_include_shared(ctx))]
    if collection_id is not None:
        conditions.append(Document.collection_id == collection_id)
    today = ctx.now.date()
    due, overdue, none = (
        await db.execute(
            select(
                func.count().filter(review.condition("due", today)),
                func.count().filter(review.condition("overdue", today)),
                func.count().filter(review.condition("none", today)),
            )
            .select_from(Document)
            .where(*conditions)
        )
    ).one()
    return ReviewCountsOut(due=due, overdue=overdue, none=none)


# --- many documents ------------------------------------------------------------------


async def _check_destination(db: DbSession, body: BulkMove) -> None:
    """422, before anything changes, when the destination does not exist. What depends on
    the document (archived collection, providers, folder of its collection) is checked
    for each one, by the rules of a single change."""
    try:
        if body.collection_id is not None:
            await service.get_collection(db, body.collection_id)
            if body.folder_id is not None:
                await folders.get_folder(db, body.folder_id, body.collection_id)
        elif body.folder_id is not None:
            found = await db.execute(select(Folder.id).where(Folder.id == body.folder_id))
            if found.scalar_one_or_none() is None:
                raise service.MelchiorError(422, "folder_not_found", "The folder does not exist")
    except service.MelchiorError as exc:
        raise _service_error(exc) from None


def _tag_patch(doc: Document, body: BulkTag) -> DocumentPatch:
    kept = [t for t in doc.tags if t not in body.remove or t in body.add]
    try:
        tags = service.normalize_tags([*kept, *body.add])
    except service.MelchiorError as exc:
        raise _service_error(exc) from None
    return DocumentPatch.model_construct(_fields_set={"tags"}, tags=tags)


async def _apply_bulk(db: DbSession, ctx: AuthContext, body: _Bulk, doc_id: uuid.UUID) -> bool:
    """One document, exactly as its own route would handle it. True if it changed."""
    if isinstance(body, BulkRestore):
        await _restore(db, ctx, await _load_deleted(db, ctx, doc_id))
        return True
    doc = await _load_for_edit(db, ctx, doc_id)
    if isinstance(body, BulkDelete):
        await _delete(db, ctx, doc)
        return True
    if isinstance(body, BulkTag):
        patch = _tag_patch(doc, body)
    else:
        sent = body.model_fields_set - {"ids", "action"}
        patch = DocumentPatch.model_validate(body.model_dump(include=sent))
    return await _patch(db, ctx, doc, patch)


async def _bulk_item(db: DbSession, ctx: AuthContext, body: _Bulk, doc_id: uuid.UUID) -> BulkResult:
    """One document in a transaction of its own, committed here."""
    result = BulkResult(id=doc_id, status="unchanged")
    savepoint = await db.begin_nested()
    try:
        changed = await _apply_bulk(db, ctx, body, doc_id)
        await savepoint.commit()
        if changed:
            result.status = "done"
    except HTTPException as exc:
        await savepoint.rollback()
        detail: Any = exc.detail
        result.status = "not_found" if detail["code"] == "document_not_found" else "refused"
        result.code, result.message = detail["code"], detail["message"]
    except SQLAlchemyError:
        logger.exception("Bulk change failed on one document")
        await savepoint.rollback()
        result.status = "refused"
        result.code, result.message = "update_failed", "The document could not be changed"
    await db.commit()
    return result


async def _caller_again(request: Request, db: DbSession, clock: ClockDep) -> AuthContext:
    """The caller of an ``Editor`` request, authenticated and authorized anew by the steps
    of its dependency: a long request must not go on with what was true when it began."""
    ctx = await current_login(request, db, clock)
    return await _require_editor(await current_user(await current_self_service(ctx)))


@router.post("/bulk", response_model_exclude_none=True)
async def bulk_documents(
    body: BulkBody, request: Request, ctx: Editor, db: DbSession, clock: ClockDep
) -> DocumentBulkOut:
    """One action on several documents. Each is handled as its single route would, in its
    own transaction: one that fails is left untouched and the others go on. A document the
    caller cannot see is ``not_found``, like one that does not exist. The caller is checked
    again before each one: what they may no longer do is ``refused``."""
    await hold_account(db, ctx)
    if isinstance(body, BulkMove):
        await _check_destination(db, body)
    await db.commit()
    # Every audit event of this request carries it.
    db.info[audit.BULK_ID_INFO] = str(uuid.uuid4())
    results: list[BulkResult] = []
    try:
        for doc_id in body.ids:
            # Nothing read for an earlier document, the caller included, is reused: it
            # may have changed since.
            db.expunge_all()
            try:
                # Outside the savepoint: these may commit, or end the caller's rights.
                ctx = await _caller_again(request, db, clock)
                await hold_account(db, ctx)
            except HTTPException as exc:
                await db.rollback()
                refusal: Any = exc.detail
                results += [
                    BulkResult(
                        id=left,
                        status="refused",
                        code=refusal["code"],
                        message=refusal["message"],
                    )
                    for left in body.ids[len(results) :]
                ]
                break
            results.append(await _bulk_item(db, ctx, body, doc_id))
    finally:
        # Who may read a running answer built from these documents may have changed. The
        # same actions as their single routes, once: the check is not per document.
        if not isinstance(body, BulkDelete | BulkRestore) and any(
            r.status == "done" for r in results
        ):
            live.hub.recheck_answers()
    return DocumentBulkOut(
        results=results,
        done=sum(r.status == "done" for r in results),
        failed=sum(r.status in ("refused", "not_found") for r in results),
    )


# --- one document --------------------------------------------------------------------


@router.get("/{doc_id}")
async def get_document(doc_id: uuid.UUID, ctx: Reader, db: DbSession) -> DocumentDetail:
    doc = await _load(db, ctx, doc_id, trash=True)
    out = await document_out(db, ctx, doc.id)
    content = await service.current_text(db, doc)
    return DocumentDetail(
        **out.model_dump(),
        content=content,
        headings=[HeadingOut.model_validate(h, from_attributes=True) for h in headings(content)],
    )


@router.patch("/{doc_id}")
async def update_document(
    doc_id: uuid.UUID, body: DocumentPatch, ctx: Editor, db: DbSession
) -> DocumentOut:
    doc = await _load_for_edit(db, ctx, doc_id)
    changed = await _patch(db, ctx, doc, body)
    await db.commit()
    if changed:
        # Who may read a running answer built from this document may have changed.
        live.hub.recheck_answers()
    return await document_out(db, ctx, doc.id)


async def _patch(db: DbSession, ctx: AuthContext, doc: Document, body: DocumentPatch) -> bool:
    """``PATCH`` on a document loaded for editing, without the commit. True if anything
    changed."""
    fields = body.model_fields_set
    changed: list[str] = []

    try:
        collection = await service.get_collection(db, doc.collection_id)
        if body.collection_id is not None and body.collection_id != doc.collection_id:
            collection = await service.get_open_collection(db, body.collection_id)
        providers = doc.allowed_providers
        if "allowed_providers" in fields:
            providers = (
                None
                if body.allowed_providers is None
                else await service.validate_provider_ids(db, body.allowed_providers)
            )
        if "allowed_providers" in fields or collection.id != doc.collection_id:
            service.check_document_providers(providers, collection)
        old_collection = await service.get_collection(db, doc.collection_id)
        folder_id = doc.folder_id if collection.id == doc.collection_id else None
        if "folder_id" in fields:
            folder_id = body.folder_id
        if folder_id is not None and folder_id != doc.folder_id:
            await folders.get_folder(db, folder_id, collection.id, hold=True)
    except service.MelchiorError as exc:
        raise _service_error(exc) from None

    # Exposing a document to more providers (AT Field) is reserved to its author and to
    # collection managers; narrowing is open to anyone who may edit it.
    before = _effective_providers(old_collection, doc.allowed_providers)
    after = _effective_providers(collection, providers)
    if not after <= before and not (
        doc.author_id == ctx.user.id or ctx.has(permissions.COLLECTIONS_MANAGE)
    ):
        raise api_error(
            status.HTTP_403_FORBIDDEN,
            "provider_widening_not_allowed",
            "Only the author or a collection manager can expose the document to more providers",
        )
    previous = {
        "collection_id": str(doc.collection_id),
        "folder_id": None if doc.folder_id is None else str(doc.folder_id),
        "allowed_providers": None if doc.allowed_providers is None else list(doc.allowed_providers),
        "tlp": doc.tlp,
    }

    if body.title is not None and body.title != doc.title:
        doc.title = body.title
        changed.append("title")
    if collection.id != doc.collection_id:
        doc.collection_id = collection.id
        changed.append("collection_id")
    if folder_id != doc.folder_id:
        doc.folder_id = folder_id
        changed.append("folder_id")
    if body.doc_type is not None and body.doc_type != doc.doc_type:
        doc.doc_type = body.doc_type
        changed.append("doc_type")
    if body.tags is not None and body.tags != list(doc.tags):
        doc.tags = body.tags
        changed.append("tags")
    if body.tlp is not None and body.tlp != doc.tlp:
        doc.tlp = body.tlp
        changed.append("tlp")
    if "allowed_providers" in fields and providers != doc.allowed_providers:
        doc.allowed_providers = providers
        changed.append("allowed_providers")

    if "review_by" in fields and body.review_by != doc.review_by:
        doc.review_by = body.review_by
        changed.append("review_by")
    if "review_owner_id" in fields and body.review_owner_id != doc.review_owner_id:
        if body.review_owner_id is not None:
            await _check_review_owner(db, doc, body.review_owner_id)
        doc.review_owner_id = body.review_owner_id
        changed.append("review_owner_id")

    visibility_changed = False
    if body.visibility is not None and body.visibility != doc.visibility:
        if doc.author_id != ctx.user.id:
            raise _denied("Only the author can change the visibility")
        if body.visibility == DocumentVisibility.SHARED.value:
            _check_share_rights(ctx)
            await share_requests.close_pending(db, ctx, doc)
        audit.record(
            db,
            ctx.user,
            AuditAction.DOCUMENT_VISIBILITY_CHANGED,
            AuditTarget.DOCUMENT,
            doc.id,
            {"from": doc.visibility, "to": body.visibility},
            at=ctx.now,
            # Making a document personal is the author's business; making it team-wide
            # is visible to auditors.
            personal=body.visibility == DocumentVisibility.PERSONAL.value,
        )
        doc.visibility = body.visibility
        visibility_changed = True
    if changed:
        current = {
            "collection_id": str(doc.collection_id),
            "folder_id": None if doc.folder_id is None else str(doc.folder_id),
            "allowed_providers": None
            if doc.allowed_providers is None
            else list(doc.allowed_providers),
            "tlp": doc.tlp,
        }
        tracked = [k for k in previous if k in changed]
        details: dict[str, object] = {"changed": changed}
        if tracked:
            details["before"] = {k: previous[k] for k in tracked}
            details["after"] = {k: current[k] for k in tracked}
        audit.record(
            db,
            ctx.user,
            AuditAction.DOCUMENT_METADATA_UPDATED,
            AuditTarget.DOCUMENT,
            doc.id,
            details,
            at=ctx.now,
            personal=_personal(doc),
        )
    return bool(changed) or visibility_changed


@router.delete("/{doc_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_document(doc_id: uuid.UUID, ctx: Editor, db: DbSession) -> Response:
    doc = await _load_for_edit(db, ctx, doc_id)
    await _delete(db, ctx, doc)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def _delete(db: DbSession, ctx: AuthContext, doc: Document) -> None:
    await share_requests.close_pending(db, ctx, doc)
    doc.deleted_at = ctx.now
    doc.deleted_by = ctx.user.id
    audit.record(
        db,
        ctx.user,
        AuditAction.DOCUMENT_DELETED,
        AuditTarget.DOCUMENT,
        doc.id,
        at=ctx.now,
        personal=_personal(doc),
    )


@router.post("/{doc_id}/restore")
async def restore_document(doc_id: uuid.UUID, ctx: Editor, db: DbSession) -> DocumentOut:
    """Undo a soft delete: the author (with ``documents.write_own``), or a holder of
    ``documents.edit_shared`` for a shared document. Others get 404."""
    doc = await _load_deleted(db, ctx, doc_id)
    await _restore(db, ctx, doc)
    await db.commit()
    return await document_out(db, ctx, doc.id)


async def _load_deleted(db: DbSession, ctx: AuthContext, doc_id: uuid.UUID) -> Document:
    """A soft-deleted document the caller may restore, locked."""
    edit_shared = ctx.has(permissions.DOCUMENTS_EDIT_SHARED)
    await hold_account(db, ctx)
    doc = (
        await db.execute(
            select(Document)
            .where(Document.id == doc_id, access.deleted_for(ctx.user.id, edit_shared=edit_shared))
            .with_for_update()
        )
    ).scalar_one_or_none()
    if doc is None:
        raise _not_found()
    own = doc.author_id == ctx.user.id and ctx.has(permissions.DOCUMENTS_WRITE_OWN)
    shared = doc.visibility == DocumentVisibility.SHARED.value and edit_shared
    if not (own or shared):
        raise _denied()
    return doc


async def _restore(db: DbSession, ctx: AuthContext, doc: Document) -> None:
    doc.deleted_at = None
    doc.deleted_by = None
    audit.record(
        db,
        ctx.user,
        AuditAction.DOCUMENT_RESTORED,
        AuditTarget.DOCUMENT,
        doc.id,
        at=ctx.now,
        personal=_personal(doc),
    )


@router.put("/{doc_id}/content")
async def put_content(
    doc_id: uuid.UUID, body: ContentBody, ctx: Editor, db: DbSession
) -> ContentSavedOut:
    doc = await _load_for_edit(db, ctx, doc_id)
    saved = await service.save_content(
        db,
        doc,
        content=service.normalize_content(body.content),
        user_id=ctx.user.id,
        note=body.note,
    )
    if saved.created:
        audit.record(
            db,
            ctx.user,
            AuditAction.DOCUMENT_CONTENT_UPDATED,
            AuditTarget.DOCUMENT,
            doc.id,
            {"version": saved.version.number},
            at=ctx.now,
            personal=_personal(doc),
        )
    await db.commit()
    return ContentSavedOut(
        created=saved.created,
        version_number=saved.version.number,
        document=await document_out(db, ctx, doc.id),
    )


@router.post("/{doc_id}/versions/{number}/restore")
async def restore_version(
    doc_id: uuid.UUID,
    number: Annotated[int, Path(ge=1, le=2_147_483_647)],
    ctx: Editor,
    db: DbSession,
) -> ContentSavedOut:
    """Save the content of an earlier version as a new one, by the rules of a content
    save. 409 ``already_current`` when the document reads like that already."""
    doc = await _load_for_edit(db, ctx, doc_id)
    versions = {
        v.number: v
        for v in (
            await db.execute(
                select(DocumentVersion).where(
                    DocumentVersion.document_id == doc.id,
                    or_(
                        DocumentVersion.number.in_((1, number)),
                        DocumentVersion.id == doc.current_version_id,
                    ),
                )
            )
        ).scalars()
    }
    wanted = versions.get(number)
    if wanted is None:
        raise api_error(status.HTTP_404_NOT_FOUND, "version_not_found", "Version not found")
    current = next((v for v in versions.values() if v.id == doc.current_version_id), None)
    if current is not None and current.content_hash == wanted.content_hash:
        raise api_error(
            status.HTTP_409_CONFLICT,
            "already_current",
            "The document already has the content of this version",
        )
    saved = await service.save_content(
        db, doc, content=wanted.content, user_id=ctx.user.id, ocr=wanted.ocr
    )
    if doc.kind == DocumentKind.IMPORTED.value:
        # Version 1 is the text as extracted from the file: back to it, nothing is edited.
        doc.text_modified = versions[1].content_hash != wanted.content_hash
    audit.record(
        db,
        ctx.user,
        AuditAction.DOCUMENT_VERSION_RESTORED,
        AuditTarget.DOCUMENT,
        doc.id,
        {"from": wanted.number, "to": saved.version.number},
        at=ctx.now,
        personal=_personal(doc),
    )
    await db.commit()
    return ContentSavedOut(
        created=True,
        version_number=saved.version.number,
        document=await document_out(db, ctx, doc.id),
    )


@router.post("/{doc_id}/reviewed")
async def mark_reviewed(
    doc_id: uuid.UUID, ctx: Editor, db: DbSession, body: ReviewedBody | None = None
) -> DocumentOut:
    """The document was checked and is still right: metadata only, no version, no index."""
    doc = await _load_for_edit(db, ctx, doc_id)
    if body is not None and "review_by" in body.model_fields_set:
        next_date = body.review_by
    else:
        collection = await service.get_collection(db, doc.collection_id)
        next_date = review.next_date(collection.review_interval_days, ctx.now.date())
    before, doc.review_by = doc.review_by, next_date
    doc.last_reviewed_at = ctx.now
    doc.last_reviewed_by = ctx.user.id
    audit.record(
        db,
        ctx.user,
        AuditAction.DOCUMENT_REVIEWED,
        AuditTarget.DOCUMENT,
        doc.id,
        {
            "before": None if before is None else before.isoformat(),
            "after": None if next_date is None else next_date.isoformat(),
        },
        at=ctx.now,
        personal=_personal(doc),
    )
    await db.commit()
    return await document_out(db, ctx, doc.id)


@router.post("/{doc_id}/reindex", status_code=status.HTTP_202_ACCEPTED)
async def reindex_document(doc_id: uuid.UUID, ctx: Editor, db: DbSession) -> DocumentOut:
    doc = await _load_for_edit(db, ctx, doc_id)
    service.request_reindex(doc)
    audit.record(
        db,
        ctx.user,
        AuditAction.DOCUMENT_REINDEX_REQUESTED,
        AuditTarget.DOCUMENT,
        doc.id,
        at=ctx.now,
        personal=_personal(doc),
    )
    await db.commit()
    return await document_out(db, ctx, doc.id)


@router.get(
    "/{doc_id}/original",
    response_class=FileResponse,
    responses={
        200: {
            "content": {
                "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}
            },
            "description": "The file as it was imported",
        }
    },
)
async def download_original(doc_id: uuid.UUID, ctx: Reader, db: DbSession) -> FileResponse:
    doc = await _load(db, ctx, doc_id, trash=True)
    if doc.original_path is None or doc.original_mime is None:
        raise api_error(status.HTTP_404_NOT_FOUND, "no_original", "The document has no original")
    path = storage.resolve(doc.original_path)
    if path is None or not path.is_file():
        raise api_error(
            status.HTTP_404_NOT_FOUND, "original_missing", "The original file is not available"
        )
    return FileResponse(
        path,
        media_type=doc.original_mime,
        filename=_filename(doc.title, doc.original_mime),
        content_disposition_type="attachment",
        headers={"X-Content-Type-Options": "nosniff"},
    )


# --- versions ------------------------------------------------------------------------


def _version_out(v: DocumentVersion, size: int) -> VersionOut:
    return VersionOut(
        id=v.id,
        number=v.number,
        content_hash=v.content_hash,
        size=size,
        created_by=v.created_by,
        created_at=v.created_at,
        note=v.note,
    )


@router.get("/{doc_id}/versions")
async def list_versions(
    doc_id: uuid.UUID, ctx: Reader, db: DbSession, page: Pagination
) -> Page[VersionOut]:
    doc = await _load(db, ctx, doc_id, trash=True)
    total = (
        await db.execute(
            select(func.count())
            .select_from(DocumentVersion)
            .where(DocumentVersion.document_id == doc.id)
        )
    ).scalar_one()
    rows = (
        await db.execute(
            select(DocumentVersion, func.length(DocumentVersion.content))
            .where(DocumentVersion.document_id == doc.id)
            .order_by(DocumentVersion.number.desc())
            .limit(page.limit)
            .offset(page.offset)
        )
    ).all()
    return Page(
        items=[_version_out(v, size) for v, size in rows],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


@router.get("/{doc_id}/versions/{number}")
async def get_version(doc_id: uuid.UUID, number: int, ctx: Reader, db: DbSession) -> VersionDetail:
    doc = await _load(db, ctx, doc_id, trash=True)
    version = (
        await db.execute(
            select(DocumentVersion).where(
                DocumentVersion.document_id == doc.id, DocumentVersion.number == number
            )
        )
    ).scalar_one_or_none()
    if version is None:
        raise api_error(status.HTTP_404_NOT_FOUND, "version_not_found", "Version not found")
    return VersionDetail(
        **_version_out(version, len(version.content)).model_dump(), content=version.content
    )
