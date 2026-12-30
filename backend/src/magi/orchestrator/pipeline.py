"""The pipeline of one answer: search, AT Field, context, second barrier, save.

Each step that touches the database runs in a short transaction of its own; none is
held open while the embedding model or the provider works. Retrieval always acts with
the identity and permissions of whoever asks (the session owner or a participant), so a
participant never gets material they may not read; settings of the session (chosen
collections, pins, exclusions) are the owner's.
"""

import logging
import re
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import and_, any_, case, exists, func, literal, not_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar import catalog, tlp_policy
from magi.balthasar.provider_config import ResolvedProvider
from magi.balthasar.registry import ProviderLease
from magi.balthasar.types import ContextItem, ReasoningLevel
from magi.casper import api_keys, instance_settings, permissions
from magi.casper.api_keys import KeyRef
from magi.casper.models import ChatSession, Message, Role, SessionVisibility, User
from magi.casper.session_access import Level, at_least, effective_level, raw_level, readable_by
from magi.db import get_sessionmaker
from magi.melchior import access, rerank
from magi.melchior.embedding import EmbeddingModelMismatch, get_runner, verify_model
from magi.melchior.models import (
    Chunk,
    Collection,
    Document,
    DocumentVersion,
    DocumentVisibility,
    Tlp,
    VersionChunk,
)
from magi.melchior.search import MAX_CONTEXT_LIMIT, SearchHit, SearchRequest, search
from magi.orchestrator import attachments, context, prompt, store, tool_provenance
from magi.orchestrator.context import Assembly, AttachedFile, Passage, PinnedDocument
from magi.orchestrator.history import Pair, collect_pairs, estimate_tokens
from magi.orchestrator.models import (
    MessageContext,
    MessageContextItem,
    MessageProvenance,
    SessionCollection,
    SessionSource,
    SessionSummary,
    SourceState,
)
from magi.orchestrator.queries import (
    NOT_REVIEWED,
    ReviewDates,
    Viewer,
    answers_with_unreadable_sources,
    provenance_of,
    visible_collection_ids,
)

if TYPE_CHECKING:
    from magi.orchestrator.tools import Tool

log = logging.getLogger(__name__)

# Waiting longer than this for the provider's model list falls back to the configured cap.
MODEL_INFO_TIMEOUT_SECONDS = 5.0
MIN_BUDGET_TOKENS = 256
WARNING_SEMANTIC_UNAVAILABLE = {
    "code": "semantic_unavailable",
    "message": "Search by meaning is unavailable; only exact and entity matches were used",
}
_WORD = re.compile(r"\w+")
# Reasons of AT Field exclusion entries.
EXCLUDED_COLLECTION = "collection"
EXCLUDED_TLP = "tlp"
EXCLUDED_TOOL = "tool"
# TLP levels, most restricted first (the order of the report).
TLP_SEVERITY = (
    Tlp.RED.value,
    Tlp.AMBER_STRICT.value,
    Tlp.AMBER.value,
    Tlp.GREEN.value,
    Tlp.CLEAR.value,
)


@dataclass(frozen=True, slots=True)
class PastMessage:
    id: uuid.UUID
    role: str
    content: str
    status: str
    # Questions: display name of who asked.
    asker: str = ""
    seq: int = 0


@dataclass(frozen=True, slots=True)
class TurnInput:
    """Everything the pipeline needs, captured when the question was accepted."""

    session_id: uuid.UUID
    owner_id: uuid.UUID
    # Who asks: the owner, or a participant with write access. Every access decision
    # on documents uses this identity.
    asker_id: uuid.UUID
    # The asker's ``documents.read_shared``.
    include_shared: bool
    provider_id: str
    model: str
    max_tokens: int
    question: str
    question_message_id: uuid.UUID
    previous: Sequence[PastMessage] = ()
    # A shared session never uses personal documents, not even the owner's.
    session_shared: bool = False
    # The session's model knowledge switch when the question was accepted.
    model_knowledge: bool = True
    # Suggest follow-up questions after the answer (instance and session switches).
    suggestions: bool = False
    # The API key the question was asked with: it narrows the asker's permissions.
    api_key: KeyRef | None = None
    # The instructions the session took from its template.
    instructions: str = ""
    # Display name of who asks, shown to the model (``prompt.asker_line``).
    asker_name: str = ""
    # ``ChatSession.acknowledged_authors``; None: the owner.
    acknowledged_authors: Sequence[uuid.UUID] | None = None
    # ``ChatSession.owner_transferred_at``: older answers are not the owner's own.
    owner_since: datetime | None = None
    # The attachments of the question.
    attachment_ids: tuple[uuid.UUID, ...] = ()
    # Kind of the provider, and whether the model reads images (None: unknown): which images
    # may go with the request.
    provider_kind: str = ""
    vision: bool | None = None
    # ``auto``, ``it`` or ``en``, resolved from the session, the asker and the instance.
    answer_language: str = "auto"
    # The asker's own preferences.
    personal_instructions: str = ""
    # How much the session asks to reason (only of a model that can).
    reasoning: ReasoningLevel = "off"
    # Fewer steps than the settings allow, asked for with the question.
    max_steps: int | None = None
    # The session is one a playbook started, whoever asks.
    of_playbook: bool = False

    @property
    def unattended(self) -> bool:
        """A playbook asks: nobody has chosen to be here, nor may be looking."""
        return self.api_key is not None and self.api_key.acting is not None

    @property
    def own_personal(self) -> bool:
        """Whether the asker's personal documents may be used. Never where others read the
        answers: a shared session, and one of the integration, whoever its service user is."""
        return not (self.session_shared or self.of_playbook or self.unattended)

    @property
    def asked_by_owner(self) -> bool:
        return self.asker_id == self.owner_id


