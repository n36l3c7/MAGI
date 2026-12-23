"""Connection to Nik, and the sessions its playbooks start.

- ``integrations``: address, encrypted key, TLP, trust, service user. ``integration_snapshots``:
  the API description its tools are made from. ``integration_accounts``: names that differ.
- ``integration_sessions``, ``integration_runs``: the sessions and the questions of playbooks.
- ``tool_calls.web_url``: where a person finds in the other system what a call was about.
- Three kinds of notification: a run waits for a confirmation, for a reply, or ended.
- Permissions: roles that manage users get all of them (``integrations.manage``,
  ``integrations.nik.use``, ``.write``, ``.sessions``, ``.sessions.follow``); the built-in
  editor role gets ``integrations.nik.use``.

Downgrade: the connection with its key, the account names and the links to incidents are lost;
the sessions stay. The new notifications and their switches are deleted, the permissions are
taken from every role.

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-23
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_UUID = postgresql.UUID(as_uuid=True)
_JSONB = postgresql.JSONB
_TLPS = "('clear', 'green', 'amber', 'amber_strict', 'red')"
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
)
_NEW_KINDS = ("run.confirmation_wanted", "run.answer_wanted", "run.finished")
_SWITCHES = ("session.team_shared",)
_USE = "integrations.nik.use"
_MANAGERS_ONLY = (
    "integrations.manage",
    "integrations.nik.write",
    "integrations.nik.sessions",
    "integrations.nik.sessions.follow",
)


def _at(name: str, *, nullable: bool = True) -> sa.Column[sa.DateTime]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def _now(name: str) -> sa.Column[sa.DateTime]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


def _user(name: str) -> sa.Column[sa.UUID]:
    return sa.Column(name, _UUID, sa.ForeignKey("users.id", ondelete="SET NULL"))


def _flag(name: str, default: str) -> sa.Column[bool]:
    return sa.Column(name, sa.Boolean(), nullable=False, server_default=default)


def _id() -> sa.Column[sa.UUID]:
    return sa.Column("id", _UUID, primary_key=True, server_default=sa.text("gen_random_uuid()"))


def _kinds(*added: str) -> None:
    for table, extra in (("notifications", ()), ("notification_preferences", _SWITCHES)):
        values = ", ".join(f"'{k}'" for k in (*_KINDS, *added, *extra))
        op.drop_constraint(f"ck_{table}_kind", table)
        op.create_check_constraint(f"ck_{table}_kind", table, f"kind IN ({values})")


def upgrade() -> None:
    op.create_table(
        "integrations",
        _id(),
        sa.Column("kind", sa.String(16), nullable=False),
        _flag("enabled", "false"),
        sa.Column("base_url", sa.String(300), nullable=False),
        sa.Column("api_key_encrypted", sa.Text()),
        sa.Column("tlp", sa.String(16), nullable=False, server_default="amber"),
        sa.Column("tls_trust", sa.String(16), nullable=False, server_default="system"),
        sa.Column("certificate_fingerprint", sa.String(64)),
        _user("service_user_id"),
        sa.Column(
            "default_provider", sa.String(64), sa.ForeignKey("providers.id", ondelete="SET NULL")
        ),
        sa.Column("default_model", sa.String(200)),
        _flag("add_assignee", "true"),
        _flag("add_followers", "true"),
        sa.Column("last_check", _JSONB(none_as_null=True)),
        _at("last_check_at"),
        _now("created_at"),
        _now("updated_at"),
        _user("updated_by"),
        sa.UniqueConstraint("kind", name="uq_integrations_kind"),
        sa.CheckConstraint("kind IN ('nik')", name="ck_integrations_kind"),
        sa.CheckConstraint(f"tlp IN {_TLPS}", name="ck_integrations_tlp"),
        sa.CheckConstraint("tls_trust IN ('system', 'pinned')", name="ck_integrations_tls_trust"),
        sa.CheckConstraint(
            "(tls_trust = 'pinned') = (certificate_fingerprint IS NOT NULL)",
            name="ck_integrations_fingerprint",
        ),
    )
    owned = sa.ForeignKey("integrations.id", ondelete="CASCADE")
    op.create_table(
        "integration_snapshots",
        sa.Column("integration_id", _UUID, owned, primary_key=True),
        sa.Column("document", _JSONB, nullable=False),
        sa.Column("digest", sa.String(64), nullable=False),
        sa.Column("api_version", sa.String(64), nullable=False, server_default=""),
        _at("fetched_at", nullable=False),
        sa.Column("refresh_error", sa.String(32)),
        _at("attempted_at", nullable=False),
    )
    op.create_table(
        "integration_accounts",
        sa.Column(
            "integration_id",
            _UUID,
            sa.ForeignKey("integrations.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "user_id", _UUID, sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("external_username", sa.String(150), nullable=False),
        _now("updated_at"),
    )
    op.create_index("ix_integration_accounts_user_id", "integration_accounts", ["user_id"])
    op.create_table(
        "integration_sessions",
        sa.Column(
            "session_id", _UUID, sa.ForeignKey("sessions.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column("integration_id", _UUID, sa.ForeignKey("integrations.id", ondelete="SET NULL")),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("incident_id", sa.String(100), nullable=False),
        sa.Column("incident_number", sa.String(50)),
        sa.Column("incident_url", sa.String(2000)),
        sa.Column("tlp", sa.String(16), nullable=False),
        _at("created_at", nullable=False),
        sa.CheckConstraint(f"tlp IN {_TLPS}", name="ck_integration_sessions_tlp"),
    )
    op.create_index(
        "ix_integration_sessions_integration_id", "integration_sessions", ["integration_id"]
    )
    op.create_table(
        "integration_runs",
        _id(),
        sa.Column("integration_id", _UUID, sa.ForeignKey("integrations.id", ondelete="SET NULL")),
        sa.Column(
            "session_id", _UUID, sa.ForeignKey("sessions.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("message_id", _UUID, sa.ForeignKey("messages.id", ondelete="CASCADE")),
        sa.Column("request_key", sa.String(410), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("starts_session", sa.Boolean(), nullable=False),
        sa.Column("max_steps", sa.Integer()),
        _at("created_at", nullable=False),
        sa.UniqueConstraint("message_id", name="integration_runs_message_id_key"),
        sa.UniqueConstraint("session_id", "request_key", name="uq_integration_runs_session_key"),
    )
    op.create_index(
        "uq_integration_runs_start",
        "integration_runs",
        ["integration_id", "request_key"],
        unique=True,
        postgresql_where=sa.text("starts_session"),
    )
    op.add_column("tool_calls", sa.Column("web_url", sa.String(2000)))
    _kinds(*_NEW_KINDS)
    for permission in (_USE, *_MANAGERS_ONLY):
        op.get_bind().execute(
            sa.text(
                "UPDATE roles SET permissions = array_append(permissions, CAST(:p AS text)) "
                "WHERE ((:editors AND is_system AND name = 'editor') "
                "OR 'users.manage' = ANY(permissions)) "
                "AND NOT (CAST(:p AS text) = ANY(permissions))"
            ),
            {"p": permission, "editors": permission == _USE},
        )


def downgrade() -> None:
    for permission in (_USE, *_MANAGERS_ONLY):
        op.get_bind().execute(
            sa.text("UPDATE roles SET permissions = array_remove(permissions, CAST(:p AS text))"),
            {"p": permission},
        )
    for table in ("notifications", "notification_preferences"):
        for kind in _NEW_KINDS:
            op.get_bind().execute(
                sa.text(f"DELETE FROM {table} WHERE kind = :k"),  # noqa: S608 - constant
                {"k": kind},
            )
    _kinds()
    op.drop_column("tool_calls", "web_url")
    for table in (
        "integration_runs",
        "integration_sessions",
        "integration_accounts",
        "integration_snapshots",
        "integrations",
    ):
        op.drop_table(table)
