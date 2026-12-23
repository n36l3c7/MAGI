"""Read helpers over saved contexts, for the sources and context endpoints.

Every function takes a *viewer* (who may differ from the session owner, for a shared
session) and applies ``access.readable_in_sessions`` inside the SQL: material of a
personal document of someone else never comes back, not even as a count. Soft-deleted
documents stay readable where the session used them. Callers check first that the
viewer may see the session at all.
"""

import uuid
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from sqlalchemy import Select, and_, any_, distinct, exists, func, not_, or_, select, union
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

from magi.casper.models import ChatSession, Message, MessageStatus
from magi.melchior import access
from magi.melchior.models import Document, DocumentVersion, DocumentVisibility
from magi.melchior.review import is_overdue
from magi.orchestrator import prompt, store
from magi.orchestrator.history import estimate_tokens
from magi.orchestrator.models import (
    ItemOrigin,
    MessageContext,
    MessageContextItem,
    MessageProvenance,
    SessionSource,
)


@dataclass(frozen=True, slots=True)
class Viewer:
    user_id: uuid.UUID
    # Whether the viewer may read shared documents (``documents.read_shared``).
    include_shared: bool
    # The caller is an API key without ``documents.read_shared``: the owner's exemption (they
    # always read the answers to their own questions) does not apply.
    narrowed: bool = False
    # What they hold now: decides which tool calls they see (``runs.may_see``). Not given:
    # none of those that ask for a permission.
    permissions: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class MessageContextView:
    context: MessageContext
    # Items the viewer may read, by ordinal. Composition and ``at_field_excluded`` are
    # returned as saved: redact them for a viewer who is not the owner.
    items: list[MessageContextItem]


@dataclass(frozen=True, slots=True)
class SourceUsage:
    document_id: uuid.UUID
    title: str
    deleted: bool
    # Answers whose context held the document, and those that cited it.
    times_retrieved: int
    times_cited: int
    # ``pinned``, ``excluded`` or None.
    state: str | None
    last_used_at: datetime | None


@dataclass(frozen=True, slots=True)
class CitedSource:
    label: str
    document_id: uuid.UUID
    version: int
    title: str
    heading_path: str = ""


@dataclass(frozen=True, slots=True)
class ReviewDates:
    """The review state shown next to a source: it never affects ranking."""

    review_by: date | None = None
    last_reviewed_at: datetime | None = None

    def payload(self, today: date) -> dict[str, Any]:
        """As the fields of an event."""
        at = self.last_reviewed_at
        return {
            "review_overdue": is_overdue(self.review_by, today),
            "last_reviewed_at": None if at is None else at.isoformat(),
        }


NOT_REVIEWED = ReviewDates()


async def review_dates(
    db: AsyncSession, document_ids: Iterable[uuid.UUID], viewer: Viewer
) -> dict[uuid.UUID, ReviewDates]:
    """Review state of the documents among ``document_ids`` that ``viewer`` may read."""
    ids = list(set(document_ids))
    if not ids:
        return {}
    rows = await db.execute(
        select(Document.id, Document.review_by, Document.last_reviewed_at).where(
            Document.id.in_(ids), _readable(viewer)
        )
    )
    return {did: ReviewDates(by, at) for did, by, at in rows.all()}


def _readable(viewer: Viewer) -> ColumnElement[bool]:
    return access.readable_in_sessions(viewer.user_id, include_shared=viewer.include_shared)


