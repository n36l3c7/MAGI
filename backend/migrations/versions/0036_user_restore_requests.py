"""Restoring a deleted user takes two people.

- ``user_restore_requests``: who asked to give an account back, and how it ended. At most
  one waiting per deleted user; gone with what is kept of them.
- Three kinds of notification: a request waits, a request ended, the rule was changed.

Downgrade: the requests, those notifications and the stored setting are dropped.

Revision ID: 0036
Revises: 0035
Create Date: 2026-12-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0036"
down_revision: str | None = "0035"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID = postgresql.UUID(as_uuid=True)
_KINDS = (
    "session.invited",
    "session.level_changed",
    "document.changed",
    "document.index_failed",
    "feedback.received",
    "provider.down",
    "evaluation.run_finished",
    "budget.warning",
    "api_key.expiring",
    "comment.mention",
    "comment.reply",
    "comment.on_my_document",
    "share_request.created",
    "share_request.decided",
    "document.review_due",
    "session.owner_changed",
    "run.confirmation_wanted",
    "run.answer_wanted",
    "run.finished",
    "provider.model_without_tools",
)
_NEW_KINDS = ("user_restore.requested", "user_restore.decided", "user_restore.rule_changed")
_TABLES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("notifications", ()),
    ("notification_preferences", ("session.team_shared",)),
)


def _set_kinds(*added: str) -> None:
    for table, extra in _TABLES:
        values = ", ".join(f"'{k}'" for k in (*_KINDS, *added, *extra))
        op.drop_constraint(f"ck_{table}_kind", table, type_="check")
        op.create_check_constraint(f"ck_{table}_kind", table, f"kind IN ({values})")


def _at(name: str, *, nullable: bool = False) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def upgrade() -> None:
    op.create_table(
        "user_restore_requests",
        sa.Column("id", _UUID, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column(
            "user_id",
            _UUID,
            sa.ForeignKey("user_deletions.user_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("username", sa.String(150), nullable=False),
        sa.Column("role_id", _UUID, sa.ForeignKey("roles.id", ondelete="SET NULL")),
        sa.Column(
            "requested_by", _UUID, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        _at("requested_at"),
        _at("expires_at"),
        sa.Column("decided_by", _UUID, sa.ForeignKey("users.id", ondelete="SET NULL")),
        _at("decided_at", nullable=True),
        sa.Column("reason", sa.String(500), nullable=False, server_default=""),
        sa.CheckConstraint(
            "status IN ('pending', 'withdrawn', 'rejected', 'expired', 'void')",
            name="ck_user_restore_requests_status",
        ),
    )
    op.create_index("ix_user_restore_requests_user_id", "user_restore_requests", ["user_id"])
    op.create_index(
        "uq_user_restore_requests_pending",
        "user_restore_requests",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
    )
    _set_kinds(*_NEW_KINDS)


def downgrade() -> None:
    for table, _ in _TABLES:
        for kind in _NEW_KINDS:
            op.get_bind().execute(
                sa.text(f"DELETE FROM {table} WHERE kind = :k"),  # noqa: S608 - constant
                {"k": kind},
            )
    _set_kinds()
    op.execute("DELETE FROM instance_settings WHERE key = 'user_restore_second_approver'")
    op.drop_table("user_restore_requests")
