"""Receiving a file for a question, and who may see it.

The body of the upload goes straight from the request to the disk: it is parsed, counted and
hashed a piece at a time, and never held in memory. What the file is comes from its content,
never from its name or from what the client says it is. Its text is read once, here, under
the importer's limits (``extraction.text_of_file``).

An attachment not sent yet is its author's alone; once a question carries it, whoever may
read the session sees it, as they see the question. Its author or the owner of the session
may remove it then: its name and TLP stay, and nothing of its content.
"""

import unicodedata
import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import anyio
import anyio.to_thread
from fastapi import HTTPException, Request, status
from python_multipart.exceptions import FormParserError
from python_multipart.multipart import MultipartParser, parse_options_header
from sqlalchemy import ColumnElement, delete, exists, func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar import images
from magi.casper import audit, image_header, instance_settings, session_access
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.clock import SystemClock
from magi.casper.deps import api_error
from magi.casper.models import (
    Attachment,
    AttachmentKind,
    AttachmentText,
    ChatSession,
    Message,
    MessageAttachment,
    User,
)
from magi.casper.shared_limits import GateFull, LeaseGate
from magi.config import get_settings
from magi.db import get_sessionmaker
from magi.melchior import extraction, storage
from magi.melchior.extraction import MIME_PDF, MIME_TEXT, ExtractionError
from magi.orchestrator import attachments as sending
from magi.orchestrator.models import MessageContext
from magi.orchestrator.prompt import FILES_TAG

CODE_NOT_FOUND = "attachment_not_found"
CODE_SENT = "attachment_sent"
CODE_REMOVED = "attachment_removed"
CODE_NOT_YOURS = "attachment_removal_not_allowed"
CODE_QUOTA = "attachment_quota_exceeded"
CODE_TOO_MANY_UPLOADS = "too_many_uploads"
CODE_TIMEOUT = "upload_timeout"
CODE_TLP_BLOCKED = "attachment_tlp_blocked"
CODE_WITHOUT_VISION = "model_without_vision"
CODE_IMAGE_TYPE = "image_type_unsupported"
CODE_IMAGE_TOO_LARGE = "image_too_large"
CODE_TOO_MANY_IMAGES = "too_many_images"

# Text kept of a file: what the largest context budget (``context_token_budget``, at most
# 400,000 tokens of four characters) could hold of attached texts, half of it.
TEXT_MAX_CHARS = 800_000
# A form field next to the file.
_FIELD_MAX_BYTES = 100


# Uploads of one user waiting for their turn, and how long one waits: the browser has the
# connection open meanwhile, and a proxy gives up on it after a while.
_MAX_WAITING = 100
_MAX_WAIT_SECONDS = 300.0


class TooLarge(Exception):
    pass


@dataclass(slots=True)
class _Turnstile:
    limiter: anyio.CapacityLimiter
    # Uploading or waiting, in this process.
    inside: int = 0


_turnstiles: dict[uuid.UUID, _Turnstile] = {}
_uploads = LeaseGate("attachment_uploads")


def _too_many_uploads() -> HTTPException:
    return api_error(
        status.HTTP_429_TOO_MANY_REQUESTS,
        CODE_TOO_MANY_UPLOADS,
        "Too many files are being uploaded at the moment; try again when some are done",
    )


@asynccontextmanager
async def upload_slot(user_id: uuid.UUID) -> AsyncIterator[None]:
    """One of the ``attachment_uploads_per_user`` uploads received from a user at a time, by
    every process together. The others wait, nothing of their body being read; 429 when too
    many do, for too long, or without the database. Hold no connection meanwhile."""
    size = get_settings().attachment_uploads_per_user
    gate = _turnstiles.get(user_id)
    if gate is None:
        gate = _turnstiles[user_id] = _Turnstile(anyio.CapacityLimiter(size))
    gate.inside += 1
    try:
        try:
            async with _uploads.place(
                str(user_id),
                size=size,
                max_waiting=_MAX_WAITING,
                max_wait_seconds=_MAX_WAIT_SECONDS,
                turn=gate.limiter,
            ):
                yield
        except GateFull:
            raise _too_many_uploads() from None
    finally:
        gate.inside -= 1
        if gate.inside == 0:
            del _turnstiles[user_id]


