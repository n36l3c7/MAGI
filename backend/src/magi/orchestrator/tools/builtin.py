"""The tools MAGI comes with.

Reading ones look for documents exactly as the question itself does: as the person who has
the answer written, with the visibility filter and the AT Field inside each query, within
the collections chosen for the session, without the documents excluded from it. A document
that does not exist, one the runner may not read and one the provider may not receive get
the same answer.
"""

import re
import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from magi.casper import audit, permissions
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.models import User
from magi.db import get_sessionmaker
from magi.melchior import access, entities, entity_queries, rerank
from magi.melchior.models import Collection, Document, DocumentVersion, Entity
from magi.melchior.search import SearchRequest
from magi.orchestrator import pipeline, runs
from magi.orchestrator.context import Passage
from magi.orchestrator.models import (
    SessionCollection,
    SessionSource,
    SessionVerdict,
    Severity,
    SourceState,
    ToolKind,
    Verdict,
)
from magi.orchestrator.pipeline import TurnInput
from magi.orchestrator.tools import (
    BUILTIN,
    Tool,
    ToolContext,
    ToolFailed,
    ToolOutput,
    ToolPassage,
    ToolScope,
    registry,
)

SEARCH = "search_knowledge"
READ = "read_document"
LOOKUP = "lookup_entity"
ASK = "ask_user"
VERDICT = "set_verdict"

SEARCH_LIMIT = 8
SEARCH_MAX = 20
READ_CHARS = 6000
READ_MAX_CHARS = 20_000
LOOKUP_DOCUMENTS = 20
SECTIONS_NAMED = 40

NOT_AVAILABLE = "No such document, or it is not available in this conversation."


# --- what the session allows -----------------------------------------------------------


async def _session_scope(
    db: AsyncSession, inp: TurnInput
) -> tuple[list[uuid.UUID], list[uuid.UUID], list[uuid.UUID]]:
    """(chosen collections, pinned documents, excluded documents) of the session."""
    chosen = await db.execute(
        select(SessionCollection.collection_id).where(
            SessionCollection.session_id == inp.session_id
        )
    )
    # access: own — pin and exclude state of the session; ids that only narrow the filtered
    # queries below
    states = await db.execute(
        select(SessionSource.document_id, SessionSource.state).where(
            SessionSource.session_id == inp.session_id
        )
    )
    rows = states.all()
    return (
        list(chosen.scalars()),
        [d for d, state in rows if state == SourceState.PINNED.value],
        [d for d, state in rows if state == SourceState.EXCLUDED.value],
    )


def _available(
    inp: TurnInput,
    chosen: Sequence[uuid.UUID],
    pinned: Sequence[uuid.UUID],
    excluded: Sequence[uuid.UUID],
) -> list[ColumnElement[bool]]:
    """The documents a question of this session could use. Requires ``Collection`` joined."""
    wanted = [
        access.visible_to(
            inp.asker_id, include_shared=inp.include_shared, include_own_personal=inp.own_personal
        ),
        access.collection_active(),
        access.allowed_for(inp.provider_id),
        Document.id.not_in(list(excluded)),
    ]
    if chosen:
        wanted.append(Document.collection_id.in_(chosen) | Document.id.in_(list(pinned)))
    return wanted


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's'}"


# --- search_knowledge ------------------------------------------------------------------


async def _search(ctx: ToolContext, args: dict[str, Any]) -> ToolOutput:
    inp, query = ctx.inp, str(args["query"]).strip()
    if not query:
        raise ToolFailed("invalid_arguments", "The query is empty.")
    limit = int(args.get("limit", SEARCH_LIMIT))
    vector, warnings = await pipeline.embed_query(query)
    async with get_sessionmaker()() as db:
        chosen, pinned, excluded = await _session_scope(db, inp)
        hits = await pipeline._search(
            db,
            inp,
            SearchRequest(
                query=query,
                collection_ids=chosen or None,
                provider_id=inp.provider_id,
                exclude_document_ids=excluded,
                limit=rerank.candidates(limit),
                include_own_personal=inp.own_personal,
            ),
            vector,
            warnings,
        )
        texts = await pipeline._chunk_texts(db, inp, [h.chunk_id for h in hits])
        versions = await _version_numbers(db, inp, {h.version_id for h in hits})
    ranked = await rerank.rerank(query, hits, limit)
    found = pipeline.passages(ranked.hits, texts)[:limit]
    documents = len({p.document_id for p in found})
    summary = (
        f"{_count(len(found), 'passage')} in {_count(documents, 'document')}"
        if found
        else "Nothing found"
    )
    if warnings:
        summary += " (search by meaning unavailable)"
    return ToolOutput(
        text="" if found else "Nothing found for this query.",
        passages=[
            ToolPassage(
                p,
                {
                    "document_id": str(p.document_id),
                    "version": str(versions.get(p.version_id, "")),
                    "reason": ",".join(p.reasons),
                    "score": f"{p.score:.4f}",
                },
            )
            for p in found
        ],
        summary=summary,
    )


