"""Search in past sessions and in-app notifications.

- ``messages.tsv``: ``tsvector`` over the message text with the Italian and English
  configurations (stemmed words in both languages), GIN-indexed. A trigger keeps it:
  it is computed when a message is written with any status but ``streaming``, so an
  answer is indexed once, when it ends, not at every partial save; only the first
  200 000 characters are used, so a long text never exceeds the tsvector limit. Every
  existing message is indexed by this migration (one update of the whole table).
- ``ix_messages_content_trgm``: trigram index on the message text, for the exact match
  of identifiers (IP addresses, hashes, CVE ids), as for chunks.
- ``notifications``: one row per event and recipient. Kind and ids only, plus
  non-sensitive scalars in ``data``: never titles or text; they are rendered at read
  time through the reader's access checks. Partial indexes on its foreign keys keep
  deletes of sessions, messages, documents and runs cheap.
- ``notification_preferences``: per-user switch per kind (missing row: enabled).

Downgrade drops the tables (notifications are lost), the trigger, the indexes and the
column.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copy: later changes to the models must not change this revision.
_KINDS = (
    "session.invited",
    "session.level_changed",
    "document.changed",
    "document.index_failed",
    "feedback.received",
    "provider.down",
    "evaluation.run_finished",
)
_UUID = postgresql.UUID(as_uuid=True)
_TSV = "to_tsvector('italian', left({c}, 200000)) || to_tsvector('english', left({c}, 200000))"
_FOREIGN_KEYS = ("session_id", "message_id", "document_id", "run_id")


def _kind_check(table: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(
        f"kind IN ({', '.join(repr(k) for k in _KINDS)})", name=f"ck_{table}_kind"
    )


def _fk(name: str, target: str, ondelete: str) -> sa.Column[object]:
    return sa.Column(name, _UUID, sa.ForeignKey(target, ondelete=ondelete))


def upgrade() -> None:
    op.add_column("messages", sa.Column("tsv", postgresql.TSVECTOR()))
    op.execute(
        f"""
        CREATE FUNCTION messages_search_vector() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.status = 'streaming' THEN
                NEW.tsv := NULL;
            ELSIF TG_OP = 'INSERT' OR NEW.content IS DISTINCT FROM OLD.content
                    OR OLD.tsv IS NULL THEN
                NEW.tsv := {_TSV.format(c="NEW.content")};
            END IF;
            RETURN NEW;
        END
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER messages_search_vector BEFORE INSERT OR UPDATE OF content, status "
        "ON messages FOR EACH ROW EXECUTE FUNCTION messages_search_vector()"
    )
    # Backfill: every finished message gets its vector now.
    op.execute(
        f"UPDATE messages SET tsv = {_TSV.format(c='content')} "  # noqa: S608 - constant
        "WHERE status <> 'streaming'"
    )
    op.create_index("ix_messages_tsv", "messages", ["tsv"], postgresql_using="gin")
    op.create_index(
        "ix_messages_content_trgm",
        "messages",
        ["content"],
        postgresql_using="gin",
        postgresql_ops={"content": "gin_trgm_ops"},
    )

    op.create_table(
        "notifications",
        sa.Column("id", _UUID, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("user_id", _UUID, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("read_at", sa.DateTime(timezone=True)),
        _fk("session_id", "sessions.id", "CASCADE"),
        _fk("message_id", "messages.id", "CASCADE"),
        _fk("document_id", "documents.id", "CASCADE"),
        _fk("run_id", "eval_runs.id", "CASCADE"),
        sa.Column("provider_id", sa.String(64)),
        _fk("actor_id", "users.id", "SET NULL"),
        sa.Column(
            "data", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        _kind_check("notifications"),
    )
    op.create_index(
        "ix_notifications_user_read_created",
        "notifications",
        ["user_id", "read_at", sa.text("created_at DESC")],
    )

    for column in _FOREIGN_KEYS:
        op.create_index(
            f"ix_notifications_{column}",
            "notifications",
            [column],
            postgresql_where=sa.text(f"{column} IS NOT NULL"),
        )

    op.create_table(
        "notification_preferences",
        sa.Column(
            "user_id",
            _UUID,
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("kind", sa.String(32), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        _kind_check("notification_preferences"),
    )


def downgrade() -> None:
    op.drop_table("notification_preferences")
    for column in _FOREIGN_KEYS:
        op.drop_index(f"ix_notifications_{column}", table_name="notifications")
    op.drop_index("ix_notifications_user_read_created", table_name="notifications")
    op.drop_table("notifications")
    op.drop_index("ix_messages_content_trgm", table_name="messages")
    op.drop_index("ix_messages_tsv", table_name="messages")
    op.execute("DROP TRIGGER messages_search_vector ON messages")
    op.execute("DROP FUNCTION messages_search_vector()")
    op.drop_column("messages", "tsv")
