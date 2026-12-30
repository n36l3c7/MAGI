"""ORM models for configured model providers and their governance: locality, the TLP
policy of the AT Field, versioned model prices and monthly budgets."""

import enum
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from magi.db import Base


class Locality(enum.StrEnum):
    """Where a provider runs, as far as the TLP policy is concerned."""

    LOCAL = "local"
    TRUSTED = "trusted"
    EXTERNAL = "external"


class TlpRule(enum.StrEnum):
    """What a TLP level of the policy admits: ``local`` only providers with locality
    local; ``trusted`` local or trusted; ``any`` every provider."""

    LOCAL = "local"
    TRUSTED = "trusted"
    ANY = "any"


def _in(column: str, values: type[enum.StrEnum]) -> str:
    return f"{column} IN ({', '.join(repr(v.value) for v in values)})"


class ProviderRow(Base):
    """One configured provider. ``api_key_encrypted`` is Fernet ciphertext, never plain."""

    __tablename__ = "providers"
    __table_args__ = (CheckConstraint(_in("locality", Locality), name="ck_providers_locality"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    display_name: Mapped[str] = mapped_column(String(100), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    base_url: Mapped[str | None] = mapped_column(Text)
    api_key_encrypted: Mapped[str | None] = mapped_column(Text)
    settings: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    # Fails closed: a provider nobody classified is treated as external.
    locality: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=Locality.EXTERNAL.value
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
    # Last recorded health check. Written by the health monitor and the test endpoint;
    # writing it never changes ``updated_at``.
    health_status: Mapped[str | None] = mapped_column(String(16))
    health_detail: Mapped[str | None] = mapped_column(String(200))
    health_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )


def _rule_column() -> Mapped[str]:
    return mapped_column(String(16), nullable=False)


class TlpPolicyRow(Base):
    """The instance-wide TLP policy: one row (``id = 1``), one column per TLP level.
    Column names are the ``documents.tlp`` values (see ``magi.balthasar.tlp_policy``)."""

    __tablename__ = "tlp_policy"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_tlp_policy_single_row"),
        *(
            CheckConstraint(_in(level, TlpRule), name=f"ck_tlp_policy_{level}")
            for level in ("red", "amber_strict", "amber", "green", "clear")
        ),
    )

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, server_default="1")
    red: Mapped[str] = _rule_column()
    amber_strict: Mapped[str] = _rule_column()
    amber: Mapped[str] = _rule_column()
    green: Mapped[str] = _rule_column()
    clear: Mapped[str] = _rule_column()
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )


class ModelPrice(Base):
    """Price of one model of a provider from ``valid_from`` on (per million tokens).
    A new price is a new row: past answers keep the price valid when they were made."""

    __tablename__ = "model_prices"
    __table_args__ = (
        CheckConstraint("input_per_million >= 0", name="ck_model_prices_input"),
        CheckConstraint("output_per_million >= 0", name="ck_model_prices_output"),
        Index(
            "ix_model_prices_lookup",
            "provider_id",
            "model",
            text("valid_from DESC"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    provider_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("providers.id", ondelete="CASCADE"), nullable=False
    )
    model: Mapped[str] = mapped_column(String(200), nullable=False)
    # Both NULL: an end marker (the price was withdrawn from ``valid_from`` on); answers
    # made after it have an unknown cost.
    input_per_million: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    output_per_million: Mapped[Decimal | None] = mapped_column(Numeric(12, 4))
    valid_from: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )


class ProviderBudget(Base):
    """Monthly spending limit of a provider (in the instance currency)."""

    __tablename__ = "provider_budgets"
    __table_args__ = (
        CheckConstraint("monthly_limit >= 0", name="ck_provider_budgets_limit"),
        CheckConstraint(
            "warn_at_percent BETWEEN 1 AND 100", name="ck_provider_budgets_warn_at_percent"
        ),
    )

    provider_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("providers.id", ondelete="CASCADE"), primary_key=True
    )
    monthly_limit: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False)
    warn_at_percent: Mapped[int] = mapped_column(Integer, nullable=False, server_default="80")
    hard_stop: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    # First day of the month a ``budget.warning`` was last sent for (once per month).
    warned_month: Mapped[date | None] = mapped_column(Date)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )


class UsagePurpose(enum.StrEnum):
    """What a model call was made for."""

    ANSWER = "answer"
    # The rolling summary of a session's older turns.
    SUMMARY = "summary"
    SUGGESTIONS = "suggestions"
    # Evaluation runs: the answers, and the judge that scores them.
    EVAL_ANSWER = "eval_answer"
    JUDGE = "judge"
    # The call that verifies a model added by hand.
    MODEL_CHECK = "model_check"
    # A step of an answer cut off by a restart: its tokens are an estimate.
    INTERRUPTED = "interrupted"


class ModelCallInFlight(Base):
    """A model call around the answers (summary, suggestions, evaluation) that has not
    ended: what it may still cost counts toward the budget. The answers themselves are
    counted from ``messages``. A row left by a process that died stops counting at
    ``expires_at`` (database clock)."""

    __tablename__ = "model_calls_in_flight"
    __table_args__ = {"prefixes": ["UNLOGGED"]}

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    provider_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    model: Mapped[str] = mapped_column(String(200), nullable=False)
    purpose: Mapped[str] = mapped_column(String(16), nullable=False)
    max_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ModelSetting(Base):
    """What an admin said about one model of a provider: that it exists although the
    provider does not list it (``manual``), and whether it reads images, reasons or calls
    tools (NULL: as the provider says). ``tools_refused``: the provider refused a request
    with tools for it."""

    __tablename__ = "model_settings"

    provider_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("providers.id", ondelete="CASCADE"), primary_key=True
    )
    model_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    manual: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    display_name: Mapped[str | None] = mapped_column(String(200))
    vision: Mapped[bool | None] = mapped_column(Boolean)
    reasoning: Mapped[bool | None] = mapped_column(Boolean)
    tools: Mapped[bool | None] = mapped_column(Boolean)
    tools_refused: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class UsageEvent(Base):
    """The usage ledger: one row per model call that reported tokens, appended when the
    call ends (``purpose`` says what it was for). No foreign key to messages or sessions,
    so deleting either never lowers usage, costs or a month-to-date total; ``user_id``
    (who asked) becomes NULL when the user is deleted. ``created_at`` is the answer's
    creation time (its price)."""

    __tablename__ = "usage_events"
    __table_args__ = (
        CheckConstraint(_in("purpose", UsagePurpose), name="ck_usage_events_purpose"),
        Index("ix_usage_events_provider_created", "provider_id", "created_at"),
        Index("ix_usage_events_user_created", "user_id", "created_at"),
        Index("ix_usage_events_created", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    provider_id: Mapped[str] = mapped_column(String(64), nullable=False)
    model: Mapped[str] = mapped_column(String(200), nullable=False)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    # Part of ``output_tokens``, so the cost includes it.
    reasoning_tokens: Mapped[int | None] = mapped_column(Integer)
    purpose: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=UsagePurpose.ANSWER.value
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
