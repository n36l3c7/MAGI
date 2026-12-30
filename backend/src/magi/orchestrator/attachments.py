"""Attachments of questions on their way to a model.

An attachment belongs to its session: it is not searched and takes no part in the knowledge
base. Who reads the session reads the attachments of its questions, so an answer is never
withheld because of one. Its TLP is checked against the provider like a document's, with the
same SQL rule (``access.tlp_allows``), each time its content could leave:

- with the question it is attached to (refused before anything is stored);
- with an earlier answer built from it, however indirectly: ``MessageAttachmentProvenance``
  holds the closure, as ``MessageProvenance`` does for documents, and ``check_history``
  leaves such a turn out;
- once more right before each request leaves (``pipeline.barrier``).
"""

import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

import anyio.to_thread
from sqlalchemy import and_, case, exists, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from magi.balthasar import images
from magi.balthasar.images import ImageFacts
from magi.balthasar.types import ChatMessage, ImagePart
from magi.casper import image_header
from magi.casper.models import (
    Attachment,
    AttachmentKind,
    AttachmentText,
    Message,
    MessageAttachment,
    MessageAttachmentProvenance,
)
from magi.melchior import access, storage
from magi.orchestrator.context import ATTACHMENT_SHARE, AttachedFile

UNREADABLE = (AttachmentText.NONE.value, AttachmentText.ERROR.value, AttachmentText.PENDING.value)


async def of_questions(
    db: AsyncSession, question_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, list[Attachment]]:
    """The attachments each question carries, in order, those removed since included. For
    questions of a session the caller may read."""
    ids = list(set(question_ids))
    if not ids:
        return {}
    rows = await db.execute(
        select(MessageAttachment.message_id, Attachment)
        .join(Attachment, Attachment.id == MessageAttachment.attachment_id)
        .where(MessageAttachment.message_id.in_(ids))
        .order_by(MessageAttachment.message_id, MessageAttachment.ordinal)
    )
    found: dict[uuid.UUID, list[Attachment]] = {}
    for message_id, attachment in rows.all():
        found.setdefault(message_id, []).append(attachment)
    return found


async def statuses_of(
    db: AsyncSession, question_ids: Iterable[uuid.UUID]
) -> dict[tuple[uuid.UUID, uuid.UUID], str]:
    """What became of each file in the request made for each question, by question and
    attachment. For whoever may read the answers."""
    rows = await db.execute(
        select(
            MessageAttachment.message_id,
            MessageAttachment.attachment_id,
            MessageAttachment.status,
        ).where(
            MessageAttachment.message_id.in_(list(set(question_ids))),
            MessageAttachment.status.is_not(None),
        )
    )
    return {(row[0], row[1]): str(row[2]) for row in rows.all()}


async def save_statuses(
    db: AsyncSession, question_id: uuid.UUID, statuses: Mapping[uuid.UUID, str]
) -> None:
    """Record what became of the files of a question (the caller's transaction)."""
    for status in sorted(set(statuses.values())):
        await db.execute(
            update(MessageAttachment)
            .where(
                MessageAttachment.message_id == question_id,
                MessageAttachment.attachment_id.in_(
                    [i for i, s in statuses.items() if s == status]
                ),
            )
            .values(status=status)
        )


async def provenance_of(
    db: AsyncSession, answer_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, set[uuid.UUID]]:
    """The attachments whose content may have reached the model for each answer, directly or
    through the history it was sent with."""
    if not answer_ids:
        return {}
    rows = await db.execute(
        select(
            MessageAttachmentProvenance.message_id, MessageAttachmentProvenance.attachment_id
        ).where(MessageAttachmentProvenance.message_id.in_(list(answer_ids)))
    )
    found: dict[uuid.UUID, set[uuid.UUID]] = {}
    for message_id, attachment_id in rows.all():
        found.setdefault(message_id, set()).add(attachment_id)
    return found


async def add_provenance(
    db: AsyncSession, message_id: uuid.UUID, attachment_ids: Iterable[uuid.UUID]
) -> None:
    """Record the closure of an answer (the caller's transaction), beside what is recorded
    already."""
    if ids := sorted(set(attachment_ids), key=str):
        await db.execute(
            insert(MessageAttachmentProvenance)
            .values([{"message_id": message_id, "attachment_id": a} for a in ids])
            .on_conflict_do_nothing()
        )