async def unsent_room(db: AsyncSession, user_id: uuid.UUID) -> int | None:
    """The bytes ``user_id`` may still upload before sending any; None: no limit."""
    limit = instance_settings.effective().max_unsent_attachment_gb
    if limit == 0:
        return None
    used = await db.execute(
        select(func.coalesce(func.sum(Attachment.size), 0)).where(
            Attachment.author_id == user_id, Attachment.message_id.is_(None)
        )
    )
    return limit * 1024**3 - int(used.scalar_one())


def quota_exceeded() -> HTTPException:
    return api_error(
        status.HTTP_413_CONTENT_TOO_LARGE,
        CODE_QUOTA,
        "Your files not sent yet take too much room: send or remove some of them",
    )


class Malformed(Exception):
    """The body is not a form with one ``file``."""


class _Form:
    """Callbacks of the multipart parser: the part named ``file`` goes to the disk, the
    other fields are short texts. Runs in a worker thread, one piece at a time."""

    def __init__(self, incoming: storage.Incoming, max_bytes: int) -> None:
        self.incoming = incoming
        self.max_bytes = max_bytes
        self.filename: str | None = None
        self.has_file = False
        self.ended = False
        self.fields: dict[str, str] = {}
        self._name = b""
        self._value = b""
        self._part = ""
        self._buffer = b""

    def begin(self) -> None:
        self._name = self._value = self._buffer = b""
        self._part = ""

    def header_field(self, data: bytes, start: int, end: int) -> None:
        self._name += data[start:end]

    def header_value(self, data: bytes, start: int, end: int) -> None:
        self._value += data[start:end]

    def header_end(self) -> None:
        if self._name.lower() == b"content-disposition":
            _, options = parse_options_header(self._value)
            self._part = options.get(b"name", b"").decode("utf-8", "replace")
            if self._part == "file":
                if self.has_file:
                    raise Malformed
                self.has_file = True
                self.filename = options.get(b"filename", b"").decode("utf-8", "replace")
        self._name = self._value = b""

    def data(self, data: bytes, start: int, end: int) -> None:
        if self._part == "file":
            if self.incoming.size + end - start > self.max_bytes:
                raise TooLarge
            self.incoming.write(data[start:end])
            return
        self._buffer += data[start:end]
        if len(self._buffer) > _FIELD_MAX_BYTES:
            raise Malformed

    def part_end(self) -> None:
        if self._part and self._part != "file":
            self.fields[self._part] = self._buffer.decode("utf-8", "replace")

    def end(self) -> None:
        self.ended = True


@dataclass(frozen=True, slots=True)
class Received:
    filename: str
    fields: dict[str, str]


async def receive(request: Request, incoming: storage.Incoming, max_bytes: int) -> Received:
    """Write the ``file`` of a multipart request to ``incoming``. Raises ``TooLarge`` or
    ``Malformed``; the caller discards the file."""
    kind, options = parse_options_header(request.headers.get("content-type"))
    boundary = options.get(b"boundary")
    if kind != b"multipart/form-data" or not boundary:
        raise Malformed
    form = _Form(incoming, max_bytes)
    try:
        parser = MultipartParser(
            boundary,
            {
                "on_part_begin": form.begin,
                "on_header_field": form.header_field,
                "on_header_value": form.header_value,
                "on_header_end": form.header_end,
                "on_part_data": form.data,
                "on_part_end": form.part_end,
                "on_end": form.end,
            },
        )
        async for piece in request.stream():
            if piece:
                await anyio.to_thread.run_sync(parser.write, piece)
    except FormParserError:
        raise Malformed from None
    # A body that stopped half way is not a file.
    if not form.ended or not form.has_file:
        raise Malformed
    await anyio.to_thread.run_sync(incoming.close)
    return Received(clean_name(form.filename), form.fields)


def clean_name(raw: str | None) -> str:
    """The name shown to people: the last component, without control or invisible
    characters (they can make a name read as another)."""
    name = extraction.clean_filename(raw)
    name = "".join(c for c in name if unicodedata.category(c)[0] != "C").strip()
    return name or "file"


@dataclass(frozen=True, slots=True)
class Inspected:
    media_type: str
    kind: str
    width: int | None = None
    height: int | None = None