async def _version_numbers(
    db: AsyncSession, inp: TurnInput, version_ids: set[uuid.UUID]
) -> dict[uuid.UUID, int]:
    rows = await db.execute(
        select(DocumentVersion.id, DocumentVersion.number)
        .join(Document, Document.id == DocumentVersion.document_id)
        .where(
            DocumentVersion.id.in_(version_ids),
            access.visible_to(
                inp.asker_id,
                include_shared=inp.include_shared,
                include_own_personal=inp.own_personal,
            ),
        )
    )
    return {version_id: number for version_id, number in rows.all()}


# --- read_document ---------------------------------------------------------------------

_HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$")
_CODE = re.compile(r"^ {0,3}(```|~~~)")


def headings(text: str) -> list[tuple[int, int, str]]:
    """(offset, level, title) of the Markdown headings outside code blocks."""
    found: list[tuple[int, int, str]] = []
    offset, fence = 0, ""
    for line in text.splitlines(keepends=True):
        if mark := _CODE.match(line):
            if not fence:
                fence = mark.group(1)
            elif mark.group(1) == fence:
                fence = ""
        elif not fence and (heading := _HEADING.match(line.rstrip("\r\n"))):
            found.append((offset, len(heading.group(1)), heading.group(2).strip()))
        offset += len(line)
    return found


def section_of(text: str, wanted: str) -> tuple[int, int, str] | None:
    """(start, end, title) of the section named ``wanted``: up to the next heading of the
    same level or above. The exact title first, then one that contains it. ``wanted`` may be
    a path as the search shows it (``A > B``): its last part counts."""
    name = " ".join(wanted.split(">")[-1].split()).casefold()
    if not name:
        return None
    marks = headings(text)
    titles = [" ".join(title.split()).casefold() for _, _, title in marks]
    index = next((i for i, t in enumerate(titles) if t == name), None)
    if index is None:
        index = next((i for i, t in enumerate(titles) if name in t), None)
    if index is None:
        return None
    start, level, title = marks[index]
    end = next((at for at, lv, _ in marks[index + 1 :] if lv <= level), len(text))
    return start, end, title


async def _read(ctx: ToolContext, args: dict[str, Any]) -> ToolOutput:
    try:
        document_id = uuid.UUID(str(args["document_id"]).strip())
    except ValueError:
        raise ToolFailed("not_found", NOT_AVAILABLE) from None
    inp = ctx.inp
    async with get_sessionmaker()() as db:
        chosen, pinned, excluded = await _session_scope(db, inp)
        row = (
            await db.execute(
                select(
                    Document.title,
                    Document.collection_id,
                    DocumentVersion.id,
                    DocumentVersion.number,
                    DocumentVersion.content,
                )
                .join(Collection, Collection.id == Document.collection_id)
                .join(DocumentVersion, DocumentVersion.id == Document.current_version_id)
                .where(Document.id == document_id, *_available(inp, chosen, pinned, excluded))
            )
        ).one_or_none()
    if row is None:
        raise ToolFailed("not_found", NOT_AVAILABLE)
    text, first, last, heading = row.content, 0, len(row.content), ""
    if wanted := str(args.get("section") or "").strip():
        found = section_of(text, wanted)
        if found is None:
            names = [title for _, _, title in headings(text)]
            listed = "\n".join(f"- {t}" for t in names[:SECTIONS_NAMED]) or "(it has no headings)"
            return ToolOutput(
                text=f"The document has no section with that name. Its sections:\n{listed}",
                document_ids=frozenset({document_id}),
                versions={document_id: row.id},
                summary="Section not found",
            )
        first, last, heading = found
    start = min(first + int(args.get("offset", 0)), last)
    end = min(start + int(args.get("max_chars", READ_CHARS)), last)
    passage = Passage(
        document_id=document_id,
        version_id=row.id,
        collection_id=row.collection_id,
        title=row.title,
        text=text[start:end],
        heading_path=heading,
    )
    if not passage.text:
        return ToolOutput(
            text="There is no text at that position.",
            document_ids=frozenset({document_id}),
            versions={document_id: row.id},
            summary="No text at that position",
        )
    return ToolOutput(
        passages=[
            ToolPassage(
                passage,
                {
                    "document_id": str(document_id),
                    "version": str(row.number),
                    "characters": f"{start - first}-{end - first} of {last - first}",
                },
                partial=end < last,
            )
        ],
        summary=f"Version {row.number}, characters {start - first}-{end - first} of {last - first}",
    )


