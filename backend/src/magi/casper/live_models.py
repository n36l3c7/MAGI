"""Short-lived state shared by the API processes: running processes, who is listening,
running answers, drafts, and the
counters of the limits they share (``magi.casper.shared_limits``).

Processes tell each other *what* changed with ids only (``magi.casper.bus``) and read the
rest here. The tables are ``UNLOGGED``: emptied by a database crash, never replicated, left
out of backups. Nothing in them is a record of anything.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, Text, func, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

import magi.casper.models  # noqa: F401  (registers "users", "sessions", "messages")
from magi.db import Base

_UNLOGGED = {"prefixes": ["UNLOGGED"]}


def _moment() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class ApiInstance(Base):
    """A running API process. ``seen_at`` is refreshed while it lives (database clock)."""

    __tablename__ = "api_instances"
    __table_args__ = _UNLOGGED

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    started_at: Mapped[datetime] = _moment()
    seen_at: Mapped[datetime] = _moment()
    # Live streams open at the last heartbeat.
    connections: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))


class LivePresence(Base):
    """A user listening to a session through one process."""

    __tablename__ = "live_presence"
    __table_args__ = _UNLOGGED

    instance_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("api_instances.id", ondelete="CASCADE"), primary_key=True
    )
    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("sessions.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    level: Mapped[str] = mapped_column(String(16), nullable=False)


class LiveAnswer(Base):
    """An answer being written by the process ``instance_id``: what the other processes
    need, besides its text (``messages.content``), to show it to their own listeners. Holds
    what the asker sees: every reader is filtered again (``magi.casper.live``)."""

    __tablename__ = "live_answers"
    __table_args__ = _UNLOGGED

    message_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("messages.id", ondelete="CASCADE"), primary_key=True
    )
    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    instance_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    asker_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    owner_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    api_key_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    # The phases so far, with their payloads.
    phases: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    # Provenance closure; NULL until the context is assembled (no text exists before).
    document_ids: Mapped[list[uuid.UUID] | None] = mapped_column(ARRAY(UUID(as_uuid=True)))
    # Document of every retrieved passage.
    retrieved: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), nullable=False, server_default=text("'{}'::uuid[]")
    )


class LiveDraft(Base):
    """What the holder of a session's floor is typing. Read only while they hold it, and
    deleted when it is sent, cleared or the floor passes on. Never logged or audited."""

    __tablename__ = "live_drafts"
    __table_args__ = _UNLOGGED

    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sessions.id", ondelete="CASCADE"), primary_key=True
    )
    author_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    text: Mapped[str] = mapped_column(Text, nullable=False)


class SharedWindow(Base):
    """The events of one limit and subject within its window."""

    __tablename__ = "shared_windows"
    __table_args__ = (Index("ix_shared_windows_expires_at", "expires_at"), _UNLOGGED)

    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    subject: Mapped[str] = mapped_column(Text, primary_key=True)
    hits: Mapped[list[datetime]] = mapped_column(ARRAY(DateTime(timezone=True)), nullable=False)
    # Whether the last event asked for was counted.
    admitted: Mapped[bool] = mapped_column(Boolean, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SharedLease(Base):
    """A holder of a place of a gate (``active``), or one waiting for it."""

    __tablename__ = "shared_leases"
    __table_args__ = (Index("ix_shared_leases_name_subject", "name", "subject"), _UNLOGGED)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    subject: Mapped[str] = mapped_column(Text, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