@dataclass(slots=True)
class Retrieval:
    search_query: str
    warnings: list[dict[str, str]] = field(default_factory=list)
    # AT Field exclusions (see ``_at_field_excluded`` for the entry shape).
    at_field_excluded: list[dict[str, Any]] = field(default_factory=list)
    # Names of the excluded collections the asker may see: the only ones the prompt names.
    at_field_named: list[str] = field(default_factory=list)
    pinned: list[PinnedDocument] = field(default_factory=list)
    retrieved: list[Passage] = field(default_factory=list)
    pairs: list[Pair] = field(default_factory=list)
    # The summary sent in place of the turns before ``pairs``.
    summary: context.Summary | None = None
    # Provenance closure of each answer in ``pairs`` or in ``summary`` (see
    # ``queries.provenance_of``).
    history_provenance: dict[uuid.UUID, set[uuid.UUID]] = field(default_factory=dict)
    dropped: dict[str, int] = field(default_factory=dict)
    # Attachments of the question, and of older questions by answer.
    files: list[AttachedFile] = field(default_factory=list)
    history_files: dict[uuid.UUID, list[AttachedFile]] = field(default_factory=dict)
    max_images: int = 0
    # Closure of attachments of each answer in ``pairs`` or in ``summary``.
    history_attachments: dict[uuid.UUID, set[uuid.UUID]] = field(default_factory=dict)
    # The same for tool results with restrictions of their own (``tool_provenance``).
    history_calls: dict[uuid.UUID, set[uuid.UUID]] = field(default_factory=dict)
    # The tools declared to the model, and the tokens kept for them (also once it turned out
    # that the model cannot use them: the rest of the context stays the same).
    tools: tuple["Tool", ...] = ()
    tool_tokens: int = 0


class AskerRevoked(Exception):
    """The asker may no longer ask in the session (read fresh before sending)."""


@dataclass(slots=True)
class PreparedContext:
    input: TurnInput
    retrieval: Retrieval
    assembly: Assembly
    # A resumed answer: every document recorded behind it before it was interrupted.
    earlier: frozenset[uuid.UUID] = frozenset()

    @property
    def provenance(self) -> frozenset[uuid.UUID]:
        """Every document whose text reaches the model with this request: the reference
        items, and the provenance of each earlier answer actually sent, as it was or
        within the summary. Who may read the answer is decided on this, never on the items
        alone."""
        ids = {item.passage.document_id for item in self.assembly.items} | self.earlier
        for message_id in self.assembly.past_answer_ids:
            ids |= self.retrieval.history_provenance.get(message_id, set())
        return frozenset(ids)

    @property
    def attachments(self) -> frozenset[uuid.UUID]:
        """Every attachment whose content may reach the model with this request: those of the
        question, whether they fit or not, and the closure of each earlier answer sent."""
        ids = set(self.input.attachment_ids)
        for message_id in self.assembly.past_answer_ids:
            ids |= self.retrieval.history_attachments.get(message_id, set())
        return frozenset(ids)

    @property
    def past_calls(self) -> frozenset[uuid.UUID]:
        """The tool results with restrictions of their own behind the earlier answers sent."""
        ids: set[uuid.UUID] = set()
        for message_id in self.assembly.past_answer_ids:
            ids |= self.retrieval.history_calls.get(message_id, set())
        return frozenset(ids)


@dataclass(frozen=True, slots=True)
class DocumentAccess:
    collection_id: uuid.UUID
    # Effective allowed providers (collection ∩ document ∩ the providers the TLP policy
    # admits for the document's level); empty when not visible or when the collection
    # is archived.
    effective: frozenset[str]
    # The collection is archived (its documents are out of every answer).
    archived: bool = False


# --- query and embedding -------------------------------------------------------------


def search_query(question: str, previous: Sequence[PastMessage], followup_words: int) -> str:
    """The question; a short follow-up also carries the previous question."""
    if len(_WORD.findall(question)) >= followup_words:
        return question
    for message in reversed(previous):
        if message.role == "user" and message.status == "complete":
            return f"{message.content}\n{question}"
    return question


async def embed_query(query: str) -> tuple[list[float] | None, list[dict[str, str]]]:
    """The query embedding, computed outside any transaction. ``None`` with a warning
    when the model is unavailable or does not match the index; ``None`` without one
    when nothing was ever embedded."""
    try:
        runner = get_runner()
        async with get_sessionmaker()() as db:
            recorded = await verify_model(db, runner.model_name, runner.dimension)
        if not recorded:
            return None, []
        return await runner.embed_query(query), []
    except EmbeddingModelMismatch:
        log.warning("Embedding model mismatch: semantic search skipped for this answer")
    except Exception as exc:
        log.warning("Query embedding failed (%s): semantic search skipped", type(exc).__name__)
    return None, [dict(WARNING_SEMANTIC_UNAVAILABLE)]


async def reads_images(config: ResolvedProvider, model: str) -> bool | None:
    """Whether the model reads images, as far as the provider says."""
    info = await catalog.describe(config, model, seconds=MODEL_INFO_TIMEOUT_SECONDS)
    return info.vision if info is not None else None


async def context_budget(lease: ProviderLease, model: str, max_tokens: int) -> int:
    """The model's context window minus the answer and a safety margin, capped."""
    settings = instance_settings.effective()
    cap = settings.context_token_budget
    info = await catalog.describe(lease.config, model, seconds=MODEL_INFO_TIMEOUT_SECONDS)
    window = info.context_window if info is not None else None
    if not window:
        return cap
    return max(MIN_BUDGET_TOKENS, min(cap, window - max_tokens - settings.context_safety_margin))


