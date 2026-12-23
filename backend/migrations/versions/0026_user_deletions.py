"""The personal material of a deleted user is kept for a while.

- ``user_deletions``: one row per deleted user whose material is still there, with what is
  needed to give the account back. Users deleted before this revision have none: nothing of
  theirs is left.
- ``messages.acknowledged_author_ids``: set on an answer that was being written when the
  owner of its session was deleted, so that it is shown like any other.

Downgrade: refused while such material exists. An earlier version would delete it at its next
sweep, and could not give the account back. Restore those users or purge them first. Answers
that were being written at a hand-over are withheld again.

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.create_table(
        "user_deletions",
        sa.Column(
            "user_id", _UUID, sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("username", sa.String(150), nullable=False),
        sa.Column("display_name", sa.String(200), nullable=False),
        sa.Column("email", sa.String(320)),
        sa.Column("role_id", _UUID, sa.ForeignKey("roles.id", ondelete="SET NULL")),
        sa.Column("answer_language", sa.String(8)),
        sa.Column("personal_instructions", sa.Text(), nullable=False, server_default=""),
        sa.Column("deleted_by", _UUID, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("purge_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_user_deletions_purge_at", "user_deletions", ["purge_at"])
    op.add_column("messages", sa.Column("acknowledged_author_ids", postgresql.ARRAY(_UUID)))


def downgrade() -> None:
    kept = op.get_bind().execute(sa.text("SELECT count(*) FROM user_deletions")).scalar_one()
    if kept:
        raise RuntimeError(
            f"Refusing to downgrade below 0026: the material of {kept} deleted user(s) is still "
            "kept, and would be lost. Restore or purge them first."
        )
    op.drop_column("messages", "acknowledged_author_ids")
    op.drop_table("user_deletions")
