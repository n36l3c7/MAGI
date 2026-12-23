"""Export of a session, or of one answer, as its reader sees it (Markdown here, Word in
``magi.orchestrator.docx``, from the same data).

The export is built from the same reader-filtered queries as the message list and the
sources endpoint (``magi.orchestrator.queries``): an answer withheld from the reader is
one fixed line, a source the reader cannot read is left out without a trace. The TLP in the
header is the strictest over the readable documents in the context of the answers the reader
may see, what was behind them, and every file attached to the questions. With a withheld
answer it is RED, whatever that answer used: the true level would tell the reader something
of documents they may not read, a lower one would be wrong.

Everything written by someone else is untrusted (rule 3): titles and names are escaped
to one line; questions and answers go through ``untrusted_markdown``, which keeps code
blocks intact and escapes, outside them, what could open a heading of the export, a
setext heading, raw HTML or an image; questions are also quoted. Turn headings are
numbered (``## Domanda 3`` / ``## Risposta 3``) and only the export writes headings of
level 1 to 3. The number of queries does not depend on the number of messages.
"""

import re
import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import ColumnElement, select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.models import Attachment, ChatSession, Message, MessageStatus, User
from magi.casper.run_views import StepOut, ToolCallOut, steps_out
from magi.integrations.models import IntegrationSession
from magi.melchior import access
from magi.melchior.export import inline, iso, strictest_tlp, tlp_label
from magi.melchior.models import Collection as DocumentCollection
from magi.melchior.models import Document, DocumentVersion, Tlp
from magi.orchestrator import attachments, queries, runs, tool_provenance
from magi.orchestrator.models import MessageContextItem
from magi.orchestrator.queries import SourceUsage, Viewer

# A session larger than this is refused instead of loaded into memory.
MAX_MESSAGES = 5000

WITHHELD_LINE = "_Answer withheld: it used material you cannot read._"
NO_TLP = "none"

GROUNDING_LABELS = {
    "partial": "Partially based on sources",
    "none": "Not based on sources (model knowledge)",
    "attachments": "Based on the attached files",
}


class TooLarge(Exception):
    """The session has more messages than ``MAX_MESSAGES``."""


class NoSuchAnswer(Exception):
    """The session has no answer with this id."""


@dataclass(frozen=True, slots=True)
class ExportSource:
    label: str
    document_id: uuid.UUID
    title: str
    version: int
    collection: str
    tlp: str
    reasons: tuple[str, ...]


@dataclass(slots=True)
class ExportMessage:
    message: Message
    author: str | None
    withheld: bool = False
    # Names of the files a question carries. Never their content.
    attachments: list[str] = field(default_factory=list)
    sources: list[ExportSource] = field(default_factory=list)
    # Of an answer that called tools.
    steps: list[StepOut] = field(default_factory=list)


@dataclass(slots=True)
class SessionExport:
    chat: ChatSession
    owner: str
    exported_by: str
    exported_at: datetime
    messages: list[ExportMessage]
    tlp: str | None
    # An answer is withheld from the reader: ``tlp`` is then the strictest there is.
    withheld: bool
    # None when sources were not asked for.
    usage: list[SourceUsage] | None


async def _header(
    db: AsyncSession,
    messages: Sequence[Message],
    withheld: Collection[uuid.UUID],
    viewer: queries.Viewer,
) -> str | None:
    """The TLP of the exported ``messages``; None: they used neither documents nor files."""
    if withheld:
        return Tlp.RED.value
    # The questions of a playbook hold text of its incident.
    incident = await db.execute(
        select(IntegrationSession.tlp).where(
            IntegrationSession.session_id.in_({m.session_id for m in messages})
        )
    )
    answers = [m.id for m in messages if m.role == "assistant"]
    attached = await attachments.of_questions(db, [m.id for m in messages if m.role == "user"])
    return strictest_tlp(
        [
            *incident.scalars(),
            *(a.tlp for group in attached.values() for a in group),
            *(await _context_tlps(db, answers, viewer) if answers else ()),
        ]
    )


async def _context_tlps(
    db: AsyncSession, readable_answers: list[uuid.UUID], viewer: queries.Viewer
) -> list[str]:
    """The header's TLP values: every readable document and every attachment behind an
    answer the reader may see, cited or not, also when it reached the answer only through
    the history (an earlier answer that is not in the export)."""
    used = await queries.provenance_of(db, readable_answers)
    files = await attachments.provenance_of(db, readable_answers)
    levels = await attachments.tlps(db, {f for ids in files.values() for f in ids})
    calls = await tool_provenance.of_answers(db, readable_answers)
    results = await tool_provenance.results(db, {c for ids in calls.values() for c in ids}, "")
    return [
        *levels,
        *(r.tlp for r in results.values() if r.tlp is not None),
        *(
            await db.execute(
                select(Document.tlp)
                .where(
                    Document.id.in_({d for ids in used.values() for d in ids}),
                    access.readable_in_sessions(
                        viewer.user_id, include_shared=viewer.include_shared
                    ),
                )
                .distinct()
            )
        ).scalars(),
    ]


