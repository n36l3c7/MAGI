"""State shared by several API processes, model calls in flight, user deletion.

- ``api_instances``, ``live_presence``, ``live_answers``, ``live_drafts`` (``UNLOGGED``):
  what the API processes read from each other. Short-lived, no history.
- ``model_calls_in_flight`` (``UNLOGGED``): calls around the answers (summaries,
  suggestions, evaluation) waiting for a provider, for the budgets.
- ``users.deleted_at``: the account was deleted and its row is only a tombstone.
- Permission ``users.delete`` for the system ``admin`` role. Nobody can manage a user who
  holds a permission they lack: custom roles holding ``users.manage`` could already not
  manage administrators (0017), so none needs it.

Downgrade: accounts already deleted stay inactive, without a name or credentials. Upgrading
again finds them by that shape and marks them deleted again.

Revision ID: 0018
Revises: 0017
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID = postgresql.UUID(as_uuid=True)
_PERMISSION = "users.delete"


def _ref(name: str, target: str, *, primary_key: bool = False) -> sa.Column[object]:
    return sa.Column(
        name,
        _UUID,
        sa.ForeignKey(target, ondelete="CASCADE"),
        primary_key=primary_key,
        nullable=False,
    )


def _now(name: str) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


def upgrade() -> None:
    op.add_column("users", sa.Column("deleted_at", sa.DateTime(timezone=True)))
    # Accounts deleted before a downgrade: only a deletion leaves a row like this one.
    op.execute(
        "UPDATE users SET deleted_at = updated_at "
        "WHERE username = 'deleted-' || id AND display_name = 'Deleted user' "
        "AND NOT is_active AND password_hash IS NULL AND email IS NULL"
    )
    op.create_table(
        "api_instances",
        sa.Column("id", _UUID, primary_key=True),
        _now("started_at"),
        _now("seen_at"),
        prefixes=["UNLOGGED"],
    )
    op.create_table(
        "live_presence",
        _ref("instance_id", "api_instances.id", primary_key=True),
        _ref("session_id", "sessions.id", primary_key=True),
        _ref("user_id", "users.id", primary_key=True),
        sa.Column("level", sa.String(16), nullable=False),
        prefixes=["UNLOGGED"],
    )
    op.create_index("ix_live_presence_session_id", "live_presence", ["session_id"])
    op.create_table(
        "live_answers",
        _ref("message_id", "messages.id", primary_key=True),
        _ref("session_id", "sessions.id"),
        sa.Column("instance_id", _UUID, nullable=False),
        sa.Column("asker_id", _UUID, nullable=False),
        sa.Column("owner_id", _UUID, nullable=False),
        sa.Column("api_key_id", _UUID),
        sa.Column(
            "phases", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
        sa.Column("document_ids", postgresql.ARRAY(_UUID)),
        sa.Column(
            "retrieved",
            postgresql.ARRAY(_UUID),
            nullable=False,
            server_default=sa.text("'{}'::uuid[]"),
        ),
        prefixes=["UNLOGGED"],
    )
    op.create_index("ix_live_answers_session_id", "live_answers", ["session_id"])
    op.create_table(
        "live_drafts",
        _ref("session_id", "sessions.id", primary_key=True),
        _ref("author_id", "users.id"),
        sa.Column("text", sa.Text(), nullable=False),
        prefixes=["UNLOGGED"],
    )
    op.create_table(
        "model_calls_in_flight",
        sa.Column("id", _UUID, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("provider_id", sa.String(64), nullable=False),
        sa.Column("model", sa.String(200), nullable=False),
        sa.Column("purpose", sa.String(16), nullable=False),
        sa.Column("max_tokens", sa.Integer(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        prefixes=["UNLOGGED"],
    )
    op.create_index(
        "ix_model_calls_in_flight_provider_id", "model_calls_in_flight", ["provider_id"]
    )
    op.execute(
        sa.text(
            "UPDATE roles SET permissions = array_append(permissions, :p) "
            "WHERE is_admin_role AND NOT (:p = ANY(permissions))"
        ).bindparams(p=_PERMISSION)
    )


def downgrade() -> None:
    op.execute(
        sa.text("UPDATE roles SET permissions = array_remove(permissions, :p)").bindparams(
            p=_PERMISSION
        )
    )
    for table in (
        "model_calls_in_flight",
        "live_drafts",
        "live_answers",
        "live_presence",
        "api_instances",
    ):
        op.drop_table(table)
    op.drop_column("users", "deleted_at")
