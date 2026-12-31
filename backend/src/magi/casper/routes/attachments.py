"""Attachments of a session: upload, read, mark, remove, save as a document.

Uploading needs what asking needs: the ``write`` level, a session that is not archived, and
a floor nobody else holds (it is not taken: only the question does). An attachment that is
not the caller's to see answers 404, whether it exists or not.
"""

import re
import uuid
from datetime import timedelta
from typing import Annotated

import anyio
import anyio.to_thread
from fastapi import APIRouter, Depends, Request, Response, status
from fastapi.responses import FileResponse
from pydantic import Field, TypeAdapter, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import (
    attachments,
    audit,
    floor,
    instance_settings,
    live,
    permissions,
    session_access,
)
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.clock import Clock
from magi.casper.deps import (
    AuthContext,
    ClockDep,
    DbSession,
    api_error,
    hold_account,
    require,
)
from magi.casper.models import Attachment, AttachmentKind, ChatSession, Message
from magi.casper.routes import documents
from magi.casper.routes.chat_sessions import private
from magi.casper.routes.documents import DocTypeName, ImportOut, Title, TlpName, VisibilityName
from magi.casper.schemas import (
    AttachmentOut,
    Listing,
    StrictModel,
)
from magi.casper.upload_limit import MULTIPART_OVERHEAD
from magi.melchior import storage
from magi.melchior.extraction import FILE_EXTENSION_FOR_MIME, IMAGE_MIMES, MIME_PDF
from magi.melchior.formats import base as base_formats
from magi.melchior.models import Tlp
from magi.orchestrator import checkpoint, store

router = APIRouter(prefix="/sessions", tags=["attachments"])

Member = Annotated[AuthContext, Depends(require(permissions.SESSIONS_USE))]
Creator = Annotated[AuthContext, Depends(require(permissions.DOCUMENTS_WRITE_OWN))]

# The path of an upload (``magi.main`` limits the size of its body).
UPLOAD_PATH = re.compile(r"/api/v1/sessions/[^/]+/attachments/?")

_TLP: TypeAdapter[TlpName] = TypeAdapter(TlpName)
_TEXT_SUFFIXES = (".md", ".markdown", ".txt", ".text", ".json", ".csv")

_FORM = {
    "requestBody": {
        "required": True,
        "content": {
            "multipart/form-data": {
                "schema": {
                    "type": "object",
                    "required": ["file"],
                    "properties": {
                        "file": {"type": "string", "format": "binary"},
                        "tlp": {"type": "string", "enum": [t.value for t in Tlp]},
                    },
                }
            }
        },
    }
}


def _check_writable(found: session_access.SessionAccess) -> ChatSession:
    session_access.require_write(found)
    if found.chat.archived_at is not None:
        raise api_error(status.HTTP_409_CONFLICT, "session_archived", "The session is archived")
    return found.chat


def _details(attachment: Attachment) -> dict[str, object]:
    # Never the name: like a title, it may describe private work.
    return {
        "attachment_id": str(attachment.id),
        "kind": attachment.kind,
        "media_type": attachment.media_type,
        "size": attachment.size,
        "tlp": attachment.tlp,
    }


def _parse_tlp(value: str) -> TlpName:
    try:
        return _TLP.validate_python(value)
    except ValidationError:
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid_tlp", "Unknown TLP level"
        ) from None


def _declared_size(request: Request) -> int:
    """The least the file can be by what the request says; 0 when it says nothing."""
    declared = request.headers.get("content-length", "")
    return max(0, int(declared) - MULTIPART_OVERHEAD) if declared.isdecimal() else 0


@router.post("/{session_id}/attachments", status_code=status.HTTP_201_CREATED, openapi_extra=_FORM)
async def upload_attachment(
    session_id: uuid.UUID, request: Request, ctx: Member, db: DbSession, clock: ClockDep
) -> AttachmentOut:
    """A form with ``file`` and, optionally, ``tlp`` (amber by default); a stricter marking
    in the file raises it. Everything that can refuse the upload is checked before the body
    is read."""
    chat = _check_writable(await session_access.load(db, ctx, session_id))
    streaming = await store.has_streaming(db, chat.id)
    held = await floor.current(db, chat, clock.now(), streaming=streaming)
    if held.holder_id not in (None, ctx.user.id):
        raise floor.FloorTaken(held).http()
    # Receiving takes as long as the client does: no connection is held meanwhile.
    await db.commit()
    async with attachments.upload_slot(ctx.user.id):
        return await _receive_and_store(session_id, request, ctx, db, clock)


