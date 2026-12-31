"""ORM models for session sources and collections, and the saved context of answers."""

import enum
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

import magi.casper.models  # noqa: F401  (registers "sessions", "messages", "users")
import magi.melchior.models  # noqa: F401  (registers "documents", "chunks", ...)
from magi.db import Base
from magi.melchior.models import Tlp


class SourceState(enum.StrEnum):
    PINNED = "pinned"
    EXCLUDED = "excluded"


class ItemOrigin(enum.StrEnum):
    RETRIEVED = "retrieved"
    PINNED = "pinned"


def _in(column: str, enum_type: type[enum.StrEnum]) -> str:
    return f"{column} IN ({', '.join(repr(m.value) for m in enum_type)})"


class SessionCollection(Base):
    """A collection chosen for a session. No rows: every collection the user can use."""

    __tablename__ = "session_collections"

    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sessions.id", ondelete="CASCADE"), primary_key=True
    )
    collection_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("collections.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )


class SessionSource(Base):
    """A document pinned to (always in the context) or excluded from a session."""

    __tablename__ = "session_sources"
    __table_args__ = (CheckConstraint(_in("state", SourceState), name="ck_session_sources_state"),)

    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sessions.id", ondelete="CASCADE"), primary_key=True
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("documents.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    set_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    set_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class MessageContext(Base):
    """What was sent to the model for one answer (the assistant message)."""

    __tablename__ = "message_contexts"

    message_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("messages.id", ondelete="CASCADE"), primary_key=True
    )
    question_message_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("messages.id", ondelete="SET NULL")
    )
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str] = mapped_column(String(200), nullable=False)
    prompt_version: Mapped[str] = mapped_column(String(32), nullable=False)
    budget_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    # Tokens per part (instructions, pinned, retrieved, history, question, total) and
    # counts of what was left out, per reason.
    composition: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    # Collections left out because they do not allow the provider: [{id, name}].
    at_field_excluded: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    # The attachments of the question and of the history, and what became of each:
    # [{id, sha256, filename, kind, tlp, tokens, current, status}] (``orchestrator.context``).
    attachments: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    search_query: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    # Exactly what was sent: the system prompt and the latest user turn (reference block
    # and question). Shown to the session owner only.
    system_prompt: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    user_turn: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    # The summary of older turns sent with the question, if any.
    summary_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey(
            "session_summaries.id", ondelete="SET NULL", name="fk_message_contexts_summary_id"
        ),
        index=True,
    )
    # The tools declared to the model: [{name, description, parameters}].
    tools: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SessionSummary(Base):
    """A summary of the older turns of a session, sent to the model in their place once
    they no longer fit. It is made from answers, so it carries their sources: who may read
    it, and which provider may receive it, is decided on its ``SessionSummaryAnswer`` rows
    (see ``orchestrator.summary``), never on the row alone. Never a document."""

    __tablename__ = "session_summaries"
    __table_args__ = (Index("ix_session_summaries_session_seq", "session_id", "up_to_seq"),)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False
    )
    # The last answer summarized, and its position in the session.
    up_to_message_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("messages.id", ondelete="CASCADE"), nullable=False
    )
    up_to_seq: Mapped[int] = mapped_column(Integer, nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str] = mapped_column(String(200), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class SessionSummaryAnswer(Base):
    """An answer a summary was made from, directly or through the summary it extends."""

    __tablename__ = "session_summary_answers"

    summary_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("session_summaries.id", ondelete="CASCADE"), primary_key=True
    )
    message_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("messages.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )


class MessageContextItem(Base):
    """One piece of reference material sent with an answer. ``content`` is the exact
    text placed in the prompt, so the record stays exact whatever happens to chunks,
    versions or documents later. Items of the same document share a ``label``."""

    __tablename__ = "message_context_items"
    __table_args__ = (
        CheckConstraint(_in("origin", ItemOrigin), name="ck_message_context_items_origin"),
        ForeignKeyConstraint(["message_id"], ["message_contexts.message_id"], ondelete="CASCADE"),
        Index("ix_message_context_items_document", "document_id", "version_id"),
    )

    message_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    ordinal: Mapped[int] = mapped_column(Integer, primary_key=True)
    label: Mapped[str] = mapped_column(String(16), nullable=False)
    origin: Mapped[str] = mapped_column(String(16), nullable=False)
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("documents.id", ondelete="RESTRICT"), nullable=False
    )
    version_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("document_versions.id", ondelete="RESTRICT"), nullable=False
    )
    # NULL for a whole pinned document, or once the chunk is garbage-collected (the
    # text is copied in ``content``). Documents and versions cannot be deleted under a
    # saved context.
    chunk_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("chunks.id", ondelete="SET NULL")
    )
    title: Mapped[str] = mapped_column(Text, nullable=False)
    heading_path: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    content: Mapped[str] = mapped_column(Text, nullable=False)
    token_count: Mapped[int] = mapped_column(Integer, nullable=False)
    reasons: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text("'{}'::text[]")
    )
    scores: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    cited: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    # The first step whose request held it: 1 for what the question itself found, the step
    # after the tool call for what a tool found.
    step: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")


