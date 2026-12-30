"""Limits shared by the API processes.

- ``shared_windows`` (``UNLOGGED``): the events of a sliding window, one row per limit and
  subject.
- ``shared_leases`` (``UNLOGGED``): who holds or waits for a place of a gate, until when.

Downgrade: both tables are dropped; they hold nothing that lasts.

Revision ID: 0033
Revises: 0032
Create Date: 2026-12-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0033"
down_revision: str | None = "0032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "shared_windows",
        sa.Column("name", sa.String(64), primary_key=True),
        sa.Column("subject", sa.Text(), primary_key=True),
        sa.Column("hits", postgresql.ARRAY(sa.DateTime(timezone=True)), nullable=False),
        sa.Column("admitted", sa.Boolean(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        prefixes=["UNLOGGED"],
    )
    op.create_index("ix_shared_windows_expires_at", "shared_windows", ["expires_at"])
    op.create_table(
        "shared_leases",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("subject", sa.Text(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        prefixes=["UNLOGGED"],
    )
    op.create_index("ix_shared_leases_name_subject", "shared_leases", ["name", "subject"])


def downgrade() -> None:
    op.drop_table("shared_leases")
    op.drop_table("shared_windows")
