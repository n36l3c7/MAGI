"""Orchestrator: session collections and sources, saved context of every answer.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID = postgresql.UUID(as_uuid=True)


def _fk(target: str, ondelete: str) -> sa.ForeignKey:
    return sa.ForeignKey(target, ondelete=ondelete)


def upgrade() -> None:
    op.create_table(
        "session_collections",
        sa.Column("session_id", _UUID, _fk("sessions.id", "CASCADE"), primary_key=True),
        sa.Column("collection_id", _UUID, _fk("collections.id", "CASCADE"), primary_key=True),
    )
    op.create_index(
        "ix_session_collections_collection_id", "session_collections", ["collection_id"]
    )

    op.create_table(
        "session_sources",
        sa.Column("session_id", _UUID, _fk("sessions.id", "CASCADE"), primary_key=True),
        sa.Column("document_id", _UUID, _fk("documents.id", "CASCADE"), primary_key=True),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("set_by", _UUID, _fk("users.id", "SET NULL")),
        sa.Column(
            "set_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint("state IN ('pinned', 'excluded')", name="ck_session_sources_state"),
    )
    op.create_index("ix_session_sources_document_id", "session_sources", ["document_id"])

    op.create_table(
        "message_contexts",
        sa.Column("message_id", _UUID, _fk("messages.id", "CASCADE"), primary_key=True),
        sa.Column("question_message_id", _UUID, _fk("messages.id", "SET NULL")),
        sa.Column("provider", sa.String(64), nullable=False),
        sa.Column("model", sa.String(200), nullable=False),
        sa.Column("prompt_version", sa.String(32), nullable=False),
        sa.Column("budget_tokens", sa.Integer(), nullable=False),
        sa.Column(
            "composition",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "at_field_excluded",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("search_query", sa.Text(), nullable=False, server_default=""),
        sa.Column("system_prompt", sa.Text(), nullable=False, server_default=""),
        sa.Column("user_turn", sa.Text(), nullable=False, server_default=""),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )

    op.create_table(
        "message_context_items",
        sa.Column("message_id", _UUID, primary_key=True),
        sa.Column("ordinal", sa.Integer(), primary_key=True),
        sa.Column("label", sa.String(16), nullable=False),
        sa.Column("origin", sa.String(16), nullable=False),
        sa.Column("document_id", _UUID, _fk("documents.id", "RESTRICT"), nullable=False),
        sa.Column("version_id", _UUID, _fk("document_versions.id", "RESTRICT"), nullable=False),
        sa.Column("chunk_id", _UUID, _fk("chunks.id", "SET NULL")),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("heading_path", sa.Text(), nullable=False, server_default=""),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("token_count", sa.Integer(), nullable=False),
        sa.Column(
            "reasons",
            postgresql.ARRAY(sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::text[]"),
        ),
        sa.Column(
            "scores", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")
        ),
        sa.Column("cited", sa.Boolean(), nullable=False, server_default="false"),
        sa.CheckConstraint(
            "origin IN ('retrieved', 'pinned')", name="ck_message_context_items_origin"
        ),
        sa.ForeignKeyConstraint(
            ["message_id"], ["message_contexts.message_id"], ondelete="CASCADE"
        ),
    )
    op.create_index(
        "ix_message_context_items_document",
        "message_context_items",
        ["document_id", "version_id"],
    )


def downgrade() -> None:
    op.drop_table("message_context_items")
    op.drop_table("message_contexts")
    op.drop_table("session_sources")
    op.drop_table("session_collections")
