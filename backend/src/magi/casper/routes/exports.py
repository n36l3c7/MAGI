"""Markdown export of a session and of a document.

Both exports show the reader's view and nothing more: a session through the
withholding and source filters of the message list, a document under the same
visibility rule and 404 as reading it. Every export is audited (format and options,
never content); the event of a private session or a personal document is marked
personal like the other events about it.
"""

import re
import unicodedata
import uuid
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Response, status
from pydantic import BaseModel
from sqlalchemy import select

from magi.casper import audit, permissions, session_access
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.deps import AuthContext, DbSession, api_error, require
from magi.casper.routes import documents
from magi.casper.routes.chat_sessions import private
from magi.melchior import service
from magi.melchior.export import DocumentExport, render_document
from magi.melchior.models import Collection, DocumentVersion
from magi.orchestrator import export as session_export
from magi.orchestrator.queries import Viewer

router = APIRouter(tags=["export"])

Member = Annotated[AuthContext, Depends(require(permissions.SESSIONS_USE))]

MEDIA_TYPE = "text/markdown; charset=utf-8"
CODE_UNSUPPORTED_FORMAT = "unsupported_format"
Format = Annotated[str, Query(description="Only `markdown` is supported")]


def _check_format(value: str) -> None:
    if value != "markdown":
        raise api_error(
            422,
            CODE_UNSUPPORTED_FORMAT,
            "Only the markdown format is supported",
        )


def attachment(title: str, fallback: str) -> dict[str, str]:
    """Headers of a Markdown attachment named after ``title``: an ASCII ``filename`` and
    the full name as RFC 5987 ``filename*``."""
    clean = re.sub(r"[\x00-\x1f\x7f-\x9f\u2028\u2029/\\:*?\"<>|]+", " ", title).strip(" .")
    stem = clean[:100].strip(" .") or fallback
    ascii_stem = unicodedata.normalize("NFKD", stem).encode("ascii", "ignore").decode("ascii")
    ascii_stem = re.sub(r"[^A-Za-z0-9._-]+", "_", ascii_stem).strip("._") or fallback
    return {
        "Content-Disposition": (
            f"attachment; filename=\"{ascii_stem}.md\"; filename*=UTF-8''{quote(stem + '.md')}"
        ),
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store",
    }


@router.get(
    "/sessions/{session_id}/export",
    response_class=Response,
    responses={200: {"content": {"text/markdown": {}}, "description": "Markdown file"}},
)
async def export_session(
    session_id: uuid.UUID,
    ctx: Member,
    db: DbSession,
    format: Format = "markdown",  # noqa: A002 - the query parameter is named `format`
    sources: bool = True,
) -> Response:
    _check_format(format)
    found = await session_access.load(db, ctx, session_id)
    chat = found.chat
    viewer = Viewer(ctx.user.id, ctx.has(permissions.DOCUMENTS_READ_SHARED), ctx.narrowed)
    try:
        collected = await session_export.collect(
            db,
            chat,
            found.owner_name,
            viewer,
            exported_by=ctx.user.display_name,
            exported_at=ctx.now,
            with_sources=sources,
        )
    except session_export.TooLarge:
        raise api_error(
            status.HTTP_413_CONTENT_TOO_LARGE,
            "export_too_large",
            "The session is too long to export",
        ) from None
    body = session_export.render(collected, with_sources=sources)
    audit.record(
        db,
        ctx.user,
        AuditAction.SESSION_EXPORTED,
        AuditTarget.SESSION,
        chat.id,
        {"format": format, "sources": sources},
        at=ctx.now,
        personal=private(chat),
    )
    await db.commit()
    return Response(
        body.encode("utf-8"),
        media_type=MEDIA_TYPE,
        headers=attachment(chat.title, "session"),
    )


class ExportMetaOut(BaseModel):
    # The TLP of the Markdown header ("amber", "amber_strict", ...), null without sources.
    tlp: str | None


@router.get("/sessions/{session_id}/export/meta")
async def export_session_meta(session_id: uuid.UUID, ctx: Member, db: DbSession) -> ExportMetaOut:
    """What the print page needs to show the export's banner: the same TLP, computed by
    the same function and for the same reader as the Markdown file."""
    found = await session_access.load(db, ctx, session_id)
    viewer = Viewer(ctx.user.id, ctx.has(permissions.DOCUMENTS_READ_SHARED), ctx.narrowed)
    try:
        tlp = await session_export.header_tlp(db, found.chat, viewer)
    except session_export.TooLarge:
        raise api_error(
            status.HTTP_413_CONTENT_TOO_LARGE, "export_too_large", "The session is too long"
        ) from None
    return ExportMetaOut(tlp=tlp)


@router.get(
    "/documents/{doc_id}/export",
    response_class=Response,
    responses={200: {"content": {"text/markdown": {}}, "description": "Markdown file"}},
)
async def export_document(
    doc_id: uuid.UUID,
    ctx: documents.Reader,
    db: DbSession,
    format: Format = "markdown",  # noqa: A002 - the query parameter is named `format`
    version: Annotated[int | None, Query(ge=1)] = None,
) -> Response:
    _check_format(format)
    doc = await documents._load(db, ctx, doc_id, trash=True)  # noqa: SLF001
    current = await service.current_version(db, doc)
    chosen: DocumentVersion | None = current
    if version is not None and (current is None or version != current.number):
        chosen = (
            await db.execute(
                select(DocumentVersion).where(
                    DocumentVersion.document_id == doc.id, DocumentVersion.number == version
                )
            )
        ).scalar_one_or_none()
        if chosen is None:
            raise api_error(status.HTTP_404_NOT_FOUND, "version_not_found", "Version not found")
    elif version is not None and current is None:  # pragma: no cover - handled above
        raise api_error(status.HTTP_404_NOT_FOUND, "version_not_found", "Version not found")
    collection = (
        await db.execute(select(Collection.name).where(Collection.id == doc.collection_id))
    ).scalar_one()
    number = chosen.number if chosen is not None else 0
    body = render_document(
        DocumentExport(
            title=doc.title,
            collection=collection,
            kind=doc.kind,
            doc_type=doc.doc_type,
            tags=list(doc.tags),
            tlp=doc.tlp,
            visibility=doc.visibility,
            version=number,
            updated_at=(
                chosen.created_at
                if chosen is not None and chosen is not current
                else doc.updated_at
            ),
            text_source=doc.text_source,
            content=chosen.content if chosen is not None else "",
        )
    )
    audit.record(
        db,
        ctx.user,
        AuditAction.DOCUMENT_EXPORTED,
        AuditTarget.DOCUMENT,
        doc.id,
        {"format": format, "version": number},
        at=ctx.now,
        personal=documents._personal(doc),  # noqa: SLF001
    )
    await db.commit()
    return Response(
        body.encode("utf-8"), media_type=MEDIA_TYPE, headers=attachment(doc.title, "document")
    )