async def _receive_and_store(
    session_id: uuid.UUID, request: Request, ctx: AuthContext, db: AsyncSession, clock: Clock
) -> AttachmentOut:
    settings = instance_settings.effective()
    limit = settings.max_attachment_mb * 1024 * 1024
    room = await attachments.unsent_room(db, ctx.user.id)
    await db.commit()
    if room is not None and (room <= 0 or _declared_size(request) > room):
        raise attachments.quota_exceeded()
    incoming = await anyio.to_thread.run_sync(storage.Incoming)
    try:
        try:
            with anyio.fail_after(settings.attachment_upload_timeout_seconds):
                received = await attachments.receive(
                    request, incoming, limit if room is None else min(limit, room)
                )
        except TimeoutError:
            raise api_error(
                status.HTTP_408_REQUEST_TIMEOUT,
                attachments.CODE_TIMEOUT,
                "The file took too long to arrive",
            ) from None
        except attachments.TooLarge:
            if room is not None and room < limit:
                raise attachments.quota_exceeded() from None
            raise api_error(
                status.HTTP_413_CONTENT_TOO_LARGE,
                "file_too_large",
                f"The file exceeds the {settings.max_attachment_mb} MB limit",
            ) from None
        except attachments.Malformed:
            raise api_error(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "invalid_upload",
                "Send a multipart form with one file",
            ) from None
        chosen = _parse_tlp(received.fields.get("tlp") or Tlp.AMBER.value)
        if incoming.size == 0:
            raise api_error(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "empty_file", "The file is empty"
            )
        what = await attachments.inspect(incoming.path)
        read = await attachments.read_text(incoming.path, received.filename, what)
        # The marking of the file raises the level, and never lowers it.
        raised = read.marked is not None and base_formats.is_stricter(read.marked, chosen)

        # Access and room may have changed while the file arrived: checked again. The
        # account is held alone, so that two uploads do not share the same room.
        await hold_account(db, ctx, alone=True)
        room = await attachments.unsent_room(db, ctx.user.id)
        if room is not None and incoming.size > room:
            raise attachments.quota_exceeded()
        chat = _check_writable(await session_access.load(db, ctx, session_id, lock=True))
        path = storage.relative_path(incoming.digest)
        await storage.lock_path(db, path)
        try:
            await anyio.to_thread.run_sync(incoming.keep)
            attachment = Attachment(
                session_id=chat.id,
                author_id=ctx.user.id,
                filename=received.filename,
                media_type=what.media_type,
                kind=what.kind,
                size=incoming.size,
                sha256=incoming.digest,
                tlp=read.marked if raised else chosen,
                tlp_marked=read.marked,
                tlp_raised=raised,
                stored_path=path,
                text_status=read.status,
                extracted_text=read.text,
                width=what.width,
                height=what.height,
                created_at=clock.now(),
            )
            db.add(attachment)
            await db.flush()
            audit.record(
                db,
                ctx.user,
                AuditAction.ATTACHMENT_UPLOADED,
                AuditTarget.SESSION,
                chat.id,
                {**_details(attachment), **({"requested_tlp": chosen} if raised else {})},
                at=ctx.now,
                personal=private(chat),
            )
            await db.commit()
        except BaseException:
            # Also when the request is cancelled: the file must not stay without its row.
            with anyio.CancelScope(shield=True):
                await storage.abandon(db, path)
            raise
        return AttachmentOut.model_validate(attachment)
    finally:
        with anyio.CancelScope(shield=True):
            await anyio.to_thread.run_sync(incoming.discard)


@router.get("/{session_id}/attachments")
async def list_unsent(session_id: uuid.UUID, ctx: Member, db: DbSession) -> Listing[AttachmentOut]:
    """The caller's own attachments not sent yet, oldest first. Those sent are listed with
    their questions."""
    await session_access.load(db, ctx, session_id)
    rows = await db.execute(
        select(Attachment)
        .where(
            Attachment.session_id == session_id,
            Attachment.author_id == ctx.user.id,
            Attachment.message_id.is_(None),
        )
        .order_by(Attachment.created_at, Attachment.id)
    )
    return Listing.of([AttachmentOut.model_validate(a) for a in rows.scalars()])


