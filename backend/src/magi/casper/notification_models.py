"""ORM models for in-app notifications and the per-user switches.

A notification stores its kind, the ids it is about and non-sensitive scalars
(``data``, for instance a session ``level``): never a title or any text. What it shows
is computed when it is read, with the reader's rights (``magi.casper.notify``).
"""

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
    String,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

import magi.casper.models  # noqa: F401  (registers "users", "sessions", "messages")
import magi.melchior.eval_models  # noqa: F401  (registers "eval_runs")
import magi.melchior.models  # noqa: F401  (registers "documents")
from magi.db import Base


class NotificationKind(enum.StrEnum):
    SESSION_INVITED = "session.invited"
    SESSION_LEVEL_CHANGED = "session.level_changed"
    DOCUMENT_CHANGED = "document.changed"
    DOCUMENT_INDEX_FAILED = "document.index_failed"
    FEEDBACK_RECEIVED = "feedback.received"
    PROVIDER_DOWN = "provider.down"
    PROVIDER_MODEL_WITHOUT_TOOLS = "provider.model_without_tools"
    EVALUATION_RUN_FINISHED = "evaluation.run_finished"
    BUDGET_WARNING = "budget.warning"
    API_KEY_EXPIRING = "api_key.expiring"
    COMMENT_MENTION = "comment.mention"
    COMMENT_REPLY = "comment.reply"
    COMMENT_ON_MY_DOCUMENT = "comment.on_my_document"
    SHARE_REQUEST_CREATED = "share_request.created"
    SHARE_REQUEST_DECIDED = "share_request.decided"
    DOCUMENT_REVIEW_DUE = "document.review_due"
    SESSION_OWNER_CHANGED = "session.owner_changed"
    # Sessions started by a playbook: nobody is there to see the answer wait, or end.
    RUN_CONFIRMATION_WANTED = "run.confirmation_wanted"
    RUN_ANSWER_WANTED = "run.answer_wanted"
    RUN_FINISHED = "run.finished"
    # A request to restore a deleted user waits for a second person; it ended; whether one is
    # needed was changed.
    USER_RESTORE_REQUESTED = "user_restore.requested"
    USER_RESTORE_DECIDED = "user_restore.decided"
    USER_RESTORE_RULE_CHANGED = "user_restore.rule_changed"


# Switches that are not kinds. This one leaves the sessions opened to the whole team out of
# ``session.invited``.
PREF_TEAM_SHARED = "session.team_shared"
EXTRA_PREFERENCES: tuple[str, ...] = (PREF_TEAM_SHARED,)


def _kind_check(table: str, *extra: str) -> CheckConstraint:
    values = ", ".join(repr(v) for v in (*(k.value for k in NotificationKind), *extra))
    return CheckConstraint(f"kind IN ({values})", name=f"ck_{table}_kind")


def _fk(target: str, ondelete: str) -> Mapped[uuid.UUID | None]:
    return mapped_column(UUID(as_uuid=True), ForeignKey(target, ondelete=ondelete))


class Notification(Base):
    __tablename__ = "notifications"
    __table_args__ = (
        _kind_check("notifications"),
        Index(
            "ix_notifications_user_read_created",
            "user_id",
            "read_at",
            text("created_at DESC"),
        ),
        *(
            Index(
                f"ix_notifications_{column}",
                column,
                postgresql_where=text(f"{column} IS NOT NULL"),
            )
            for column in ("session_id", "message_id", "document_id", "run_id")
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    session_id: Mapped[uuid.UUID | None] = _fk("sessions.id", "CASCADE")
    message_id: Mapped[uuid.UUID | None] = _fk("messages.id", "CASCADE")
    document_id: Mapped[uuid.UUID | None] = _fk("documents.id", "CASCADE")
    run_id: Mapped[uuid.UUID | None] = _fk("eval_runs.id", "CASCADE")
    provider_id: Mapped[str | None] = mapped_column(String(64))
    actor_id: Mapped[uuid.UUID | None] = _fk("users.id", "SET NULL")
    # Non-sensitive scalars only (``level``).
    data: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )


class NotificationPreference(Base):
    """A user's switches for one kind. No row: enabled in the app, no e-mail."""

    __tablename__ = "notification_preferences"
    __table_args__ = (_kind_check("notification_preferences", *EXTRA_PREFERENCES),)

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    kind: Mapped[str] = mapped_column(String(32), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # Also by e-mail. Off unless switched on.
    email: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
