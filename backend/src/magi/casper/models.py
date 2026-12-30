"""ORM models for accounts, roles, login sessions, chat sessions, messages and the audit log."""

import enum
import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ColumnElement,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    SQLColumnExpression,
    String,
    Text,
    UniqueConstraint,
    any_,
    false,
    func,
    or_,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR, UUID, array
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Mapped, mapped_column, relationship

from magi.balthasar.models import ProviderRow  # noqa: F401  (registers "providers")
from magi.db import Base


def _uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


def _updated_at() -> Mapped[datetime]:
    return mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class LoginState(enum.StrEnum):
    MFA_PENDING = "mfa_pending"
    RESTRICTED = "restricted"
    FULL = "full"


class SessionVisibility(enum.StrEnum):
    PRIVATE = "private"
    SHARED = "shared"


class TeamAccess(enum.StrEnum):
    """What the whole team may do in a session, besides its named members."""

    NONE = "none"
    READ = "read"
    WRITE = "write"


class MemberLevel(enum.StrEnum):
    READ = "read"
    WRITE = "write"


class Role(Base):
    __tablename__ = "roles"
    __table_args__ = (
        Index(
            "uq_roles_admin_role",
            "is_admin_role",
            unique=True,
            postgresql_where=text("is_admin_role"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    name: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    is_system: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    # The system administrator role (one at most): the role the first admin gets and the
    # one that must keep the permissions needed to manage users and roles. Identified by
    # this flag, never by its name.
    is_admin_role: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    mfa_required: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    permissions: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False, server_default="{}")
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        Index("uq_users_username_lower", func.lower(text("username")), unique=True),
        UniqueConstraint("external_issuer", "external_subject", name="uq_users_external"),
        CheckConstraint("answer_language IN ('auto', 'it', 'en')", name="ck_users_answer_language"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    username: Mapped[str] = mapped_column(String(150), nullable=False)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    email: Mapped[str | None] = mapped_column(String(320))
    password_hash: Mapped[str | None] = mapped_column(Text)
    role_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("roles.id", ondelete="RESTRICT"), nullable=False
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    must_change_password: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false"
    )
    failed_logins: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    totp_secret_encrypted: Mapped[str | None] = mapped_column(Text)
    totp_enabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Last accepted TOTP time step, so a code cannot be replayed within its window.
    totp_last_step: Mapped[int | None] = mapped_column(BigInteger)
    external_issuer: Mapped[str | None] = mapped_column(Text)
    external_subject: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Deleted account (``magi.casper.user_deletion``): the row stays as a tombstone, inactive
    # and without name or credentials, for what still refers to it. Usable again only if it
    # is restored while a ``UserDeletion`` keeps its material.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # ``auto``, ``it`` or ``en``; NULL: the instance setting applies.
    answer_language: Mapped[str | None] = mapped_column(String(8))
    # The user's own preferences for the answers to their questions. Sent with their turns;
    # shown to nobody else.
    personal_instructions: Mapped[str] = mapped_column(Text, nullable=False, server_default="")

    role: Mapped[Role] = relationship(lazy="raise")

    @property
    def mfa_enabled(self) -> bool:
        return self.totp_enabled_at is not None


class UserDeletion(Base):
    """A deleted user whose personal material is still kept, and may be restored with the
    account until ``purge_at`` (``magi.casper.user_deletion``). Holds what the tombstone lost;
    never a credential. Gone once the account is restored or purged."""

    __tablename__ = "user_deletions"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    username: Mapped[str] = mapped_column(String(150), nullable=False)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    email: Mapped[str | None] = mapped_column(String(320))
    # NULL: the role was deleted meanwhile.
    role_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("roles.id", ondelete="SET NULL")
    )
    answer_language: Mapped[str | None] = mapped_column(String(8))
    personal_instructions: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    deleted_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    deleted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    purge_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)


class RestoreRequestStatus(enum.StrEnum):
    PENDING = "pending"
    WITHDRAWN = "withdrawn"
    REJECTED = "rejected"
    EXPIRED = "expired"
    # It could not stand any more: who asked lost the right to, the role is gone, ...
    VOID = "void"


