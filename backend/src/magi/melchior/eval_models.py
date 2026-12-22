"""ORM models of the evaluation: cases, runs and per-case results.

A case is a question with what retrieval should find (documents, phrases) or, for
``off_topic`` cases, that nothing relevant exists, and optionally the facts a good answer
states. A run evaluates retrieval, as a synthetic reader of shared documents, and in
``answer`` mode also a generated answer, scored by a judge model; its results copy the
question and kind of each case, so a run stays readable after its cases change or are
deleted.
"""

import enum
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

import magi.casper.models  # noqa: F401  (registers "users")
from magi.db import Base


class EvalCaseKind(enum.StrEnum):
    EXACT = "exact"
    SEMANTIC = "semantic"
    ENTITY = "entity"
    OFF_TOPIC = "off_topic"


class EvalRunStatus(enum.StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    # The monthly budget of a provider ran out: the cases done so far are kept.
    STOPPED_BUDGET = "stopped_budget"


class EvalRunMode(enum.StrEnum):
    RETRIEVAL = "retrieval"
    ANSWER = "answer"


class JudgeStatus(enum.StrEnum):
    JUDGED = "judged"
    # Judged, but on fewer passages than retrieval found: the judge's provider may not
    # read the others.
    PARTIAL = "judge_partial"
    # The judge's provider may read none of the passages: nothing was sent to it.
    SKIPPED = "judge_skipped"
    # No valid verdict after the retries.
    FAILED = "judge_failed"


def _in(column: str, enum_type: type[enum.StrEnum]) -> str:
    return f"{column} IN ({', '.join(repr(m.value) for m in enum_type)})"


class EvalCase(Base):
    __tablename__ = "eval_cases"
    __table_args__ = (CheckConstraint(_in("kind", EvalCaseKind), name="ck_eval_cases_kind"),)

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    question: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    # Collections the search is limited to (empty: every collection).
    collection_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), nullable=False, server_default=text("'{}'::uuid[]")
    )
    expected_document_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), nullable=False, server_default=text("'{}'::uuid[]")
    )
    expected_phrases: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text("'{}'::text[]")
    )
    notes: Mapped[str | None] = mapped_column(Text)
    # Short statements a good answer contains, and notes for the judge (answer runs).
    expected_facts: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text("'{}'::text[]")
    )
    expected_answer_notes: Mapped[str | None] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    created_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class EvalRun(Base):
    __tablename__ = "eval_runs"
    __table_args__ = (
        CheckConstraint(_in("status", EvalRunStatus), name="ck_eval_runs_status"),
        CheckConstraint(_in("mode", EvalRunMode), name="ck_eval_runs_mode"),
        Index("ix_eval_runs_started_at", "started_at"),
        Index(
            "uq_eval_runs_one_active",
            text("(true)"),
            unique=True,
            postgresql_where=text("status IN ('pending', 'running')"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )
    label: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    mode: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=EvalRunMode.RETRIEVAL.value
    )
    # The provider whose AT Field was applied (NULL: no provider filter); in ``answer``
    # mode it also writes the answers, with ``model``.
    provider_id: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(Text)
    judge_provider: Mapped[str | None] = mapped_column(Text)
    judge_model: Mapped[str | None] = mapped_column(Text)
    started_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL")
    )
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Snapshot of the search settings the run used.
    settings: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    # {overall: {...}, by_kind: {...}} once done.
    metrics: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(Text)
    # {cases, search, answer, judge, save}: how far the run got, as counts.
    steps: Mapped[dict[str, int] | None] = mapped_column(JSONB)


class EvalResult(Base):
    __tablename__ = "eval_results"
    __table_args__ = (
        CheckConstraint(_in("kind", EvalCaseKind), name="ck_eval_results_kind"),
        CheckConstraint(_in("judge_status", JudgeStatus), name="ck_eval_results_judge_status"),
        CheckConstraint("faithfulness BETWEEN 0 AND 1", name="ck_eval_results_faithfulness"),
        CheckConstraint("coverage BETWEEN 0 AND 1", name="ck_eval_results_coverage"),
    )

    run_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("eval_runs.id", ondelete="CASCADE"), primary_key=True
    )
    position: Mapped[int] = mapped_column(Integer, primary_key=True)
    case_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("eval_cases.id", ondelete="SET NULL"), index=True
    )
    question: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    # Rank (1-based) of the first expected document retrieved; NULL when none was.
    hit_rank: Mapped[int | None] = mapped_column(Integer)
    passed: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # [{document_id, title, score, reason}] in rank order.
    retrieved: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    # ``answer`` runs only. The answer and the judge's reasons are untrusted text built
    # from ``answer_document_ids`` (the expected documents too, once the judge got facts):
    # shown only while all of them are live and shared.
    answer: Mapped[str | None] = mapped_column(Text)
    # Kind of provider failure when there is no answer.
    answer_error: Mapped[str | None] = mapped_column(String(32))
    judge_status: Mapped[str | None] = mapped_column(String(16))
    faithfulness: Mapped[float | None] = mapped_column(Float)
    faithfulness_reason: Mapped[str | None] = mapped_column(Text)
    # NULL also when the case lists no expected fact.
    coverage: Mapped[float | None] = mapped_column(Float)
    coverage_reason: Mapped[str | None] = mapped_column(Text)
    answer_document_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), nullable=False, server_default=text("'{}'::uuid[]")
    )