class MessageProvenance(Base):
    """A document whose text may have reached the model for one answer: one of its own
    context items, or a document in the provenance of an earlier answer sent with it as
    history. Who may read an answer is decided on this closure, never on the items
    alone: an answer that restates an earlier one carries the earlier one's sources."""

    __tablename__ = "message_provenance"

    message_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("messages.id", ondelete="CASCADE"), primary_key=True
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("documents.id", ondelete="RESTRICT"),
        primary_key=True,
        index=True,
    )


class StepStatus(enum.StrEnum):
    RUNNING = "running"
    COMPLETE = "complete"
    ERROR = "error"
    CANCELLED = "cancelled"


class MessageStep(Base):
    """One model call of an answer. What it was sent is the saved context of the answer,
    then for each earlier step its ``text``, its calls and their ``result_text``, then
    ``notice``: nothing else (``orchestrator.runs.appended``)."""

    __tablename__ = "message_steps"
    __table_args__ = (CheckConstraint(_in("status", StepStatus), name="ck_message_steps_status"),)

    message_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("messages.id", ondelete="CASCADE"), primary_key=True
    )
    step: Mapped[int] = mapped_column(Integer, primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    # ``none``: the tools were declared, but the model was told not to call them.
    tool_choice: Mapped[str] = mapped_column(String(8), nullable=False, server_default="auto")
    # What the server added after the results of the step before (which limit was reached).
    notice: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    # What the model wrote. The text of the last step is the answer.
    text: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    stop_reason: Mapped[str | None] = mapped_column(String(64))
    error_kind: Mapped[str | None] = mapped_column(String(32))
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    reasoning_tokens: Mapped[int | None] = mapped_column(Integer)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # While the answer runs: the tool calls of the step as the model made them, and the turn as
    # the provider wrote it (``orchestrator.checkpoint``). Never shown.
    model_turn: Mapped[str | None] = mapped_column(Text, deferred=True)


class MessageRun(Base):
    """An answer that runs, or was interrupted and can go on: which process writes it, and what
    is needed to carry on from its steps (``orchestrator.checkpoint``). Deleted when the answer
    ends. Nothing of it is ever returned."""

    __tablename__ = "message_runs"

    message_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("messages.id", ondelete="CASCADE"), primary_key=True
    )
    # Changes each time a process takes the run over: whoever holds an older one writes nothing.
    claim_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    # ``ApiInstance.id`` of the process that writes the answer. None: it stopped cleanly.
    instance_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    # Since when it is interrupted and waits for somebody to continue it.
    parked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # When somebody stopped it: it is closed by whoever looks at it next.
    stop_requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # How many times it was resumed without anybody asking.
    auto_resumes: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    # Its row of the usage ledger.
    usage_event_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    # What the question was asked with that cannot be read again: whose rights, at most which.
    input: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    # The context its first step was sent, exactly (JSON). Erased with anything it quotes.
    checkpoint: Mapped[str | None] = mapped_column(Text, deferred=True)