async def allowed(
    db: AsyncSession, session_id: uuid.UUID, attachment_ids: Iterable[uuid.UUID], provider_id: str
) -> set[uuid.UUID]:
    """Of ``attachment_ids``, those of the session whose TLP allows the provider, by the
    policy and the locality as they are now."""
    ids = list(set(attachment_ids))
    if not ids:
        return set()
    rows = await db.execute(
        select(Attachment.id).where(
            Attachment.id.in_(ids),
            Attachment.session_id == session_id,
            access.tlp_allows(provider_id, Attachment.tlp),
        )
    )
    return set(rows.scalars())


async def tlps(db: AsyncSession, attachment_ids: Iterable[uuid.UUID]) -> set[str]:
    ids = list(set(attachment_ids))
    if not ids:
        return set()
    rows = await db.execute(select(Attachment.tlp).where(Attachment.id.in_(ids)).distinct())
    return set(rows.scalars())


async def names(
    db: AsyncSession, attachment_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, tuple[str, str]]:
    """Name and TLP of each."""
    ids = list(set(attachment_ids))
    if not ids:
        return {}
    rows = await db.execute(
        select(Attachment.id, Attachment.filename, Attachment.tlp).where(Attachment.id.in_(ids))
    )
    return {row[0]: (row[1], row[2]) for row in rows.all()}


async def has_images(db: AsyncSession, session_id: uuid.UUID) -> bool:
    found = select(
        exists().where(
            Attachment.session_id == session_id,
            Attachment.kind == AttachmentKind.IMAGE.value,
            Attachment.removed_at.is_(None),
        )
    )
    return bool((await db.execute(found)).scalar_one())


def image_facts(attachment: Attachment) -> ImageFacts:
    return ImageFacts(
        attachment.media_type, attachment.size, attachment.width or 1, attachment.height or 1
    )


def _animated(stored_path: str | None) -> bool:
    path = storage.resolve(stored_path or "")
    if path is None:
        return False
    with path.open("rb") as handle:
        return image_header.animated_gif(handle)


async def facts_for(kind: str, attachment: Attachment) -> ImageFacts:
    """``image_facts``, with a GIF opened to see whether it moves when the provider minds."""
    facts = image_facts(attachment)
    if facts.media_type != images.GIF or images.limits_of(kind).animated_gif:
        return facts
    animated = await anyio.to_thread.run_sync(_animated, attachment.stored_path)
    return replace(facts, animated=animated)


def _file(
    attachment: Attachment,
    kind: str,
    model: str,
    vision: bool | None,
    count: int,
    facts: ImageFacts | None,
) -> AttachedFile:
    is_image = attachment.kind == AttachmentKind.IMAGE.value
    cost: int | None = None
    if facts is not None and vision is not False:
        if images.problem(kind, facts, count) is None:
            cost = images.tokens(kind, model, facts)
    return AttachedFile(
        id=attachment.id,
        filename=attachment.filename,
        media_type=attachment.media_type,
        sha256=attachment.sha256 or "",
        tlp=attachment.tlp,
        size=attachment.size,
        stored_path=attachment.stored_path or "",
        is_image=is_image,
        unreadable=not is_image and attachment.text_status in UNREADABLE,
        image_tokens=cost,
    )


def _shares(lengths: Mapping[uuid.UUID, int], chars: int) -> dict[uuid.UUID, int]:
    """How much of each text could be sent when they share ``chars``: the shortest whole,
    and what they leave to the longer ones, as ``context`` divides the tokens. A little
    more, because it rounds and the marks of a cut are not text."""
    shares: dict[uuid.UUID, int] = {}
    for index, (key, length) in enumerate(sorted(lengths.items(), key=lambda i: i[1])):
        each = max(0, chars) // (len(lengths) - index)
        shares[key] = min(length, each + 8)
        chars -= min(length, each)
    return shares


