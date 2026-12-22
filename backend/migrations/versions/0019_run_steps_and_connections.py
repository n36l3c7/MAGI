"""Progress of evaluation runs, open live connections of each API process.

- ``eval_runs.steps``: how far a run has got, as counts; NULL for runs made before.
- ``api_instances.connections``: live streams the process had open at its last heartbeat.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("eval_runs", sa.Column("steps", postgresql.JSONB()))
    op.add_column(
        "api_instances",
        sa.Column("connections", sa.Integer(), nullable=False, server_default=sa.text("0")),
    )


def downgrade() -> None:
    op.drop_column("api_instances", "connections")
    op.drop_column("eval_runs", "steps")