def _inspect(path: Path) -> Inspected:
    with path.open("rb") as handle:
        head = handle.read(1024)
        image = image_header.media_type(head)
        if image is not None:
            width, height = image_header.dimensions(handle, image)
            return Inspected(image, AttachmentKind.IMAGE.value, width, height)
    if head.lstrip()[:5] == b"%PDF-":
        return Inspected(MIME_PDF, AttachmentKind.FILE.value)
    extraction.check_text_file(path)
    return Inspected(MIME_TEXT, AttachmentKind.FILE.value)


async def inspect(path: Path) -> Inspected:
    """What the file is, from its content. 422 for anything but the images, PDF and text."""
    try:
        return await anyio.to_thread.run_sync(_inspect, path)
    except image_header.ImageInvalid:
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "image_invalid", "The image cannot be read"
        ) from None
    except ExtractionError as exc:
        raise api_error(status.HTTP_422_UNPROCESSABLE_CONTENT, exc.code, exc.message) from None


@dataclass(frozen=True, slots=True)
class FileText:
    text: str | None
    # ``AttachmentText``.
    status: str
    # The strictest TLP marking in the file, also past the end of ``text``; RED for an
    # indicator file too damaged to tell.
    marked: str | None = None


async def read_text(path: Path, filename: str, found: Inspected) -> FileText:
    """The text of the file, and the TLP it is marked with. A PDF that cannot be read is
    accepted all the same: the model is told that nothing could be read from it."""
    if found.kind == AttachmentKind.IMAGE.value:
        return FileText(None, AttachmentText.NONE.value)
    settings = instance_settings.effective()
    try:
        text, more = await extraction.text_of_file(
            path,
            found.media_type,
            max_chars=TEXT_MAX_CHARS,
            max_pages=settings.pdf_max_pages,
            time_limit=settings.extraction_timeout_seconds,
            concurrency=settings.attachment_extraction_concurrency,
            ocr=extraction.OcrOptions(
                enabled=settings.ocr_enabled,
                max_pages=settings.ocr_max_pages,
                timeout=settings.ocr_timeout_seconds,
                memory_mb=settings.ocr_memory_mb,
            ),
            memory_mb=settings.extraction_memory_mb,
        )
    except ExtractionError:
        return FileText(None, AttachmentText.ERROR.value)
    marked = await extraction.marking_of_file(
        path,
        filename,
        found.media_type,
        text,
        concurrency=settings.attachment_extraction_concurrency,
    )
    if not text.strip():
        return FileText(None, AttachmentText.NONE.value, marked)
    status_ = AttachmentText.TRUNCATED if more else AttachmentText.READY
    return FileText(text, status_.value, marked)


# --- who may see one -----------------------------------------------------------------


def visible_to(user_id: uuid.UUID) -> ColumnElement[bool]:
    """Within a session ``user_id`` may read (checked by the caller)."""
    return or_(Attachment.message_id.is_not(None), Attachment.author_id == user_id)


def not_found() -> HTTPException:
    return api_error(status.HTTP_404_NOT_FOUND, CODE_NOT_FOUND, "Attachment not found")


async def load(
    db: AsyncSession, session_id: uuid.UUID, attachment_id: uuid.UUID, user_id: uuid.UUID
) -> Attachment:
    """An attachment of a session the caller may read; 404 for what they may not see."""
    found = (
        await db.execute(
            select(Attachment).where(
                Attachment.id == attachment_id,
                Attachment.session_id == session_id,
                visible_to(user_id),
            )
        )
    ).scalar_one_or_none()
    if found is None:
        raise not_found()
    return found


def removed() -> HTTPException:
    return api_error(status.HTTP_410_GONE, CODE_REMOVED, "The attachment was removed")


@dataclass(frozen=True, slots=True)
class Counts:
    """The files whoever reads a session can open: those sent and not removed."""

    total: int = 0
    # Only with variants that are not the active one: not in the conversation as listed.
    inactive: int = 0


