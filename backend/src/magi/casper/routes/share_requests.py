"""Share requests: asked by the author of a personal document, decided by someone else who
holds ``documents.review`` (rules in ``magi.casper.share_requests``).

The queue tells a reviewer who asks, when and with which note; the title and the rest of
the document only come with the request itself, where reading is audited.
"""

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, StringConstraints, field_validator
from sqlalchemy import Select, and_, any_, case, func, literal, select
from sqlalchemy.orm import aliased

from magi.casper import audit, instance_settings, live, notify, permissions, share_requests
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.deps import AuthContext, DbSession, api_error, hold_account, require, require_any
from magi.casper.models import Role, User
from magi.casper.routes.common import Pagination
from magi.casper.routes.documents import (
    ProviderReach,
    _include_shared,
    _load,
    _no_nul,
    attach_reach,
)
from magi.casper.schemas import Page, StrictModel
from magi.melchior import access
from magi.melchior.models import (
    Collection,
    Document,
    DocumentComment,
    DocumentVersion,
    DocumentVisibility,
    ShareRequest,
    ShareRequestStatus,
)
from magi.orchestrator import store

router = APIRouter(tags=["share requests"])

Requester = Annotated[AuthContext, Depends(require(permissions.DOCUMENTS_SHARE_OWN))]
Reviewer = Annotated[AuthContext, Depends(require(permissions.DOCUMENTS_REVIEW))]
Either = Annotated[
    AuthContext,
    Depends(require_any(permissions.DOCUMENTS_SHARE_OWN, permissions.DOCUMENTS_REVIEW)),
]
# Who may still take a request back, even after losing the permission to share.
Author = Annotated[
    AuthContext,
    Depends(require_any(permissions.DOCUMENTS_SHARE_OWN, permissions.DOCUMENTS_WRITE_OWN)),
]

StatusName = Literal["pending", "approved", "rejected", "withdrawn"]
RequestNote = Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class ShareRequestCreate(StrictModel):
    note: RequestNote = ""

    _note = field_validator("note")(_no_nul)


class ApproveBody(StrictModel):
    note: RequestNote = ""

    _note = field_validator("note")(_no_nul)


class RejectBody(StrictModel):
    note: Reason

    _note = field_validator("note")(_no_nul)


class ShareRequestOut(BaseModel):
    id: uuid.UUID
    status: StatusName
    version_number: int
    # Pending, but the document has a newer version: it cannot be approved any more.
    version_changed: bool
    # Pending, but the document is not described as it was submitted: same consequence.
    metadata_changed: bool
    requested_by: uuid.UUID
    requested_by_name: str
    requested_by_deleted: bool
    # The caller asked for it.
    own: bool
    # The caller may approve or reject it now.
    can_decide: bool
    note: str
    created_at: datetime
    decided_by_name: str | None
    decided_by_deleted: bool
    decided_at: datetime | None
    decision_note: str
    # Null unless the caller may read the document itself, apart from the request.
    document_id: uuid.UUID | None
    document_title: str | None


class SharedDocumentOut(BaseModel):
    """What was submitted: the requested version, and the metadata of that moment."""

    id: uuid.UUID
    title: str
    kind: str
    doc_type: str
    tags: list[str]
    tlp: str
    collection_id: uuid.UUID
    collection_name: str
    allowed_providers: list[str] | None
    providers: list[ProviderReach]
    text_source: str
    content: str


class ShareRequestDetail(ShareRequestOut):
    document: SharedDocumentOut
    # What else readers get with an approval: the text is not what was extracted from the
    # file, the original file, the versions before this one, the comments not private.
    text_modified: bool
    has_original: bool
    earlier_versions: int
    comments_becoming_visible: int


def _not_found() -> Exception:
    return api_error(
        status.HTTP_404_NOT_FOUND, "share_request_not_found", "Share request not found"
    )


def _conflict(code: str, message: str) -> Exception:
    return api_error(status.HTTP_409_CONFLICT, code, message)


def _open_to(ctx: AuthContext) -> Any:
    return access.share_request_open_to(ctx.user.id, review=share_requests.reviewing(ctx))