async def _with_texts(
    db: AsyncSession, groups: Sequence[Sequence[AttachedFile]], chars: int
) -> list[list[AttachedFile]]:
    """The files with their texts, at most ``chars`` in all (however many they are): the
    first groups first. Only what can be sent is read from the database."""
    result: list[list[AttachedFile]] = []
    for group in groups:
        wanted = [f.id for f in group if not f.is_image and not f.unreadable]
        texts: dict[uuid.UUID, tuple[str, bool]] = {}
        if wanted and chars > 0:
            body = func.coalesce(Attachment.extracted_text, "")
            rows = await db.execute(
                select(Attachment.id, func.length(body), Attachment.text_status).where(
                    Attachment.id.in_(wanted)
                )
            )
            known = {row[0]: (row[1], row[2]) for row in rows.all()}
            shares = _shares({key: length for key, (length, _) in known.items()}, chars)
            share = case(shares, value=Attachment.id, else_=0)
            found = await db.execute(
                select(Attachment.id, func.left(body, share)).where(Attachment.id.in_(wanted))
            )
            for attachment_id, text in found.all():
                length, status = known[attachment_id]
                cut = status == AttachmentText.TRUNCATED.value or length > len(text)
                texts[attachment_id] = (text, cut)
                chars -= len(text)
        result.append(
            [
                replace(f, text=texts[f.id][0], partial=texts[f.id][1]) if f.id in texts else f
                for f in group
            ]
        )
    return result


@dataclass(frozen=True, slots=True)
class Loaded:
    # Of the question being asked.
    files: list[AttachedFile]
    # Of older turns, by answer.
    history: dict[uuid.UUID, list[AttachedFile]]
    max_images: int


async def load(
    db: AsyncSession,
    *,
    question_id: uuid.UUID,
    answer_ids: Sequence[uuid.UUID],
    provider_kind: str,
    model: str,
    vision: bool | None,
    budget: int,
) -> Loaded:
    """The attachments of the question being asked, and those of older turns by answer
    (``answer_ids``, oldest first), as the model may take them. Texts are loaded as far as
    ``budget`` tokens could hold them."""
    question = aliased(Message)
    rows = (
        await db.execute(
            select(Message.id, question.id)
            .join(
                question,
                and_(question.session_id == Message.session_id, question.seq == Message.seq - 1),
            )
            .where(Message.id.in_(list(answer_ids)))
        )
    ).all()
    asked = {row[0]: row[1] for row in rows}
    found = {
        # One removed since is no longer part of the conversation.
        asked_id: [a for a in group if not a.removed]
        for asked_id, group in (await of_questions(db, [question_id, *asked.values()])).items()
    }
    facts = {
        a.id: await facts_for(provider_kind, a)
        for group in found.values()
        for a in group
        if a.kind == AttachmentKind.IMAGE.value
    }
    pictures = {q: [facts[a.id] for a in group if a.id in facts] for q, group in found.items()}
    own = pictures.get(question_id, [])
    total = sum(len(p) for p in pictures.values())

    def files(asked_id: uuid.UUID) -> list[AttachedFile]:
        # The question's own images were accepted as they are; the older ones make room.
        count = len(own) if asked_id == question_id else total
        return [
            _file(a, provider_kind, model, vision, count, facts.get(a.id))
            for a in found.get(asked_id, [])
        ]

    chars = max(1, int(budget * ATTACHMENT_SHARE) * 4)
    current = await _with_texts(db, [files(question_id)], chars)
    answers = [a for a in reversed(answer_ids) if a in asked and found.get(asked[a])]
    older = await _with_texts(db, [files(asked[a]) for a in answers], chars)
    return Loaded(
        current[0], dict(zip(answers, older, strict=True)), images.most_images(provider_kind, own)
    )


def _read(files: Sequence[AttachedFile]) -> tuple[ImagePart, ...]:
    parts = []
    for file in files:
        path = storage.resolve(file.stored_path)
        if path is None:
            raise FileNotFoundError("An attachment has no file")
        parts.append(ImagePart(file.media_type, path.read_bytes()))
    return tuple(parts)


async def with_images(
    messages: Sequence[ChatMessage], images: Mapping[int, Sequence[AttachedFile]]
) -> list[ChatMessage]:
    """``messages`` with the images that go with them, read from the disk."""
    result = list(messages)
    for index, files in images.items():
        parts = await anyio.to_thread.run_sync(_read, files)
        result[index] = replace(result[index], images=parts)
    return result


def tlp_entries(blocked: Mapping[uuid.UUID, tuple[str, str]]) -> list[dict[str, Any]]:
    """Entries of the AT Field report for attachments kept from the provider with the turns
    built from them: ``{"id", "name", "reason": "attachment_tlp", "tlp"}``."""
    return [
        {"id": str(aid), "name": name, "reason": "attachment_tlp", "tlp": tlp}
        for aid, (name, tlp) in sorted(blocked.items(), key=lambda i: (i[1][0], str(i[0])))
    ]
