"""Personal API keys: api_keys, api_keys.use, the key on audit events, expiry notices.

- ``api_keys``: a key belongs to a user (deleted with them). Only the SHA-256 of the
  secret is stored; ``public_id`` (8 characters, unique) finds the row. ``scopes``
  is fixed at creation (NULL, never written, grants nothing). ``expiry_notified_at`` is set
  when the owner was told the key is about to expire, so it happens once per key.
- ``audit_events.api_key_public_id``: the key an audited action was made with; NULL for
  a login session, the command line and every earlier event. Not a foreign key: an event
  outlives the key.
- Notification kind ``api_key.expiring``.
- Permission ``api_keys.use`` for the system roles ``reader``, ``editor`` and ``admin``,
  and for every role holding ``users.manage``: nobody can manage a user who holds a
  permission they lack, so custom managers would lose readers and editors otherwise.

Downgrade drops the keys (they stop working), the audit column, the notifications and
preferences of the new kind and the permission from every role.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copies: later changes to the models must not change this revision.
_OLD_KINDS = (
    "session.invited",
    "session.level_changed",
    "document.changed",
    "document.index_failed",
    "feedback.received",
    "provider.down",
    "evaluation.run_finished",
    "budget.warning",
)
_NEW_KINDS = (*_OLD_KINDS, "api_key.expiring")
_NOTIFICATION_TABLES = ("notifications", "notification_preferences")
_PERMISSION = "api_keys.use"
_ROLES = ("reader", "editor", "admin")
_UUID = postgresql.UUID(as_uuid=True)


def _set_kinds(kinds: Sequence[str]) -> None:
    allowed = ", ".join(repr(k) for k in kinds)
    for table in _NOTIFICATION_TABLES:
        op.drop_constraint(f"ck_{table}_kind", table, type_="check")
        op.create_check_constraint(f"ck_{table}_kind", table, f"kind IN ({allowed})")


def _moment(name: str, *, nullable: bool = True) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def upgrade() -> None:
    op.create_table(
        "api_keys",
        sa.Column("id", _UUID, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("user_id", _UUID, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("public_id", sa.String(8), nullable=False),
        sa.Column("secret_hash", sa.String(64), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("scopes", postgresql.ARRAY(sa.Text())),
        _moment("created_at", nullable=False),
        _moment("expires_at", nullable=False),
        _moment("last_used_at"),
        sa.Column("last_used_ip", sa.String(45)),
        _moment("revoked_at"),
        sa.Column("revoked_by", _UUID, sa.ForeignKey("users.id", ondelete="SET NULL")),
        _moment("expiry_notified_at"),
        sa.UniqueConstraint("public_id", name="uq_api_keys_public_id"),
        sa.CheckConstraint("public_id ~ '^[a-z0-9]{8}$'", name="ck_api_keys_public_id"),
    )
    op.create_index("ix_api_keys_user_id", "api_keys", ["user_id"])
    op.add_column("audit_events", sa.Column("api_key_public_id", sa.String(8)))
    _set_kinds(_NEW_KINDS)
    op.execute(
        sa.text(
            "UPDATE roles SET permissions = array_append(permissions, :p) "
            "WHERE ((is_system AND name = ANY(:roles)) OR 'users.manage' = ANY(permissions)) "
            "AND NOT (:p = ANY(permissions))"
        ).bindparams(p=_PERMISSION, roles=list(_ROLES))
    )


def downgrade() -> None:
    op.execute(
        sa.text("UPDATE roles SET permissions = array_remove(permissions, :p)").bindparams(
            p=_PERMISSION
        )
    )
    for table in _NOTIFICATION_TABLES:
        op.execute(f"DELETE FROM {table} WHERE kind = 'api_key.expiring'")  # noqa: S608 - constant
    _set_kinds(_OLD_KINDS)
    op.drop_column("audit_events", "api_key_public_id")
    op.drop_index("ix_api_keys_user_id", table_name="api_keys")
    op.drop_table("api_keys")
