"""Status history, and the opt-in switch for sessions shared with the whole team.

- ``status_events``: one row per change of state of a module or provider seen by the
  health monitor (``from_state`` is NULL for the first observation after a start).
- ``notification_preferences.kind`` also accepts ``session.team_shared``: a switch, not a
  notification kind. No row means off.

Downgrade drops the history and the switches of the new preference.

Revision ID: 0015
Revises: 0014
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copies: later changes to the models must not change this revision.
_OLD_PREFERENCES = (
    "session.invited",
    "session.level_changed",
    "document.changed",
    "document.index_failed",
    "feedback.received",
    "provider.down",
    "evaluation.run_finished",
    "budget.warning",
    "api_key.expiring",
)
_NEW_PREFERENCES = (*_OLD_PREFERENCES, "session.team_shared")
_STATES = "('operational', 'degraded', 'down', 'unknown')"


def _set_preferences(kinds: Sequence[str]) -> None:
    table = "notification_preferences"
    allowed = ", ".join(repr(k) for k in kinds)
    op.drop_constraint(f"ck_{table}_kind", table, type_="check")
    op.create_check_constraint(f"ck_{table}_kind", table, f"kind IN ({allowed})")


def upgrade() -> None:
    op.create_table(
        "status_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=True), primary_key=True),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("module", sa.String(16), nullable=False),
        sa.Column("check_name", sa.String(80), nullable=False),
        sa.Column("from_state", sa.String(16)),
        sa.Column("to_state", sa.String(16), nullable=False),
        sa.Column("detail", sa.String(200), nullable=False, server_default=""),
        sa.CheckConstraint(
            "module IN ('casper', 'melchior', 'balthasar')", name="ck_status_events_module"
        ),
        sa.CheckConstraint(f"from_state IN {_STATES}", name="ck_status_events_from_state"),
        sa.CheckConstraint(f"to_state IN {_STATES}", name="ck_status_events_to_state"),
    )
    op.create_index("ix_status_events_check_at", "status_events", ["module", "check_name", "at"])
    op.create_index("ix_status_events_at", "status_events", ["at"])
    _set_preferences(_NEW_PREFERENCES)


def downgrade() -> None:
    op.execute("DELETE FROM notification_preferences WHERE kind = 'session.team_shared'")
    _set_preferences(_OLD_PREFERENCES)
    op.drop_table("status_events")
