"""Answer quality: model knowledge switch, grounding, feedback, retrieval evaluation.

- ``sessions.model_knowledge``: whether answers may add the model's general knowledge
  (always labelled). Existing sessions keep today's behaviour: true.
- ``messages.grounding`` (``sourced`` / ``partial`` / ``none``, NULL for questions and
  older answers) and ``messages.model_knowledge`` (the switch as it was for the turn).
- ``answer_feedback``: one rating per user and answer, with reasons and a note.
- ``eval_cases``, ``eval_runs``, ``eval_results``: the retrieval evaluation set and its
  runs.
- Permissions ``feedback.read``, ``evaluation.read`` and ``evaluation.manage`` for the
  system ``admin`` role, ``evaluation.read`` for ``editor``.

Downgrade drops the tables and columns (feedback, cases and runs are lost) and removes
the permissions from every role.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copies: later changes to the models must not change this revision.
_GROUNDING = ("sourced", "partial", "none")
_RATINGS = ("up", "down")
_REASONS = ("wrong_source", "missing_source", "invented", "incomplete", "other")
_KINDS = ("exact", "semantic", "entity", "off_topic")
_RUN_STATUS = ("pending", "running", "done", "failed")
# Frozen: system roles seeded by 0002 (system roles cannot be renamed) and what each gains.
_GRANTS = {
    "admin": ("feedback.read", "evaluation.read", "evaluation.manage"),
    "editor": ("evaluation.read",),
}
_PERMISSIONS = ("feedback.read", "evaluation.read", "evaluation.manage")


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _uuid_pk() -> sa.Column[object]:
    return sa.Column(
        "id",
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    )


def _now(name: str) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


def _user_fk(name: str) -> sa.Column[object]:
    return sa.Column(
        name, postgresql.UUID(as_uuid=True), sa.ForeignKey("users.id", ondelete="SET NULL")
    )


def upgrade() -> None:
    op.add_column(
        "sessions",
        sa.Column("model_knowledge", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.add_column("messages", sa.Column("grounding", sa.String(16)))
    op.create_check_constraint("ck_messages_grounding", "messages", _in("grounding", _GROUNDING))
    op.add_column("messages", sa.Column("model_knowledge", sa.Boolean()))

    op.create_table(
        "answer_feedback",
        _uuid_pk(),
        sa.Column(
            "message_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("messages.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("rating", sa.String(8), nullable=False),
        sa.Column(
            "reasons",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column("note", sa.Text()),
        _now("created_at"),
        _now("updated_at"),
        sa.UniqueConstraint("message_id", "user_id", name="uq_answer_feedback_message_user"),
        sa.CheckConstraint(_in("rating", _RATINGS), name="ck_answer_feedback_rating"),
        sa.CheckConstraint(
            f"reasons <@ ARRAY[{', '.join(repr(r) for r in _REASONS)}]::text[]",
            name="ck_answer_feedback_reasons",
        ),
    )
    op.create_index("ix_answer_feedback_user_id", "answer_feedback", ["user_id"])
    op.create_index("ix_answer_feedback_created_at", "answer_feedback", ["created_at"])

    op.create_table(
        "eval_cases",
        _uuid_pk(),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column(
            "collection_ids",
            postgresql.ARRAY(postgresql.UUID(as_uuid=True)),
            nullable=False,
            server_default=sa.text("'{}'::uuid[]"),
        ),
        sa.Column(
            "expected_document_ids",
            postgresql.ARRAY(postgresql.UUID(as_uuid=True)),
            nullable=False,
            server_default=sa.text("'{}'::uuid[]"),
        ),
        sa.Column(
            "expected_phrases",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column("notes", sa.Text()),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        _user_fk("created_by"),
        _now("created_at"),
        _now("updated_at"),
        sa.CheckConstraint(_in("kind", _KINDS), name="ck_eval_cases_kind"),
    )

    op.create_table(
        "eval_runs",
        _uuid_pk(),
        sa.Column("label", sa.Text()),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("provider_id", sa.Text()),
        _user_fk("started_by"),
        _now("started_at"),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column(
            "settings",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("metrics", postgresql.JSONB()),
        sa.Column("error", sa.Text()),
        sa.CheckConstraint(_in("status", _RUN_STATUS), name="ck_eval_runs_status"),
    )
    op.create_index("ix_eval_runs_started_at", "eval_runs", ["started_at"])
    # At most one run pending or running at a time, enforced by the database.
    op.execute(
        "CREATE UNIQUE INDEX uq_eval_runs_one_active ON eval_runs ((true)) "
        "WHERE status IN ('pending', 'running')"
    )

    op.create_table(
        "eval_results",
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("eval_runs.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("position", sa.Integer(), primary_key=True),
        sa.Column(
            "case_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("eval_cases.id", ondelete="SET NULL"),
        ),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("hit_rank", sa.Integer()),
        sa.Column("passed", sa.Boolean(), nullable=False),
        sa.Column(
            "retrieved",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.CheckConstraint(_in("kind", _KINDS), name="ck_eval_results_kind"),
    )
    op.create_index("ix_eval_results_case_id", "eval_results", ["case_id"])

    for role, granted in _GRANTS.items():
        for permission in granted:
            op.execute(
                sa.text(
                    "UPDATE roles SET permissions = array_append(permissions, :p) "
                    "WHERE is_system AND name = :r AND NOT (:p = ANY(permissions))"
                ).bindparams(p=permission, r=role)
            )


def downgrade() -> None:
    for permission in _PERMISSIONS:
        op.execute(
            sa.text("UPDATE roles SET permissions = array_remove(permissions, :p)").bindparams(
                p=permission
            )
        )
    op.drop_index("ix_eval_results_case_id", table_name="eval_results")
    op.drop_table("eval_results")
    op.drop_index("ix_eval_runs_started_at", table_name="eval_runs")
    op.drop_table("eval_runs")
    op.drop_table("eval_cases")
    op.drop_index("ix_answer_feedback_created_at", table_name="answer_feedback")
    op.drop_index("ix_answer_feedback_user_id", table_name="answer_feedback")
    op.drop_table("answer_feedback")
    op.drop_column("messages", "model_knowledge")
    op.drop_constraint("ck_messages_grounding", "messages", type_="check")
    op.drop_column("messages", "grounding")
    op.drop_column("sessions", "model_knowledge")