class ToolKind(enum.StrEnum):
    READ = "read"
    # Changes something outside the session: needs a confirmation.
    WRITE = "write"
    # Of the session itself: a question to the people in it, its verdict.
    INTERACTION = "interaction"


class CallStatus(enum.StrEnum):
    RUNNING = "running"
    AWAITING_CONFIRMATION = "awaiting_confirmation"
    AWAITING_ANSWER = "awaiting_answer"
    # Confirmed, not started yet.
    APPROVED = "approved"
    DENIED = "denied"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"
    # A write that began, and nobody can say how it ended.
    EFFECT_UNKNOWN = "effect_unknown"


WAITING = (CallStatus.AWAITING_CONFIRMATION.value, CallStatus.AWAITING_ANSWER.value)
OPEN = (CallStatus.RUNNING.value, CallStatus.APPROVED.value, *WAITING)


class CallDecision(enum.StrEnum):
    ONCE = "once"
    SESSION = "session"
    DENY = "deny"
    # Nobody decided (or answered) in time.
    EXPIRED = "expired"
    # Not asked: the tool is marked safe, or was approved for the session before.
    SAFE = "safe"
    REMEMBERED = "remembered"
    # The reply to a question.
    ANSWER = "answer"
    # The same, sent by a playbook: ``decided_by`` is nobody.
    PLAYBOOK = "playbook"


class ToolCallRecord(Base):
    """A tool call the model made, from its request to its result. The arguments never
    change after the row is written: what is confirmed is what is executed."""

    __tablename__ = "tool_calls"
    __table_args__ = (
        UniqueConstraint("message_id", "step", "ordinal", name="uq_tool_calls_position"),
        CheckConstraint(_in("kind", ToolKind), name="ck_tool_calls_kind"),
        CheckConstraint(_in("status", CallStatus), name="ck_tool_calls_status"),
        CheckConstraint(_in("decision", CallDecision), name="ck_tool_calls_decision"),
        CheckConstraint(_in("result_tlp", Tlp), name="ck_tool_calls_result_tlp"),
        Index(
            "ix_tool_calls_waiting",
            "message_id",
            postgresql_where=text("status IN ('awaiting_confirmation', 'awaiting_answer')"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    message_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("messages.id", ondelete="CASCADE"), nullable=False
    )
    # The step that asked for it, and its position among the calls of that step, from 1.
    step: Mapped[int] = mapped_column(Integer, nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    tool: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False, server_default="")
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    # Of the tool when it was called: who does not hold it is not shown the arguments and the
    # result. Empty: there is no such tool.
    permission: Mapped[str] = mapped_column(String(64), nullable=False, server_default="")
    # Confirmed call by call only.
    destructive: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    arguments: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    arguments_hash: Mapped[str] = mapped_column(String(64), nullable=False, server_default="")
    # The definition of the tool (``Tool.fingerprint``) when it was called.
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False, server_default="")
    status: Mapped[str] = mapped_column(String(24), nullable=False)
    # ``ask_user``: {question, options}.
    question: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    summary: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    # Exactly what the model was given, fence and escapes included.
    result_text: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    # What people are shown of the result, structured (``integrations.views``). Never given to
    # the model. Withheld and erased like ``result_text``.
    # Up to 64 KiB: read only by who shows results (``runs.load(views=True)``).
    result_view: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB(none_as_null=True), deferred=True
    )
    # While the answer runs: the sources the result added to its context (JSON). Erased like
    # ``result_text``. Never shown.
    found: Mapped[str | None] = mapped_column(Text, deferred=True)
    truncated: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    error: Mapped[str | None] = mapped_column(String(32))
    # Restrictions of the result itself; those of the documents behind it are read from them.
    result_tlp: Mapped[str | None] = mapped_column(String(16))
    result_providers: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    # Where people find it in the system it came from. Withheld like the result.
    web_url: Mapped[str | None] = mapped_column(String(2000))
    # A tool that is a request to another system: its method and path, the parameters in braces;
    # ``http_path`` is the path as it was sent. Withheld like the arguments.
    http_method: Mapped[str | None] = mapped_column(String(8))
    http_template: Mapped[str | None] = mapped_column(Text)
    http_path: Mapped[str | None] = mapped_column(Text)
    # The result may not reach this provider: the model was told so, and the result was not
    # kept.
    at_field_blocked: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    decision: Mapped[str | None] = mapped_column(String(16))
    # The note of a refusal, or the reply to a question.
    decision_note: Mapped[str | None] = mapped_column(Text)
    decided_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ToolCallDocument(Base):
    """A document whose text is in the result of a call. Who may read the result is decided
    on these rows; they are part of the answer's ``MessageProvenance`` too."""

    __tablename__ = "tool_call_documents"

    tool_call_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("tool_calls.id", ondelete="CASCADE"), primary_key=True
    )
    document_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("documents.id", ondelete="RESTRICT"),
        primary_key=True,
        index=True,
    )
    # The version that was read, for the link. None: not known, or gone.
    version_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("document_versions.id", ondelete="SET NULL"), index=True
    )