async def count_sent(db: AsyncSession, session_id: uuid.UUID) -> Counts:
    shown = exists().where(
        MessageAttachment.attachment_id == Attachment.id,
        Message.id == MessageAttachment.message_id,
        Message.active,
    )
    row = (
        await db.execute(
            select(func.count(), func.count().filter(~shown)).where(
                Attachment.session_id == session_id,
                Attachment.message_id.is_not(None),
                Attachment.removed_at.is_(None),
            )
        )
    ).one()
    return Counts(row[0], row[1])


async def remove_sent(db: AsyncSession, attachment: Attachment, now: datetime) -> None:
    """Leave the name and the TLP of a sent attachment, and nothing of its content: not the
    file, nor its text or hash where saved contexts repeat them. What a model wrote from it
    stays, under the same TLP. The caller holds the session row lock, no answer runs, and
    removes the file after the commit (``storage.run_removals``)."""
    if attachment.stored_path is not None:
        await storage.ask_removal(db, [attachment.stored_path])
    asked = select(MessageAttachment.message_id).where(
        MessageAttachment.attachment_id == attachment.id
    )
    # The files are one block of the saved prompt, where nothing says which text is whose:
    # all of it goes. Their texts are escaped, so the first end is that of the block.
    # access: internal — erases the text of the file, nothing is read
    await db.execute(
        update(MessageContext)
        .where(
            MessageContext.question_message_id.in_(asked),
            MessageContext.user_turn.contains(f"<{FILES_TAG}>"),
        )
        .values(
            user_turn=func.regexp_replace(
                MessageContext.user_turn, f"<{FILES_TAG}>.*?</{FILES_TAG}>\\s*", ""
            )
        )
    )
    # access: internal — erases the hash of the file, nothing is read
    await db.execute(
        text(
            "UPDATE message_contexts SET attachments = (SELECT jsonb_agg(CASE "
            "WHEN f.entry->>'id' = :id THEN f.entry - 'sha256' ELSE f.entry END ORDER BY f.at) "
            "FROM jsonb_array_elements(message_contexts.attachments) "
            "WITH ORDINALITY AS f(entry, at)) "
            "FROM messages WHERE messages.id = message_contexts.message_id "
            "AND messages.session_id = :session "
            "AND message_contexts.attachments @> "
            "jsonb_build_array(jsonb_build_object('id', CAST(:id AS text)))"
        ),
        {"id": str(attachment.id), "session": attachment.session_id},
    )
    attachment.removed_at = now
    attachment.stored_path = None
    attachment.sha256 = None
    attachment.extracted_text = None
    attachment.text_status = AttachmentText.NONE.value
    await db.flush()


async def drop_unreachable(db: AsyncSession, chat: ChatSession, actor: User, now: datetime) -> None:
    """Delete the unsent files of those who may no longer read the session: nobody can see
    them, nor delete them. One audit event says how many; ``actor`` closed the access. In the
    transaction that changed who may, under the session row lock; the caller
    removes the files after the commit (``storage.run_removals``)."""
    await db.flush()
    unsent = (Attachment.session_id == chat.id, Attachment.message_id.is_(None))
    authors = await db.execute(
        select(Attachment.author_id)
        .where(*unsent, Attachment.author_id != chat.owner_id)
        .distinct()
    )
    out = []
    for author_id in list(authors.scalars()):
        reads = exists().where(ChatSession.id == chat.id, session_access.readable_by(author_id))
        if not (await db.execute(select(reads))).scalar_one():
            out.append(author_id)
    if not out:
        return
    gone = await db.execute(
        delete(Attachment)
        .where(*unsent, Attachment.author_id.in_(out))
        .returning(Attachment.stored_path)
    )
    paths = [p for p in gone.scalars() if p is not None]
    await storage.ask_removal(db, paths)
    audit.record(
        db,
        actor,
        AuditAction.ATTACHMENTS_UNSENT_REMOVED,
        AuditTarget.SESSION,
        chat.id,
        {"count": len(paths), "reason": "access_lost"},
        at=now,
        # Shared until this change, whatever it is now.
        personal=False,
    )


