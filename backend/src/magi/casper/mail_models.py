"""ORM models of outgoing e-mail and password recovery."""

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

import magi.casper.notification_models  # noqa: F401  (registers "users", "notifications")
from magi.db import Base


def _id() -> Mapped[uuid.UUID]:
    return mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )


def _time(*, nullable: bool = True) -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), nullable=nullable)


class MailSettings(Base):
    """The SMTP server of the instance. One row at most."""

    __tablename__ = "mail_settings"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_mail_settings_one_row"),
        CheckConstraint("security IN ('starttls', 'tls', 'none')", name="ck_mail_security"),
    )

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    host: Mapped[str] = mapped_column(String(253), nullable=False, server_default="")
    port: Mapped[int] = mapped_column(Integer, nullable=False, server_default="587")
    security: Mapped[str] = mapped_column(String(8), nullable=False, server_default="starttls")
    # ``security = none`` towards a host that is not this machine.
    allow_insecure: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    username: Mapped[str | None] = mapped_column(String(320))
    # Encrypted with a key derived from MAGI_SECRET_KEY.
    password_encrypted: Mapped[str | None] = mapped_column(Text)
    from_address: Mapped[str] = mapped_column(String(320), nullable=False, server_default="")
    from_name: Mapped[str] = mapped_column(String(100), nullable=False, server_default="MAGI")
    timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False, server_default="15")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class MailOutbox(Base):
    """A mail waiting to be sent, or sent in the last days.

    ``kind`` is a notification kind (``notification_id`` set; the body is composed when it
    is sent), ``recovery`` (``body`` encrypted), ``password_changed`` or ``email_changed``.
    """

    __tablename__ = "mail_outbox"
    __table_args__ = (
        Index(
            "ix_mail_outbox_due",
            "not_before",
            postgresql_where=text("sent_at IS NULL AND failed_at IS NULL"),
        ),
        Index("ix_mail_outbox_notification_id", "notification_id"),
    )

    id: Mapped[uuid.UUID] = _id()
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    to_address: Mapped[str] = mapped_column(String(320), nullable=False)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE")
    )
    notification_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("notifications.id", ondelete="CASCADE")
    )
    subject: Mapped[str] = mapped_column(String(200), nullable=False, server_default="")
    body: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    not_before: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = _time(nullable=False)
    # Set while one process sends the row: nobody else takes it.
    claimed_at: Mapped[datetime | None] = _time()
    # The per-user limits of an alert were counted: a retry does not count them again.
    admitted: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    last_error: Mapped[str | None] = mapped_column(String(64))
    sent_at: Mapped[datetime | None] = _time()
    failed_at: Mapped[datetime | None] = _time()


class PasswordRecovery(Base):
    """A recovery link. Only the hash of its token is kept."""

    __tablename__ = "password_recoveries"

    id: Mapped[uuid.UUID] = _id()
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    created_at: Mapped[datetime] = _time(nullable=False)
    expires_at: Mapped[datetime] = _time(nullable=False)
    # Used, or replaced by a later request or a change of the account.
    used_at: Mapped[datetime | None] = _time()
    requested_ip: Mapped[str | None] = mapped_column(String(45))
