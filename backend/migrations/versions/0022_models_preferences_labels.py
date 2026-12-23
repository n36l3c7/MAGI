"""Model settings, answer preferences, reasoning, and personal labels and pins.

- ``model_settings``: models added by hand to a provider, and the capability overrides
  an admin set on any model.
- ``users.answer_language`` and ``users.personal_instructions``; ``sessions.answer_language``
  and ``sessions.reasoning``.
- ``messages.reasoning_tokens`` and ``usage_events.reasoning_tokens``: the part of the
  output tokens a model spent reasoning (its text is never stored).
- ``session_labels``, ``session_label_links``, ``session_pins``: of one user, seen by nobody
  else.
- ``messages.grounding`` also takes ``attachments``.

Downgrade: models added by hand, preferences, labels and pins are lost; answers marked
``attachments`` become ``none``.

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID = postgresql.UUID(as_uuid=True)
_LANGUAGES = "answer_language IN ('auto', 'it', 'en')"


def _now(name: str) -> sa.Column[sa.DateTime]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


def _owned_by(name: str, table: str, *, primary_key: bool = True) -> sa.Column[str]:
    return sa.Column(
        name,
        _UUID,
        sa.ForeignKey(f"{table}.id", ondelete="CASCADE"),
        primary_key=primary_key,
        nullable=False,
    )


def _grounding(values: str) -> None:
    op.drop_constraint("ck_messages_grounding", "messages", type_="check")
    op.create_check_constraint("ck_messages_grounding", "messages", f"grounding IN ({values})")


def upgrade() -> None:
    op.create_table(
        "model_settings",
        sa.Column(
            "provider_id",
            sa.String(64),
            sa.ForeignKey("providers.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("model_id", sa.String(200), primary_key=True),
        sa.Column("manual", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column("display_name", sa.String(200)),
        sa.Column("vision", sa.Boolean()),
        sa.Column("reasoning", sa.Boolean()),
        _now("created_at"),
    )
    op.add_column("users", sa.Column("answer_language", sa.String(8)))
    op.add_column(
        "users", sa.Column("personal_instructions", sa.Text(), nullable=False, server_default="")
    )
    op.add_column("sessions", sa.Column("answer_language", sa.String(8)))
    op.add_column(
        "sessions", sa.Column("reasoning", sa.Boolean(), nullable=False, server_default="false")
    )
    for table in ("users", "sessions"):
        op.create_check_constraint(f"ck_{table}_answer_language", table, _LANGUAGES)
    op.add_column("messages", sa.Column("reasoning_tokens", sa.Integer()))
    op.add_column("usage_events", sa.Column("reasoning_tokens", sa.Integer()))
    op.create_table(
        "session_labels",
        sa.Column("id", _UUID, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        _owned_by("user_id", "users", primary_key=False),
        sa.Column("name", sa.String(50), nullable=False),
        _now("created_at"),
    )
    op.create_index(
        "uq_session_labels_user_name",
        "session_labels",
        ["user_id", sa.text("lower(name)")],
        unique=True,
    )
    op.create_table(
        "session_label_links",
        _owned_by("label_id", "session_labels"),
        _owned_by("session_id", "sessions"),
    )
    op.create_index("ix_session_label_links_session_id", "session_label_links", ["session_id"])
    op.create_table(
        "session_pins",
        _owned_by("user_id", "users"),
        _owned_by("session_id", "sessions"),
        _now("pinned_at"),
    )
    op.create_index("ix_session_pins_session_id", "session_pins", ["session_id"])
    _grounding("'sourced', 'partial', 'none', 'attachments'")


def downgrade() -> None:
    op.execute("UPDATE messages SET grounding = 'none' WHERE grounding = 'attachments'")
    _grounding("'sourced', 'partial', 'none'")
    op.drop_table("session_pins")
    op.drop_table("session_label_links")
    op.drop_table("session_labels")
    op.drop_column("usage_events", "reasoning_tokens")
    op.drop_column("messages", "reasoning_tokens")
    for table in ("sessions", "users"):
        op.drop_constraint(f"ck_{table}_answer_language", table, type_="check")
        op.drop_column(table, "answer_language")
    op.drop_column("sessions", "reasoning")
    op.drop_column("users", "personal_instructions")
    op.drop_table("model_settings")