class RestoreRequest(Base):
    """Somebody asked to give a deleted user their account back; another person decides
    (``magi.casper.user_restore``). At most one waits per user. Gone with the
    ``UserDeletion``: an approved one leaves only its audit events."""

    __tablename__ = "user_restore_requests"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'withdrawn', 'rejected', 'expired', 'void')",
            name="ck_user_restore_requests_status",
        ),
        Index(
            "uq_user_restore_requests_pending",
            "user_id",
            unique=True,
            postgresql_where=text("status = 'pending'"),
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("user_deletions.user_id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="pending")
    # What the account gets back.
    username: Mapped[str] = mapped_column(String(150), nullable=False)
    # NULL: the role was deleted meanwhile, and the request cannot be approved.
    role_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("roles.id", ondelete="SET NULL")
    )
    requested_by: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decided_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Of a rejection. Never written to the audit log.
    reason: Mapped[str] = mapped_column(String(500), nullable=False, server_default="")


class RecoveryCode(Base):
    __tablename__ = "recovery_codes"

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    code_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LoginSession(Base):
    __tablename__ = "login_sessions"
    __table_args__ = (
        CheckConstraint(
            "state IN ('mfa_pending', 'restricted', 'full')", name="ck_login_sessions_state"
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    user_agent: Mapped[str | None] = mapped_column(String(512))
    ip: Mapped[str | None] = mapped_column(String(45))


class ApiKey(Base):
    """A personal API key. Only the SHA-256 of its secret is stored."""

    __tablename__ = "api_keys"
    __table_args__ = (
        UniqueConstraint("public_id", name="uq_api_keys_public_id"),
        CheckConstraint("public_id ~ '^[a-z0-9]{8}$'", name="ck_api_keys_public_id"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    public_id: Mapped[str] = mapped_column(String(8), nullable=False)
    secret_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    # Fixed at creation, always written. NULL would grant nothing.
    scopes: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_used_ip: Mapped[str | None] = mapped_column(String(45))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    # When the owner was told that the key is about to expire (once per key).
    expiry_notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class InstanceSetting(Base):
    __tablename__ = "instance_settings"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[Any] = mapped_column(JSONB, nullable=False)
    updated_at: Mapped[datetime] = _updated_at()
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )


class StatusEvent(Base):
    """A change of state seen by the health monitor (``magi.status_history``).

    ``check_name`` is ``module`` for the module itself or ``provider:<id>``.
    ``from_state`` is NULL for the first observation after a start. ``detail`` is one of
    the fixed status labels or provider messages: never a document name or user data.
    """

    __tablename__ = "status_events"
    __table_args__ = (
        CheckConstraint(
            "module IN ('casper', 'melchior', 'balthasar')", name="ck_status_events_module"
        ),
        CheckConstraint(
            "from_state IN ('operational', 'degraded', 'down', 'unknown')",
            name="ck_status_events_from_state",
        ),
        CheckConstraint(
            "to_state IN ('operational', 'degraded', 'down', 'unknown')",
            name="ck_status_events_to_state",
        ),
        Index("ix_status_events_check_at", "module", "check_name", "at"),
        Index("ix_status_events_at", "at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    module: Mapped[str] = mapped_column(String(16), nullable=False)
    check_name: Mapped[str] = mapped_column(String(80), nullable=False)
    from_state: Mapped[str | None] = mapped_column(String(16))
    to_state: Mapped[str] = mapped_column(String(16), nullable=False)
    detail: Mapped[str] = mapped_column(String(200), nullable=False, server_default="")


class ChatSession(Base):
    """A chat session. Private to its owner unless explicitly shared.

    ``visibility`` is derived and kept in the same transaction as the sharing settings:
    ``shared`` iff ``team_access`` is not ``none`` or the session has a member.
    """

    __tablename__ = "sessions"
    __table_args__ = (
        CheckConstraint("visibility IN ('private', 'shared')", name="ck_sessions_visibility"),
        CheckConstraint(
            "reasoning IN ('off', 'low', 'medium', 'high')", name="ck_sessions_reasoning"
        ),
        CheckConstraint("team_access IN ('none', 'read', 'write')", name="ck_sessions_team_access"),
        CheckConstraint(
            "answer_language IN ('auto', 'it', 'en')", name="ck_sessions_answer_language"
        ),
        CheckConstraint("step_limit BETWEEN 2 AND 500", name="ck_sessions_step_limit"),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    provider: Mapped[str] = mapped_column(
        String(64), ForeignKey("providers.id", ondelete="RESTRICT"), nullable=False
    )
    model: Mapped[str] = mapped_column(String(200), nullable=False)
    visibility: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=SessionVisibility.PRIVATE.value
    )
    team_access: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=TeamAccess.NONE.value
    )
    # The participant allowed to write now, and until when. Stored so the check made
    # when a message is posted (under the session row lock) is authoritative.
    floor_user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    floor_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Whether answers may add the model's general knowledge (always labelled as such).
    model_knowledge: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    # Suggested follow-up questions in this session (only while the instance allows them).
    suggestions_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true"
    )
    # The language of the answers; NULL: the asker's preference, then the instance's.
    answer_language: Mapped[str | None] = mapped_column(String(8))
    # Whether a model that can reason is asked to, before it answers.
    # "off", "low", "medium" or "high".
    reasoning: Mapped[str] = mapped_column(String(8), nullable=False, server_default="off")
    # Whether an answer may go on by itself for more steps (``tool_steps_default``).
    autonomy: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    # The steps of an autonomous answer in this session; NULL: the instance's values.
    step_limit: Mapped[int | None] = mapped_column(Integer)
    # Copied from the template the session was created from, whatever happens to it later.
    instructions: Mapped[str | None] = mapped_column(Text)
    template_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("session_templates.id", ondelete="SET NULL", name="fk_sessions_template_id"),
        index=True,
    )
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # When the session of a deleted user passed to its present owner.
    owner_transferred_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Whose personal documents were acknowledged when the session was shared. NULL: the
    # owner's, as long as that is who shared it. Empty: nobody's (the owner was deleted).
    acknowledged_author_ids: Mapped[list[uuid.UUID] | None] = mapped_column(
        ARRAY(UUID(as_uuid=True))
    )

    @hybrid_property
    def acknowledged_authors(self) -> Sequence[uuid.UUID]:
        """An answer is not withheld from a reader because of personal documents of these
        users: they accepted it when they shared the session. What a deleted owner accepted
        ends with their account, and a new owner has accepted nothing yet."""
        if self.acknowledged_author_ids is None:
            return (self.owner_id,)
        return tuple(self.acknowledged_author_ids)

    @acknowledged_authors.inplace.expression
    @classmethod
    def _acknowledged_authors_sql(cls) -> ColumnElement[Sequence[uuid.UUID]]:
        return func.coalesce(cls.acknowledged_author_ids, array([cls.owner_id]))

    def owned_at(self, created_at: datetime) -> bool:
        """Whether an answer created then was asked under the present owner. One from before
        the transfer stays, for the new owner, what it was for the participant they were:
        taking over a session shows them nothing that was withheld."""
        return self.owner_transferred_at is None or created_at > self.owner_transferred_at

    @classmethod
    def owned_at_sql(cls, created_at: SQLColumnExpression[datetime]) -> ColumnElement[bool]:
        """``owned_at`` in SQL."""
        return or_(cls.owner_transferred_at.is_(None), created_at > cls.owner_transferred_at)


class SessionTemplate(Base):
    """Values to start a session from. ``personal``: its owner's alone, admins excluded.
    ``shared``: everyone's to use, written by holders of ``templates.manage``.

    ``instructions`` are sent to the model as instructions of the session. Collections and
    pinned documents are ids to check again at every use: a template gives nobody access to
    anything (``magi.casper.session_templates``)."""

    __tablename__ = "session_templates"
    __table_args__ = (
        CheckConstraint(
            "visibility IN ('personal', 'shared')", name="ck_session_templates_visibility"
        ),
        CheckConstraint(
            "(provider_id IS NULL) = (model IS NULL)", name="ck_session_templates_model"
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    owner_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    visibility: Mapped[str] = mapped_column(String(16), nullable=False, server_default="personal")
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    instructions: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    collection_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), nullable=False, server_default=text("'{}'::uuid[]")
    )
    pinned_document_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), nullable=False, server_default=text("'{}'::uuid[]")
    )
    model_knowledge: Mapped[bool | None] = mapped_column(Boolean)
    suggestions_enabled: Mapped[bool | None] = mapped_column(Boolean)
    provider_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("providers.id", ondelete="RESTRICT")
    )
    model: Mapped[str | None] = mapped_column(String(200))
    # Proposed to the user as the first question: never sent on its own.
    first_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SessionMember(Base):
    """A user invited to a session by its owner, with a level. The owner is never a row."""

    __tablename__ = "session_members"
    __table_args__ = (
        CheckConstraint("level IN ('read', 'write')", name="ck_session_members_level"),
    )

    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sessions.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
    level: Mapped[str] = mapped_column(String(16), nullable=False)
    added_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class MessageStatus(enum.StrEnum):
    COMPLETE = "complete"
    STREAMING = "streaming"
    ERROR = "error"
    CANCELLED = "cancelled"