async def tlp_of_answer(
    db: AsyncSession, answer_id: uuid.UUID, viewer: queries.Viewer
) -> str | None:
    """The strictest TLP of everything behind one answer the reader may see; None: nothing."""
    return strictest_tlp(await _context_tlps(db, [answer_id], viewer))


async def header_tlp(
    db: AsyncSession, chat: ChatSession, viewer: queries.Viewer
) -> tuple[str | None, bool]:
    """The TLP the export shows in its header for this reader (None: no document or file was
    used), computed by the same rule as ``collect``, and whether an answer is withheld."""
    rows = (
        (
            await db.execute(
                select(Message)
                .where(Message.session_id == chat.id, Message.active)
                .order_by(Message.seq)
                .limit(MAX_MESSAGES + 1)
            )
        )
        .scalars()
        .all()
    )
    if len(rows) > MAX_MESSAGES:
        raise TooLarge
    messages = list(rows)
    withheld = await queries.withheld_answers(db, chat, viewer, messages)
    return await _header(db, messages, withheld, viewer), bool(withheld)


async def collect(
    db: AsyncSession,
    chat: ChatSession,
    owner_name: str,
    viewer: Viewer,
    *,
    exported_by: str,
    exported_at: datetime,
    with_sources: bool,
    answer_id: uuid.UUID | None = None,
) -> SessionExport:
    """The active conversation, or with ``answer_id`` one answer (active or not) and its
    question."""
    which: ColumnElement[bool] = Message.active.expression
    if answer_id is not None:
        seq = (
            await db.execute(
                select(Message.seq).where(
                    Message.id == answer_id,
                    Message.session_id == chat.id,
                    Message.role == "assistant",
                )
            )
        ).scalar_one_or_none()
        if seq is None:
            raise NoSuchAnswer
        which = Message.seq.in_([seq - 1, seq])
    rows = (
        await db.execute(
            select(Message, User.display_name)
            .outerjoin(User, User.id == Message.author_id)
            .where(Message.session_id == chat.id, which)
            .order_by(Message.seq)
            .limit(MAX_MESSAGES + 1)
        )
    ).all()
    if len(rows) > MAX_MESSAGES:
        raise TooLarge
    messages = [m for m, _ in rows]
    withheld = await queries.withheld_answers(db, chat, viewer, messages)
    attached = await attachments.of_questions(db, [m.id for m in messages if m.role == "user"])
    items = [
        ExportMessage(m, name, m.id in withheld, [_file_name(a) for a in attached.get(m.id, [])])
        for m, name in rows
    ]

    readable_answers = [
        i.message.id for i in items if i.message.role == "assistant" and not i.withheld
    ]
    by_message: dict[uuid.UUID, list[ExportSource]] = {}
    if readable_answers:
        cited = (
            await db.execute(
                select(
                    MessageContextItem.message_id,
                    MessageContextItem.label,
                    MessageContextItem.document_id,
                    MessageContextItem.title,
                    MessageContextItem.reasons,
                    DocumentVersion.number,
                    DocumentCollection.name,
                    Document.tlp,
                )
                .join(Document, Document.id == MessageContextItem.document_id)
                .join(DocumentVersion, DocumentVersion.id == MessageContextItem.version_id)
                .join(DocumentCollection, DocumentCollection.id == Document.collection_id)
                .where(
                    MessageContextItem.message_id.in_(readable_answers),
                    MessageContextItem.cited.is_(True),
                    access.readable_in_sessions(
                        viewer.user_id, include_shared=viewer.include_shared
                    ),
                )
                .order_by(MessageContextItem.message_id, MessageContextItem.ordinal)
            )
        ).all()
        seen: set[tuple[uuid.UUID, str]] = set()
        for mid, label, doc_id, title, reasons, number, collection, tlp in cited:
            if (mid, label) in seen:
                continue
            seen.add((mid, label))
            by_message.setdefault(mid, []).append(
                ExportSource(label, doc_id, title, number, collection, tlp, tuple(reasons))
            )
    for item in items:
        sources = by_message.get(item.message.id, [])
        sources.sort(key=lambda s: (int(s.label[1:]) if s.label[1:].isdigit() else 0, s.label))
        item.sources = sources
    states = await runs.load(db, readable_answers)
    shown = await steps_out(db, list(states.values()), viewer, results=False)
    steps = {mid: found for mid, found in zip(states, shown, strict=True)}
    for item in items:
        found = steps.get(item.message.id, [])
        if any(step.calls for step in found):
            item.steps = found

    usage = None
    if with_sources and answer_id is None:
        usage = await queries.session_sources(db, chat.id, viewer)
    return SessionExport(
        chat=chat,
        owner=owner_name,
        exported_by=exported_by,
        exported_at=exported_at,
        messages=items,
        tlp=await _header(db, messages, withheld, viewer),
        withheld=bool(withheld),
        usage=usage,
    )


