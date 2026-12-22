"""Answer quality, second part: judged evaluation, session summaries, suggestions.

- ``eval_cases.expected_facts`` and ``expected_answer_notes``: what a good answer says.
- ``eval_runs.mode`` (``retrieval``, as every earlier run, or ``answer``) with the
  answering ``model`` and the judge's provider and model; status ``stopped_budget``.
- ``eval_results``: the answer, the judge's status, scores and reasons, and the documents
  the answer was built from (the text is shown only while they are live and shared).
- ``usage_events.purpose``: what the tokens were spent for. Every earlier row is an
  ``answer``.
- ``session_summaries`` and ``session_summary_answers``: the stored summary of older turns
  and the answers it was made from (which decide who may read it), and
  ``message_contexts.summary_id``, the summary sent with an answer.
- ``messages.suggestions`` and ``sessions.suggestions_enabled`` (on: the instance setting
  decides).

Downgrade drops all of it: summaries, suggestions, judged answers and scores are lost,
runs stopped by a budget become ``failed``, and the usage rows of every purpose stay (so
costs do not change) without telling what they were for.

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copies: later changes to the models must not change this revision.
_OLD_STATUS = ("pending", "running", "done", "failed")
_NEW_STATUS = (*_OLD_STATUS, "stopped_budget")
_MODES = ("retrieval", "answer")
_JUDGE = ("judged", "judge_partial", "judge_skipped", "judge_failed")
_PURPOSES = ("answer", "judge", "summary", "suggestions", "eval_answer")


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _set_run_status(values: Sequence[str]) -> None:
    op.drop_constraint("ck_eval_runs_status", "eval_runs", type_="check")
    op.create_check_constraint("ck_eval_runs_status", "eval_runs", _in("status", values))


def upgrade() -> None:
    empty_texts = sa.text("'{}'::text[]")
    op.add_column(
        "eval_cases",
        sa.Column(
            "expected_facts",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=empty_texts,
        ),
    )
    op.add_column("eval_cases", sa.Column("expected_answer_notes", sa.Text()))

    op.add_column(
        "eval_runs",
        sa.Column("mode", sa.String(16), nullable=False, server_default="retrieval"),
    )
    op.create_check_constraint("ck_eval_runs_mode", "eval_runs", _in("mode", _MODES))
    op.add_column("eval_runs", sa.Column("model", sa.Text()))
    op.add_column("eval_runs", sa.Column("judge_provider", sa.Text()))
    op.add_column("eval_runs", sa.Column("judge_model", sa.Text()))
    _set_run_status(_NEW_STATUS)

    op.add_column("eval_results", sa.Column("answer", sa.Text()))
    op.add_column("eval_results", sa.Column("answer_error", sa.String(32)))
    op.add_column("eval_results", sa.Column("judge_status", sa.String(16)))
    op.create_check_constraint(
        "ck_eval_results_judge_status", "eval_results", _in("judge_status", _JUDGE)
    )
    for name in ("faithfulness", "coverage"):
        op.add_column("eval_results", sa.Column(name, sa.Float()))
        op.create_check_constraint(
            f"ck_eval_results_{name}", "eval_results", f"{name} BETWEEN 0 AND 1"
        )
        op.add_column("eval_results", sa.Column(f"{name}_reason", sa.Text()))
    op.add_column(
        "eval_results",
        sa.Column(
            "answer_document_ids",
            postgresql.ARRAY(postgresql.UUID(as_uuid=True)),
            nullable=False,
            server_default=sa.text("'{}'::uuid[]"),
        ),
    )

    op.add_column(
        "usage_events",
        sa.Column("purpose", sa.String(16), nullable=False, server_default="answer"),
    )
    op.create_check_constraint("ck_usage_events_purpose", "usage_events", _in("purpose", _PURPOSES))

    op.create_table(
        "session_summaries",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "session_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "up_to_message_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("messages.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("up_to_seq", sa.Integer(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("provider", sa.String(64), nullable=False),
        sa.Column("model", sa.String(200), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
    )
    op.create_index(
        "ix_session_summaries_session_seq", "session_summaries", ["session_id", "up_to_seq"]
    )
    op.create_table(
        "session_summary_answers",
        sa.Column(
            "summary_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("session_summaries.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "message_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("messages.id", ondelete="CASCADE"),
            primary_key=True,
        ),
    )
    op.create_index(
        "ix_session_summary_answers_message_id", "session_summary_answers", ["message_id"]
    )
    op.add_column(
        "message_contexts",
        sa.Column(
            "summary_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey(
                "session_summaries.id",
                ondelete="SET NULL",
                name="fk_message_contexts_summary_id",
            ),
        ),
    )
    op.create_index("ix_message_contexts_summary_id", "message_contexts", ["summary_id"])

    op.add_column(
        "messages",
        sa.Column(
            "suggestions",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=empty_texts,
        ),
    )
    op.add_column(
        "sessions",
        sa.Column("suggestions_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
    )


def downgrade() -> None:
    op.drop_column("sessions", "suggestions_enabled")
    op.drop_column("messages", "suggestions")
    op.drop_column("message_contexts", "summary_id")
    op.drop_table("session_summary_answers")
    op.drop_table("session_summaries")
    op.drop_column("usage_events", "purpose")
    for name in (
        "answer_document_ids",
        "coverage_reason",
        "coverage",
        "faithfulness_reason",
        "faithfulness",
        "judge_status",
        "answer_error",
        "answer",
    ):
        op.drop_column("eval_results", name)
    op.execute(
        "UPDATE eval_runs SET status = 'failed', error = coalesce(error, 'budget_exceeded') "
        "WHERE status = 'stopped_budget'"
    )
    _set_run_status(_OLD_STATUS)
    for name in ("judge_model", "judge_provider", "model", "mode"):
        op.drop_column("eval_runs", name)
    op.drop_column("eval_cases", "expected_answer_notes")
    op.drop_column("eval_cases", "expected_facts")
    # The instance settings of this version mean nothing to the previous one.
    op.execute(
        "DELETE FROM instance_settings WHERE key IN ('eval_judge_provider', 'eval_judge_model', "
        "'rerank_enabled', 'rerank_model', 'rerank_top_n', 'suggestions_enabled', "
        "'history_summary_enabled')"
    )
