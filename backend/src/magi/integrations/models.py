"""ORM models of the integrations and of the sessions they started."""

import enum
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

import magi.casper.models  # noqa: F401  (registers "users", "sessions", "messages")
from magi.db import Base

NIK = "nik"

_TLPS = "('clear', 'green', 'amber', 'amber_strict', 'red')"


class TlsTrust(enum.StrEnum):
    # The certificate authorities of the system.
    SYSTEM = "system"
    # One certificate, by its SHA-256 fingerprint, accepted by an administrator.
    PINNED = "pinned"


def _pk() -> Mapped[uuid.UUID]:
    return mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )


def _at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class Integration(Base):
    """A connected system. One row for each kind."""

    __tablename__ = "integrations"
    __table_args__ = (
        UniqueConstraint("kind", name="uq_integrations_kind"),
        CheckConstraint("kind IN ('nik')", name="ck_integrations_kind"),
        CheckConstraint(f"tlp IN {_TLPS}", name="ck_integrations_tlp"),
        CheckConstraint("tls_trust IN ('system', 'pinned')", name="ck_integrations_tls_trust"),
        CheckConstraint(
            "(tls_trust = 'pinned') = (certificate_fingerprint IS NOT NULL)",
            name="ck_integrations_fingerprint",
        ),
    )

    id: Mapped[uuid.UUID] = _pk()
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    # An origin: scheme, host, port.
    base_url: Mapped[str] = mapped_column(String(300), nullable=False)
    # Encrypted with a key derived from MAGI_SECRET_KEY, bound to the row.
    api_key_encrypted: Mapped[str | None] = mapped_column(Text)
    # Of whatever comes from the system, at least.
    tlp: Mapped[str] = mapped_column(String(16), nullable=False, server_default="amber")
    tls_trust: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=TlsTrust.SYSTEM.value
    )
    certificate_fingerprint: Mapped[str | None] = mapped_column(String(64))
    # Whose API key starts the sessions of playbooks; they are the owner of those sessions.
    service_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    # The model of the sessions of playbooks that name none.
    default_provider: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("providers.id", ondelete="SET NULL")
    )
    default_model: Mapped[str | None] = mapped_column(String(200))
    # Who takes part in the sessions a playbook starts.
    add_assignee: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    add_followers: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    # The runs of playbooks that ask for it go on by themselves for more steps.
    allow_autonomy: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    # Outcome of the last connection test. Codes and names, never an error text.
    last_check: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    last_check_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _at()
    updated_at: Mapped[datetime] = _at()
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )


class IntegrationSnapshot(Base):
    """The API description of the connected instance, as it was when it was read."""

    __tablename__ = "integration_snapshots"

    integration_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("integrations.id", ondelete="CASCADE"), primary_key=True
    )
    document: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    # Of the canonical document: what was built from it is kept in memory under this name.
    digest: Mapped[str] = mapped_column(String(64), nullable=False)
    api_version: Mapped[str] = mapped_column(String(64), nullable=False, server_default="")
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # Why the last refresh failed; the document is then the one before it.
    refresh_error: Mapped[str | None] = mapped_column(String(32))
    attempted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class IntegrationAccount(Base):
    """The name of a MAGI user in the connected system, where an administrator set it. No row:
    their own username."""

    __tablename__ = "integration_accounts"

    integration_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("integrations.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    external_username: Mapped[str] = mapped_column(String(150), nullable=False)
    updated_at: Mapped[datetime] = _at()


class IntegrationSession(Base):
    """A session a playbook started: the incident it is about."""

    __tablename__ = "integration_sessions"
    __table_args__ = (CheckConstraint(f"tlp IN {_TLPS}", name="ck_integration_sessions_tlp"),)

    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sessions.id", ondelete="CASCADE"), primary_key=True
    )
    integration_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("integrations.id", ondelete="SET NULL"), index=True
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    incident_id: Mapped[str] = mapped_column(String(100), nullable=False)
    incident_number: Mapped[str | None] = mapped_column(String(50))
    incident_url: Mapped[str | None] = mapped_column(String(2000))
    # As Nik last said it, in its own words. None: not known.
    incident_severity: Mapped[str | None] = mapped_column(String(50))
    # Of the incident: the questions of a playbook hold its text, so no model the policy does
    # not admit for this level is asked anything in the session.
    tlp: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class IntegrationRun(Base):
    """A question a playbook asked, by the key that makes a retry the same request."""

    __tablename__ = "integration_runs"
    __table_args__ = (
        UniqueConstraint("session_id", "request_key", name="uq_integration_runs_session_key"),
        Index(
            "uq_integration_runs_start",
            "integration_id",
            "request_key",
            unique=True,
            postgresql_where=text("starts_session"),
        ),
    )

    id: Mapped[uuid.UUID] = _pk()
    integration_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("integrations.id", ondelete="SET NULL")
    )
    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False
    )
    # The answer. None: the question was not asked yet.
    message_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("messages.id", ondelete="CASCADE"), unique=True
    )
    # Run and step of the playbook.
    request_key: Mapped[str] = mapped_column(String(410), nullable=False)
    # Of what was asked: the same key with another question is a mistake, not a retry.
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    starts_session: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # Fewer steps than the settings allow; never more.
    max_steps: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