async def message_citations(
    db: AsyncSession, message_ids: Sequence[uuid.UUID], viewer: Viewer
) -> dict[uuid.UUID, list[CitedSource]]:
    """Cited sources of the given answers that ``viewer`` may read, by label order. The
    heading is the one of the label's first item, as in the ``done`` event."""
    if not message_ids:
        return {}
    rows = (
        await db.execute(
            select(
                MessageContextItem.message_id,
                MessageContextItem.label,
                MessageContextItem.document_id,
                DocumentVersion.number,
                MessageContextItem.title,
                MessageContextItem.heading_path,
            )
            .join(Document, Document.id == MessageContextItem.document_id)
            .join(DocumentVersion, DocumentVersion.id == MessageContextItem.version_id)
            .where(
                MessageContextItem.message_id.in_(list(message_ids)),
                MessageContextItem.cited.is_(True),
                _readable(viewer),
            )
            .order_by(
                MessageContextItem.message_id,
                MessageContextItem.label,
                MessageContextItem.ordinal,
            )
        )
    ).all()
    result: dict[uuid.UUID, list[CitedSource]] = {}
    seen: set[tuple[uuid.UUID, str]] = set()
    for message_id, label, document_id, number, title, heading in rows:
        if (message_id, label) in seen:
            continue
        seen.add((message_id, label))
        result.setdefault(message_id, []).append(
            CitedSource(label, document_id, number, title, heading)
        )
    for cited in result.values():
        cited.sort(key=lambda c: (int(c.label[1:]) if c.label[1:].isdigit() else 0, c.label))
    return result


def _provenance_rows(message_ids: Sequence[uuid.UUID]) -> Any:
    """(message_id, document_id) of the provenance closure of the given answers: the
    recorded provenance, and their own context items (always part of it)."""
    ids = list(message_ids)
    # access: fragment — document ids only; every caller filters or checks them
    return union(
        select(MessageProvenance.message_id, MessageProvenance.document_id).where(
            MessageProvenance.message_id.in_(ids)
        ),
        select(MessageContextItem.message_id, MessageContextItem.document_id).where(
            MessageContextItem.message_id.in_(ids)
        ),
    ).subquery("provenance")


async def provenance_of(
    db: AsyncSession, message_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, set[uuid.UUID]]:
    """Provenance closure of each answer: every document whose text may have reached the
    model for it, directly or through the history it was sent with. Ids only: callers
    check them with an access predicate before anything is shown."""
    if not message_ids:
        return {}
    # access: internal — document ids, checked by the callers; never returned as such
    rows = _provenance_rows(message_ids)
    found = (await db.execute(select(rows.c.message_id, rows.c.document_id))).all()
    result: dict[uuid.UUID, set[uuid.UUID]] = {}
    for message_id, document_id in found:
        result.setdefault(message_id, set()).add(document_id)
    return result


async def answers_with_unreadable_sources(
    db: AsyncSession,
    message_ids: Sequence[uuid.UUID],
    viewer: Viewer,
    *,
    acknowledged_authors: Collection[uuid.UUID] | None = None,
) -> set[uuid.UUID]:
    """Of ``message_ids``, the answers whose provenance closure (their own context and
    the history they were built on, see ``provenance_of``) holds at least one document
    ``viewer`` may not read, in one query. Personal documents of
    ``acknowledged_authors`` (``ChatSession.acknowledged_authors``: they acknowledged them
    when sharing the session) do not count, nor do those the answer kept from a deleted
    owner (``Message.acknowledged_author_ids``). None: everything counts, for what shows
    the text of the documents and not only the answer."""
    if not message_ids:
        return set()
    rows = _provenance_rows(message_ids)
    hidden = _hidden(viewer, acknowledged_authors or ())
    if acknowledged_authors is not None:
        kept = and_(
            Message.acknowledges(Document.author_id),
            Document.visibility == DocumentVisibility.PERSONAL.value,
        )
        hidden = and_(hidden, not_(kept))
    found = await db.execute(
        select(rows.c.message_id)
        .join(Document, Document.id == rows.c.document_id)
        .join(Message, Message.id == rows.c.message_id)
        .where(hidden)
        .distinct()
    )
    return set(found.scalars())


