"""Collections can be archived; the admin role is identified by a flag, not by its name.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("collections", sa.Column("archived_at", sa.DateTime(timezone=True)))
    op.add_column(
        "roles",
        sa.Column("is_admin_role", sa.Boolean(), nullable=False, server_default="false"),
    )
    # The system admin role seeded by 0002 (system roles cannot be renamed).
    op.execute("UPDATE roles SET is_admin_role = true WHERE is_system AND name = 'admin'")
    op.create_index(
        "uq_roles_admin_role",
        "roles",
        ["is_admin_role"],
        unique=True,
        postgresql_where=sa.text("is_admin_role"),
    )


def downgrade() -> None:
    op.drop_index("uq_roles_admin_role", table_name="roles")
    op.drop_column("roles", "is_admin_role")
    op.drop_column("collections", "archived_at")