def _select(ctx: AuthContext) -> Select[*tuple[Any, ...]]:
    decider = aliased(User)
    readable = access.visible_to(ctx.user.id, include_shared=_include_shared(ctx))
    return (
        select(
            ShareRequest,
            User.display_name.label("requester_name"),
            User.deleted_at.is_not(None).label("requester_deleted"),
            decider.display_name.label("decider_name"),
            decider.deleted_at.is_not(None).label("decider_deleted"),
            case((readable, Document.id)).label("document_id"),
            case((readable, Document.title)).label("document_title"),
            DocumentVersion.number.label("current"),
            share_requests.metadata_changed().label("metadata_changed"),
        )
        .join(Document, Document.id == ShareRequest.document_id)
        .join(Collection, Collection.id == Document.collection_id)
        .join(User, User.id == ShareRequest.requested_by)
        .outerjoin(decider, decider.id == ShareRequest.decided_by)
        .outerjoin(DocumentVersion, DocumentVersion.id == Document.current_version_id)
        .where(_open_to(ctx))
    )


def _out(row: Any, ctx: AuthContext) -> ShareRequestOut:
    request: ShareRequest = row[0]
    waiting = request.status == ShareRequestStatus.PENDING.value
    own = request.requested_by == ctx.user.id
    return ShareRequestOut(
        id=request.id,
        status=request.status,  # type: ignore[arg-type]
        version_number=request.version_number,
        version_changed=waiting and row.current != request.version_number,
        metadata_changed=waiting and row.metadata_changed,
        requested_by=request.requested_by,
        requested_by_name=row.requester_name,
        requested_by_deleted=row.requester_deleted,
        own=own,
        can_decide=waiting and not own and ctx.has(permissions.DOCUMENTS_REVIEW),
        note=request.note,
        created_at=request.created_at,
        decided_by_name=row.decider_name,
        decided_by_deleted=bool(row.decider_deleted),
        decided_at=request.decided_at,
        decision_note=request.decision_note,
        document_id=row.document_id,
        document_title=row.document_title,
    )


async def _serialize(
    db: DbSession, ctx: AuthContext, request: ShareRequest, doc: Document
) -> ShareRequestOut:
    """The outcome of a decision, for who took it: the request may be closed to them now."""
    people = await store.people_of(db, [request.requested_by, request.decided_by])
    requester = people[request.requested_by]
    decider = people.get(request.decided_by)
    own = request.requested_by == ctx.user.id
    readable = own or (doc.visibility == DocumentVisibility.SHARED.value and _include_shared(ctx))
    return ShareRequestOut(
        id=request.id,
        status=request.status,  # type: ignore[arg-type]
        version_number=request.version_number,
        version_changed=False,
        metadata_changed=False,
        requested_by=request.requested_by,
        requested_by_name=requester.display_name,
        requested_by_deleted=requester.deleted,
        own=own,
        can_decide=False,
        note=request.note,
        created_at=request.created_at,
        decided_by_name=None if decider is None else decider.display_name,
        decided_by_deleted=decider is not None and decider.deleted,
        decided_at=request.decided_at,
        decision_note=request.decision_note,
        document_id=doc.id if readable else None,
        document_title=doc.title if readable else None,
    )


@router.post("/documents/{doc_id}/share-requests", status_code=status.HTTP_201_CREATED)
async def create_share_request(
    doc_id: uuid.UUID, body: ShareRequestCreate, ctx: Requester, db: DbSession
) -> ShareRequestOut:
    doc = await _load(db, ctx, doc_id, lock=True)
    if doc.author_id != ctx.user.id:
        raise api_error(
            status.HTTP_403_FORBIDDEN,
            "permission_denied",
            "Only the author can ask to share a document",
        )
    if doc.visibility != DocumentVisibility.PERSONAL.value:
        raise _conflict("already_shared", "The document is already shared")
    if not instance_settings.effective().sharing_review_required:
        raise _conflict("sharing_review_not_required", "The document can be shared directly")
    if await share_requests.pending(db, doc.id) is not None:
        raise _conflict("share_request_pending", "A request for this document is waiting already")
    # access: authorized — the caller's own document, loaded and locked above
    version = (
        await db.execute(
            select(DocumentVersion.number).where(DocumentVersion.id == doc.current_version_id)
        )
    ).scalar_one()
    collection = await db.get_one(Collection, doc.collection_id)
    request = ShareRequest(
        document_id=doc.id,
        version_number=version,
        title=doc.title,
        doc_type=doc.doc_type,
        tags=list(doc.tags),
        tlp=doc.tlp,
        collection_id=collection.id,
        collection_name=collection.name,
        allowed_providers=doc.allowed_providers,
        requested_by=ctx.user.id,
        note=body.note,
        created_at=ctx.now,
    )
    db.add(request)
    await db.flush()
    share_requests.record(db, ctx, AuditAction.SHARE_REQUEST_CREATED, request)
    await notify.share_request_created(
        db, request_id=request.id, document_id=doc.id, actor_id=ctx.user.id
    )
    await db.commit()
    row = (await db.execute(_select(ctx).where(ShareRequest.id == request.id))).one()
    return _out(row, ctx)


