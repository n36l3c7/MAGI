"""Reasoning becomes a level; models may declare that they do not call tools.

- ``sessions.reasoning``: ``off``, ``low``, ``medium`` or ``high`` (was a flag; on is high).
- ``model_settings.tools`` (an admin's override) and ``tools_refused`` (seen).
- The notification kind ``provider.model_without_tools``.

Revision ID: 0035
Revises: 0034
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0035"
down_revision: str | None = "0034"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_KIND = "provider.model_without_tools"
KINDS = (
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
)
EXTRA_PREFERENCES = ("session.team_shared",)


def _checks(kinds: tuple[str, ...]) -> None:
    for table, extra in (("notifications", ()), ("notification_preferences", EXTRA_PREFERENCES)):
        name = f"ck_{table}_kind"
        values = ", ".join(repr(v) for v in (*kinds, *extra))
        op.drop_constraint(name, table, type_="check")
        op.create_check_constraint(name, table, f"kind IN ({values})")


def upgrade() -> None:
    op.alter_column("sessions", "reasoning", server_default=None)
    op.alter_column(
        "sessions",
        "reasoning",
        type_=sa.String(8),
        postgresql_using="CASE WHEN reasoning THEN 'high' ELSE 'off' END",
    )
    op.alter_column("sessions", "reasoning", server_default="off")
    op.create_check_constraint(
        "ck_sessions_reasoning", "sessions", "reasoning IN ('off', 'low', 'medium', 'high')"
    )
    op.add_column("model_settings", sa.Column("tools", sa.Boolean()))
    op.add_column(
        "model_settings",
        sa.Column("tools_refused", sa.Boolean(), nullable=False, server_default="false"),
    )
    _checks((*KINDS, NEW_KIND))


def downgrade() -> None:
    for table in ("notifications", "notification_preferences"):
        op.execute(sa.text(f"DELETE FROM {table} WHERE kind = '{NEW_KIND}'"))  # noqa: S608
    _checks(KINDS)
    op.drop_column("model_settings", "tools_refused")
    op.drop_column("model_settings", "tools")
    op.drop_constraint("ck_sessions_reasoning", "sessions", type_="check")
    op.alter_column("sessions", "reasoning", server_default=None)
    op.alter_column(
        "sessions", "reasoning", type_=sa.Boolean(), postgresql_using="reasoning <> 'off'"
    )
    op.alter_column("sessions", "reasoning", server_default="false")