async def withheld_answers(
    db: AsyncSession, chat: ChatSession, viewer: Viewer, messages: Sequence[Message]
) -> set[uuid.UUID]:
    """Of ``messages`` (all of ``chat``), the answers withheld from ``viewer``: the rule of
    the message list. ``answer_not_withheld`` is the same rule in SQL."""
    answers = [m.id for m in messages if m.role == "assistant"]
    if chat.owner_id != viewer.user_id:
        # An answer built from material this reader may not read is withheld, except
        # for the personal documents acknowledged when the session was shared (the
        # owner's, see ``ChatSession.acknowledged_authors``); so is an answer still
        # streaming (its sources are not saved yet).
        withheld = await answers_with_unreadable_sources(
            db, answers, viewer, acknowledged_authors=chat.acknowledged_authors
        )
        withheld |= {
            m.id
            for m in messages
            if m.role == "assistant" and m.status == MessageStatus.STREAMING.value
        }
        return withheld
    # The owner reads their own answers as before. An answer a participant asked may
    # hold material the owner may not read (shared documents without
    # ``documents.read_shared``): the same rule as for any other reader. An answer
    # whose asker is unknown is not taken for the owner's, nor is one from before they
    # became the owner. A narrower key of the owner is checked on every answer.
    others = answers
    if not viewer.narrowed:
        askers = await store.answer_askers(db, answers)
        others = [
            m.id
            for m in messages
            if m.role == "assistant"
            and (askers.get(m.id) != chat.owner_id or not chat.owned_at(m.created_at))
        ]
    withheld = await answers_with_unreadable_sources(
        db, others, viewer, acknowledged_authors=chat.acknowledged_authors
    )
    withheld |= {
        m.id for m in messages if m.id in others and m.status == MessageStatus.STREAMING.value
    }
    return withheld


def answer_not_withheld(viewer: Viewer) -> ColumnElement[bool]:
    """``withheld_answers`` in SQL, negated: the answer (``Message``, joined with its
    ``ChatSession``) is not withheld from ``viewer``. Does not check that the session is
    readable (``session_access.readable_by``)."""
    readable = _readable(viewer)
    is_owner = ChatSession.owner_id == viewer.user_id
    acknowledged = and_(
        or_(
            Document.author_id == any_(ChatSession.acknowledged_authors),
            Message.acknowledges(Document.author_id),
        ),
        Document.visibility == DocumentVisibility.PERSONAL.value,
    )
    hidden = and_(not_(readable), not_(acknowledged))
    item = aliased(MessageContextItem)
    unreadable_provenance = or_(
        exists(
            select(MessageProvenance.document_id)
            .join(Document, Document.id == MessageProvenance.document_id)
            .where(MessageProvenance.message_id == Message.id, hidden)
            .correlate(Message, ChatSession)
        ),
        exists(
            select(item.document_id)
            .join(Document, Document.id == item.document_id)
            .where(item.message_id == Message.id, hidden)
            .correlate(Message, ChatSession)
        ),
    )
    question = aliased(Message)
    asked_by_owner = exists(
        select(question.id)
        .where(
            question.session_id == Message.session_id,
            question.seq == Message.seq - 1,
            store.asked_by(question) == ChatSession.owner_id,
        )
        .correlate(Message, ChatSession)
    )
    withheld = or_(Message.status == MessageStatus.STREAMING.value, unreadable_provenance)
    if not viewer.narrowed:
        own = and_(is_owner, asked_by_owner, ChatSession.owned_at_sql(Message.created_at))
        withheld = and_(not_(own), withheld)
    return not_(withheld)


def _hidden(viewer: Viewer, acknowledged_authors: Collection[uuid.UUID]) -> ColumnElement[bool]:
    """Documents ``viewer`` may not read, except personal documents of
    ``acknowledged_authors``: the rule that withholds an answer."""
    hidden = not_(_readable(viewer))
    if acknowledged_authors:
        hidden = and_(
            hidden,
            not_(
                and_(
                    Document.author_id.in_(acknowledged_authors),
                    Document.visibility == DocumentVisibility.PERSONAL.value,
                )
            ),
        )
    return hidden


async def documents_hidden_from(
    db: AsyncSession,
    document_ids: Sequence[uuid.UUID],
    viewer: Viewer,
    *,
    acknowledged_authors: Collection[uuid.UUID] = (),
) -> bool:
    """Whether at least one of ``document_ids`` (the provenance of an answer still being
    written) is a document ``viewer`` may not read: the same rule as
    ``answers_with_unreadable_sources`` applies to saved contexts."""
    if not document_ids:
        return False
    found = await db.execute(
        select(Document.id)
        .where(Document.id.in_(list(document_ids)), _hidden(viewer, acknowledged_authors))
        .limit(1)
    )
    return found.first() is not None