@router.get("/share-requests")
async def list_share_requests(
    ctx: Either,
    db: DbSession,
    page: Pagination,
    status: StatusName | None = None,
    scope: Literal["all", "mine", "to_review"] = "all",
) -> Page[ShareRequestOut]:
    """The caller's own requests, and for a reviewer those of others still pending."""
    conditions = [_open_to(ctx)]
    if status is not None:
        conditions.append(ShareRequest.status == status)
    if scope == "mine":
        conditions.append(ShareRequest.requested_by == ctx.user.id)
    elif scope == "to_review":
        conditions.append(ShareRequest.requested_by != ctx.user.id)
    total = (
        await db.execute(
            select(func.count())
            .select_from(ShareRequest)
            .join(Document, Document.id == ShareRequest.document_id)
            .where(*conditions)
        )
    ).scalar_one()
    rows = (
        await db.execute(
            _select(ctx)
            .where(*conditions)
            .order_by(ShareRequest.created_at.desc(), ShareRequest.id)
            .limit(page.limit)
            .offset(page.offset)
        )
    ).all()
    return Page(
        items=[_out(r, ctx) for r in rows], total=total, limit=page.limit, offset=page.offset
    )


@router.get("/share-requests/{request_id}")
async def get_share_request(
    request_id: uuid.UUID, ctx: Either, db: DbSession
) -> ShareRequestDetail:
    """The request with the submitted version. A reviewer's reading is recorded before
    anything is sent."""
    row = (await db.execute(_select(ctx).where(ShareRequest.id == request_id))).one_or_none()
    if row is None:
        raise _not_found()
    request: ShareRequest = row[0]
    found = (
        await db.execute(
            select(Document, DocumentVersion.content)
            .join(ShareRequest, ShareRequest.document_id == Document.id)
            .join(
                DocumentVersion,
                and_(
                    DocumentVersion.document_id == Document.id,
                    DocumentVersion.number == ShareRequest.version_number,
                ),
            )
            .where(ShareRequest.id == request_id, _open_to(ctx))
        )
    ).one_or_none()
    if found is None:
        raise _not_found()
    doc, content = found
    out = _out(row, ctx)
    # access: authorized — of the document of a request open to the caller, read above
    earlier = (
        await db.execute(
            select(func.count()).where(
                DocumentVersion.document_id == doc.id,
                DocumentVersion.number < request.version_number,
            )
        )
    ).scalar_one()
    # access: authorized — a number, of the document of a request open to the caller
    opening = (
        await db.execute(
            select(func.count()).where(
                DocumentComment.document_id == doc.id,
                DocumentComment.deleted_at.is_(None),
                DocumentComment.written_while_personal.is_(False),
            )
        )
    ).scalar_one()
    # The metadata comes from the request: what the document became later is not shown.
    submitted = SharedDocumentOut(
        id=doc.id,
        title=request.title,
        kind=doc.kind,
        doc_type=request.doc_type,
        tags=list(request.tags),
        tlp=request.tlp,
        collection_id=request.collection_id,
        collection_name=request.collection_name,
        allowed_providers=request.allowed_providers,
        providers=[],
        text_source=doc.text_source,
        content=content,
    )
    await attach_reach(db, [submitted])
    detail = ShareRequestDetail(
        **out.model_dump(),
        document=submitted,
        text_modified=doc.text_modified,
        has_original=doc.original_path is not None,
        earlier_versions=earlier,
        comments_becoming_visible=opening,
    )
    if not out.own:
        share_requests.record(db, ctx, AuditAction.SHARE_REQUEST_VIEWED, request)
        await db.commit()
    return detail


async def _lock_for_decision(
    db: DbSession, ctx: AuthContext, request_id: uuid.UUID
) -> tuple[ShareRequest, Document]:
    """The pending request and its document, both locked (the document first, as every
    change of a document does), for someone who may decide it."""
    await hold_account(db, ctx)
    doc = (
        await db.execute(
            select(Document)
            .join(ShareRequest, ShareRequest.document_id == Document.id)
            .where(ShareRequest.id == request_id, _open_to(ctx))
            .with_for_update(of=Document)
        )
    ).scalar_one_or_none()
    # Read again now that the document cannot change.
    request = (
        await db.execute(
            select(ShareRequest)
            .join(Document, Document.id == ShareRequest.document_id)
            .where(ShareRequest.id == request_id, _open_to(ctx))
            .with_for_update(of=ShareRequest)
        )
    ).scalar_one_or_none()
    if doc is None or request is None:
        raise _not_found()
    if request.requested_by == ctx.user.id:
        raise api_error(
            status.HTTP_403_FORBIDDEN,
            "own_share_request",
            "Someone else has to decide your own request",
        )
    return request, doc


