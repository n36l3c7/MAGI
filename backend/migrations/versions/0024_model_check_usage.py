"""The usage ledger also keeps the call that verifies a model added by hand.

Downgrade: those rows are kept as answers, the purpose of every row before revision 0016, so
that no month-to-date total goes down.

Revision ID: 0024
Revises: 0023
Create Date: 2026-12-23
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_BEFORE = "'answer', 'judge', 'summary', 'suggestions', 'eval_answer'"


def _check(purposes: str) -> None:
    op.drop_constraint("ck_usage_events_purpose", "usage_events", type_="check")
    op.create_check_constraint(
        "ck_usage_events_purpose", "usage_events", f"purpose IN ({purposes})"
    )


def upgrade() -> None:
    _check(f"{_BEFORE}, 'model_check'")


def downgrade() -> None:
    op.execute("UPDATE usage_events SET purpose = 'answer' WHERE purpose = 'model_check'")
    _check(_BEFORE)
