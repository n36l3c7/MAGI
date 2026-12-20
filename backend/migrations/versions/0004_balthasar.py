"""Balthasar: providers, chat messages, sessions.provider foreign key.

Seeds two providers, both enabled (a provider is usable only when it is also
configured): ``claude`` and ``local`` (OpenAI-compatible; its base URL comes from
OLLAMA_BASE_URL at run time unless an administrator stores one). Existing sessions that
name an unknown provider are moved to ``local`` so the foreign key can be added.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-20
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_SESSIONS_FK = "sessions_provider_fkey"


def _ts(name: str, nullable: bool = True, default_now: bool = False) -> sa.Column[object]:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=nullable,
        server_default=sa.func.now() if default_now else None,
    )


def upgrade() -> None:
    providers = op.create_table(
        "providers",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("display_name", sa.String(100), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("base_url", sa.Text()),
        sa.Column("api_key_encrypted", sa.Text()),
        sa.Column(
            "settings",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        _ts("updated_at", nullable=False, default_now=True),
        sa.Column(
            "updated_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
        ),
    )
    op.bulk_insert(
        providers,
        [
            {
                "id": "claude",
                "kind": "claude",
                "display_name": "Claude",
                "enabled": True,
            },
            {
                "id": "local",
                "kind": "openai_compatible",
                "display_name": "Local (Ollama)",
                "enabled": True,
            },
        ],
    )

    op.execute(
        "UPDATE sessions SET provider = lower(provider) "
        "WHERE lower(provider) IN ('claude', 'local') AND provider <> lower(provider)"
    )
    op.execute("UPDATE sessions SET provider = 'local' WHERE provider NOT IN ('claude', 'local')")
    op.create_foreign_key(
        _SESSIONS_FK, "sessions", "providers", ["provider"], ["id"], ondelete="RESTRICT"
    )

    op.create_table(
        "messages",
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            primary_key=True,
            server_default=sa.text("gen_random_uuid()"),
        ),
        sa.Column(
            "session_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False, server_default=""),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("provider", sa.String(64)),
        sa.Column("model", sa.String(200)),
        sa.Column("input_tokens", sa.Integer()),
        sa.Column("output_tokens", sa.Integer()),
        sa.Column("stop_reason", sa.String(64)),
        sa.Column("error_kind", sa.String(32)),
        _ts("created_at", nullable=False),
        _ts("updated_at", nullable=False),
        _ts("completed_at"),
        sa.UniqueConstraint("session_id", "seq", name="uq_messages_session_seq"),
        sa.CheckConstraint("role IN ('user', 'assistant')", name="ck_messages_role"),
        sa.CheckConstraint(
            "status IN ('complete', 'streaming', 'error', 'cancelled')", name="ck_messages_status"
        ),
    )
    op.create_index(
        "uq_messages_one_streaming",
        "messages",
        ["session_id"],
        unique=True,
        postgresql_where=sa.text("status = 'streaming'"),
    )


def downgrade() -> None:
    op.drop_index("uq_messages_one_streaming", table_name="messages")
    op.drop_table("messages")
    op.drop_constraint(_SESSIONS_FK, "sessions", type_="foreignkey")
    op.drop_table("providers")