class AttachmentPatch(StrictModel):
    tlp: Annotated[str, Field(max_length=16)]


@router.patch("/{session_id}/attachments/{attachment_id}")
async def change_attachment(
    session_id: uuid.UUID,
    attachment_id: uuid.UUID,
    body: AttachmentPatch,
    ctx: Member,
    db: DbSession,
) -> AttachmentOut:
    """Its author sets its TLP, before it is sent: not below a marking found in the file."""
    chat = (await session_access.load(db, ctx, session_id, lock=True)).chat
    attachment = await attachments.load(db, session_id, attachment_id, ctx.user.id)
    if attachment.message_id is not None:
        raise api_error(
            status.HTTP_409_CONFLICT, attachments.CODE_SENT, "The attachment was already sent"
        )
    tlp = _parse_tlp(body.tlp)
    marked = attachment.tlp_marked
    if marked is not None and base_formats.is_stricter(marked, tlp):
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "tlp_too_low",
            "The file is marked with a stricter TLP",
        )
    if tlp != attachment.tlp:
        before = attachment.tlp
        attachment.tlp, attachment.tlp_raised = tlp, False
        audit.record(
            db,
            ctx.user,
            AuditAction.ATTACHMENT_TLP_CHANGED,
            AuditTarget.SESSION,
            chat.id,
            {"attachment_id": str(attachment.id), "before": before, "after": tlp},
            at=ctx.now,
            personal=private(chat),
        )
    out = AttachmentOut.model_validate(attachment)
    await db.commit()
    return out


@router.delete("/{session_id}/attachments/{attachment_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_attachment(
    session_id: uuid.UUID, attachment_id: uuid.UUID, ctx: Member, db: DbSession, clock: ClockDep
) -> Response:
    """Before it is sent, its author deletes it. After, its author or the owner of the
    session removes it: its name stays with the question, its content does not. Also after
    they lost the right to ask here."""
    chat = (await session_access.load(db, ctx, session_id, lock=True)).chat
    attachment = await attachments.load(db, session_id, attachment_id, ctx.user.id)
    sent = attachment.message_id is not None
    if sent:
        if ctx.user.id not in (attachment.author_id, chat.owner_id):
            raise api_error(
                status.HTTP_403_FORBIDDEN,
                attachments.CODE_NOT_YOURS,
                "Only who uploaded it or the session owner can remove an attachment",
            )
        if attachment.removed:
            return Response(status_code=status.HTTP_204_NO_CONTENT)
        now = clock.now()
        stale = timedelta(seconds=instance_settings.effective().chat_stream_stale_seconds)
        await store.expire_stale(db, now=now, cutoff=now - stale, session_id=chat.id)
        if await store.has_streaming(db, chat.id):
            # It may be on its way to the model, and what is saved of it comes at the end.
            raise api_error(
                status.HTTP_409_CONFLICT,
                "stream_in_progress",
                "An answer is streaming in this session; remove the file once it is done",
            )
    audit.record(
        db,
        ctx.user,
        AuditAction.ATTACHMENT_REMOVED if sent else AuditAction.ATTACHMENT_DELETED,
        AuditTarget.SESSION,
        chat.id,
        _details(attachment),
        at=ctx.now,
        personal=private(chat),
    )
    if sent:
        await attachments.remove_sent(db, attachment, clock.now())
        # Interrupted answers cannot be resumed with what they were sent of it.
        await checkpoint.forget(db, Message.session_id == chat.id)
    else:
        if attachment.stored_path is not None:
            await storage.ask_removal(db, [attachment.stored_path])
        await db.delete(attachment)
    await db.commit()
    if sent:
        # Whoever is listening reads the messages again.
        live.hub.session_changed(chat.id, members=False)
    await storage.run_removals()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/{session_id}/attachments/{attachment_id}/content",
    response_class=FileResponse,
    responses={
        200: {
            "content": {
                "application/octet-stream": {"schema": {"type": "string", "format": "binary"}}
            },
            "description": "The file",
        }
    },
)
async def attachment_content(
    session_id: uuid.UUID, attachment_id: uuid.UUID, ctx: Member, db: DbSession
) -> FileResponse:
    """The file as it was uploaded. Untrusted: only an image, whose type was read from its
    content, is shown in place, and nothing in it may run."""
    await session_access.load(db, ctx, session_id)
    attachment = await attachments.load(db, session_id, attachment_id, ctx.user.id)
    if attachment.stored_path is None:
        raise attachments.removed()
    path = storage.resolve(attachment.stored_path)
    if path is None or not path.is_file():
        raise _missing()
    image = attachment.kind == AttachmentKind.IMAGE.value
    return FileResponse(
        path,
        media_type=attachment.media_type,
        filename=attachment.filename,
        content_disposition_type="inline" if image else "attachment",
        headers={
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; sandbox",
            "Cache-Control": "private, no-store",
        },
    )


