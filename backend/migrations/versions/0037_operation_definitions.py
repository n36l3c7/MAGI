"""The definition an operation of a connected system was switched on with.

``tool_settings.definition``: a hash of all the system publishes of the operation. Null for the
settings there are: the next refresh of the catalogue fills it in, or sends to review what it
cannot vouch for (``integrations.nik``).

Downgrade: the column is dropped. "Safe" marks and session approvals of Nik lapse.

Revision ID: 0037
Revises: 0036
Create Date: 2026-12-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0037"
down_revision: str | None = "0036"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("tool_settings", sa.Column("definition", sa.String(64), nullable=True))


def downgrade() -> None:
    op.drop_column("tool_settings", "definition")
