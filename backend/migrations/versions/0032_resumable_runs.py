"""Answers that survive a restart.

- ``message_runs``: one row for each answer that runs or was interrupted: which process writes
  it, how often it was resumed, and the context it started from.
- ``message_steps.model_turn`` and ``tool_calls.found``: what the next step is built from and
  no other column holds. Kept while the answer runs.
- ``messages.resumed_at``: when the answer was last resumed.
- The usage ledger also keeps the steps that were cut off, with an estimate of their tokens.

Answers running during the upgrade have no row and are closed as interrupted, as before.

Downgrade: all of it is dropped; interrupted answers cannot be resumed any more. The rows of the
ledger are kept as answers, so that no month-to-date total goes down.

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0032"
down_revision: str | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_BEFORE = "'answer', 'judge', 'summary', 'suggestions', 'eval_answer', 'model_check'"


def _purposes(allowed: str) -> None:
    op.drop_constraint("ck_usage_events_purpose", "usage_events", type_="check")
    op.create_check_constraint("ck_usage_events_purpose", "usage_events", f"purpose IN ({allowed})")


def upgrade() -> None:
    op.create_table(
        "message_runs",
        sa.Column(
            "message_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("messages.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("claim_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("instance_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("parked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stop_requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("auto_resumes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("usage_event_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("input", postgresql.JSONB(), nullable=False),
        sa.Column("checkpoint", sa.Text(), nullable=True),
    )
    op.add_column("message_steps", sa.Column("model_turn", sa.Text(), nullable=True))
    op.add_column("tool_calls", sa.Column("found", sa.Text(), nullable=True))
    op.add_column("messages", sa.Column("resumed_at", sa.DateTime(timezone=True), nullable=True))
    _purposes(f"{_BEFORE}, 'interrupted'")


def downgrade() -> None:
    op.execute("UPDATE usage_events SET purpose = 'answer' WHERE purpose = 'interrupted'")
    _purposes(_BEFORE)
    op.drop_column("messages", "resumed_at")
    op.drop_column("tool_calls", "found")
    op.drop_column("message_steps", "model_turn")
    op.drop_table("message_runs")
