"""Requests to share a personal document, decided by a holder of ``documents.review``.

The author asks at one version, with the metadata the document has then. While the request
is pending, a reviewer reads that version through the request and nowhere else
(``access.share_request_open_to``), and every such reading is audited. The request ends when
it is decided or withdrawn, when the author shares the document directly, when the document
is deleted, or when sharing stops needing a review: it is closed, not only hidden, so
nothing that happens to the document later opens it again. While no review is needed nobody
reviews (``reviewing``), also where the setting changed with a restart and nothing was
closed.

Audit events are about the request and never name the document: an auditor who may not
read it learns who asked and who read, nothing else.
"""

import uuid

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from magi.casper import audit, instance_settings, notify, permissions
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.deps import AuthContext
from magi.melchior.models import Collection, Document, ShareRequest, ShareRequestStatus

SWITCHED_OFF_NOTE = "Closed by the system: sharing a document no longer needs a review."


def reviewing(ctx: AuthContext) -> bool:
    """The caller reviews the requests of others now."""
    return (
        ctx.has(permissions.DOCUMENTS_REVIEW)
        and instance_settings.effective().sharing_review_required
    )


def metadata_changed() -> ColumnElement[bool]:
    """The document is not described any more as the request says. Requires ``Document`` and
    its ``Collection`` joined to ``ShareRequest``."""
    return or_(
        Document.title != ShareRequest.title,
        Document.doc_type != ShareRequest.doc_type,
        Document.tags != ShareRequest.tags,
        Document.tlp != ShareRequest.tlp,
        Document.collection_id != ShareRequest.collection_id,
        Collection.name != ShareRequest.collection_name,
        Document.allowed_providers.is_distinct_from(ShareRequest.allowed_providers),
    )


def record(db: AsyncSession, ctx: AuthContext, action: AuditAction, request: ShareRequest) -> None:
    audit.record(
        db,
        ctx.user,
        action,
        AuditTarget.SHARE_REQUEST,
        request.id,
        {"version": request.version_number},
        at=ctx.now,
        personal=False,
    )


def close(
    ctx: AuthContext, request: ShareRequest, status: ShareRequestStatus, note: str = ""
) -> None:
    request.status = status.value
    request.decided_by = ctx.user.id
    request.decided_at = ctx.now
    request.decision_note = note


async def pending(db: AsyncSession, document_id: uuid.UUID) -> ShareRequest | None:
    # access: authorized — callers loaded and locked the document through a predicate
    found = await db.execute(
        select(ShareRequest)
        .where(
            ShareRequest.document_id == document_id,
            ShareRequest.status == ShareRequestStatus.PENDING.value,
        )
        .with_for_update()
    )
    return found.scalar_one_or_none()


async def close_pending(db: AsyncSession, ctx: AuthContext, doc: Document) -> None:
    """Withdraw the pending request of a document its author shares or deletes. The caller
    holds the document's row lock and commits."""
    request = await pending(db, doc.id)
    if request is None:
        return
    close(ctx, request, ShareRequestStatus.WITHDRAWN)
    record(db, ctx, AuditAction.SHARE_REQUEST_WITHDRAWN, request)


async def notify_decision(db: AsyncSession, ctx: AuthContext, request: ShareRequest) -> None:
    await notify.share_request_decided(
        db,
        request_id=request.id,
        document_id=request.document_id,
        requester_id=request.requested_by,
        actor_id=ctx.user.id,
        status=request.status,
    )


async def close_all_pending(db: AsyncSession, ctx: AuthContext) -> None:
    """Sharing stops needing a review: withdraw every pending request and tell who asked.
    The caller commits."""
    waiting = ShareRequest.status == ShareRequestStatus.PENDING.value
    # The documents first, as everywhere, so that no decision is under way.
    # access: internal — only locks; nothing read here is returned
    await db.execute(
        select(Document.id)
        .join(ShareRequest, ShareRequest.document_id == Document.id)
        .where(waiting)
        .order_by(Document.id)
        .with_for_update(of=Document)
    )
    # access: internal — every pending request is closed; none is returned
    requests = await db.execute(
        select(ShareRequest).where(waiting).order_by(ShareRequest.id).with_for_update()
    )
    for request in requests.scalars().all():
        close(ctx, request, ShareRequestStatus.WITHDRAWN, SWITCHED_OFF_NOTE)
        record(db, ctx, AuditAction.SHARE_REQUEST_WITHDRAWN, request)
        await notify_decision(db, ctx, request)
