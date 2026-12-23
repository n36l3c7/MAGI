"""Attachments: marking found in the file, removal after sending, what became of each.

- ``attachments.tlp_marked``: the strictest TLP marking read in the file, below which its
  level cannot go; ``tlp_raised``: it raised the level that was asked for. Files uploaded
  before this revision keep their level: it is read only at the upload.
- ``attachments.removed_at``: removed after it was sent. The row stays, with the name and the
  TLP; the bytes, their hash and the text do not.
- ``message_attachments.status``: what became of the file in the request that was sent.
- ``messages.run_by_id``: who had an answer written again (or compared), when it is not who
  asked the question.

Downgrade: refused while a removed attachment or an answer run by somebody else exists. The
older version would look for the file of the first, and take the second for an answer to who
asked the question, who would then read what was prepared for somebody else.

Revision ID: 0023
Revises: 0022
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("attachments", sa.Column("tlp_marked", sa.String(16)))
    op.add_column(
        "attachments", sa.Column("tlp_raised", sa.Boolean(), nullable=False, server_default="false")
    )
    op.add_column("attachments", sa.Column("removed_at", sa.DateTime(timezone=True)))
    op.alter_column("attachments", "stored_path", nullable=True)
    op.alter_column("attachments", "sha256", nullable=True)
    op.create_check_constraint(
        "ck_attachments_tlp_marked",
        "attachments",
        "tlp_marked IN ('clear', 'green', 'amber', 'amber_strict', 'red')",
    )
    op.create_check_constraint(
        "ck_attachments_removed",
        "attachments",
        "CASE WHEN removed_at IS NULL THEN stored_path IS NOT NULL AND sha256 IS NOT NULL "
        "ELSE stored_path IS NULL AND sha256 IS NULL AND extracted_text IS NULL END",
    )
    op.add_column("message_attachments", sa.Column("status", sa.String(16)))
    op.create_check_constraint(
        "ck_message_attachments_status",
        "message_attachments",
        "status IN ('sent', 'cut', 'left_out', 'unreadable')",
    )
    op.add_column("messages", sa.Column("run_by_id", postgresql.UUID(as_uuid=True)))
    op.create_foreign_key(
        "fk_messages_run_by_id", "messages", "users", ["run_by_id"], ["id"], ondelete="RESTRICT"
    )
    op.create_index(
        "ix_messages_run_by_id",
        "messages",
        ["run_by_id"],
        postgresql_where=sa.text("run_by_id IS NOT NULL"),
    )


def downgrade() -> None:
    found = op.get_bind().execute(
        sa.text(
            "SELECT (SELECT count(*) FROM attachments WHERE removed_at IS NOT NULL), "
            "(SELECT count(*) FROM messages WHERE run_by_id IS NOT NULL)"
        )
    )
    removed, run = found.one()
    if removed or run:
        raise RuntimeError(
            f"Refusing to downgrade below 0023: {removed} removed attachment(s) and {run} "
            "answer(s) run by somebody other than who asked, which the older version would "
            "misread. Delete their sessions first."
        )
    op.drop_index("ix_messages_run_by_id", table_name="messages")
    op.drop_constraint("fk_messages_run_by_id", "messages", type_="foreignkey")
    op.drop_column("messages", "run_by_id")
    op.drop_constraint("ck_message_attachments_status", "message_attachments", type_="check")
    op.drop_column("message_attachments", "status")
    op.drop_constraint("ck_attachments_removed", "attachments", type_="check")
    op.drop_constraint("ck_attachments_tlp_marked", "attachments", type_="check")
    op.alter_column("attachments", "sha256", nullable=False)
    op.alter_column("attachments", "stored_path", nullable=False)
    op.drop_column("attachments", "removed_at")
    op.drop_column("attachments", "tlp_raised")
    op.drop_column("attachments", "tlp_marked")