def _missing() -> Exception:
    return api_error(
        status.HTTP_404_NOT_FOUND, "attachment_file_missing", "The file is not available"
    )


class SaveAttachmentBody(StrictModel):
    collection_id: uuid.UUID
    title: Title | None = None
    doc_type: DocTypeName = "other"
    # The attachment's own by default; never lower.
    tlp: TlpName | None = None
    visibility: VisibilityName = "personal"
    tags: list[str] = Field(default_factory=list, max_length=100)
    # A folder of that collection.
    folder_id: uuid.UUID | None = None


def _import_name(attachment: Attachment) -> str:
    """The importer goes by the extension; here the type is known from the content."""
    name = attachment.filename
    if attachment.media_type in IMAGE_MIMES:
        extension = FILE_EXTENSION_FOR_MIME[attachment.media_type]
        suffixes = (".jpg", ".jpeg") if extension == ".jpg" else (extension,)
        return name if name.lower().endswith(suffixes) else name[:250] + extension
    pdf = attachment.media_type == MIME_PDF
    if name.lower().endswith((".pdf",) if pdf else _TEXT_SUFFIXES):
        return name
    return name[:250] + (".pdf" if pdf else ".txt")


@router.post(
    "/{session_id}/attachments/{attachment_id}/save-as-document",
    status_code=status.HTTP_201_CREATED,
)
async def save_attachment(
    session_id: uuid.UUID,
    attachment_id: uuid.UUID,
    body: SaveAttachmentBody,
    ctx: Member,
    _creator: Creator,
    db: DbSession,
) -> ImportOut:
    """An explicit request, never automatic: the file becomes a document by the ordinary
    import, for whoever may see the attachment. The text of an image is what OCR reads."""
    chat = (await session_access.load(db, ctx, session_id)).chat
    attachment = await attachments.load(db, session_id, attachment_id, ctx.user.id)
    if attachment.stored_path is None:
        raise attachments.removed()
    if body.tlp is not None and base_formats.is_stricter(attachment.tlp, body.tlp):
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "tlp_too_low",
            "The TLP of the document cannot be lower than that of the attachment",
        )
    limit = instance_settings.effective().max_upload_mb
    if attachment.size > limit * 1024 * 1024:
        raise documents.too_large(limit)
    path = storage.resolve(attachment.stored_path)
    await db.commit()
    if path is None or not path.is_file():
        raise _missing()
    data = await anyio.to_thread.run_sync(path.read_bytes)

    def saved(document_id: uuid.UUID) -> None:
        audit.record(
            db,
            ctx.user,
            AuditAction.ATTACHMENT_SAVED_AS_DOCUMENT,
            AuditTarget.SESSION,
            session_id,
            {"attachment_id": str(attachment_id), "document_id": str(document_id)},
            at=ctx.now,
            personal=private(chat) or body.visibility == "personal",
        )

    return await documents.import_bytes(
        db,
        ctx,
        data,
        filename=_import_name(attachment),
        collection_id=body.collection_id,
        title=body.title,
        doc_type=body.doc_type,
        tlp=body.tlp or _TLP.validate_python(attachment.tlp),
        visibility=body.visibility,
        tags=body.tags,
        folder_id=body.folder_id,
        saved=saved,
    )