def _file_name(attachment: Attachment) -> str:
    return attachment.filename + (" (removed)" if attachment.removed else "")


_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_HEADING = re.compile(r"^( {0,3})(#{1,3})(?=[ \t]|$)")
_SETEXT = re.compile(r"^( {0,3})(=+|-+)[ \t]*$")
# A ``<`` that could open a tag, with the backslashes before it: all of them, so that a long
# run of backslashes is tried once and not from each of them.
_HTML_TAG = re.compile(r"(?<!\\)(\\*)<(?=[A-Za-z/!?])")
_TICKS = re.compile(r"`+")
_LEADING_EMPHASIS = re.compile(r"^( {0,3})([_*])(?=\S)")


def _escaped(text: str) -> str:
    """Text outside code: no tag opens (one already escaped is left as it is), no image."""
    text = _HTML_TAG.sub(lambda m: m.group(1) + ("<" if len(m.group(1)) % 2 else "\\<"), text)
    return text.replace("![", "\\![")


def _code_spans(line: str) -> tuple[list[tuple[int, int]], bool]:
    """The inline code spans opened and closed on this line, and whether a run of
    backticks is left that a later line could close."""
    spans: list[tuple[int, int]] = []
    at = 0
    open_run = False
    while found := _TICKS.search(line, at):
        start, end = found.span()
        slashes = start - len(line[:start].rstrip("\\"))
        if slashes % 2:  # an escaped backtick is text; the rest of the run is not
            start += 1
        at = end
        if start == end:
            continue
        for closing in _TICKS.finditer(line, end):
            if len(closing.group()) == end - start:
                spans.append((start, closing.end()))
                at = closing.end()
                break
        else:
            open_run = True
    return spans, open_run


def _neutral_inline(line: str, spans: list[tuple[int, int]]) -> str:
    out: list[str] = []
    at = 0
    for start, end in spans:
        # A pipe could split a table row inside the span: then it is not code.
        if "|" in line[start:end]:
            continue
        out += [_escaped(line[at:start]), line[start:end]]
        at = end
    out.append(_escaped(line[at:]))
    return "".join(out)


def _neutral_line(line: str, *, code_spans: bool) -> str:
    """``code_spans``: what stands in inline code of this line is left as written."""
    line = _HEADING.sub(r"\1\\\2", line)
    line = _SETEXT.sub(r"\1\\\2", line)
    line = _neutral_inline(line, _code_spans(line)[0] if code_spans else [])
    # A line opening with emphasis could pass for one of the export's own italic lines
    # (the withheld placeholder, the metadata).
    return _LEADING_EMPHASIS.sub(r"\1\\\2", line)


def untrusted_markdown(text: str) -> list[str]:
    """Lines of untrusted Markdown that cannot forge the export's structure. Inside
    fenced code blocks nothing is changed; a block left open is closed."""
    out: list[str] = []
    fence: str | None = None
    # An earlier line of the paragraph left backticks open (or holds a link): which ones
    # are code is then not decided by one line, and every tag is escaped.
    unsure = False
    for line in text.splitlines():
        found = _FENCE.match(line)
        if fence is not None:
            out.append(line)
            if (
                found
                and found.group(1)[0] == fence[0]
                and len(found.group(1)) >= len(fence)
                and not found.group(2).strip()
            ):
                fence = None
            continue
        if found and not (found.group(1)[0] == "`" and "`" in found.group(2)):
            fence = found.group(1)
            unsure = False
            out.append(line)
            continue
        # The destination or title of a link may hold a backtick that pairs with nothing.
        linked = "](" in line
        out.append(_neutral_line(line, code_spans=not (unsure or linked)))
        unsure = bool(line.strip()) and (unsure or linked or _code_spans(line)[1])
    if fence is not None:
        out.append(fence)
    return out


def _quote(text: str) -> list[str]:
    """A question as a block quote: it cannot open headings of the export."""
    return [("> " + line).rstrip() for line in untrusted_markdown(text)] or [">"]


