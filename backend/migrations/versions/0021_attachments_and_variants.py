"""Files attached to questions, and several answers to one question.

- ``attachments``: files of a session, with their TLP and the text read from them.
  ``message_attachments``: which question carries which file (a repeated question carries
  the same files). ``message_attachment_provenance``: the files whose content may have
  reached the model for an answer, directly or through its history.
- ``message_contexts.attachments``: what became of each file in the request that was sent.
- ``messages.replaces_id`` and ``messages.active``: the variants of a turn. Each variant is a
  question and its answer; ``replaces_id`` is the first question (or answer) of the turn, and
  one variant of a turn is active. Every message so far is the only variant of its turn.

Downgrade: refused while an answer was built from an attachment. Without these tables
nothing would keep it from a provider the TLP of the file does not allow; delete those
sessions first. Variants that are not active are deleted (there is no way to tell them from
turns of their own), and so are files never sent (their removal from the disk is left to
``file_removals``).

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID = postgresql.UUID(as_uuid=True)


def _links(name: str, *extra: sa.Column[int]) -> None:
    op.create_table(
        name,
        sa.Column(
            "message_id",
            _UUID,
            sa.ForeignKey("messages.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "attachment_id",
            _UUID,
            sa.ForeignKey("attachments.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        *extra,
    )
    op.create_index(f"ix_{name}_attachment_id", name, ["attachment_id"])


def upgrade() -> None:
    op.create_table(
        "attachments",
        sa.Column("id", _UUID, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column(
            "session_id", _UUID, sa.ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("message_id", _UUID, sa.ForeignKey("messages.id", ondelete="CASCADE")),
        sa.Column(
            "author_id", _UUID, sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
        ),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("media_type", sa.String(100), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("tlp", sa.String(16), nullable=False, server_default="amber"),
        sa.Column("stored_path", sa.String(200), nullable=False),
        sa.Column("text_status", sa.String(16), nullable=False, server_default="none"),
        sa.Column("extracted_text", sa.Text()),
        sa.Column("width", sa.Integer()),
        sa.Column("height", sa.Integer()),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint("kind IN ('image', 'file')", name="ck_attachments_kind"),
        sa.CheckConstraint(
            "tlp IN ('clear', 'green', 'amber', 'amber_strict', 'red')", name="ck_attachments_tlp"
        ),
        sa.CheckConstraint(
            "text_status IN ('none', 'pending', 'ready', 'error', 'truncated')",
            name="ck_attachments_text_status",
        ),
    )
    for column in ("session_id", "message_id", "author_id", "stored_path"):
        op.create_index(f"ix_attachments_{column}", "attachments", [column])
    _links("message_attachments", sa.Column("ordinal", sa.Integer(), nullable=False))
    _links("message_attachment_provenance")
    op.add_column(
        "message_contexts",
        sa.Column(
            "attachments",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    op.add_column(
        "messages", sa.Column("active", sa.Boolean(), nullable=False, server_default="true")
    )
    op.add_column("messages", sa.Column("replaces_id", _UUID))
    op.create_foreign_key(
        "fk_messages_replaces_id",
        "messages",
        "messages",
        ["replaces_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index("ix_messages_replaces_id", "messages", ["replaces_id"])
    op.create_index(
        "uq_messages_active_variant",
        "messages",
        [sa.text("coalesce(replaces_id, id)")],
        unique=True,
        postgresql_where=sa.text("active"),
    )


def downgrade() -> None:
    built = op.get_bind().execute(
        sa.text("SELECT count(DISTINCT message_id) FROM message_attachment_provenance")
    )
    if count := built.scalar_one():
        raise RuntimeError(
            f"Refusing to downgrade below 0021: {count} answer(s) were built from attachments, "
            "and nothing would keep them from a provider the TLP of the files does not allow. "
            "Delete their sessions first."
        )
    op.execute("INSERT INTO file_removals (path) SELECT DISTINCT stored_path FROM attachments")
    op.drop_index("uq_messages_active_variant", table_name="messages")
    # The variant kept may be a later one: it must not go with the one it replaced.
    op.execute("UPDATE messages SET replaces_id = NULL WHERE replaces_id IS NOT NULL")
    op.execute("DELETE FROM messages WHERE NOT active")
    op.drop_constraint("fk_messages_replaces_id", "messages", type_="foreignkey")
    op.drop_index("ix_messages_replaces_id", table_name="messages")
    op.drop_column("messages", "replaces_id")
    op.drop_column("messages", "active")
    op.drop_column("message_contexts", "attachments")
    op.drop_table("message_attachment_provenance")
    op.drop_table("message_attachments")
    op.drop_table("attachments")
