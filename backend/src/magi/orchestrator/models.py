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
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

import magi.casper.models  # noqa: F401  (registers "sessions", "messages", "users")
import magi.melchior.models  # noqa: F401  (registers "documents", "chunks", ...)
from magi.db import Base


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
