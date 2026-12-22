"""Durable file removals, sessions that outlive their owner.

- ``file_removals``: original files of deleted documents, still to be removed from the disk.
  Written in the transaction that deletes the documents, worked off after it.
- ``sessions.owner_transferred_at``: when the session of a deleted user passed to a
  participant.
- ``sessions.acknowledged_author_ids``: whose personal documents were acknowledged when the
  session was shared. NULL: its owner's. Empty after the owner was deleted: nobody's,
  until a new owner accepts.
- Notification kind ``session.owner_changed``.

Downgrade: refused while a session that outlived its deleted owner exists, transferred or
archived. Without these columns its owner would count as having accepted to disclose their
personal documents, and a new one would read answers withheld from them; upgrading again
could not tell. Delete those sessions first.
Files still waiting for their removal stay on the disk; let the API run once before
downgrading.

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0020"
down_revision: str | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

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
)
_ADDED = "session.owner_changed"
_SWITCH = "session.team_shared"


def _set_kinds(kinds: Sequence[str]) -> None:
    for table, extra in (("notifications", ()), ("notification_preferences", (_SWITCH,))):
        allowed = ", ".join(repr(k) for k in (*kinds, *extra))
        op.drop_constraint(f"ck_{table}_kind", table, type_="check")
        op.create_check_constraint(f"ck_{table}_kind", table, f"kind IN ({allowed})")


def upgrade() -> None:
    op.create_table(
        "file_removals",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("path", sa.String(200), nullable=False),
        sa.Column(
            "requested_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.add_column("sessions", sa.Column("owner_transferred_at", sa.DateTime(timezone=True)))
    op.add_column(
        "sessions",
        sa.Column("acknowledged_author_ids", postgresql.ARRAY(postgresql.UUID(as_uuid=True))),
    )
    _set_kinds((*_KINDS, _ADDED))


def downgrade() -> None:
    transferred = op.get_bind().execute(
        sa.text("SELECT count(*) FROM sessions WHERE acknowledged_author_ids IS NOT NULL")
    )
    if count := transferred.scalar_one():
        raise RuntimeError(
            f"Refusing to downgrade below 0020: {count} session(s) outlived their "
            "deleted owner, and would disclose answers that are withheld now. Delete them "
            "first."
        )
    for table in ("notifications", "notification_preferences"):
        op.execute(f"DELETE FROM {table} WHERE kind = '{_ADDED}'")  # noqa: S608 - constants
    _set_kinds(_KINDS)
    op.drop_column("sessions", "acknowledged_author_ids")
    op.drop_column("sessions", "owner_transferred_at")
    op.drop_table("file_removals")
