"""Governance: provider locality, the TLP policy, model prices, budgets, usage.read.

- ``providers.locality`` (``local`` / ``trusted`` / ``external``, NOT NULL, default
  ``external``). Backfill, failing closed: ``local`` only for the OpenAI-compatible kind
  whose effective base URL has a local host (loopback, private or link-local address,
  ``localhost``, single-label name such as a Compose service, ``host.docker.internal``
  and its equivalents); ``external`` otherwise.
- ``tlp_policy``: one row (``id = 1``), one column per TLP level of ``documents.tlp``
  (``red``, ``amber_strict``, ``amber``, ``green``, ``clear``), each ``local`` /
  ``trusted`` / ``any``. Seeded with the default: red local; amber+strict and amber
  trusted; green and clear any.
- ``model_prices``: versioned prices per provider and model (per million tokens),
  looked up by ``(provider_id, model, valid_from DESC)``.
- ``provider_budgets``: monthly limit, warning threshold, hard stop and the month a
  warning was last sent.
- ``instance_settings`` already exists (0002) with the shape this wave needs: unchanged.
- ``usage_events``: the usage ledger, one row per answer that reported tokens, with no
  foreign key to messages or sessions (deleting them never lowers usage or costs).
  Backfilled from the answers already saved.
- Notification kind ``budget.warning``.
- Permission ``usage.read`` for the system ``admin`` role.

Downgrade drops the tables (prices and budgets are lost), the column, the notifications
and preferences of kind ``budget.warning`` and the permission from every role.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copies: later changes to the models must not change this revision.
_LOCALITIES = ("local", "trusted", "external")
_LOCAL_KINDS = ("openai_compatible",)
_RULES = ("local", "trusted", "any")
_DEFAULT_POLICY = {
    "red": "local",
    "amber_strict": "trusted",
    "amber": "trusted",
    "green": "any",
    "clear": "any",
}
_OLD_KINDS = (
    "session.invited",
    "session.level_changed",
    "document.changed",
    "document.index_failed",
    "feedback.received",
    "provider.down",
    "evaluation.run_finished",
)
_NEW_KINDS = (*_OLD_KINDS, "budget.warning")
_NOTIFICATION_TABLES = ("notifications", "notification_preferences")
_PERMISSION = "usage.read"
_USAGE_INDEXES = {
    "ix_usage_events_provider_created": ("provider_id", "created_at"),
    "ix_usage_events_user_created": ("user_id", "created_at"),
    "ix_usage_events_created": ("created_at",),
}
_UUID = postgresql.UUID(as_uuid=True)


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _user_fk(name: str) -> sa.Column[object]:
    return sa.Column(name, _UUID, sa.ForeignKey("users.id", ondelete="SET NULL"))


def _now(name: str) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


def _set_kinds(kinds: Sequence[str]) -> None:
    for table in _NOTIFICATION_TABLES:
        op.drop_constraint(f"ck_{table}_kind", table, type_="check")
        op.create_check_constraint(f"ck_{table}_kind", table, _in("kind", kinds))


def _backfill_locality() -> None:
    """Fail closed: ``local`` only for an OpenAI-compatible provider whose effective
    base URL (stored, else the environment default the application would use) has a
    local host (``magi.balthasar.locality.host_is_local``); everything else stays
    ``external``. Review the localities after upgrading."""
    from magi.balthasar.locality import effective_base_url, host_is_local

    conn = op.get_bind()
    rows = conn.execute(
        sa.text("SELECT id, base_url FROM providers WHERE kind = ANY(:kinds)").bindparams(
            kinds=list(_LOCAL_KINDS)
        )
    ).all()
    local = [pid for pid, base_url in rows if host_is_local(effective_base_url(pid, base_url))]
    if local:
        conn.execute(
            sa.text("UPDATE providers SET locality = 'local' WHERE id = ANY(:ids)").bindparams(
                ids=local
            )
        )


def upgrade() -> None:
    op.add_column(
        "providers",
        sa.Column("locality", sa.String(16), nullable=False, server_default="external"),
    )
    op.create_check_constraint("ck_providers_locality", "providers", _in("locality", _LOCALITIES))
    _backfill_locality()

    op.create_table(
        "tlp_policy",
        sa.Column("id", sa.SmallInteger(), primary_key=True, server_default="1"),
        *(sa.Column(level, sa.String(16), nullable=False) for level in _DEFAULT_POLICY),
        _now("updated_at"),
        _user_fk("updated_by"),
        sa.CheckConstraint("id = 1", name="ck_tlp_policy_single_row"),
        *(
            sa.CheckConstraint(_in(level, _RULES), name=f"ck_tlp_policy_{level}")
            for level in _DEFAULT_POLICY
        ),
    )
    op.execute(
        sa.text(
            "INSERT INTO tlp_policy (id, red, amber_strict, amber, green, clear) "
            "VALUES (1, :red, :amber_strict, :amber, :green, :clear)"
        ).bindparams(**_DEFAULT_POLICY)
    )

    op.create_table(
        "model_prices",
        sa.Column("id", _UUID, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column(
            "provider_id",
            sa.String(64),
            sa.ForeignKey("providers.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("model", sa.String(200), nullable=False),
        # NULL prices: an end marker (see ``ModelPrice``).
        sa.Column("input_per_million", sa.Numeric(12, 4)),
        sa.Column("output_per_million", sa.Numeric(12, 4)),
        _now("valid_from"),
        _user_fk("created_by"),
        sa.CheckConstraint("input_per_million >= 0", name="ck_model_prices_input"),
        sa.CheckConstraint("output_per_million >= 0", name="ck_model_prices_output"),
    )
    op.create_index(
        "ix_model_prices_lookup",
        "model_prices",
        ["provider_id", "model", sa.text("valid_from DESC")],
    )

    op.create_table(
        "provider_budgets",
        sa.Column(
            "provider_id",
            sa.String(64),
            sa.ForeignKey("providers.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("monthly_limit", sa.Numeric(12, 2), nullable=False),
        sa.Column("warn_at_percent", sa.Integer(), nullable=False, server_default="80"),
        sa.Column("hard_stop", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("warned_month", sa.Date()),
        _now("updated_at"),
        _user_fk("updated_by"),
        sa.CheckConstraint("monthly_limit >= 0", name="ck_provider_budgets_limit"),
        sa.CheckConstraint(
            "warn_at_percent BETWEEN 1 AND 100", name="ck_provider_budgets_warn_at_percent"
        ),
    )

    op.create_table(
        "usage_events",
        sa.Column("id", _UUID, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column("provider_id", sa.String(64), nullable=False),
        sa.Column("model", sa.String(200), nullable=False),
        _user_fk("user_id"),
        sa.Column("input_tokens", sa.Integer()),
        sa.Column("output_tokens", sa.Integer()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    for name, cols in _USAGE_INDEXES.items():
        op.create_index(name, "usage_events", list(cols))
    # Backfill: every saved answer that reported tokens, owned by who asked its question.
    op.execute(
        "INSERT INTO usage_events (provider_id, model, user_id, input_tokens, output_tokens, "
        "created_at) SELECT a.provider, coalesce(a.model, ''), q.author_id, a.input_tokens, "
        "a.output_tokens, a.created_at FROM messages a LEFT JOIN messages q "
        "ON q.session_id = a.session_id AND q.seq = a.seq - 1 "
        "WHERE a.role = 'assistant' AND a.provider IS NOT NULL "
        "AND (a.input_tokens IS NOT NULL OR a.output_tokens IS NOT NULL)"
    )

    _set_kinds(_NEW_KINDS)
    op.execute(
        sa.text(
            "UPDATE roles SET permissions = array_append(permissions, :p) "
            "WHERE is_system AND name = 'admin' AND NOT (:p = ANY(permissions))"
        ).bindparams(p=_PERMISSION)
    )


def downgrade() -> None:
    op.execute(
        sa.text("UPDATE roles SET permissions = array_remove(permissions, :p)").bindparams(
            p=_PERMISSION
        )
    )
    for table in _NOTIFICATION_TABLES:
        op.execute(f"DELETE FROM {table} WHERE kind = 'budget.warning'")  # noqa: S608 - constant
    _set_kinds(_OLD_KINDS)
    for name in _USAGE_INDEXES:
        op.drop_index(name, table_name="usage_events")
    op.drop_table("usage_events")
    op.drop_table("provider_budgets")
    op.drop_index("ix_model_prices_lookup", table_name="model_prices")
    op.drop_table("model_prices")
    op.drop_table("tlp_policy")
    op.drop_constraint("ck_providers_locality", "providers", type_="check")
    op.drop_column("providers", "locality")
