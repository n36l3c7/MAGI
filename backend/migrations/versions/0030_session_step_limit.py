"""A session's own limit of steps.

- ``sessions.step_limit``: the steps an autonomous answer of the session may take; NULL, the
  instance's values.

Downgrade: the column is dropped.

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("sessions", sa.Column("step_limit", sa.Integer()))
    op.create_check_constraint("ck_sessions_step_limit", "sessions", "step_limit BETWEEN 2 AND 500")


def downgrade() -> None:
    op.drop_constraint("ck_sessions_step_limit", "sessions")
    op.drop_column("sessions", "step_limit")