# --- access read fresh ---------------------------------------------------------------


async def fresh_access(
    db: AsyncSession,
    user_id: uuid.UUID,
    include_shared: bool,
    document_ids: Iterable[uuid.UUID],
    *,
    include_own_personal: bool = True,
) -> dict[uuid.UUID, DocumentAccess]:
    """One query: collection, effective providers (the lists and the TLP policy, read in
    the same statement), visibility and whether the collection is archived, for every
    document."""
    ids = list(set(document_ids))
    if not ids:
        return {}
    predicate = access.visible_to(
        user_id, include_shared=include_shared, include_own_personal=include_own_personal
    )
    visible = case((predicate, True), else_=False)
    rows = (
        await db.execute(
            select(
                Document.id,
                Document.collection_id,
                Collection.allowed_providers,
                Document.allowed_providers,
                access.tlp_allowed_providers(),
                visible,
                ~access.collection_active(),
            )
            .join(Collection, Collection.id == Document.collection_id)
            .where(Document.id.in_(ids))
        )
    ).all()
    result: dict[uuid.UUID, DocumentAccess] = {}
    for (
        doc_id,
        collection_id,
        collection_list,
        document_list,
        tlp_list,
        is_visible,
        archived,
    ) in rows:
        effective = set(collection_list or ())
        if document_list is not None:
            effective &= set(document_list)
        effective &= set(tlp_list or ())
        usable = is_visible and not archived
        result[doc_id] = DocumentAccess(
            collection_id, frozenset(effective) if usable else frozenset(), bool(archived)
        )
    return result


async def _current_permissions(
    db: AsyncSession, user_id: uuid.UUID, api_key: KeyRef | None
) -> frozenset[str] | None:
    """The user's current permissions, narrowed to the API key they asked with; ``None``
    if the account is gone or disabled, or the key may not be used any more."""
    if api_key is not None:
        caller = await api_keys.current(db, api_key.id, datetime.now(UTC))
        if caller is None or api_key.acting is None:
            return None if caller is None else caller.permissions
        return await api_keys.acting_permissions(db, caller, api_key.acting)
    row = (
        await db.execute(
            select(Role.permissions)
            .join(User, User.role_id == Role.id)
            .where(User.id == user_id, User.is_active.is_(True))
        )
    ).first()
    return None if row is None else permissions.effective(row[0])


async def _recorded_contexts(db: AsyncSession, message_ids: Sequence[uuid.UUID]) -> set[uuid.UUID]:
    if not message_ids:
        return set()
    # access: internal — which answers have a saved context; ids only, never returned
    rows = await db.execute(
        select(MessageContext.message_id).where(MessageContext.message_id.in_(list(message_ids)))
    )
    return set(rows.scalars())


async def _history_documents(
    db: AsyncSession, message_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, set[uuid.UUID]]:
    """Provenance closure of history answers (their own sources and those of the history
    they were built on); checked by ``fresh_access`` next."""
    return await provenance_of(db, message_ids)


def _visible(inp: TurnInput) -> Any:
    return access.visible_to(
        inp.asker_id, include_shared=inp.include_shared, include_own_personal=inp.own_personal
    )


def _allowed(entry: DocumentAccess | None, provider_id: str) -> bool:
    return entry is not None and provider_id in entry.effective


# --- retrieval -----------------------------------------------------------------------


async def _at_field_excluded(
    db: AsyncSession, inp: TurnInput, chosen: list[uuid.UUID]
) -> list[dict[str, Any]]:
    """What the AT Field leaves out for the session's provider, in two kinds of entry.

    ``{"id", "name", "reason": "collection"}``: chosen collections (or, with none
    chosen, the collections holding a document the asker can see) whose list does not
    allow the provider. Archived collections are out of retrieval altogether and are not
    reported.

    ``{"id": "tlp:<level>", "name": "TLP:<LEVEL>", "reason": "tlp", "tlp": <level>,
    "count": n}``: per TLP level, how many documents the asker can read (in the chosen
    collections, active ones) the lists allow but the TLP policy does not. Counts only:
    never a title; documents the asker cannot read are never counted."""
    stmt = select(Collection.id, Collection.name).where(
        ~(literal(inp.provider_id) == any_(Collection.allowed_providers)),
        access.collection_active(),
    )
    if chosen:
        stmt = stmt.where(Collection.id.in_(chosen))
    else:
        stmt = stmt.where(
            exists().where(
                Document.collection_id == Collection.id,
                _visible(inp),
            )
        )
    rows = (await db.execute(stmt.order_by(Collection.name))).all()
    entries: list[dict[str, Any]] = [
        {"id": str(row[0]), "name": row[1], "reason": EXCLUDED_COLLECTION} for row in rows
    ]
    tlp_stmt = (
        select(Document.tlp, func.count())
        .join(Collection, Collection.id == Document.collection_id)
        .where(
            _visible(inp),
            access.collection_active(),
            access.lists_allow(inp.provider_id),
            ~access.tlp_allows(inp.provider_id),
        )
        .group_by(Document.tlp)
    )
    if chosen:
        tlp_stmt = tlp_stmt.where(Document.collection_id.in_(chosen))
    counts = dict((await db.execute(tlp_stmt)).all())
    for level in TLP_SEVERITY:
        if counts.get(level):
            entries.append(
                {
                    "id": f"tlp:{level}",
                    "name": tlp_policy.LEVEL_LABELS[level],
                    "reason": EXCLUDED_TLP,
                    "tlp": level,
                    "count": int(counts[level]),
                }
            )
    return entries