class Grounding(enum.StrEnum):
    """How an answer rests on its sources (``magi.orchestrator.grounding``)."""

    SOURCED = "sourced"
    PARTIAL = "partial"
    NONE = "none"
    # No source was given to the model and none cited: the answer rests on attached files.
    ATTACHMENTS = "attachments"


class FeedbackRating(enum.StrEnum):
    UP = "up"
    DOWN = "down"


class FeedbackReason(enum.StrEnum):
    WRONG_SOURCE = "wrong_source"
    MISSING_SOURCE = "missing_source"
    INVENTED = "invented"
    INCOMPLETE = "incomplete"
    OTHER = "other"


def _in(column: str, enum_type: type[enum.StrEnum]) -> str:
    return f"{column} IN ({', '.join(repr(m.value) for m in enum_type)})"


class RunLimit(enum.StrEnum):
    """What ended an answer that was still using tools."""

    STEPS = "steps"
    TIME = "time"
    CONTEXT = "context"
    LOOP = "loop"
    BUDGET = "budget"
    # Tokens of all its steps together.
    TOKENS = "tokens"
    # The time it may spend waiting for people.
    WAITING = "waiting"


class Message(Base):
    """One turn of a chat session. At most one ``streaming`` message per session."""

    __tablename__ = "messages"
    __table_args__ = (
        UniqueConstraint("session_id", "seq", name="uq_messages_session_seq"),
        CheckConstraint("role IN ('user', 'assistant')", name="ck_messages_role"),
        CheckConstraint(
            "status IN ('complete', 'streaming', 'error', 'cancelled')", name="ck_messages_status"
        ),
        CheckConstraint(_in("grounding", Grounding), name="ck_messages_grounding"),
        CheckConstraint("tools IN ('available', 'unsupported')", name="ck_messages_tools"),
        CheckConstraint(_in("limit_reached", RunLimit), name="ck_messages_limit_reached"),
        Index(
            "ix_messages_continues_id",
            "continues_id",
            postgresql_where=text("continues_id IS NOT NULL"),
        ),
        Index(
            "uq_messages_one_streaming",
            "session_id",
            unique=True,
            postgresql_where=text("status = 'streaming'"),
        ),
        # One active variant per turn (see ``replaces_id``).
        Index(
            "uq_messages_active_variant",
            text("coalesce(replaces_id, id)"),
            unique=True,
            postgresql_where=text("active"),
        ),
        Index("ix_messages_run_by_id", "run_by_id", postgresql_where=text("run_by_id IS NOT NULL")),
        # Search in past sessions: words (``tsv``) and identifiers (trigrams).
        Index("ix_messages_tsv", "tsv", postgresql_using="gin"),
        Index(
            "ix_messages_content_trgm",
            "content",
            postgresql_using="gin",
            postgresql_ops={"content": "gin_trgm_ops"},
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    # Who asked: set on user messages (the session owner or a participant). A
    # deleted user keeps a row, so who asked is never taken for somebody else.
    author_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT")
    )
    content: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    provider: Mapped[str | None] = mapped_column(String(64))
    model: Mapped[str | None] = mapped_column(String(200))
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    # The part of ``output_tokens`` spent reasoning; NULL when the provider did not say.
    reasoning_tokens: Mapped[int | None] = mapped_column(Integer)
    stop_reason: Mapped[str | None] = mapped_column(String(64))
    error_kind: Mapped[str | None] = mapped_column(String(32))
    # Answers: computed from the saved text when the answer closes; NULL for questions,
    # answers older than the column and answers that never produced text.
    grounding: Mapped[str | None] = mapped_column(String(16))
    # Answers: the session's model knowledge switch as it was for this turn.
    model_knowledge: Mapped[bool | None] = mapped_column(Boolean)
    # Answers: follow-up questions a model suggested (untrusted plain text). They derive
    # from the answer and are withheld with it.
    suggestions: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text("'{}'::text[]")
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # Last write while streaming; a stale `streaming` row is a crashed stream.
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Variants of a turn (asked again, edited, compared): each is a question and its answer,
    # so an answer always replies to the message right before it, whoever ran the variant.
    # The first question (or answer) of the turn; NULL on the first ones themselves.
    replaces_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("messages.id", ondelete="CASCADE", name="fk_messages_replaces_id"),
        index=True,
    )
    # Answers: who had it written, when it is not who asked the question (asked again or
    # compared by somebody else). The answer was prepared with their rights and is theirs
    # wherever that matters (``store.asked_by``).
    run_by_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("users.id", ondelete="RESTRICT", name="fk_messages_run_by_id"),
    )
    # Answers: what ``ChatSession.acknowledged_authors`` said, for an answer that was being
    # written when the session's owner was deleted. It stays as readable as it would have
    # been; the documents behind it do not become readable to anybody.
    acknowledged_author_ids: Mapped[list[uuid.UUID] | None] = mapped_column(
        ARRAY(UUID(as_uuid=True))
    )
    # Answers: whether tools were offered to the model, or it cannot use them. NULL: there
    # was none to offer, and on answers older than the column.
    tools: Mapped[str | None] = mapped_column(String(16))
    # Answers: the limit that ended the run before the model had finished.
    limit_reached: Mapped[str | None] = mapped_column(String(16))
    # Answers: the answer, ended by a limit, that this one goes on from.
    continues_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("messages.id", ondelete="SET NULL", name="fk_messages_continues_id"),
    )
    # Answers: when it was last resumed after an interruption (a restart of the server).
    resumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The variant the session goes on from: the only one that enters the history, the
    # summary, the searches, the counts and the export.
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    # Words of the text in Italian and English (stemmed), for the search in sessions.
    # Kept by a database trigger (migration 0012): computed when a message is written
    # with any status but ``streaming`` (an answer gets it once, when it ends), from the
    # first ``SEARCH_TEXT_LIMIT`` characters. Never loaded with the row.
    tsv: Mapped[Any] = mapped_column(TSVECTOR, deferred=True)

    @classmethod
    def acknowledges(cls, author_id: SQLColumnExpression[uuid.UUID]) -> ColumnElement[bool]:
        """``author_id`` is among ``acknowledged_author_ids``; false, never NULL, without."""
        return func.coalesce(author_id == any_(cls.acknowledged_author_ids), false())


