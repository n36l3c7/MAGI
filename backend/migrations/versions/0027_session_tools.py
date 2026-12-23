"""Tools of a session: runs of several steps, tool calls, confirmations, verdicts.

- ``message_steps``: the model calls of an answer, in order. Answers written before this
  revision have none.
- ``tool_calls``, ``tool_call_documents``: the calls the model made and the documents behind
  each result. ``message_tool_provenance``: the calls whose result, with a TLP or a provider
  list of its own, may have reached the model for an answer, directly or through history.
- ``tool_settings``, ``session_tool_approvals``, ``session_verdicts``.
- ``sessions.autonomy``; ``messages.tools``, ``limit_reached`` and ``continues_id``;
  ``message_contexts.tools``; ``message_context_items.step``.
- Permissions: ``sessions.autonomy`` and ``sessions.tools.approve`` go to the built-in editor
  role and to the roles that manage users.

Downgrade: the steps, the calls with their results, the approvals and the verdicts are lost;
questions and answers stay. The permissions are taken from every role.

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID = postgresql.UUID(as_uuid=True)
_JSONB = postgresql.JSONB
_TLPS = "('clear', 'green', 'amber', 'amber_strict', 'red')"
PERMISSIONS = ("sessions.autonomy", "sessions.tools.approve")


def _at(name: str, *, nullable: bool = True) -> sa.Column[sa.DateTime]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def _now(name: str) -> sa.Column[sa.DateTime]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


def _message(*, primary_key: bool = False) -> sa.Column[sa.UUID]:
    return sa.Column(
        "message_id",
        _UUID,
        sa.ForeignKey("messages.id", ondelete="CASCADE"),
        primary_key=primary_key,
        nullable=False,
    )


def _user(name: str) -> sa.Column[sa.UUID]:
    return sa.Column(name, _UUID, sa.ForeignKey("users.id", ondelete="SET NULL"))


def _empty(name: str) -> sa.Column[str]:
    return sa.Column(name, sa.Text(), nullable=False, server_default="")


def _false(name: str) -> sa.Column[bool]:
    return sa.Column(name, sa.Boolean(), nullable=False, server_default="false")


def upgrade() -> None:
    op.create_table(
        "message_steps",
        _message(primary_key=True),
        sa.Column("step", sa.Integer(), primary_key=True),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("tool_choice", sa.String(8), nullable=False, server_default="auto"),
        _empty("notice"),
        _empty("text"),
        sa.Column("stop_reason", sa.String(64)),
        sa.Column("error_kind", sa.String(32)),
        sa.Column("input_tokens", sa.Integer()),
        sa.Column("output_tokens", sa.Integer()),
        sa.Column("reasoning_tokens", sa.Integer()),
        _at("started_at", nullable=False),
        _at("completed_at"),
        sa.CheckConstraint(
            "status IN ('running', 'complete', 'error', 'cancelled')",
            name="ck_message_steps_status",
        ),
    )
    op.create_table(
        "tool_calls",
        sa.Column("id", _UUID, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        _message(),
        sa.Column("step", sa.Integer(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("tool", sa.String(64), nullable=False),
        sa.Column("title", sa.String(200), nullable=False, server_default=""),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("permission", sa.String(64), nullable=False, server_default=""),
        _false("destructive"),
        sa.Column("arguments", _JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("arguments_hash", sa.String(64), nullable=False, server_default=""),
        sa.Column("fingerprint", sa.String(64), nullable=False, server_default=""),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("question", _JSONB(none_as_null=True)),
        _empty("summary"),
        _empty("result_text"),
        _false("truncated"),
        sa.Column("error", sa.String(32)),
        sa.Column("result_tlp", sa.String(16)),
        sa.Column("result_providers", postgresql.ARRAY(sa.Text())),
        _false("at_field_blocked"),
        sa.Column("decision", sa.String(16)),
        sa.Column("decision_note", sa.Text()),
        _user("decided_by"),
        _at("requested_at", nullable=False),
        _at("expires_at"),
        _at("decided_at"),
        _at("started_at"),
        _at("completed_at"),
        sa.UniqueConstraint("message_id", "step", "ordinal", name="uq_tool_calls_position"),
        sa.CheckConstraint("kind IN ('read', 'write', 'interaction')", name="ck_tool_calls_kind"),
        sa.CheckConstraint(
            "status IN ('running', 'awaiting_confirmation', 'awaiting_answer', 'approved', "
            "'denied', 'done', 'failed', 'cancelled', 'effect_unknown')",
            name="ck_tool_calls_status",
        ),
        sa.CheckConstraint(
            "decision IN ('once', 'session', 'deny', 'expired', 'safe', 'remembered', 'answer')",
            name="ck_tool_calls_decision",
        ),
        sa.CheckConstraint(f"result_tlp IN {_TLPS}", name="ck_tool_calls_result_tlp"),
    )
    op.create_index(
        "ix_tool_calls_waiting",
        "tool_calls",
        ["message_id"],
        postgresql_where=sa.text("status IN ('awaiting_confirmation', 'awaiting_answer')"),
    )
    call = sa.ForeignKey("tool_calls.id", ondelete="CASCADE")
    op.create_table(
        "tool_call_documents",
        sa.Column("tool_call_id", _UUID, call, primary_key=True),
        sa.Column(
            "document_id",
            _UUID,
            sa.ForeignKey("documents.id", ondelete="RESTRICT"),
            primary_key=True,
        ),
        sa.Column("version_id", _UUID, sa.ForeignKey("document_versions.id", ondelete="SET NULL")),
    )
    op.create_index("ix_tool_call_documents_document_id", "tool_call_documents", ["document_id"])
    op.create_index("ix_tool_call_documents_version_id", "tool_call_documents", ["version_id"])
    op.create_table(
        "message_tool_provenance",
        _message(primary_key=True),
        sa.Column(
            "tool_call_id",
            _UUID,
            sa.ForeignKey("tool_calls.id", ondelete="CASCADE"),
            primary_key=True,
        ),
    )
    op.create_index(
        "ix_message_tool_provenance_tool_call_id", "message_tool_provenance", ["tool_call_id"]
    )
    op.create_table(
        "tool_settings",
        sa.Column("name", sa.String(64), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        _false("force_write"),
        _false("force_destructive"),
        sa.Column("safe_fingerprint", sa.String(64)),
        _now("updated_at"),
        _user("updated_by"),
    )
    op.create_table(
        "session_tool_approvals",
        sa.Column(
            "session_id",
            _UUID,
            sa.ForeignKey("sessions.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("tool", sa.String(64), primary_key=True),
        sa.Column("title", sa.String(200), nullable=False, server_default=""),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column(
            "approved_by",
            _UUID,
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        _at("approved_at", nullable=False),
    )
    op.create_table(
        "session_verdicts",
        sa.Column("id", _UUID, primary_key=True, server_default=sa.text("gen_random_uuid()")),
        sa.Column(
            "session_id",
            _UUID,
            sa.ForeignKey("sessions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        # Both empty: set by a person.
        sa.Column("message_id", _UUID, sa.ForeignKey("messages.id", ondelete="CASCADE")),
        sa.Column("step", sa.Integer()),
        sa.Column("verdict", sa.String(16), nullable=False),
        sa.Column("confidence", sa.Integer(), nullable=False),
        sa.Column("severity", sa.String(16), nullable=False),
        _user("set_by"),
        _at("created_at", nullable=False),
        sa.CheckConstraint(
            "verdict IN ('false_positive', 'undetermined', 'true_positive')",
            name="ck_session_verdicts_verdict",
        ),
        sa.CheckConstraint(
            "severity IN ('low', 'medium', 'high', 'critical')",
            name="ck_session_verdicts_severity",
        ),
        sa.CheckConstraint("confidence BETWEEN 0 AND 100", name="ck_session_verdicts_confidence"),
        sa.CheckConstraint(
            "(message_id IS NULL) = (step IS NULL)", name="ck_session_verdicts_origin"
        ),
    )
    op.create_index("ix_session_verdicts_session", "session_verdicts", ["session_id", "created_at"])

    op.add_column("sessions", _false("autonomy"))
    op.add_column("messages", sa.Column("tools", sa.String(16)))
    op.add_column("messages", sa.Column("limit_reached", sa.String(16)))
    op.add_column(
        "messages",
        sa.Column(
            "continues_id",
            _UUID,
            sa.ForeignKey("messages.id", ondelete="SET NULL", name="fk_messages_continues_id"),
        ),
    )
    op.create_index(
        "ix_messages_continues_id",
        "messages",
        ["continues_id"],
        postgresql_where=sa.text("continues_id IS NOT NULL"),
    )
    op.create_check_constraint(
        "ck_messages_tools", "messages", "tools IN ('available', 'unsupported')"
    )
    op.create_check_constraint(
        "ck_messages_limit_reached",
        "messages",
        "limit_reached IN ('steps', 'time', 'context', 'loop', 'budget', 'tokens', 'waiting')",
    )
    op.add_column(
        "message_contexts",
        sa.Column("tools", _JSONB, nullable=False, server_default=sa.text("'[]'::jsonb")),
    )
    op.add_column(
        "message_context_items",
        sa.Column("step", sa.Integer(), nullable=False, server_default="1"),
    )
    for permission in PERMISSIONS:
        op.get_bind().execute(
            sa.text(
                "UPDATE roles SET permissions = array_append(permissions, CAST(:p AS text)) "
                "WHERE ((is_system AND name = 'editor') OR 'users.manage' = ANY(permissions)) "
                "AND NOT (CAST(:p AS text) = ANY(permissions))"
            ),
            {"p": permission},
        )


def downgrade() -> None:
    for permission in PERMISSIONS:
        op.get_bind().execute(
            sa.text("UPDATE roles SET permissions = array_remove(permissions, CAST(:p AS text))"),
            {"p": permission},
        )
    op.drop_column("message_context_items", "step")
    op.drop_column("message_contexts", "tools")
    op.drop_constraint("ck_messages_limit_reached", "messages")
    op.drop_constraint("ck_messages_tools", "messages")
    op.drop_index("ix_messages_continues_id", table_name="messages")
    for column in ("continues_id", "limit_reached", "tools"):
        op.drop_column("messages", column)
    op.drop_column("sessions", "autonomy")
    for table in (
        "session_verdicts",
        "session_tool_approvals",
        "tool_settings",
        "message_tool_provenance",
        "tool_call_documents",
        "tool_calls",
        "message_steps",
    ):
        op.drop_table(table)