# --- lookup_entity ---------------------------------------------------------------------


async def _lookup(ctx: ToolContext, args: dict[str, Any]) -> ToolOutput:
    inp, raw = ctx.inp, str(args["value"])
    wanted = args.get("type")
    kinds = [str(wanted)] if wanted else list(entities.ENTITY_TYPES)
    pairs = [(k, v) for k in kinds if (v := entities.normalize(k, raw)) is not None]
    if not pairs:
        raise ToolFailed("invalid_arguments", "The value is not an indicator of a known type.")
    async with get_sessionmaker()() as db:
        chosen, pinned, excluded = await _session_scope(db, inp)
        # Vocabulary ids: they only narrow the filtered query below
        ids = [
            await entity_queries.entity_id_of(db, entity_type, value)
            for entity_type, value in pairs
        ]
        holding = entity_queries.effective(
            entity_queries.Reader(inp.asker_id, inp.include_shared), entity_ids=ids
        )
        rows = (
            await db.execute(
                select(
                    Entity.type,
                    Entity.value,
                    Document.id,
                    Document.title,
                    Document.current_version_id,
                    Document.doc_type,
                    Document.updated_at,
                    holding.c.occurrences,
                )
                .select_from(holding)
                .join(Entity, Entity.id == holding.c.entity_id)
                .join(Document, Document.id == holding.c.document_id)
                .join(Collection, Collection.id == Document.collection_id)
                .where(*_available(inp, chosen, pinned, excluded))
                .order_by(Entity.type, Document.updated_at.desc(), Document.id)
                .limit(LOOKUP_DOCUMENTS + 1)
            )
        ).all()
    if not rows:
        return ToolOutput(
            text="No available document mentions this indicator.", summary="Not found in documents"
        )
    shown = rows[:LOOKUP_DOCUMENTS]
    lines = []
    for row in shown:
        times = "added by hand" if row.occurrences is None else _count(row.occurrences, "mention")
        lines.append(
            f"- {row.type} {row.value}: document {row.id}, title {row.title!r}, type "
            f"{row.doc_type}, updated {row.updated_at.date().isoformat()}, {times}"
        )
    if len(rows) > len(shown):
        lines.append(f"- more documents mention it: only the latest {len(shown)} are listed")
    documents = {row.id for row in shown}
    return ToolOutput(
        text="Documents that mention it:\n" + "\n".join(lines),
        document_ids=frozenset(documents),
        versions={r.id: r.current_version_id for r in shown if r.current_version_id is not None},
        summary=f"In {_count(len(documents), 'document')}",
    )


# --- set_verdict -----------------------------------------------------------------------


async def _set_verdict(ctx: ToolContext, args: dict[str, Any]) -> ToolOutput:
    row = SessionVerdict(
        session_id=ctx.inp.session_id,
        message_id=ctx.message_id,
        step=ctx.step,
        verdict=str(args["verdict"]),
        confidence=int(args["confidence"]),
        severity=str(args["severity"]),
        set_by=ctx.inp.asker_id,
        created_at=ctx.now,
    )
    async with get_sessionmaker()() as db:
        db.add(row)
        audit.record(
            db,
            await db.get(User, ctx.inp.asker_id),
            AuditAction.VERDICT_SET,
            AuditTarget.SESSION,
            ctx.inp.session_id,
            {
                "message_id": str(ctx.message_id),
                "verdict": row.verdict,
                "confidence": row.confidence,
                "severity": row.severity,
            },
            at=ctx.now,
            personal=not ctx.inp.session_shared,
            api_key_public_id=ctx.inp.api_key.public_id if ctx.inp.api_key else None,
        )
        await db.flush()
        stands = await runs.current_verdict(db, ctx.inp.session_id)
        await db.commit()
    said = f"{row.verdict}, confidence {row.confidence}%, severity {row.severity}"
    text = f"Verdict recorded: {said}."
    if stands is not None and stands.message_id is None:
        text += (
            f" A person set the verdict of the conversation while you were working: "
            f"{stands.verdict}, severity {stands.severity}. Theirs stands."
        )
    return ToolOutput(text=text, summary=said)


