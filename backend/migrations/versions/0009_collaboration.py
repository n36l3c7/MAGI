"""Collaborative sessions: team access, named members, the floor, message authors.

- ``sessions.team_access`` (``none`` / ``read`` / ``write``): existing shared sessions
  become ``read``, which is what sharing meant until now.
- ``session_members``: users invited by the owner with a level (``read`` / ``write``).
- ``sessions.floor_user_id`` / ``floor_expires_at``: who may write now.
- ``messages.author_id``: who asked; user messages are backfilled with the session owner
  (the only one who could ask until now).
- Permission ``sessions.collaborate`` added to the three system roles.
- ``message_provenance``: per answer, every document whose text may have reached the
  model for it, directly (its context items) or through the earlier answers sent as
  history. Backfilled conservatively: an existing answer inherits the documents of
  every earlier answer of its session.

``sessions.visibility`` stays and is derived from the two sharing settings.

Downgrade: a session shared with the team stays shared; one shared with named members
only becomes private (the older code has no members). Members, floor, authors,
provenance and the permission are removed.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_PERMISSION = "sessions.collaborate"
# Frozen: the system roles seeded by 0002 (system roles cannot be renamed).
_SYSTEM_ROLES = ("reader", "editor", "admin")


def upgrade() -> None:
    op.add_column(
        "sessions",
        sa.Column("team_access", sa.String(16), nullable=False, server_default="none"),
    )
    op.create_check_constraint(
        "ck_sessions_team_access", "sessions", "team_access IN ('none', 'read', 'write')"
    )
    op.execute("UPDATE sessions SET team_access = 'read' WHERE visibility = 'shared'")
    op.add_column(
        "sessions",
        sa.Column(
            "floor_user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
        ),
    )
    op.add_column("sessions", sa.Column("floor_expires_at", sa.DateTime(timezone=True)))

    op.create_table(
        "session_members",
        sa.Column(
            "session_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("sessions.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("level", sa.String(16), nullable=False),
        sa.Column(
            "added_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
        ),
        sa.Column(
            "added_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint("level IN ('read', 'write')", name="ck_session_members_level"),
    )
    op.create_index("ix_session_members_user_id", "session_members", ["user_id"])

    op.add_column(
        "messages",
        sa.Column(
            "author_id",
            postgresql.UUID(as_uuid=True),
            # Users are never deleted (they are deactivated): who asked is never lost.
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
        ),
    )
    op.execute(
        "UPDATE messages m SET author_id = s.owner_id FROM sessions s "
        "WHERE s.id = m.session_id AND m.role = 'user'"
    )

    op.create_table(
        "message_provenance",
        sa.Column(
            "message_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("messages.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "document_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("documents.id", ondelete="RESTRICT"),
            primary_key=True,
        ),
    )
    op.create_index("ix_message_provenance_document_id", "message_provenance", ["document_id"])
    # Fail closed: which earlier answers were sent as history was not recorded, so every
    # earlier answer of the session counts.
    op.execute(
        "INSERT INTO message_provenance (message_id, document_id) "
        "SELECT DISTINCT a.id, i.document_id FROM messages a "
        "JOIN messages e ON e.session_id = a.session_id AND e.role = 'assistant' "
        "AND e.seq <= a.seq "
        "JOIN message_context_items i ON i.message_id = e.id "
        "WHERE a.role = 'assistant'"
    )

    op.execute(
        sa.text(
            "UPDATE roles SET permissions = array_append(permissions, :p) "
            "WHERE is_system AND name = ANY(:names) AND NOT (:p = ANY(permissions))"
        ).bindparams(
            sa.bindparam("p", _PERMISSION),
            sa.bindparam("names", list(_SYSTEM_ROLES), type_=postgresql.ARRAY(sa.Text())),
        )
    )


def downgrade() -> None:
    op.execute(
        sa.text("UPDATE roles SET permissions = array_remove(permissions, :p)").bindparams(
            p=_PERMISSION
        )
    )
    op.execute(
        "UPDATE sessions SET visibility = "
        "CASE WHEN team_access <> 'none' THEN 'shared' ELSE 'private' END"
    )
    # IF EXISTS: databases upgraded by an earlier build of this unreleased revision
    # have no provenance table.
    op.execute("DROP TABLE IF EXISTS message_provenance")
    op.drop_column("messages", "author_id")
    op.drop_index("ix_session_members_user_id", table_name="session_members")
    op.drop_table("session_members")
    op.drop_column("sessions", "floor_expires_at")
    op.drop_column("sessions", "floor_user_id")
    op.drop_constraint("ck_sessions_team_access", "sessions", type_="check")
    op.drop_column("sessions", "team_access")