# Characters of a message fed to its search vector (the trigger of migration 0012).
SEARCH_TEXT_LIMIT = 200_000


class AttachmentKind(enum.StrEnum):
    IMAGE = "image"
    FILE = "file"


class AttachmentText(enum.StrEnum):
    """What is known of the text of an attachment."""

    NONE = "none"  # an image, or a file without text
    PENDING = "pending"
    READY = "ready"
    ERROR = "error"  # it could not be read
    TRUNCATED = "truncated"  # only its beginning is kept


class AttachmentStatus(enum.StrEnum):
    """What became of a file in the request that was sent (``context.Assembly``)."""

    SENT = "sent"
    CUT = "cut"
    LEFT_OUT = "left_out"
    UNREADABLE = "unreadable"


class Attachment(Base):
    """A file attached to a question. It belongs to the session: it is never searched and
    never part of the knowledge base. Before it is sent only its author sees it; after, who
    reads the session does.

    Removed after it was sent, it leaves its name and its TLP (answers were built from it),
    and nothing of its content."""

    __tablename__ = "attachments"
    __table_args__ = (
        CheckConstraint(_in("kind", AttachmentKind), name="ck_attachments_kind"),
        CheckConstraint(
            "tlp IN ('clear', 'green', 'amber', 'amber_strict', 'red')", name="ck_attachments_tlp"
        ),
        CheckConstraint(_in("text_status", AttachmentText), name="ck_attachments_text_status"),
        CheckConstraint(
            "tlp_marked IN ('clear', 'green', 'amber', 'amber_strict', 'red')",
            name="ck_attachments_tlp_marked",
        ),
        CheckConstraint(
            "CASE WHEN removed_at IS NULL THEN stored_path IS NOT NULL AND sha256 IS NOT NULL "
            "ELSE stored_path IS NULL AND sha256 IS NULL AND extracted_text IS NULL END",
            name="ck_attachments_removed",
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # The question it was first sent with; NULL until then.
    message_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("messages.id", ondelete="CASCADE"), index=True
    )
    author_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    # Found in the content, never taken from the name or the client.
    media_type: Mapped[str] = mapped_column(String(100), nullable=False)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # NULL, like ``stored_path``, only once removed.
    sha256: Mapped[str | None] = mapped_column(String(64))
    tlp: Mapped[str] = mapped_column(String(16), nullable=False, server_default="amber")
    # The strictest marking read in the file: ``tlp`` is never lower. NULL: none found.
    tlp_marked: Mapped[str | None] = mapped_column(String(16))
    # The marking raised the level that was asked for.
    tlp_raised: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    stored_path: Mapped[str | None] = mapped_column(String(200), index=True)
    text_status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="none")
    # Large: loaded only where it is needed.
    extracted_text: Mapped[str | None] = mapped_column(Text, deferred=True)
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = _created_at()
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    @property
    def removed(self) -> bool:
        return self.removed_at is not None


