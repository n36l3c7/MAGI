"""Casper: roles, users, MFA, login sessions, settings, chat sessions, audit log.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-20
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copy of the system roles at the time of this migration.
_READER = ["sessions.use", "documents.read_shared", "documents.write_own"]
_EDITOR = [*_READER, "documents.edit_shared", "documents.share_own", "entities.edit"]
_ADMIN = [
    *_EDITOR,
    "collections.manage",
    "providers.manage",
    "users.manage",
    "roles.manage",
    "audit.read",
    "settings.manage",
]
SYSTEM_ROLES = [
    ("reader", "Uses shared material and own documents", _READER),
    ("editor", "Edits shared material and shares own documents", _EDITOR),
    ("admin", "Manages collections, providers, members, roles and settings", _ADMIN),
]


def _uuid_pk() -> sa.Column[object]:
    return sa.Column(
        "id",
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    )


def _ts(name: str, nullable: bool = True, default_now: bool = False) -> sa.Column[object]:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=nullable,
        server_default=sa.func.now() if default_now else None,
    )


def upgrade() -> None:
    op.create_table(
        "roles",
        _uuid_pk(),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("is_system", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("mfa_required", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("permissions", postgresql.ARRAY(sa.Text()), nullable=False, server_default="{}"),
        _ts("created_at", nullable=False, default_now=True),
        _ts("updated_at", nullable=False, default_now=True),
        sa.UniqueConstraint("name", name="roles_name_key"),
    )

    op.create_table(
        "users",
        _uuid_pk(),
        sa.Column("username", sa.String(150), nullable=False),
        sa.Column("display_name", sa.String(200), nullable=False),
        sa.Column("email", sa.String(320)),
        sa.Column("password_hash", sa.Text()),
        sa.Column(
            "role_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("roles.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("must_change_password", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("failed_logins", sa.Integer(), nullable=False, server_default="0"),
        _ts("locked_until"),
        sa.Column("totp_secret_encrypted", sa.Text()),
        _ts("totp_enabled_at"),
        sa.Column("totp_last_step", sa.BigInteger()),
        sa.Column("external_issuer", sa.Text()),
        sa.Column("external_subject", sa.Text()),
        _ts("created_at", nullable=False, default_now=True),
        _ts("updated_at", nullable=False, default_now=True),
        _ts("last_login_at"),
        sa.UniqueConstraint("external_issuer", "external_subject", name="uq_users_external"),
    )
    op.create_index("uq_users_username_lower", "users", [sa.text("lower(username)")], unique=True)

    op.create_table(
        "recovery_codes",
        _uuid_pk(),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("code_hash", sa.String(64), nullable=False),
        _ts("used_at"),
    )
    op.create_index("ix_recovery_codes_user_id", "recovery_codes", ["user_id"])

    op.create_table(
        "login_sessions",
        _uuid_pk(),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        _ts("created_at", nullable=False),
        _ts("last_seen_at", nullable=False),
        _ts("expires_at", nullable=False),
        _ts("revoked_at"),
        sa.Column("user_agent", sa.String(512)),
        sa.Column("ip", sa.String(45)),
        sa.UniqueConstraint("token_hash", name="login_sessions_token_hash_key"),
        sa.CheckConstraint(
            "state IN ('mfa_pending', 'restricted', 'full')", name="ck_login_sessions_state"
        ),
    )
    op.create_index("ix_login_sessions_user_id", "login_sessions", ["user_id"])

    op.create_table(
        "instance_settings",
        sa.Column("key", sa.String(100), primary_key=True),
        sa.Column("value", postgresql.JSONB(), nullable=False),
        _ts("updated_at", nullable=False, default_now=True),
        sa.Column(
            "updated_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
        ),
    )

    op.create_table(
        "sessions",
        _uuid_pk(),
        sa.Column(
            "owner_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("provider", sa.String(64), nullable=False),
        sa.Column("model", sa.String(200), nullable=False),
        sa.Column("visibility", sa.String(16), nullable=False, server_default="private"),
        _ts("created_at", nullable=False, default_now=True),
        _ts("updated_at", nullable=False, default_now=True),
        _ts("archived_at"),
        sa.CheckConstraint("visibility IN ('private', 'shared')", name="ck_sessions_visibility"),
    )
    op.create_index("ix_sessions_owner_id", "sessions", ["owner_id"])

    op.create_table(
        "audit_events",
        _uuid_pk(),
        _ts("at", nullable=False, default_now=True),
        sa.Column(
            "actor_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
        ),
        sa.Column("actor_username", sa.String(150)),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("target_type", sa.String(64), nullable=False),
        sa.Column("target_id", sa.String(200)),
        sa.Column(
            "details",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    op.create_index("ix_audit_events_at", "audit_events", ["at"])
    op.create_index("ix_audit_events_actor_id", "audit_events", ["actor_id"])
    op.create_index("ix_audit_events_action", "audit_events", ["action"])
    op.create_index("ix_audit_events_target", "audit_events", ["target_type", "target_id"])

    roles = sa.table(
        "roles",
        sa.column("name", sa.String()),
        sa.column("description", sa.Text()),
        sa.column("is_system", sa.Boolean()),
        sa.column("permissions", postgresql.ARRAY(sa.Text())),
    )
    op.bulk_insert(
        roles,
        [
            {"name": name, "description": desc, "is_system": True, "permissions": perms}
            for name, desc, perms in SYSTEM_ROLES
        ],
    )


def downgrade() -> None:
    op.drop_table("audit_events")
    op.drop_table("sessions")
    op.drop_table("instance_settings")
    op.drop_table("login_sessions")
    op.drop_table("recovery_codes")
    op.drop_table("users")
    op.drop_table("roles")