@router.post("/share-requests/{request_id}/approve")
async def approve_share_request(
    request_id: uuid.UUID, ctx: Reviewer, db: DbSession, body: ApproveBody | None = None
) -> ShareRequestOut:
    """Make the document shared, if it still is what was submitted and its author could
    still ask. Its collection, TLP and allowed providers stay as they are."""
    request, doc = await _lock_for_decision(db, ctx, request_id)
    may_share = (
        await db.execute(
            select(User.id)
            .join(Role, Role.id == User.role_id)
            .where(
                User.id == request.requested_by,
                User.is_active.is_(True),
                literal(permissions.DOCUMENTS_SHARE_OWN) == any_(Role.permissions),
            )
        )
    ).scalar_one_or_none()
    if may_share is None:
        raise _conflict("requester_cannot_share", "Who asked can no longer share documents")
    # access: authorized — the document of a request open to the caller, locked above
    current = (
        await db.execute(
            select(DocumentVersion.number).where(DocumentVersion.id == doc.current_version_id)
        )
    ).scalar_one()
    if current != request.version_number:
        raise _conflict(
            "version_changed", "The document changed after the request; a new one is needed"
        )
    # access: authorized — the same document, compared with the request
    changed = (
        await db.execute(
            select(share_requests.metadata_changed())
            .select_from(ShareRequest)
            .join(Document, Document.id == ShareRequest.document_id)
            .join(Collection, Collection.id == Document.collection_id)
            .where(ShareRequest.id == request.id)
        )
    ).scalar_one()
    if changed:
        raise _conflict(
            "metadata_changed",
            "The details of the document changed after the request; a new one is needed",
        )
    before, doc.visibility = doc.visibility, DocumentVisibility.SHARED.value
    share_requests.close(
        ctx, request, ShareRequestStatus.APPROVED, body.note if body is not None else ""
    )
    share_requests.record(db, ctx, AuditAction.SHARE_REQUEST_APPROVED, request)
    audit.record(
        db,
        ctx.user,
        AuditAction.DOCUMENT_VISIBILITY_CHANGED,
        AuditTarget.DOCUMENT,
        doc.id,
        {"from": before, "to": doc.visibility, "share_request_id": str(request.id)},
        at=ctx.now,
        personal=False,
    )
    await share_requests.notify_decision(db, ctx, request)
    await db.commit()
    live.hub.recheck_answers()
    return await _serialize(db, ctx, request, doc)


@router.post("/share-requests/{request_id}/reject")
async def reject_share_request(
    request_id: uuid.UUID, body: RejectBody, ctx: Reviewer, db: DbSession
) -> ShareRequestOut:
    request, doc = await _lock_for_decision(db, ctx, request_id)
    share_requests.close(ctx, request, ShareRequestStatus.REJECTED, body.note)
    share_requests.record(db, ctx, AuditAction.SHARE_REQUEST_REJECTED, request)
    await share_requests.notify_decision(db, ctx, request)
    await db.commit()
    return await _serialize(db, ctx, request, doc)


@router.post("/share-requests/{request_id}/withdraw")
async def withdraw_share_request(
    request_id: uuid.UUID, ctx: Author, db: DbSession
) -> ShareRequestOut:
    await hold_account(db, ctx)
    mine = access.share_request_open_to(ctx.user.id, review=False)
    doc = (
        await db.execute(
            select(Document)
            .join(ShareRequest, ShareRequest.document_id == Document.id)
            .where(ShareRequest.id == request_id, mine)
            .with_for_update(of=Document)
        )
    ).scalar_one_or_none()
    request = (
        await db.execute(
            select(ShareRequest)
            .join(Document, Document.id == ShareRequest.document_id)
            .where(ShareRequest.id == request_id, mine)
            .with_for_update(of=ShareRequest)
        )
    ).scalar_one_or_none()
    if doc is None or request is None:
        raise _not_found()
    if request.status != ShareRequestStatus.PENDING.value:
        raise _conflict("share_request_closed", "The request was already decided or withdrawn")
    share_requests.close(ctx, request, ShareRequestStatus.WITHDRAWN)
    share_requests.record(db, ctx, AuditAction.SHARE_REQUEST_WITHDRAWN, request)
    await db.commit()
    return await _serialize(db, ctx, request, doc)