# --- definitions -----------------------------------------------------------------------


def _object(properties: dict[str, Any], *required: str) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


TOOLS: tuple[Tool, ...] = (
    Tool(
        name=SEARCH,
        title="Search the knowledge base",
        description=(
            "Search the team's knowledge base (manuals, runbooks, incident reports, research) "
            "by meaning and by exact match. Use it when the material you have does not answer "
            "the question, with other words or one aspect at a time. Exact values such as "
            "addresses, hashes, host names and CVE ids are matched literally."
        ),
        parameters=_object(
            {
                "query": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 1000,
                    "description": "What to look for.",
                },
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": SEARCH_MAX,
                    "description": f"Passages to return, {SEARCH_LIMIT} by default.",
                },
            },
            "query",
        ),
        kind=ToolKind.READ,
        permission=permissions.SESSIONS_USE,
        handler=_search,
    ),
    Tool(
        name=READ,
        title="Read a document",
        description=(
            "Read a document of the knowledge base, when a passage is not enough. Give the "
            "document_id shown by another tool, and either the name of a section or a position."
        ),
        parameters=_object(
            {
                "document_id": {"type": "string", "maxLength": 64},
                "section": {
                    "type": "string",
                    "maxLength": 500,
                    "description": "Title of the section to read. The whole document if left out.",
                },
                "offset": {
                    "type": "integer",
                    "minimum": 0,
                    "description": "First character to read, from the beginning of the section "
                    "or of the document.",
                },
                "max_chars": {
                    "type": "integer",
                    "minimum": 200,
                    "maximum": READ_MAX_CHARS,
                    "description": f"Characters to read, {READ_CHARS} by default.",
                },
            },
            "document_id",
        ),
        kind=ToolKind.READ,
        permission=permissions.SESSIONS_USE,
        handler=_read,
    ),
    Tool(
        name=LOOKUP,
        title="Look up an indicator",
        description=(
            "List the documents of the knowledge base that mention an indicator: an IP "
            "address, domain, URL, email address, file hash, file name, CVE id, ASN or MITRE "
            "ATT&CK technique."
        ),
        parameters=_object(
            {
                "value": {"type": "string", "minLength": 1, "maxLength": 2048},
                "type": {
                    "type": "string",
                    "enum": list(entities.ENTITY_TYPES),
                    "description": "Its type, when it could be more than one.",
                },
            },
            "value",
        ),
        kind=ToolKind.READ,
        permission=permissions.SESSIONS_USE,
        handler=_lookup,
    ),
    Tool(
        name=ASK,
        title="Ask a person",
        description=(
            "Ask the people in the conversation something only they can tell or decide, and "
            "wait for the reply. Use it only when the answer depends on it. Give two to four "
            "options; they can also reply with a text of their own."
        ),
        parameters=_object(
            {
                "question": {"type": "string", "minLength": 1, "maxLength": 1000},
                "options": {
                    "type": "array",
                    "minItems": 2,
                    "maxItems": 4,
                    "items": {"type": "string", "minLength": 1, "maxLength": 200},
                },
            },
            "question",
            "options",
        ),
        kind=ToolKind.INTERACTION,
        permission=permissions.SESSIONS_USE,
        handler=None,
    ),
    Tool(
        name=VERDICT,
        title="Set the verdict",
        description=(
            "Record your verdict on the alert or incident this conversation is about, once the "
            "analysis supports it; call it again if it changes. Do not use it for questions "
            "that are not about an alert or an incident."
        ),
        parameters=_object(
            {
                "verdict": {"type": "string", "enum": [v.value for v in Verdict]},
                "confidence": {
                    "type": "integer",
                    "minimum": 0,
                    "maximum": 100,
                    "description": "How sure you are, in percent.",
                },
                "severity": {"type": "string", "enum": [s.value for s in Severity]},
            },
            "verdict",
            "confidence",
            "severity",
        ),
        kind=ToolKind.INTERACTION,
        permission=permissions.SESSIONS_USE,
        handler=_set_verdict,
    ),
)


class _BuiltIn:
    id = BUILTIN

    async def tools(self, db: AsyncSession, scope: ToolScope | None) -> Sequence[Tool]:
        return TOOLS


# Imported by the package itself, before any other source can register.
registry.register(_BuiltIn())
