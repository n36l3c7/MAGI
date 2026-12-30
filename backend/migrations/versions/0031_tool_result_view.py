"""The structured view of a result of a tool.

- ``tool_calls.result_view``: what people are shown of an answer of Nik; NULL, nothing. Never
  given to the model; withheld and erased with ``result_text``.

Downgrade: the column is dropped.

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("tool_calls", sa.Column("result_view", postgresql.JSONB()))


def downgrade() -> None:
    op.drop_column("tool_calls", "result_view")