async def readable_documents(
    db: AsyncSession, document_ids: Sequence[uuid.UUID], viewer: Viewer
) -> set[uuid.UUID]:
    """Of ``document_ids``, the ones ``viewer`` may read now."""
    if not document_ids:
        return set()
    found = await db.execute(
        select(Document.id).where(Document.id.in_(list(set(document_ids))), _readable(viewer))
    )
    return set(found.scalars())


async def visible_collection_ids(
    db: AsyncSession,
    collection_ids: Sequence[uuid.UUID],
    viewer: Viewer,
    *,
    shared_only: bool = False,
) -> set[uuid.UUID]:
    """Of ``collection_ids``, those holding at least one live document ``viewer`` can see.
    A collection known only through someone else's personal documents is not returned."""
    if not collection_ids:
        return set()
    rows = (
        await db.execute(
            select(Document.collection_id)
            .where(
                Document.collection_id.in_(list(collection_ids)),
                access.visible_to(viewer.user_id, include_shared=viewer.include_shared),
                *([access.shared_live()] if shared_only else []),
            )
            .distinct()
        )
    ).scalars()
    return set(rows)


async def personal_source_count(
    db: AsyncSession, session_id: uuid.UUID, owner_id: uuid.UUID
) -> int:
    """Personal documents of the session owner behind the answers of the session
    (``provenance_of``: those only a tool named included), variants that are not active
    included: whoever joins can read them. Documents of other authors that became personal
    since are not counted: their existence is not the owner's to know."""
    answers = await db.execute(
        select(Message.id).where(Message.session_id == session_id, Message.role == "assistant")
    )
    rows = _provenance_rows(list(answers.scalars()))
    return int(
        (
            await db.execute(
                select(func.count(distinct(rows.c.document_id)))
                .join(Document, Document.id == rows.c.document_id)
                .where(
                    access.readable_in_sessions(owner_id, include_shared=False),
                    Document.visibility == DocumentVisibility.PERSONAL.value,
                )
            )
        ).scalar_one()
    )


def viewer_composition(
    saved: dict[str, Any],
    items: Sequence[MessageContextItem],
    *,
    answer_withheld: bool,
    summary_readable: bool,
) -> dict[str, Any]:
    """The composition as seen by someone who is not the session owner: the per-part
    numbers are recomputed from the items the viewer may read, so nothing in them
    reveals a hidden source. Counts of dropped material are not carried over. The sizes of
    the history and of the summary are for whoever may read the answer (and the summary)."""
    pinned = sum(i.token_count for i in items if i.origin == ItemOrigin.PINNED.value)
    retrieved = sum(i.token_count for i in items if i.origin == ItemOrigin.RETRIEVED.value)
    system = estimate_tokens(prompt.system_prompt(bool(items)))
    overhead = estimate_tokens(f"<{prompt.BLOCK_TAG}>\n\n</{prompt.BLOCK_TAG}>\n\n")
    instructions = system + (overhead if items else 0)
    summary = int(saved.get("summary", 0)) if summary_readable and not answer_withheld else 0
    history = 0 if answer_withheld else int(saved.get("history", 0))
    # The session's own instructions, which every reader of the session sees.
    template = int(saved.get("template_instructions", 0))
    question = int(saved.get("question", 0))
    # Attachments are seen by whoever reads the session; how much of them went with an
    # answer (its history included) is for whoever may read it.
    attached = 0 if answer_withheld else int(saved.get("attachments", 0))
    return {
        "instructions": instructions,
        "template_instructions": template,
        "pinned": pinned,
        "retrieved": retrieved,
        "summary": summary,
        "history": history,
        "question": question,
        **({"attachments": attached} if attached else {}),
        "total": instructions
        + template
        + pinned
        + retrieved
        + summary
        + history
        + question
        + attached,
        "history_pairs": 0 if answer_withheld else int(saved.get("history_pairs", 0)),
    }