async def choose(
    db: AsyncSession,
    session_id: uuid.UUID,
    author_id: uuid.UUID,
    wanted: Sequence[uuid.UUID],
    already: Sequence[Attachment] = (),
) -> list[Attachment]:
    """The attachments named for a question, in order: the author's own not sent yet, and
    ``already``, those of the question it takes the place of. 404 for any other. The caller
    holds the session row lock."""
    ids = list(dict.fromkeys(wanted))
    if not ids:
        return []
    known = {a.id: a for a in already}
    rows = await db.execute(
        select(Attachment).where(
            Attachment.id.in_(ids),
            Attachment.session_id == session_id,
            Attachment.author_id == author_id,
            Attachment.message_id.is_(None),
        )
    )
    known |= {a.id: a for a in rows.scalars()}
    if any(i not in known for i in ids):
        raise not_found()
    return [known[i] for i in ids]


# --- whether they can be sent --------------------------------------------------------


def _refused(status_code: int, code: str, message: str, ids: Sequence[uuid.UUID]) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={"code": code, "message": message, "attachment_ids": [str(i) for i in ids]},
    )


async def expire_unsent() -> int:
    """Remove the files uploaded more than ``unsent_attachment_hours`` ago and never sent
    with a question, their stored bytes included (``file_removals``). Returns how many; one
    audit event says so."""
    hours = instance_settings.effective().unsent_attachment_hours
    now = SystemClock().now()
    cutoff = now - timedelta(hours=hours)
    old = (Attachment.message_id.is_(None), Attachment.created_at < cutoff)
    maker = get_sessionmaker()
    async with maker() as db:
        found = await db.execute(select(Attachment.session_id).where(*old).distinct())
        session_ids = list(found.scalars())
    removed = 0
    for session_id in session_ids:
        async with maker() as db:
            # As sending does: a file being sent right now is waited for, then left alone.
            await db.execute(
                select(ChatSession.id).where(ChatSession.id == session_id).with_for_update()
            )
            gone = await db.execute(
                delete(Attachment)
                .where(Attachment.session_id == session_id, *old)
                .returning(Attachment.stored_path)
            )
            paths = [p for p in gone.scalars() if p is not None]
            await storage.ask_removal(db, paths)
            await db.commit()
            removed += len(paths)
    if removed:
        async with maker() as db:
            # No session is named: most are private.
            audit.record(
                db,
                None,
                AuditAction.ATTACHMENTS_UNSENT_REMOVED,
                AuditTarget.SESSION,
                None,
                {"count": removed, "reason": "expired"},
                actor_username="system",
                at=now,
                personal=False,
            )
            await db.commit()
    await storage.run_removals()
    return removed


async def check_sendable(
    db: AsyncSession,
    session_id: uuid.UUID,
    chosen: Sequence[Attachment],
    provider_id: str,
    provider_kind: str,
    vision: bool | None,
) -> None:
    """Refuse the question while nothing is stored or sent: an attachment whose TLP does not
    allow the provider (409), or an image the model or the provider cannot take (422)."""
    if not chosen:
        return
    ids = [a.id for a in chosen]
    allowed = await sending.allowed(db, session_id, ids, provider_id)
    if blocked := [i for i in ids if i not in allowed]:
        raise _refused(
            status.HTTP_409_CONFLICT,
            CODE_TLP_BLOCKED,
            "The TLP of an attachment does not allow this provider",
            blocked,
        )
    pictures = [a for a in chosen if a.kind == AttachmentKind.IMAGE.value]
    if not pictures:
        return
    invalid = status.HTTP_422_UNPROCESSABLE_CONTENT
    if vision is False:
        raise _refused(
            invalid,
            CODE_WITHOUT_VISION,
            "The model of this session does not read images",
            [a.id for a in pictures],
        )
    facts = {a.id: await sending.facts_for(provider_kind, a) for a in pictures}
    if not images.fits_request(provider_kind, list(facts.values())):
        raise _refused(
            invalid,
            CODE_TOO_MANY_IMAGES,
            "The images are too many, or too large together, for one question",
            list(facts),
        )
    problems = {i: images.problem(provider_kind, f, len(facts)) for i, f in facts.items()}
    if wrong := [i for i, p in problems.items() if p == images.TYPE_UNSUPPORTED]:
        raise _refused(
            invalid, CODE_IMAGE_TYPE, "The provider does not accept this type of image", wrong
        )
    if wrong := [i for i, p in problems.items() if p is not None]:
        raise _refused(
            invalid, CODE_IMAGE_TOO_LARGE, "The image is larger than the provider accepts", wrong
        )