_CALL_STATUS = {
    "running": "running",
    "awaiting_confirmation": "waiting for a confirmation",
    "awaiting_answer": "waiting for a reply",
    "approved": "approved",
    "denied": "refused",
    "done": "done",
    "failed": "failed",
    "cancelled": "not carried out",
    "effect_unknown": "whether it had its effect is not known",
}
_DECISIONS = {
    "once": "confirmed by",
    "session": "confirmed for the session by",
    "remembered": "confirmed for the session by",
    "deny": "refused by",
    "answer": "answered by",
}


def call_line(call: ToolCallOut) -> str:
    """A tool call in one line of plain text: never its result."""
    cut_off = call.error == "interrupted" and call.status == "cancelled"
    status = "interrupted" if cut_off else _CALL_STATUS[call.status]
    parts = [f"{call.title or call.tool}: {status}"]
    if call.withheld:
        parts.append("details withheld")
    elif call.question is not None:
        parts.append(call.question.question)
    elif call.summary:
        parts.append(call.summary)
    by = _DECISIONS.get(call.decision or "")
    if by is not None and call.decided_by is not None:
        parts.append(f"{by} {call.decided_by.display_name or 'a deleted user'}")
    elif call.decision == "expired":
        parts.append("nobody decided in time")
    return " · ".join(parts)


def _source_line(s: ExportSource) -> str:
    parts = [
        f"**{inline(s.label)}**",
        inline(s.title),
        f"v{s.version}",
        inline(s.collection),
        tlp_label(s.tlp),
    ]
    if s.reasons:
        parts.append("match: " + ", ".join(inline(r) for r in s.reasons))
    return "- " + " · ".join(parts)


def render(export: SessionExport, *, with_sources: bool) -> str:
    chat = export.chat
    tlp = tlp_label(export.tlp).split(":", 1)[1] if export.tlp else NO_TLP
    out: list[str] = [
        f"# {inline(chat.title)}",
        "",
        f"- Owner: {inline(export.owner)}",
        f"- Model: {inline(chat.model)} ({inline(chat.provider)})",
        f"- Created: {iso(chat.created_at)}",
        f"- Updated: {iso(chat.updated_at)}",
        f"- Exported: {iso(export.exported_at)} by {inline(export.exported_by)}",
        f"- TLP: {tlp}",
        "",
    ]
    turn = 0
    for item in export.messages:
        m = item.message
        if m.role == "user":
            turn += 1
            who = inline(item.author) if item.author else "?"
            out += [f"## Domanda {turn}", "", f"_{who} · {iso(m.created_at)}_", ""]
            out += _quote(m.content) + [""]
            if item.attachments:
                out += ["Allegati:", ""]
                out += [f"- {inline(name)}" for name in item.attachments] + [""]
            continue
        out += [f"## Risposta {turn}", ""]
        if item.withheld:
            out += [WITHHELD_LINE, ""]
            continue
        meta = [iso(m.created_at)]
        if m.model:
            meta.append(f"{inline(m.model)} ({inline(m.provider or '')})")
        if m.input_tokens is not None or m.output_tokens is not None:
            meta.append(f"tokens {m.input_tokens or 0} in / {m.output_tokens or 0} out")
        out += [f"_{' · '.join(meta)}_", ""]
        if m.status == MessageStatus.ERROR.value:
            out += ["_Answer failed" + (f" ({m.error_kind})" if m.error_kind else "") + "._"]
        elif m.status == MessageStatus.CANCELLED.value:
            out += ["_Answer stopped before completion._"]
        elif m.status == MessageStatus.STREAMING.value:
            out += ["_Answer still in progress when exported._"]
        if m.status != MessageStatus.COMPLETE.value:
            out += [""]
        if m.content:
            out += untrusted_markdown(m.content) + [""]
        label = GROUNDING_LABELS.get(m.grounding or "")
        if label:
            out += [f"_{label}_", ""]
        if item.steps:
            out += ["### Passi", ""]
            out += [
                f"- Passo {step.step} · {inline(call_line(call))}"
                for step in item.steps
                for call in step.calls
            ] + [""]
        if with_sources and item.sources:
            out += ["### Fonti", ""] + [_source_line(s) for s in item.sources] + [""]
    if with_sources and export.usage:
        out += ["## Documenti usati", ""]
        for u in export.usage:
            line = f"- {inline(u.title)} — retrieved {u.times_retrieved}, cited {u.times_cited}"
            out.append(line + (" (deleted)" if u.deleted else ""))
        out.append("")
    return "\n".join(out).rstrip("\n") + "\n"