class MessageToolProvenance(Base):
    """A call whose result has restrictions of its own (``result_tlp``,
    ``result_providers``) and may have reached the model for an answer: one of its own calls,
    or one behind an earlier answer sent with it. Which provider may receive the answer later
    is decided on these rows as well."""

    __tablename__ = "message_tool_provenance"

    message_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("messages.id", ondelete="CASCADE"), primary_key=True
    )
    tool_call_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("tool_calls.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )


class ToolSetting(Base):
    """What an administrator set for a tool. No row: enabled if it is of MAGI itself, not safe,
    as its source declares it."""

    __tablename__ = "tool_settings"

    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # Stricter than its source says, never less: it writes, it cannot be undone.
    force_write: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    force_destructive: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    # Safe (no confirmation) as long as this is the definition of the tool
    # (``Tool.fingerprint``): a tool that changed has to be marked again.
    safe_fingerprint: Mapped[str | None] = mapped_column(String(64))
    # It was on, and its source changed its definition: off until somebody looks at it.
    needs_review: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    # The whole definition it was set for, where its source publishes more than the tool shows
    # (``integrations.openapi``). None: not kept.
    definition: Mapped[str | None] = mapped_column(String(64))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )


class SessionToolApproval(Base):
    """A tool approved for a session, by somebody who still may approve in it."""

    __tablename__ = "session_tool_approvals"

    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sessions.id", ondelete="CASCADE"), primary_key=True
    )
    tool: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False, server_default="")
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    approved_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    approved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class Verdict(enum.StrEnum):
    FALSE_POSITIVE = "false_positive"
    UNDETERMINED = "undetermined"
    TRUE_POSITIVE = "true_positive"


class Severity(enum.StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"


class SessionVerdict(Base):
    """A verdict on a session, of the model or of a person (no ``message_id``). Which one is the
    session's: ``runs.current_verdict``. One of the model follows the answer that set it:
    withheld from whoever may not read that answer."""

    __tablename__ = "session_verdicts"
    __table_args__ = (
        CheckConstraint(_in("verdict", Verdict), name="ck_session_verdicts_verdict"),
        CheckConstraint(_in("severity", Severity), name="ck_session_verdicts_severity"),
        CheckConstraint("confidence BETWEEN 0 AND 100", name="ck_session_verdicts_confidence"),
        CheckConstraint("(message_id IS NULL) = (step IS NULL)", name="ck_session_verdicts_origin"),
        Index("ix_session_verdicts_session", "session_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False
    )
    message_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("messages.id", ondelete="CASCADE")
    )
    step: Mapped[int | None] = mapped_column(Integer)
    verdict: Mapped[str] = mapped_column(String(16), nullable=False)
    confidence: Mapped[int] = mapped_column(Integer, nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    # Who set it, or whose run did.
    set_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