def collection_entries(excluded: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The collection entries of an AT Field report (saved before the reasons existed:
    no ``reason``)."""
    return [e for e in excluded if e.get("reason", EXCLUDED_COLLECTION) == EXCLUDED_COLLECTION]


async def _named_for_asker(
    db: AsyncSession, inp: TurnInput, excluded: list[dict[str, Any]]
) -> list[str]:
    """Names of the excluded collections holding a live shared document. A collection
    holding only personal documents (the asker's own included) is never named to the
    model: the name would reveal that they exist."""
    collections = collection_entries(excluded)
    if not collections:
        return []
    ids = [uuid.UUID(e["id"]) for e in collections]
    visible = await visible_collection_ids(
        db, ids, Viewer(inp.asker_id, inp.include_shared), shared_only=True
    )
    return [e["name"] for e in collections if uuid.UUID(e["id"]) in visible]


async def _load_pinned(
    db: AsyncSession, inp: TurnInput, pinned_ids: list[uuid.UUID]
) -> dict[uuid.UUID, Passage]:
    """Whole current version of each pinned document still visible and allowed."""
    if not pinned_ids:
        return {}
    rows = (
        await db.execute(
            select(
                Document.id,
                Document.current_version_id,
                Document.collection_id,
                Document.title,
                DocumentVersion.content,
            )
            .join(Collection, Collection.id == Document.collection_id)
            .join(DocumentVersion, DocumentVersion.id == Document.current_version_id)
            .where(
                Document.id.in_(pinned_ids),
                Document.current_version_id.is_not(None),
                _visible(inp),
                access.collection_active(),
                access.allowed_for(inp.provider_id),
            )
        )
    ).all()
    return {
        row[0]: Passage(
            document_id=row[0],
            version_id=row[1],  # type: ignore[arg-type]  # joined on: never NULL
            collection_id=row[2],
            title=row[3],
            text=row[4],
        )
        for row in rows
    }


async def _chunk_texts(
    db: AsyncSession, inp: TurnInput, chunk_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, tuple[str, int]]:
    """Chunk id -> (content, ordinal in the current version), filter applied again."""
    ids = list(set(chunk_ids))
    if not ids:
        return {}
    rows = (
        await db.execute(
            select(Chunk.id, Chunk.content, func.min(VersionChunk.ordinal))
            .join(Document, Document.id == Chunk.document_id)
            .join(Collection, Collection.id == Document.collection_id)
            .join(
                VersionChunk,
                and_(
                    VersionChunk.chunk_id == Chunk.id,
                    VersionChunk.version_id == Document.current_version_id,
                ),
            )
            .where(
                Chunk.id.in_(ids),
                _visible(inp),
                access.collection_active(),
                access.allowed_for(inp.provider_id),
            )
            .group_by(Chunk.id, Chunk.content)
        )
    ).all()
    return {row[0]: (row[1], int(row[2])) for row in rows}


async def _first_chunks(
    db: AsyncSession, inp: TurnInput, document_ids: list[uuid.UUID], limit: int
) -> list[Passage]:
    """The first ``limit`` chunks of each document's current version (document order)."""
    if not document_ids:
        return []
    rows = (
        await db.execute(
            select(
                Chunk.id,
                Chunk.content,
                Chunk.heading_path,
                VersionChunk.ordinal,
                Document.id,
                Document.current_version_id,
                Document.collection_id,
                Document.title,
            )
            .join(Document, Document.id == Chunk.document_id)
            .join(Collection, Collection.id == Document.collection_id)
            .join(
                VersionChunk,
                and_(
                    VersionChunk.chunk_id == Chunk.id,
                    VersionChunk.version_id == Document.current_version_id,
                ),
            )
            .where(
                Document.id.in_(document_ids),
                VersionChunk.ordinal < limit,
                _visible(inp),
                access.collection_active(),
                access.allowed_for(inp.provider_id),
            )
            .order_by(Document.id, VersionChunk.ordinal)
        )
    ).all()
    return [
        Passage(
            document_id=row[4],
            version_id=row[5],  # type: ignore[arg-type]  # joined on: never NULL
            collection_id=row[6],
            title=row[7],
            text=row[1],
            chunk_id=row[0],
            ordinal=int(row[3]),
            heading_path=row[2],
        )
        for row in rows
    ]


async def _search(
    db: AsyncSession,
    inp: TurnInput,
    request: SearchRequest,
    vector: list[float] | None,
    warnings: list[dict[str, str]],
) -> list[SearchHit]:
    try:
        return await search(
            db,
            request,
            user_id=inp.asker_id,
            include_shared=inp.include_shared,
            semantic=vector is not None,
            query_vector=vector,
        )
    except EmbeddingModelMismatch:
        # The recorded model changed since the query was embedded: degrade, do not fail.
        if WARNING_SEMANTIC_UNAVAILABLE not in warnings:
            warnings.append(dict(WARNING_SEMANTIC_UNAVAILABLE))
        return await search(
            db, request, user_id=inp.asker_id, include_shared=inp.include_shared, semantic=False
        )


def passages(hits: Sequence[SearchHit], texts: dict[uuid.UUID, tuple[str, int]]) -> list[Passage]:
    found_passages: list[Passage] = []
    reranked = any(hit.rerank_score is not None for hit in hits)
    for position, hit in enumerate(hits):
        found = texts.get(hit.chunk_id)
        if found is None:
            continue
        found_passages.append(
            Passage(
                document_id=hit.document_id,
                version_id=hit.version_id,
                collection_id=hit.collection_id,
                title=hit.title,
                text=found[0],
                chunk_id=hit.chunk_id,
                ordinal=found[1],
                heading_path=hit.heading_path,
                reasons=tuple(hit.reasons),
                scores={
                    **hit.scores,
                    **({} if hit.rerank_score is None else {"rerank_score": hit.rerank_score}),
                },
                score=hit.score,
                rank=position if reranked else 0,
            )
        )
    return found_passages


@dataclass(frozen=True, slots=True)
class HistoryCheck:
    """Which earlier answers may go into this request, whole or summarized."""

    # Why an answer may not (a ``DROP_HISTORY_*`` key).
    refused: dict[uuid.UUID, str]
    # Provenance closure of the others.
    provenance: dict[uuid.UUID, set[uuid.UUID]]
    # Their closure of attachments.
    attachments: dict[uuid.UUID, set[uuid.UUID]] = field(default_factory=dict)
    # Attachments the provider may not receive, behind the refused ones.
    blocked: set[uuid.UUID] = field(default_factory=set)
    # Tool results with restrictions of their own, behind the admitted ones.
    calls: dict[uuid.UUID, set[uuid.UUID]] = field(default_factory=dict)
    # The tools (title by name) whose result the provider may not receive, behind the
    # refused ones.
    blocked_tools: dict[str, str] = field(default_factory=dict)


async def check_history(
    db: AsyncSession, inp: TurnInput, answer_ids: Sequence[uuid.UUID]
) -> HistoryCheck:
    """The one rule for earlier answers, whether sent as they are, summarized, or already
    part of a stored summary. Refused: an answer with no saved context (what it was built
    from is unknown), one withheld from the asker, and one whose sources (its provenance
    closure) are archived or may not reach this provider, read fresh; and one built from an
    attachment whose TLP does not allow this provider."""
    refused: dict[uuid.UUID, str] = {}
    recorded = await _recorded_contexts(db, answer_ids)
    for answer in answer_ids:
        if answer not in recorded:
            refused[answer] = context.DROP_HISTORY_NO_CONTEXT
    # Fail closed: an answer withheld from the asker when they read the session never
    # reaches the model as their history, and neither does the question it answered. The
    # rule of ``list_messages``: a participant is checked on every answer (personal
    # documents acknowledged at sharing aside); the owner on the answers others asked.
    candidates = [a for a in answer_ids if a not in refused]
    acknowledged = inp.acknowledged_authors
    if inp.asked_by_owner:
        askers = await store.answer_askers(db, candidates)
        earlier: set[uuid.UUID] = set()
        if inp.owner_since is not None:
            found = await db.execute(
                select(Message.id).where(
                    Message.id.in_(candidates), Message.created_at <= inp.owner_since
                )
            )
            earlier = set(found.scalars())
        candidates = [a for a in candidates if askers.get(a) != inp.owner_id or a in earlier]
    for answer in await answers_with_unreadable_sources(
        db,
        candidates,
        Viewer(inp.asker_id, inp.include_shared),
        acknowledged_authors=(inp.owner_id,) if acknowledged is None else acknowledged,
    ):
        refused[answer] = context.DROP_HISTORY_UNREADABLE
    used = await _history_documents(db, [a for a in answer_ids if a not in refused])
    docs = await fresh_access(
        db,
        inp.asker_id,
        inp.include_shared,
        {d for ids in used.values() for d in ids},
        include_own_personal=inp.own_personal,
    )
    for answer in answer_ids:
        if answer in refused:
            continue
        sources = [docs.get(d) for d in used.get(answer, ())]
        if any(e and e.archived for e in sources):
            refused[answer] = context.DROP_HISTORY_ARCHIVED
        elif not all(_allowed(e, inp.provider_id) for e in sources):
            refused[answer] = context.DROP_HISTORY_AT_FIELD
    files = await attachments.provenance_of(db, [a for a in answer_ids if a not in refused])
    wanted = {f for ids in files.values() for f in ids}
    blocked = wanted - await attachments.allowed(db, inp.session_id, wanted, inp.provider_id)
    for answer, ids in files.items():
        if ids & blocked:
            refused[answer] = context.DROP_HISTORY_ATTACHMENT
    calls = await tool_provenance.of_answers(db, [a for a in answer_ids if a not in refused])
    results = await tool_provenance.results(
        db, {c for ids in calls.values() for c in ids}, inp.provider_id
    )
    blocked_tools: dict[str, str] = {}
    for answer, ids in calls.items():
        kept_out = [results[c] for c in ids if c in results and not results[c].allowed]
        if kept_out or ids - results.keys():
            refused[answer] = context.DROP_HISTORY_AT_FIELD
            blocked_tools |= {r.tool: r.title for r in kept_out}
    admitted = [a for a in answer_ids if a not in refused]
    return HistoryCheck(
        refused,
        {a: set(used.get(a, ())) for a in admitted},
        {a: files[a] for a in admitted if a in files},
        blocked,
        {a: calls[a] for a in admitted if a in calls},
        blocked_tools,
    )


def apply_history(result: Retrieval, pairs: Sequence[Pair], check: HistoryCheck) -> None:
    """Keep the admitted pairs in ``result`` and count the others by reason."""
    result.pairs = [p for p in pairs if p.answer_id in check.provenance]
    result.history_provenance = dict(check.provenance)
    result.history_attachments = dict(check.attachments)
    result.history_calls = dict(check.calls)
    for reason in (
        context.DROP_HISTORY_NO_CONTEXT,
        context.DROP_HISTORY_UNREADABLE,
        context.DROP_HISTORY_ARCHIVED,
        context.DROP_HISTORY_AT_FIELD,
        context.DROP_HISTORY_ATTACHMENT,
    ):
        result.dropped[reason] = sum(
            1 for p in pairs if p.answer_id is not None and check.refused.get(p.answer_id) == reason
        )


async def retrieve(
    inp: TurnInput,
    query: str,
    vector: list[float] | None,
    warnings: list[dict[str, str]],
) -> Retrieval:
    """Search, pinned documents, AT Field report and history filter, in one transaction;
    then, outside it, the optional second stage of the search."""
    settings = instance_settings.effective()
    result = Retrieval(search_query=query, warnings=warnings)
    async with get_sessionmaker()() as db:
        chosen = list(
            (
                await db.execute(
                    select(SessionCollection.collection_id).where(
                        SessionCollection.session_id == inp.session_id
                    )
                )
            ).scalars()
        )
        # access: own — pin and exclude state of the session, set by its owner; every
        # pinned document is loaded again through access predicates for the asker
        sources = (
            await db.execute(
                select(SessionSource.document_id, SessionSource.state)
                .where(SessionSource.session_id == inp.session_id)
                .order_by(SessionSource.set_at, SessionSource.document_id)
            )
        ).all()
        pinned_ids = [d for d, state in sources if state == SourceState.PINNED.value]
        excluded_ids = [d for d, state in sources if state == SourceState.EXCLUDED.value]

        result.at_field_excluded = await _at_field_excluded(db, inp, chosen)
        result.at_field_named = await _named_for_asker(db, inp, result.at_field_excluded)

        main_hits = await _search(
            db,
            inp,
            SearchRequest(
                query=query,
                collection_ids=chosen or None,
                provider_id=inp.provider_id,
                exclude_document_ids=[*excluded_ids, *pinned_ids],
                limit=rerank.candidates(settings.context_retrieved_limit),
                include_own_personal=inp.own_personal,
            ),
            vector,
            warnings,
        )
        wholes = await _load_pinned(db, inp, pinned_ids)
        pinned_hits: list[SearchHit] = []
        if wholes:
            pinned_hits = await _search(
                db,
                inp,
                SearchRequest(
                    query=query,
                    provider_id=inp.provider_id,
                    document_ids=list(wholes),
                    limit=min(MAX_CONTEXT_LIMIT, settings.context_pinned_chunks * len(wholes)),
                    include_own_personal=inp.own_personal,
                ),
                vector,
                warnings,
            )
        texts = await _chunk_texts(db, inp, [h.chunk_id for h in [*main_hits, *pinned_hits]])

        fallback: dict[uuid.UUID, list[Passage]] = {}
        for passage in passages(pinned_hits, texts):
            bucket = fallback.setdefault(passage.document_id, [])
            if len(bucket) < settings.context_pinned_chunks:
                bucket.append(passage)
        # A pinned document no chunk of which matches the question: its first chunks.
        unmatched = [d for d in wholes if d not in fallback]
        for passage in await _first_chunks(db, inp, unmatched, settings.context_pinned_chunks):
            fallback.setdefault(passage.document_id, []).append(passage)
        result.pinned = [
            PinnedDocument(wholes[d], tuple(fallback.get(d, ()))) for d in pinned_ids if d in wholes
        ]
        missing = [d for d in pinned_ids if d not in wholes]
        if inp.asked_by_owner:
            personal = 0
            if missing and not inp.own_personal:
                # The owner's personal pins are kept but ignored while the session is
                # shared.
                # access: own — a count of the asking owner's own personal pins
                personal = int(
                    (
                        await db.execute(
                            select(func.count()).where(
                                Document.id.in_(missing),
                                Document.author_id == inp.owner_id,
                                Document.visibility == DocumentVisibility.PERSONAL.value,
                            )
                        )
                    ).scalar_one()
                )
            result.dropped[context.DROP_PINNED_PERSONAL] = personal
            result.dropped[context.DROP_PINNED_UNAVAILABLE] = len(missing) - personal
        else:
            # The pins are the owner's: how many of them the participant cannot use would
            # tell them about documents they may not see (personal ones included).
            result.dropped[context.DROP_PINNED_PERSONAL] = 0
            result.dropped[context.DROP_PINNED_UNAVAILABLE] = 0

        # History, decided for the asker and this provider.
        pairs = [p for p in collect_pairs(inp.previous) if p.answer_id is not None]
        answer_ids = [p.answer_id for p in pairs if p.answer_id is not None]
        check = await check_history(db, inp, answer_ids)
        apply_history(result, pairs, check)
        # Said openly: the files behind the turns that the provider may not receive.
        result.at_field_excluded += attachments.tlp_entries(
            await attachments.names(db, check.blocked)
        )
        result.at_field_excluded += tool_entries(check.blocked_tools)
        loaded = await attachments.load(
            db,
            question_id=inp.question_message_id,
            answer_ids=[p.answer_id for p in result.pairs if p.answer_id is not None],
            provider_kind=inp.provider_kind,
            model=inp.model,
            vision=inp.vision,
            budget=settings.context_token_budget,
        )
        result.files, result.history_files = loaded.files, loaded.history
        result.max_images = loaded.max_images
    ranked = await rerank.rerank(query, main_hits, settings.context_retrieved_limit)
    result.retrieved = passages(ranked.hits, texts)
    return result


def tool_entries(blocked: Mapping[str, str]) -> list[dict[str, Any]]:
    """Entries of the AT Field report for tools whose results were left out: ``{"id":
    "tool:<name>", "name": <title>, "reason": "tool"}``. For whoever asked alone."""
    return [
        {"id": f"tool:{name}", "name": title or name, "reason": EXCLUDED_TOOL}
        for name, title in sorted(blocked.items())
    ]


def assemble(inp: TurnInput, retrieval: Retrieval, budget: int) -> Assembly:
    settings = instance_settings.effective()
    assembly = context.assemble(
        budget=budget,
        question=inp.question,
        pinned=retrieval.pinned,
        retrieved=retrieval.retrieved,
        pairs=retrieval.pairs,
        history_cap=max(0, settings.chat_history_token_budget - estimate_tokens(inp.question)),
        dropped=retrieval.dropped,
        model_knowledge=inp.model_knowledge,
        at_field_excluded=retrieval.at_field_named,
        summary=retrieval.summary,
        template_instructions=inp.instructions,
        answer_language=inp.answer_language,
        personal_instructions=inp.personal_instructions,
        asker=inp.asker_name,
        files=retrieval.files,
        history_files=retrieval.history_files,
        max_images=retrieval.max_images,
        tools=bool(retrieval.tools),
        tool_tokens=retrieval.tool_tokens,
    )
    assembly.composition["warnings"] = [w["code"] for w in retrieval.warnings]
    return assembly


# --- second barrier ------------------------------------------------------------------


async def _tlp_of_incident(session_id: uuid.UUID) -> str | None:
    """Asked for in the other system now. The source of its tools needs this module."""
    from magi.integrations import nik

    return await nik.tlp_of_session(session_id)


async def second_barrier(
    inp: TurnInput,
    assembly: Assembly,
    document_ids: Iterable[uuid.UUID] = (),
    call_ids: Iterable[uuid.UUID] = (),
) -> list[ContextItem]:
    """``barrier`` for a step of the answer itself: the reference items, the history pairs
    and the answers behind the summary; and what its tools returned so far, by the documents
    behind it and the calls."""
    return await barrier(
        inp,
        {item.passage.document_id for item in assembly.items} | set(document_ids),
        assembly.past_answer_ids,
        inp.attachment_ids,
        call_ids,
    )


async def _require_asker(db: AsyncSession, inp: TurnInput) -> frozenset[str] | None:
    """The asker's permissions now (None: the account is gone). ``AskerRevoked`` when the
    key is not valid any more, or a participant may not ask in the session any more."""
    granted = await _current_permissions(db, inp.asker_id, inp.api_key)
    if inp.api_key is not None and granted is None:
        raise AskerRevoked
    if not inp.asked_by_owner:
        await _require_write(db, inp, granted)
    return granted


async def _require_write(db: AsyncSession, inp: TurnInput, granted: frozenset[str] | None) -> None:
    raw = (
        await db.execute(
            select(raw_level(inp.asker_id)).where(
                ChatSession.id == inp.session_id, readable_by(inp.asker_id)
            )
        )
    ).scalar_one_or_none()
    level = Level.NONE if raw is None or granted is None else effective_level(raw, granted)
    if not at_least(level, Level.WRITE):
        raise AskerRevoked


async def as_of_now(db: AsyncSession, inp: TurnInput) -> tuple[TurnInput, frozenset[str]]:
    """``inp`` with the rights the asker has now, never wider than when they asked, and
    their permissions: what a tool runs with. ``AskerRevoked`` when they (the owner too) may
    not ask in the session any more."""
    granted = await _require_asker(db, inp)
    if granted is None or permissions.SESSIONS_USE not in granted:
        raise AskerRevoked
    await _require_write(db, inp, granted)
    visibility = (
        await db.execute(select(ChatSession.visibility).where(ChatSession.id == inp.session_id))
    ).scalar_one_or_none()
    return (
        replace(
            inp,
            include_shared=inp.include_shared and permissions.DOCUMENTS_READ_SHARED in granted,
            session_shared=inp.session_shared or visibility != SessionVisibility.PRIVATE.value,
        ),
        granted,
    )


async def barrier(
    inp: TurnInput,
    document_ids: Iterable[uuid.UUID],
    answer_ids: Sequence[uuid.UUID],
    attachment_ids: Iterable[uuid.UUID] = (),
    call_ids: Iterable[uuid.UUID] = (),
) -> list[ContextItem]:
    """Re-read, immediately before sending, every document whose material is in a request
    made for this turn (``document_ids``, and the provenance of ``answer_ids``): deleted,
    visible to the asker with their current permissions, and the effective allowed
    providers, and whether the session is shared now (then no personal document
    qualifies). The same goes for the attachments (``attachment_ids``, and those behind
    ``answer_ids``) and for tool results with restrictions of their own (``call_ids``, and
    those behind ``answer_ids``): their TLP against the provider as it is now. Nothing carried from
    retrieval is trusted. The result feeds the AT Field
    check inside ``dispatch``.

    The asker must still be allowed to ask in the session (the owner, or the ``write``
    level with ``sessions.collaborate``), read fresh, and the API key they asked with must
    still be valid: ``AskerRevoked`` otherwise."""
    doc_ids = set(document_ids)
    # A session about an incident of another system: its questions hold text of the incident,
    # whose TLP is checked like that of any material. No transaction is open meanwhile.
    incident = await _tlp_of_incident(inp.session_id)
    items: list[ContextItem] = []
    async with get_sessionmaker()() as db:
        granted = await _require_asker(db, inp)
        if incident is not None:
            admitted_now = access.tlp_allows(inp.provider_id, literal(incident))
            passes = (await db.execute(select(admitted_now))).scalar_one()
            items.append(
                ContextItem("incident:nik", frozenset({inp.provider_id} if passes else ()))
            )
        history = await _history_documents(db, answer_ids)
        for ids in history.values():
            doc_ids |= ids
        file_ids = set(attachment_ids)
        for ids in (await attachments.provenance_of(db, answer_ids)).values():
            file_ids |= ids
        admitted = await attachments.allowed(db, inp.session_id, file_ids, inp.provider_id)
        items += [
            ContextItem(
                "attachments",
                frozenset({inp.provider_id}) if file_id in admitted else frozenset(),
                attachment_id=str(file_id),
            )
            for file_id in sorted(file_ids, key=str)
        ]
        calls = set(call_ids)
        for ids in (await tool_provenance.of_answers(db, answer_ids)).values():
            calls |= ids
        results = await tool_provenance.results(db, calls, inp.provider_id)
        for call_id in sorted(calls, key=str):
            found = results.get(call_id)
            passes = found is not None and found.allowed
            items.append(
                ContextItem(
                    f"tool:{found.tool if found is not None else 'unknown'}",
                    frozenset({inp.provider_id}) if passes else frozenset(),
                )
            )
        if not doc_ids:
            return items
        include_shared = granted is not None and permissions.DOCUMENTS_READ_SHARED in granted
        visibility = (
            await db.execute(select(ChatSession.visibility).where(ChatSession.id == inp.session_id))
        ).scalar_one_or_none()
        shared_now = visibility != SessionVisibility.PRIVATE.value
        docs = await fresh_access(
            db,
            inp.asker_id,
            include_shared,
            doc_ids,
            include_own_personal=inp.own_personal and not shared_now,
        )
    for doc_id in sorted(doc_ids, key=str):
        entry = docs.get(doc_id)
        allowed = entry.effective if entry is not None and granted is not None else frozenset()
        collection = str(entry.collection_id) if entry is not None else "unknown"
        items.append(ContextItem(collection, allowed, str(doc_id)))
    return items


# --- saving --------------------------------------------------------------------------


async def add_context(
    db: AsyncSession,
    prepared: PreparedContext,
    message_id: uuid.UUID,
    cited: Sequence[str],
) -> None:
    """Add the context and its items to ``db`` (the caller's transaction). A document purged
    with its author while the answer was written leaves no text here: not its items, nor
    the prompt that quotes it. Its provenance row stays, and keeps the answer withheld."""
    inp, assembly = prepared.input, prepared.assembly
    summary_id = assembly.summary.id if assembly.summary is not None else None
    if summary_id is not None:
        # The same deletion takes the summaries first, then the documents.
        # access: internal — whether it still exists; nothing is read
        summary_id = (
            await db.execute(
                select(SessionSummary.id)
                .where(SessionSummary.id == summary_id)
                .with_for_update(read=True, key_share=True)
            )
        ).scalar_one_or_none()
    wanted = {item.passage.document_id for item in assembly.items}
    # Locked until the commit: a deletion waits, and then finds what is saved here.
    # access: internal — ids of the documents the model was given; nothing is read
    held = await db.execute(
        select(Document.id)
        .where(Document.id.in_(wanted), not_(access.emptied_document()))
        .order_by(Document.id)
        .with_for_update(read=True, key_share=True)
    )
    kept = set(held.scalars())
    db.add(
        MessageContext(
            message_id=message_id,
            question_message_id=inp.question_message_id,
            provider=inp.provider_id,
            model=inp.model,
            prompt_version=prompt.PROMPT_VERSION,
            budget_tokens=assembly.budget,
            composition=assembly.composition,
            at_field_excluded=prepared.retrieval.at_field_excluded,
            attachments=[file.record() for file in assembly.files],
            search_query=prepared.retrieval.search_query,
            system_prompt=assembly.system,
            user_turn=assembly.user_turn if kept == wanted else "",
            summary_id=summary_id,
            tools=[tool.declaration() for tool in prepared.retrieval.tools],
        )
    )
    await attachments.save_statuses(
        db, inp.question_message_id, {f.file.id: f.status for f in assembly.files if f.current}
    )
    cited_set = set(cited)
    db.add_all(
        MessageContextItem(
            message_id=message_id,
            ordinal=item.ordinal,
            label=item.label,
            origin=item.origin,
            document_id=item.passage.document_id,
            version_id=item.passage.version_id,
            chunk_id=item.passage.chunk_id,
            title=item.passage.title,
            heading_path=item.passage.heading_path,
            content=item.content,
            token_count=item.token_count,
            reasons=list(item.passage.reasons),
            scores=dict(item.passage.scores),
            cited=item.label in cited_set,
            step=item.step,
        )
        for item in assembly.items
        if item.passage.document_id in kept
    )


async def add_provenance(
    db: AsyncSession, message_id: uuid.UUID, document_ids: Iterable[uuid.UUID]
) -> None:
    """Record the provenance closure of an answer (the caller's transaction), beside what is
    recorded already."""
    if ids := sorted(set(document_ids), key=str):
        await db.execute(
            # access: internal — records what an answer is made of; nothing is read
            insert(MessageProvenance)
            .values([{"message_id": message_id, "document_id": d} for d in ids])
            .on_conflict_do_nothing()
        )


def citations(
    assembly: Assembly, cited: Sequence[str], reviews: Mapping[uuid.UUID, ReviewDates], today: date
) -> list[dict[str, Any]]:
    """One entry per cited label, in label order. ``reviews``: ``queries.review_dates``."""
    first: dict[str, context.Item] = {}
    for item in assembly.items:
        first.setdefault(item.label, item)
    return [
        {
            "label": label,
            "document_id": str(first[label].passage.document_id),
            "version_id": str(first[label].passage.version_id),
            "title": first[label].passage.title,
            "heading_path": first[label].passage.heading_path,
            **reviews.get(first[label].passage.document_id, NOT_REVIEWED).payload(today),
        }
        for label in sorted(set(cited) & set(first), key=lambda lb: int(lb[1:]))
    ]