class MessageAttachment(Base):
    """A question carries an attachment. A variant of the question may carry it again."""

    __tablename__ = "message_attachments"
    __table_args__ = (
        CheckConstraint(_in("status", AttachmentStatus), name="ck_message_attachments_status"),
    )

    message_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("messages.id", ondelete="CASCADE"), primary_key=True
    )
    attachment_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("attachments.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    # NULL until a request was prepared with the question.
    status: Mapped[str | None] = mapped_column(String(16))


class MessageAttachmentProvenance(Base):
    """An attachment whose content may have reached the model for an answer: of its own
    question, or in the provenance of an earlier answer sent with it. Its TLP decides which
    provider may receive that answer later, as the documents' does."""

    __tablename__ = "message_attachment_provenance"

    message_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("messages.id", ondelete="CASCADE"), primary_key=True
    )
    attachment_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("attachments.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )


FEEDBACK_NOTE_MAX_CHARS = 2000


class AnswerFeedback(Base):
    """A user's rating of one answer: one per user and answer. ``reasons`` only with a
    ``down`` rating (checked by the API); the note's length is checked by the API."""

    __tablename__ = "answer_feedback"
    __table_args__ = (
        UniqueConstraint("message_id", "user_id", name="uq_answer_feedback_message_user"),
        CheckConstraint(_in("rating", FeedbackRating), name="ck_answer_feedback_rating"),
        CheckConstraint(
            f"reasons <@ ARRAY[{', '.join(repr(r.value) for r in FeedbackReason)}]::text[]",
            name="ck_answer_feedback_reasons",
        ),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    message_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("messages.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    rating: Mapped[str] = mapped_column(String(8), nullable=False)
    reasons: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text("'{}'::text[]")
    )
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()
    updated_at: Mapped[datetime] = _updated_at()


Index("ix_answer_feedback_created_at", AnswerFeedback.created_at)


class AuditEvent(Base):
    """Append-only record of changes. There is no update or delete path in the code."""

    __tablename__ = "audit_events"

    id: Mapped[uuid.UUID] = _uuid_pk()
    at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), index=True
    )
    actor_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id"), index=True
    )
    actor_username: Mapped[str | None] = mapped_column(String(150))
    action: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    target_type: Mapped[str] = mapped_column(String(64), nullable=False)
    target_id: Mapped[str | None] = mapped_column(String(200))
    # Public id of the API key the action was made with; NULL for a login session.
    api_key_public_id: Mapped[str | None] = mapped_column(String(8))
    details: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )


Index("ix_audit_events_target", AuditEvent.target_type, AuditEvent.target_id)


class SessionLabel(Base):
    """A name a user gives to group sessions. Theirs alone: nobody else sees it."""

    __tablename__ = "session_labels"
    __table_args__ = (
        Index("uq_session_labels_user_name", "user_id", text("lower(name)"), unique=True),
    )

    id: Mapped[uuid.UUID] = _uuid_pk()
    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(50), nullable=False)
    created_at: Mapped[datetime] = _created_at()


class SessionLabelLink(Base):
    __tablename__ = "session_label_links"

    label_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("session_labels.id", ondelete="CASCADE"), primary_key=True
    )
    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("sessions.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )


class SessionPin(Base):
    """A session a user keeps at the top of their own list."""

    __tablename__ = "session_pins"

    user_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    session_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("sessions.id", ondelete="CASCADE"),
        primary_key=True,
        index=True,
    )
    pinned_at: Mapped[datetime] = _created_at()
