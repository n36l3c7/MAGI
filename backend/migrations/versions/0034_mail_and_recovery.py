"""Outgoing e-mail and password recovery.

- ``mail_settings``: the SMTP server, one row at most.
- ``mail_outbox``: mails waiting to be sent, or sent in the last days.
- ``password_recoveries``: the hashes of the recovery links.
- ``notification_preferences.email``: the e-mail switch of a kind, off by default.

Downgrade: the three tables and the column are dropped, with the SMTP settings.

Revision ID: 0034
Revises: 0033
Create Date: 2026-12-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0034"
down_revision: str | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _time(name: str, *, nullable: bool = True, now: bool = False) -> sa.Column[object]:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=nullable,
        server_default=sa.func.now() if now else None,
    )


def _id() -> sa.Column[object]:
    return sa.Column(
        "id",
        postgresql.UUID(as_uuid=True),
        primary_key=True,
        server_default=sa.text("gen_random_uuid()"),
    )


def _user(*, nullable: bool) -> sa.Column[object]:
    return sa.Column(
        "user_id",
        postgresql.UUID(as_uuid=True),
        sa.ForeignKey("users.id", ondelete="CASCADE"),
        nullable=nullable,
    )


def _flag(name: str) -> sa.Column[object]:
    return sa.Column(name, sa.Boolean(), nullable=False, server_default="false")


def _text(name: str, length: int, default: str) -> sa.Column[object]:
    return sa.Column(name, sa.String(length), nullable=False, server_default=default)


def upgrade() -> None:
    op.create_table(
        "mail_settings",
        sa.Column("id", sa.SmallInteger(), primary_key=True, autoincrement=False),
        _flag("enabled"),
        _text("host", 253, ""),
        sa.Column("port", sa.Integer(), nullable=False, server_default="587"),
        _text("security", 8, "starttls"),
        _flag("allow_insecure"),
        sa.Column("username", sa.String(320)),
        sa.Column("password_encrypted", sa.Text()),
        _text("from_address", 320, ""),
        _text("from_name", 100, "MAGI"),
        sa.Column("timeout_seconds", sa.Integer(), nullable=False, server_default="15"),
        _time("updated_at", nullable=False, now=True),
        sa.CheckConstraint("id = 1", name="ck_mail_settings_one_row"),
        sa.CheckConstraint("security IN ('starttls', 'tls', 'none')", name="ck_mail_security"),
    )
    op.create_table(
        "mail_outbox",
        _id(),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("to_address", sa.String(320), nullable=False),
        _user(nullable=True),
        sa.Column(
            "notification_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("notifications.id", ondelete="CASCADE"),
        ),
        _text("subject", 200, ""),
        sa.Column("body", sa.Text(), nullable=False, server_default=""),
        _time("created_at", nullable=False, now=True),
        _time("not_before", nullable=False, now=True),
        _time("expires_at", nullable=False),
        _time("claimed_at"),
        _flag("admitted"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_error", sa.String(64)),
        _time("sent_at"),
        _time("failed_at"),
    )
    op.create_index(
        "ix_mail_outbox_due",
        "mail_outbox",
        ["not_before"],
        postgresql_where=sa.text("sent_at IS NULL AND failed_at IS NULL"),
    )
    op.create_index("ix_mail_outbox_notification_id", "mail_outbox", ["notification_id"])
    op.create_table(
        "password_recoveries",
        _id(),
        _user(nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        _time("created_at", nullable=False),
        _time("expires_at", nullable=False),
        _time("used_at"),
        sa.Column("requested_ip", sa.String(45)),
    )
    op.create_index("ix_password_recoveries_user_id", "password_recoveries", ["user_id"])
    op.add_column("notification_preferences", _flag("email"))


def downgrade() -> None:
    op.drop_column("notification_preferences", "email")
    op.drop_table("password_recoveries")
    op.drop_table("mail_outbox")
    op.drop_table("mail_settings")
