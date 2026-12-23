"""What the calls to Nik show, and what an administrator has to look at again.

- ``tool_calls.http_method``, ``http_template``, ``http_path``: the request behind a call, and
  the address it was sent to.
- ``tool_calls.decision`` may be ``playbook``: a question answered by a playbook, by no person.
- ``tool_settings.needs_review``: switched off because its definition changed.
- ``integrations.allow_autonomy``: the runs of playbooks may go on by themselves.
- ``integration_sessions.incident_severity``: as Nik last said it, for who sees the session.

Downgrade: the columns are dropped, and an answer of a playbook becomes one without a name.

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_DECISIONS = ("once", "session", "deny", "expired", "safe", "remembered", "answer")


def _decisions(*added: str) -> None:
    values = ", ".join(f"'{d}'" for d in (*_DECISIONS, *added))
    op.drop_constraint("ck_tool_calls_decision", "tool_calls")
    op.create_check_constraint("ck_tool_calls_decision", "tool_calls", f"decision IN ({values})")


def upgrade() -> None:
    op.add_column("tool_calls", sa.Column("http_method", sa.String(8)))
    op.add_column("tool_calls", sa.Column("http_template", sa.Text()))
    op.add_column("tool_calls", sa.Column("http_path", sa.Text()))
    _decisions("playbook")
    op.add_column(
        "tool_settings",
        sa.Column("needs_review", sa.Boolean(), nullable=False, server_default="false"),
    )
    op.add_column(
        "integrations",
        sa.Column("allow_autonomy", sa.Boolean(), nullable=False, server_default="true"),
    )
    op.add_column("integration_sessions", sa.Column("incident_severity", sa.String(50)))


def downgrade() -> None:
    op.drop_column("integration_sessions", "incident_severity")
    op.drop_column("integrations", "allow_autonomy")
    op.drop_column("tool_settings", "needs_review")
    op.execute("UPDATE tool_calls SET decision = 'answer' WHERE decision = 'playbook'")
    _decisions()
    for name in ("http_path", "http_template", "http_method"):
        op.drop_column("tool_calls", name)