async def message_context(
    db: AsyncSession, message_id: uuid.UUID, viewer: Viewer
) -> MessageContextView | None:
    """The saved context of one answer, items filtered for ``viewer``."""
    # access: authorized — callers pass an answer of a session the viewer may see; the
    # row holds the composition only, its items are filtered below
    ctx = (
        await db.execute(select(MessageContext).where(MessageContext.message_id == message_id))
    ).scalar_one_or_none()
    if ctx is None:
        return None
    items = (
        await db.execute(
            select(MessageContextItem)
            .join(Document, Document.id == MessageContextItem.document_id)
            .where(MessageContextItem.message_id == message_id, _readable(viewer))
            .order_by(MessageContextItem.ordinal)
        )
    ).scalars()
    return MessageContextView(ctx, list(items))


def _session_items(session_id: uuid.UUID, viewer: Viewer) -> Select[Any]:
    return (
        select(MessageContextItem.document_id)
        .join(Message, Message.id == MessageContextItem.message_id)
        .join(Document, Document.id == MessageContextItem.document_id)
        .where(Message.session_id == session_id, _readable(viewer))
    )


async def session_sources(
    db: AsyncSession, session_id: uuid.UUID, viewer: Viewer
) -> list[SourceUsage]:
    """Documents used in the session (or pinned / excluded in it) that ``viewer`` may
    read, with how many answers retrieved and cited each. Most used first. Only answers
    not withheld from ``viewer`` count, for the numbers and the last use alike."""
    usage_rows = (
        await db.execute(
            select(
                MessageContextItem.document_id,
                func.count(distinct(MessageContextItem.message_id)),
                func.count(distinct(MessageContextItem.message_id)).filter(
                    MessageContextItem.cited.is_(True)
                ),
                func.max(Message.created_at),
            )
            .join(Message, Message.id == MessageContextItem.message_id)
            .join(ChatSession, ChatSession.id == Message.session_id)
            .join(Document, Document.id == MessageContextItem.document_id)
            .where(
                Message.session_id == session_id,
                Message.active,
                _readable(viewer),
                answer_not_withheld(viewer),
            )
            .group_by(MessageContextItem.document_id)
        )
    ).all()
    usage = {row[0]: (int(row[1]), int(row[2]), row[3]) for row in usage_rows}
    states = dict(
        (
            await db.execute(
                select(SessionSource.document_id, SessionSource.state)
                .join(Document, Document.id == SessionSource.document_id)
                .where(SessionSource.session_id == session_id, _readable(viewer))
            )
        ).all()
    )
    ids = set(usage) | set(states)
    if not ids:
        return []
    docs = (
        await db.execute(
            select(Document.id, Document.title, Document.deleted_at).where(
                Document.id.in_(list(ids)), _readable(viewer)
            )
        )
    ).all()
    result = [
        SourceUsage(
            document_id=doc_id,
            title=title,
            deleted=deleted_at is not None,
            times_retrieved=usage.get(doc_id, (0, 0, None))[0],
            times_cited=usage.get(doc_id, (0, 0, None))[1],
            state=states.get(doc_id),
            last_used_at=usage.get(doc_id, (0, 0, None))[2],
        )
        for doc_id, title, deleted_at in docs
    ]
    result.sort(
        key=lambda s: (-s.times_retrieved, -s.times_cited, s.title.lower(), str(s.document_id))
    )
    return result


async def session_used_version(
    db: AsyncSession,
    session_id: uuid.UUID,
    document_id: uuid.UUID,
    version_number: int,
    viewer: Viewer,
) -> DocumentVersion | None:
    """Version ``version_number`` of the document, only if an answer of this session
    really had it in its context and ``viewer`` may read the document (soft-deleted
    documents included)."""
    used = _session_items(session_id, viewer).where(
        MessageContextItem.document_id == document_id,
        MessageContextItem.version_id == DocumentVersion.id,
    )
    return (
        await db.execute(
            select(DocumentVersion).where(
                and_(
                    DocumentVersion.document_id == document_id,
                    DocumentVersion.number == version_number,
                    used.exists(),
                )
            )
        )
    ).scalar_one_or_none()
