"""Sources of a session, its collections, the saved context of an answer, the versions
a citation points to, and "save as research".

Everything about a session is readable by whoever may read the session and writable by
its owner only. Material comes back through ``magi.orchestrator.queries``, which applies
the viewer's visibility inside the SQL: a personal document of the owner never reaches
someone else reading a shared session.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal

import anyio.to_thread
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import case, delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import audit, instance_settings, permissions, session_access
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.deps import AuthContext, DbSession, api_error, require
from magi.casper.models import ChatSession, Message, MessageStatus, SessionVisibility
from magi.casper.routes.chat_sessions import private
from magi.casper.routes.documents import DocumentOut, Title, document_out
from magi.casper.schemas import StrictModel
from magi.casper.session_access import require_owner
from magi.integrations.models import IntegrationSession
from magi.melchior import access, entities, entity_queries, extraction, service
from magi.melchior.models import (
    Collection,
    Document,
    DocumentKind,
    DocumentVersion,
    DocumentVisibility,
    Tlp,
)
from magi.orchestrator import attachments, pipeline, queries, store, summary, tool_provenance
from magi.orchestrator.models import (
    SessionCollection,
    SessionSource,
    SourceState,
)
from magi.orchestrator.queries import Viewer

router = APIRouter(tags=["sources"])

# Distinct entities of one answer that are looked up.
MAX_ANSWER_ENTITIES = 1000

Member = Annotated[AuthContext, Depends(require(permissions.SESSIONS_USE))]
Creator = Annotated[AuthContext, Depends(require(permissions.DOCUMENTS_WRITE_OWN))]

SOURCE_AUDIT = {
    SourceState.PINNED.value: AuditAction.SESSION_SOURCE_PINNED,
    SourceState.EXCLUDED.value: AuditAction.SESSION_SOURCE_EXCLUDED,
}


# --- schemas -------------------------------------------------------------------------


class SourceOut(BaseModel):
    document_id: uuid.UUID
    title: str
    deleted: bool
    # Answers whose context held the document, and answers that cited it.
    times_retrieved: int
    times_cited: int
    state: Literal["pinned", "excluded"] | None
    last_used_at: datetime | None
    review_overdue: bool
    last_reviewed_at: datetime | None


class SourceStateBody(StrictModel):
    state: Literal["pinned", "excluded", "none"]


class SourceStateOut(BaseModel):
    document_id: uuid.UUID
    state: Literal["pinned", "excluded"] | None


class CollectionSelection(BaseModel):
    # Empty: every collection the user can use.
    collection_ids: list[uuid.UUID]


class CollectionSelectionBody(StrictModel):
    collection_ids: list[uuid.UUID] = Field(max_length=200)


class ContextItemOut(BaseModel):
    ordinal: int
    label: str
    origin: str
    document_id: uuid.UUID
    version: int
    title: str
    heading_path: str
    content: str
    token_count: int
    reasons: list[str]
    scores: dict[str, Any]
    cited: bool
    # The first step of the answer whose request held it (later than 1: found by a tool).
    step: int = 1
    # State of the document's review now, not when the answer was written.
    review_overdue: bool
    last_reviewed_at: datetime | None


class ContextAttachmentOut(BaseModel):
    """What became of an attachment in the request: ``sent``, ``cut`` (only the beginning
    of its text), ``left_out`` or ``unreadable`` (only its name was sent)."""

    id: uuid.UUID
    filename: str
    kind: Literal["image", "file"]
    tlp: str
    tokens: int
    # Of this question; false: of an older one kept as history.
    current: bool
    status: Literal["sent", "cut", "left_out", "unreadable"]


class AtFieldExcludedOut(BaseModel):
    """A collection left out (``reason: "collection"``; answers saved before reasons
    existed read as such), or the documents of one TLP level left out by the TLP policy
    (``reason: "tlp"``: ``id`` ``tlp:<level>``, ``name`` such as ``TLP:RED``, ``tlp``
    and ``count``, documents the asker could read; shown to the asker only), or an
    attachment of an earlier question left out by its TLP, with the turns built from it
    (``reason: "attachment_tlp"``: its ``id``, file ``name`` and ``tlp``; to the asker only)."""

    id: str
    name: str
    reason: Literal["collection", "tlp", "attachment_tlp", "tool"] = "collection"
    tlp: str | None = None
    count: int | None = None


class SummarySourceOut(BaseModel):
    document_id: uuid.UUID
    version: int
    title: str


class SummaryOut(BaseModel):
    """A summary of older turns, sent to the model in their place. ``text`` was written by
    a model from the conversation: untrusted plain text."""

    id: uuid.UUID
    text: str
    # Answered turns it stands for, and the last answer among them.
    turns: int
    up_to_message_id: uuid.UUID
    provider: str
    model: str
    created_at: datetime
    # Document versions those answers cited, among those the caller may read.
    sources: list[SummarySourceOut]


class SessionSummaryOut(BaseModel):
    # None: no older turn was summarized, or the caller may not read the summary.
    summary: SummaryOut | None


class MessageContextOut(BaseModel):
    message_id: uuid.UUID
    question_message_id: uuid.UUID | None
    # With ``budget_tokens``, None when the answer is withheld from the caller.
    provider: str | None
    model: str | None
    prompt_version: str
    budget_tokens: int | None
    composition: dict[str, Any]
    at_field_excluded: list[AtFieldExcludedOut]
    search_query: str
    created_at: datetime
    items: list[ContextItemOut]
    # Exactly what was sent. Only for whoever asked the question (the block may hold
    # sources hidden from other readers), and only while they can still read every
    # source of it.
    system_prompt: str | None = None
    user_turn: str | None = None
    # True when the asker's saved prompt is held back because one of its sources is no
    # longer readable by them. Always false for other readers (never offered).
    prompt_withheld: bool = False
    # Whether the asker's personal instructions went with the question (their text is in
    # ``system_prompt``). None for anybody else: not even that is theirs to know.
    personal_instructions: bool | None = None
    # The summary of older turns sent with the question; None also when it was made from
    # an answer withheld from the caller.
    summary: SummaryOut | None = None
    # Attachments of the question and of the turns sent as history. Empty when the answer
    # is withheld from the caller.
    attachments: list[ContextAttachmentOut] = Field(default_factory=list)


class UsedVersionOut(BaseModel):
    document_id: uuid.UUID
    title: str
    deleted: bool
    number: int
    content: str
    note: str | None
    created_at: datetime


class SaveAsDocumentBody(StrictModel):
    title: Title
    collection_id: uuid.UUID


# --- helpers -------------------------------------------------------------------------


def _viewer(ctx: AuthContext) -> Viewer:
    return Viewer(ctx.user.id, ctx.has(permissions.DOCUMENTS_READ_SHARED), ctx.narrowed)


def _document_not_found() -> Exception:
    return api_error(status.HTTP_404_NOT_FOUND, "document_not_found", "Document not found")


def _personal(visibility: str) -> bool:
    return visibility == DocumentVisibility.PERSONAL.value


# --- sources -------------------------------------------------------------------------


@router.get("/sessions/{session_id}/sources")
async def list_sources(session_id: uuid.UUID, ctx: Member, db: DbSession) -> list[SourceOut]:
    await session_access.load(db, ctx, session_id)
    viewer = _viewer(ctx)
    usage = await queries.session_sources(db, session_id, viewer)
    reviews = await queries.review_dates(db, [u.document_id for u in usage], viewer)
    today = ctx.now.date()
    return [
        SourceOut(
            document_id=u.document_id,
            title=u.title,
            deleted=u.deleted,
            times_retrieved=u.times_retrieved,
            times_cited=u.times_cited,
            state=u.state,  # type: ignore[arg-type]
            last_used_at=u.last_used_at,
            **reviews.get(u.document_id, queries.NOT_REVIEWED).payload(today),
        )
        for u in usage
    ]


@router.put("/sessions/{session_id}/sources/{document_id}")
async def set_source(
    session_id: uuid.UUID,
    document_id: uuid.UUID,
    body: SourceStateBody,
    ctx: Member,
    db: DbSession,
) -> SourceStateOut:
    chat = (await session_access.load(db, ctx, session_id, lock=True)).chat
    require_owner(chat, ctx)
    include_shared = ctx.has(permissions.DOCUMENTS_READ_SHARED)

    # access: own — pin and exclude state of the caller's own session (require_owner)
    current = (
        await db.execute(
            select(SessionSource).where(
                SessionSource.session_id == chat.id, SessionSource.document_id == document_id
            )
        )
    ).scalar_one_or_none()
    previous = current.state if current is not None else None

    visibility: str
    if body.state == "none":
        # The owner can always clear a row of their own session, whatever happened to
        # the document since. The answer is the same whether a row or a document exists.
        if current is None:
            return SourceStateOut(document_id=document_id, state=None)
        visibility = (
            await db.execute(select(Document.visibility).where(Document.id == document_id))
        ).scalar_one()
    else:
        # Pinning and excluding need a live document the owner can see.
        found = (
            await db.execute(
                select(
                    Document.visibility,
                    access.allowed_for(chat.provider),
                    access.collection_active(),
                )
                .join(Collection, Collection.id == Document.collection_id)
                .where(
                    Document.id == document_id,
                    access.visible_to(ctx.user.id, include_shared=include_shared),
                )
            )
        ).one_or_none()
        if found is None:
            # Not readable by the owner: the same answer whether it exists or not.
            raise _document_not_found()
        visibility = found[0]
        provider_allowed = bool(found[1])
        collection_active = bool(found[2])

    if body.state == "pinned":
        if chat.visibility == SessionVisibility.SHARED.value and _personal(visibility):
            raise api_error(
                status.HTTP_409_CONFLICT,
                "personal_document_in_shared_session",
                "A shared session cannot use personal documents",
            )
        if not provider_allowed:
            raise api_error(
                status.HTTP_409_CONFLICT,
                "provider_not_allowed",
                "The provider of this session is not allowed to read this document",
            )
        if not collection_active:
            raise api_error(
                status.HTTP_409_CONFLICT,
                "collection_archived",
                "The document's collection is archived",
            )
        if previous != SourceState.PINNED.value:
            # Only pins the owner can still read count against the limit.
            pinned = (
                await db.execute(
                    select(func.count())
                    .select_from(SessionSource)
                    .join(Document, Document.id == SessionSource.document_id)
                    .where(
                        SessionSource.session_id == chat.id,
                        SessionSource.state == SourceState.PINNED.value,
                        access.visible_to(ctx.user.id, include_shared=include_shared),
                    )
                )
            ).scalar_one()
            if pinned >= instance_settings.effective().session_max_pinned:
                raise api_error(
                    status.HTTP_409_CONFLICT,
                    "pinned_limit_reached",
                    "This session already has the maximum number of pinned documents",
                )

    new_state: str | None = None if body.state == "none" else body.state
    if new_state != previous:
        if new_state is None:
            # access: own — pin and exclude state of the caller's own session (require_owner)
            await db.execute(
                delete(SessionSource).where(
                    SessionSource.session_id == chat.id, SessionSource.document_id == document_id
                )
            )
            action = AuditAction.SESSION_SOURCE_CLEARED
        else:
            if current is None:
                db.add(
                    SessionSource(
                        session_id=chat.id,
                        document_id=document_id,
                        state=new_state,
                        set_by=ctx.user.id,
                        set_at=ctx.now,
                    )
                )
            else:
                current.state = new_state
                current.set_by = ctx.user.id
                current.set_at = ctx.now
            action = SOURCE_AUDIT[new_state]
        audit.record(
            db,
            ctx.user,
            action,
            AuditTarget.SESSION,
            chat.id,
            {"document_id": str(document_id)},
            at=ctx.now,
            personal=private(chat) or _personal(visibility),
        )
        await db.commit()
    return SourceStateOut(document_id=document_id, state=new_state)  # type: ignore[arg-type]


# --- collections ---------------------------------------------------------------------


async def _selected(db: AsyncSession, session_id: uuid.UUID) -> list[uuid.UUID]:
    rows = (
        await db.execute(
            select(SessionCollection.collection_id).where(
                SessionCollection.session_id == session_id
            )
        )
    ).scalars()
    return sorted(rows, key=str)


@router.get("/sessions/{session_id}/collections")
async def get_collections(session_id: uuid.UUID, ctx: Member, db: DbSession) -> CollectionSelection:
    await session_access.load(db, ctx, session_id)
    return CollectionSelection(collection_ids=await _selected(db, session_id))


@router.put("/sessions/{session_id}/collections")
async def put_collections(
    session_id: uuid.UUID, body: CollectionSelectionBody, ctx: Member, db: DbSession
) -> CollectionSelection:
    chat = (await session_access.load(db, ctx, session_id, lock=True)).chat
    require_owner(chat, ctx)
    wanted = sorted(set(body.collection_ids), key=str)
    before = await _selected(db, chat.id)
    if wanted:
        archived = dict(
            (
                await db.execute(
                    select(Collection.id, Collection.archived_at.is_not(None))
                    .where(Collection.id.in_(wanted))
                    # Share locks: a collection cannot be deleted while being chosen.
                    .with_for_update(read=True)
                )
            ).all()
        )
        if missing := [c for c in wanted if c not in archived]:
            raise api_error(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "collection_not_found",
                f"Unknown collection: {missing[0]}",
            )
        # An archived collection cannot be chosen; one chosen before it was archived may
        # stay in the selection (it is simply left out of retrieval).
        if added := [c for c in wanted if archived[c] and c not in before]:
            raise api_error(
                status.HTTP_409_CONFLICT,
                "collection_archived",
                f"The collection is archived: {added[0]}",
            )
    if before != wanted:
        await db.execute(delete(SessionCollection).where(SessionCollection.session_id == chat.id))
        db.add_all(SessionCollection(session_id=chat.id, collection_id=c) for c in wanted)
        audit.record(
            db,
            ctx.user,
            AuditAction.SESSION_COLLECTIONS_UPDATED,
            AuditTarget.SESSION,
            chat.id,
            {"collection_ids": [str(c) for c in wanted]},
            at=ctx.now,
            personal=private(chat),
        )
        await db.commit()
    return CollectionSelection(collection_ids=wanted)


# --- saved context of an answer ------------------------------------------------------


def _summary_out(found: summary.ReadableSummary | None) -> SummaryOut | None:
    if found is None:
        return None
    return SummaryOut(
        id=found.row.id,
        text=found.row.text,
        turns=found.turns,
        up_to_message_id=found.row.up_to_message_id,
        provider=found.row.provider,
        model=found.row.model,
        created_at=found.row.created_at,
        sources=[
            SummarySourceOut(document_id=s.document_id, version=s.version, title=s.title)
            for s in found.sources
        ],
    )


@router.get("/sessions/{session_id}/summary")
async def get_session_summary(
    session_id: uuid.UUID, ctx: Member, db: DbSession
) -> SessionSummaryOut:
    """The latest summary of older turns the caller may read."""
    chat = (await session_access.load(db, ctx, session_id)).chat
    return SessionSummaryOut(summary=_summary_out(await summary.readable(db, chat, _viewer(ctx))))


@router.get("/messages/{message_id}/context")
async def get_message_context(
    message_id: uuid.UUID, ctx: Member, db: DbSession
) -> MessageContextOut:
    not_found = api_error(status.HTTP_404_NOT_FOUND, "message_not_found", "Message not found")
    session_id = (
        await db.execute(select(Message.session_id).where(Message.id == message_id))
    ).scalar_one_or_none()
    if session_id is None:
        raise not_found
    try:
        chat = (await session_access.load(db, ctx, session_id)).chat
    except HTTPException:
        raise not_found from None
    return (await message_context_out(db, ctx, chat, message_id))[0]


async def message_context_out(
    db: AsyncSession,
    ctx: AuthContext,
    chat: ChatSession,
    message_id: uuid.UUID,
    *,
    step: int | None = None,
) -> tuple[MessageContextOut, list[dict[str, Any]]]:
    """The saved context of an answer as the caller may see it, and the tools declared with
    it. ``step``: with the sources that were in the request of that step only."""
    viewer = _viewer(ctx)
    view = await queries.message_context(db, message_id, viewer)
    if view is None:
        raise api_error(
            status.HTTP_404_NOT_FOUND, "context_not_found", "This message has no saved context"
        )
    saved = view.context
    # The full record (verbatim prompt, saved composition) is for whoever asked the
    # question: the session owner, or the participant who asked it.
    # An answer whose asker is unknown has no full record for anybody.
    asker = (await store.answer_askers(db, [message_id])).get(message_id)
    # Nor for a key narrower than its owner: the composition counts what they could read.
    owner = asker is not None and asker == ctx.user.id and not viewer.narrowed
    # The verbatim prompt holds the full text of every source: withhold it as soon as
    # one of them is no longer readable (made personal by its author, for instance).
    withheld = owner and bool(
        await queries.answers_with_unreadable_sources(db, [message_id], viewer)
    )
    show_prompt = owner and not withheld

    # access: authorized — version ids of the items filtered for the viewer above
    numbers = dict(
        (
            await db.execute(
                select(DocumentVersion.id, DocumentVersion.number).where(
                    DocumentVersion.id.in_([i.version_id for i in view.items])
                )
            )
        ).all()
    )
    reviews = await queries.review_dates(db, [i.document_id for i in view.items], viewer)
    excluded = list(saved.at_field_excluded)
    composition = dict(saved.composition)
    answer = await db.get(Message, message_id)
    hidden = answer is None or bool(await queries.withheld_answers(db, chat, viewer, [answer]))
    readable = await summary.readable(db, chat, viewer, message_id=message_id)
    if not owner or hidden:
        # Reduced to what the viewer could have computed from the items they may read.
        composition = queries.viewer_composition(
            composition,
            view.items,
            answer_withheld=hidden,
            summary_readable=readable is not None,
        )
    # Those of the session's questions, seen by whoever reads it; what became of them in
    # an answer is for whoever may read the answer.
    files = list(saved.attachments)
    if not owner:
        # TLP entries count documents the asker could read: theirs alone.
        excluded = pipeline.collection_entries(excluded)
        ids = [uuid.UUID(e["id"]) for e in excluded]
        listed = await queries.visible_collection_ids(db, ids, viewer)
        excluded = [e for e in excluded if uuid.UUID(e["id"]) in listed]
    out = MessageContextOut(
        message_id=saved.message_id,
        question_message_id=saved.question_message_id,
        provider=None if hidden else saved.provider,
        model=None if hidden else saved.model,
        prompt_version=saved.prompt_version,
        budget_tokens=None if hidden else saved.budget_tokens,
        composition=composition,
        at_field_excluded=[
            AtFieldExcludedOut(
                id=e["id"],
                name=e["name"],
                reason=e.get("reason", "collection"),
                tlp=e.get("tlp"),
                count=e.get("count"),
            )
            for e in excluded
        ],
        search_query=saved.search_query,
        created_at=saved.created_at,
        system_prompt=saved.system_prompt if show_prompt else None,
        user_turn=saved.user_turn if show_prompt else None,
        prompt_withheld=withheld,
        personal_instructions="personal_instructions" in saved.composition if owner else None,
        attachments=[] if hidden else [ContextAttachmentOut.model_validate(a) for a in files],
        summary=_summary_out(readable),
        items=[
            ContextItemOut(
                ordinal=i.ordinal,
                label=i.label,
                origin=i.origin,
                document_id=i.document_id,
                version=numbers[i.version_id],
                title=i.title,
                heading_path=i.heading_path,
                content=i.content,
                token_count=i.token_count,
                reasons=list(i.reasons),
                scores=dict(i.scores),
                cited=i.cited,
                step=i.step,
                **reviews.get(i.document_id, queries.NOT_REVIEWED).payload(ctx.now.date()),
            )
            for i in view.items
            if step is None or i.step <= step
        ],
    )
    return out, list(saved.tools)


# --- entities of an answer -----------------------------------------------------------


class AnswerEntityOut(BaseModel):
    id: uuid.UUID
    type: str
    # As stored (normalised): the text may write it defanged or in another case.
    value: str


class AnswerEntitiesOut(BaseModel):
    message_id: uuid.UUID
    items: list[AnswerEntityOut]


@router.get("/messages/{message_id}/entities")
async def get_message_entities(
    message_id: uuid.UUID, ctx: Member, db: DbSession
) -> AnswerEntitiesOut:
    """Entities written in an answer that are also entities of a document it cites and
    the caller may read now. Nothing for a question or an answer withheld from them, and
    nothing about an entity only unreadable documents hold."""
    not_found = api_error(status.HTTP_404_NOT_FOUND, "message_not_found", "Message not found")
    message = await db.get(Message, message_id)
    if message is None:
        raise not_found
    try:
        found = await session_access.load(db, ctx, message.session_id)
    except HTTPException:
        raise not_found from None
    viewer = _viewer(ctx)
    empty = AnswerEntitiesOut(message_id=message_id, items=[])
    if message.role != "assistant" or await queries.withheld_answers(
        db, found.chat, viewer, [message]
    ):
        return empty
    cited = await queries.message_citations(db, [message_id], viewer)
    documents = sorted({c.document_id for c in cited.get(message_id, [])}, key=str)
    if not documents:
        return empty
    written = entities.unique(await anyio.to_thread.run_sync(entities.extract_all, message.content))
    written = written[:MAX_ANSWER_ENTITIES]
    reader = entity_queries.Reader(viewer.user_id, viewer.include_shared, viewer.narrowed)
    known = await entity_queries.among_documents(db, reader, documents, written)
    return AnswerEntitiesOut(
        message_id=message_id,
        items=[
            AnswerEntityOut(id=known[pair], type=pair[0], value=pair[1])
            for pair in written
            if pair in known
        ],
    )


# --- the version a citation points to ------------------------------------------------


@router.get("/sessions/{session_id}/sources/{document_id}/versions/{number}")
async def get_used_version(
    session_id: uuid.UUID, document_id: uuid.UUID, number: int, ctx: Member, db: DbSession
) -> UsedVersionOut:
    await session_access.load(db, ctx, session_id)
    version = await queries.session_used_version(db, session_id, document_id, number, _viewer(ctx))
    if version is None:
        raise api_error(status.HTTP_404_NOT_FOUND, "version_not_found", "Version not found")
    document = (
        await db.execute(
            select(Document.title, Document.deleted_at).where(
                Document.id == document_id,
                access.readable_in_sessions(
                    ctx.user.id, include_shared=ctx.has(permissions.DOCUMENTS_READ_SHARED)
                ),
            )
        )
    ).one()
    return UsedVersionOut(
        document_id=document_id,
        title=document[0],
        deleted=document[1] is not None,
        number=version.number,
        content=version.content,
        note=version.note,
        created_at=version.created_at,
    )


# --- save as research ----------------------------------------------------------------


def _one_line(text: str) -> str:
    return " ".join(text.split())


@dataclass(frozen=True)
class _Restrictions:
    # Providers allowed by every source still in the transcript; None: no sources.
    providers: set[str] | None
    tlp: str
    left_out: int


_TLP_ORDER = [t.value for t in Tlp]


async def _transcript(
    db: AsyncSession, chat: ChatSession, title: str, viewer: Viewer
) -> tuple[str, _Restrictions]:
    """The transcript, and the restrictions it inherits from the documents its answers
    (and the attachments) were built from. A question and answer whose provenance closure (its
    context and the history it was built on) holds a document the owner can no longer read are
    left out (and a note says so)."""
    messages = list(
        (
            await db.execute(
                select(Message)
                .where(
                    Message.session_id == chat.id,
                    Message.active,
                    Message.status == MessageStatus.COMPLETE.value,
                )
                .order_by(Message.seq)
            )
        ).scalars()
    )
    if not messages:
        raise api_error(
            status.HTTP_409_CONFLICT, "session_empty", "The session has no complete messages yet"
        )
    answers = [m.id for m in messages if m.role == "assistant"]
    # Document ids of the provenance closures, checked for the owner below before any
    # pair is kept; never returned.
    used = await queries.provenance_of(db, answers)
    all_docs = {d for ids in used.values() for d in ids}
    # Current state of every source: who can read it, its effective providers, its TLP.
    readable = access.readable_in_sessions(viewer.user_id, include_shared=viewer.include_shared)
    rows = (
        await db.execute(
            select(
                Document.id,
                Collection.allowed_providers,
                Document.allowed_providers,
                Document.tlp,
                case((readable, True), else_=False),
            )
            .join(Collection, Collection.id == Document.collection_id)
            .where(Document.id.in_(list(all_docs)))
        )
    ).all()
    state = {row[0]: row for row in rows}

    kept: list[Message] = []
    left_out = 0
    for message in messages:
        if message.role == "assistant" and any(
            d not in state or not state[d][4] for d in used.get(message.id, ())
        ):
            left_out += 1
            if kept and kept[-1].role == "user":
                kept.pop()
            continue
        kept.append(message)
    if not kept:
        raise api_error(
            status.HTTP_409_CONFLICT,
            "sources_no_longer_available",
            "Every answer of this session used documents that are no longer available",
        )
    kept_answers = [m.id for m in kept if m.role == "assistant"]
    sources = {d for m in kept_answers for d in used.get(m, ())}
    providers: set[str] | None = None
    tlp = Tlp.AMBER.value
    for doc_id in sources:
        _, collection_list, document_list, doc_tlp, _ = state[doc_id]
        effective = set(collection_list or ())
        if document_list is not None:
            effective &= set(document_list)
        providers = effective if providers is None else providers & effective
        if _TLP_ORDER.index(doc_tlp) > _TLP_ORDER.index(tlp):
            tlp = doc_tlp
    files = await attachments.provenance_of(db, kept_answers)
    for level in await attachments.tlps(db, {f for ids in files.values() for f in ids}):
        if _TLP_ORDER.index(level) > _TLP_ORDER.index(tlp):
            tlp = level
    # The questions of a playbook hold text of its incident.
    incident = (
        await db.execute(
            select(IntegrationSession.tlp).where(IntegrationSession.session_id == chat.id)
        )
    ).scalar_one_or_none()
    if incident is not None and _TLP_ORDER.index(incident) > _TLP_ORDER.index(tlp):
        tlp = incident

    calls = await tool_provenance.of_answers(db, kept_answers)
    results = await tool_provenance.results(db, {c for ids in calls.values() for c in ids}, "")
    for result in results.values():
        if result.providers is not None:
            named = set(result.providers)
            providers = named if providers is None else providers & named
        if result.tlp is not None and _TLP_ORDER.index(result.tlp) > _TLP_ORDER.index(tlp):
            tlp = result.tlp

    cited = await queries.message_citations(db, kept_answers, viewer)
    lines = [f"# {_one_line(title)}", ""]
    if left_out:
        lines += [
            f"> Note: {left_out} question(s) and answer(s) of the session were left out "
            "because they used documents that are no longer available.",
            "",
        ]
    round_number = 0
    answer_round: dict[uuid.UUID, int] = {}
    for message in kept:
        if message.role == "user":
            round_number += 1
            lines += [f"## Question {round_number}", "", message.content, ""]
        else:
            answer_round[message.id] = round_number
            lines += [f"### Answer {round_number}", "", message.content, ""]

    listed: dict[tuple[uuid.UUID, int], tuple[str, list[str]]] = {}
    for message_id in kept_answers:
        for source in cited.get(message_id, []):
            entry = listed.setdefault((source.document_id, source.version), (source.title, []))
            entry[1].append(f"{source.label} in answer {answer_round[message_id]}")
    if listed:
        lines += ["## Sources", ""]
        lines += [
            f"- {_one_line(name)}, version {version} ({', '.join(labels)})"
            for (_, version), (name, labels) in listed.items()
        ]
        lines.append("")
    return "\n".join(lines), _Restrictions(providers, tlp, left_out)


@router.post("/sessions/{session_id}/save-as-document", status_code=status.HTTP_201_CREATED)
async def save_as_document(
    session_id: uuid.UUID,
    body: SaveAsDocumentBody,
    ctx: Member,
    _creator: Creator,
    db: DbSession,
) -> DocumentOut:
    """An explicit request, never automatic: a personal ``research`` document with the
    transcript of the session and the sources its answers cited."""
    chat = (await session_access.load(db, ctx, session_id, lock=True)).chat
    require_owner(chat, ctx)
    try:
        collection = await service.get_open_collection(db, body.collection_id)
    except service.MelchiorError as exc:
        raise api_error(exc.status_code, exc.code, exc.message) from None
    transcript, limits = await _transcript(db, chat, body.title, _viewer(ctx))
    content = service.normalize_content(transcript)
    if len(content) > extraction.MAX_TEXT_CHARS:
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "transcript_too_large",
            "The session is too long to be saved as one document",
        )
    # The new document never opens up what its sources restricted: providers allowed by
    # every source (within the target collection's list) and the strictest TLP.
    allowed: list[str] | None = None
    if limits.providers is not None:
        allowed = sorted(limits.providers & set(collection.allowed_providers))
        if not allowed:
            raise api_error(
                status.HTTP_409_CONFLICT,
                "collection_too_open",
                "No provider allowed by the session's sources is allowed by this collection",
            )
    doc = Document(
        collection_id=collection.id,
        author_id=ctx.user.id,
        title=body.title,
        kind=DocumentKind.NATIVE.value,
        doc_type="research",
        tags=[],
        tlp=limits.tlp,
        visibility=DocumentVisibility.PERSONAL.value,
        allowed_providers=allowed,
    )
    db.add(doc)
    await db.flush()
    await service.save_content(db, doc, content=content, user_id=ctx.user.id, initial=True)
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
            "folder_id": None,
            "source_session_id": str(chat.id),
            "allowed_providers": allowed,
            "tlp": limits.tlp,
            "turns_left_out": limits.left_out,
        },
        at=ctx.now,
        personal=True,
    )
    audit.record(
        db,
        ctx.user,
        AuditAction.SESSION_SAVED_AS_DOCUMENT,
        AuditTarget.SESSION,
        chat.id,
        {"document_id": str(doc.id)},
        at=ctx.now,
        personal=True,
    )
    await db.commit()
    return await document_out(db, ctx, doc.id)
