"""Team work: comments, sharing reviews, session templates, review dates.

- ``document_comments``: comments and replies (one level) on documents, each marked when it
  was written while the document was personal.
- ``share_requests``: requests to share a personal document at one version, with a copy of
  its metadata; at most one pending per document.
- ``session_templates``, and ``sessions.template_id`` and ``sessions.instructions`` (the
  text copied from the template).
- ``documents``: ``review_by``, ``review_owner_id``, ``last_reviewed_at``,
  ``last_reviewed_by`` and the date each notice was sent for;
  ``collections.review_interval_days``. Nothing is scheduled for existing documents.
- Notification kinds ``comment.mention``, ``comment.reply``, ``comment.on_my_document``,
  ``share_request.created``, ``share_request.decided`` and ``document.review_due``.
- Permissions ``comments.write`` (reader, editor, admin), ``templates.manage`` (editor,
  admin), ``comments.moderate`` and ``documents.review`` (admin). Nobody can manage a user
  who holds a permission they lack, so custom roles holding ``users.manage`` also get
  ``comments.write``, and ``templates.manage`` when they hold everything an editor held (they
  could already manage editors, and still can). The two admin permissions are given to no
  custom role: ``documents.review`` discloses other people's documents.

Downgrade drops all of it: comments, requests, templates, session instructions and review
dates are lost. Personal documents waiting for a decision stay personal.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0017"
down_revision: str | None = "0016"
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
    "api_key.expiring",
)
_ADDED_KINDS = (
    "comment.mention",
    "comment.reply",
    "comment.on_my_document",
    "share_request.created",
    "share_request.decided",
    "document.review_due",
)
_OPT_IN = "session.team_shared"
_OLD_EDITOR = (
    "sessions.use",
    "sessions.collaborate",
    "documents.read_shared",
    "documents.write_own",
    "documents.edit_shared",
    "documents.share_own",
    "entities.edit",
    "evaluation.read",
    "api_keys.use",
)
_GRANTS = {
    "comments.write": ("reader", "editor", "admin"),
    "templates.manage": ("editor", "admin"),
    "comments.moderate": ("admin",),
    "documents.review": ("admin",),
}
_UUID = postgresql.UUID(as_uuid=True)


def _set_kinds(kinds: Sequence[str]) -> None:
    for table, extra in (("notifications", ()), ("notification_preferences", (_OPT_IN,))):
        allowed = ", ".join(repr(k) for k in (*kinds, *extra))
        op.drop_constraint(f"ck_{table}_kind", table, type_="check")
        op.create_check_constraint(f"ck_{table}_kind", table, f"kind IN ({allowed})")


def _grant(permission: str, where: str, **params: object) -> None:
    op.execute(
        sa.text(
            "UPDATE roles SET permissions = array_append(permissions, :p) "  # noqa: S608 - constants
            f"WHERE ({where}) AND NOT (:p = ANY(permissions))"
        ).bindparams(p=permission, **params)
    )


def _id() -> sa.Column[object]:
    return sa.Column("id", _UUID, primary_key=True, server_default=sa.text("gen_random_uuid()"))


def _ref(name: str, target: str, ondelete: str, *, nullable: bool = True) -> sa.Column[object]:
    return sa.Column(name, _UUID, sa.ForeignKey(target, ondelete=ondelete), nullable=nullable)


def _moment(name: str) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True))


def _now(name: str) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now())


def _ids(name: str) -> sa.Column[object]:
    return sa.Column(
        name, postgresql.ARRAY(_UUID), nullable=False, server_default=sa.text("'{}'::uuid[]")
    )


def _text(name: str) -> sa.Column[object]:
    return sa.Column(name, sa.Text(), nullable=False, server_default="")


def upgrade() -> None:
    op.create_table(
        "document_comments",
        _id(),
        _ref("document_id", "documents.id", "CASCADE", nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False),
        _ref("parent_id", "document_comments.id", "CASCADE"),
        _ref("author_id", "users.id", "RESTRICT", nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("anchor", postgresql.JSONB()),
        sa.Column("written_while_personal", sa.Boolean(), nullable=False),
        _ids("mentions"),
        _now("created_at"),
        _moment("edited_at"),
        _moment("resolved_at"),
        _ref("resolved_by", "users.id", "SET NULL"),
        _moment("deleted_at"),
    )
    op.create_index("ix_document_comments_document_id", "document_comments", ["document_id"])
    op.create_index("ix_document_comments_parent_id", "document_comments", ["parent_id"])

    op.create_table(
        "share_requests",
        _id(),
        _ref("document_id", "documents.id", "CASCADE", nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("doc_type", sa.String(24), nullable=False),
        sa.Column("tags", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("tlp", sa.String(16), nullable=False),
        sa.Column("collection_id", _UUID, nullable=False),
        sa.Column("collection_name", sa.String(100), nullable=False),
        sa.Column("allowed_providers", postgresql.ARRAY(sa.Text())),
        _ref("requested_by", "users.id", "RESTRICT", nullable=False),
        _text("note"),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        _ref("decided_by", "users.id", "SET NULL"),
        _moment("decided_at"),
        _text("decision_note"),
        _now("created_at"),
        sa.CheckConstraint(
            "status IN ('pending', 'approved', 'rejected', 'withdrawn')",
            name="ck_share_requests_status",
        ),
    )
    op.create_index("ix_share_requests_document_id", "share_requests", ["document_id"])
    op.create_index("ix_share_requests_requested_by", "share_requests", ["requested_by"])
    op.create_index("ix_share_requests_status_created", "share_requests", ["status", "created_at"])
    op.create_index(
        "uq_share_requests_one_pending",
        "share_requests",
        ["document_id"],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
    )

    op.create_table(
        "session_templates",
        _id(),
        _ref("owner_id", "users.id", "RESTRICT", nullable=False),
        sa.Column("visibility", sa.String(16), nullable=False, server_default="personal"),
        sa.Column("name", sa.String(100), nullable=False),
        _text("description"),
        _text("instructions"),
        _ids("collection_ids"),
        _ids("pinned_document_ids"),
        sa.Column("model_knowledge", sa.Boolean()),
        sa.Column("suggestions_enabled", sa.Boolean()),
        sa.Column("provider_id", sa.String(64), sa.ForeignKey("providers.id", ondelete="RESTRICT")),
        sa.Column("model", sa.String(200)),
        sa.Column("first_message", sa.Text()),
        _now("created_at"),
        _now("updated_at"),
        _moment("archived_at"),
        sa.CheckConstraint(
            "visibility IN ('personal', 'shared')", name="ck_session_templates_visibility"
        ),
        sa.CheckConstraint(
            "(provider_id IS NULL) = (model IS NULL)", name="ck_session_templates_model"
        ),
    )
    op.create_index("ix_session_templates_owner_id", "session_templates", ["owner_id"])
    op.add_column("sessions", sa.Column("instructions", sa.Text()))
    op.add_column(
        "sessions",
        sa.Column(
            "template_id",
            _UUID,
            sa.ForeignKey(
                "session_templates.id", ondelete="SET NULL", name="fk_sessions_template_id"
            ),
        ),
    )
    op.create_index("ix_sessions_template_id", "sessions", ["template_id"])

    op.add_column("collections", sa.Column("review_interval_days", sa.Integer()))
    op.add_column("documents", sa.Column("review_by", sa.Date()))
    op.add_column("documents", _ref("review_owner_id", "users.id", "SET NULL"))
    op.add_column("documents", _moment("last_reviewed_at"))
    op.add_column("documents", _ref("last_reviewed_by", "users.id", "SET NULL"))
    op.add_column("documents", sa.Column("review_soon_notified_for", sa.Date()))
    op.add_column("documents", sa.Column("review_due_notified_for", sa.Date()))
    op.create_index(
        "ix_documents_review_by",
        "documents",
        ["review_by"],
        postgresql_where=sa.text("review_by IS NOT NULL"),
    )

    _set_kinds((*_OLD_KINDS, *_ADDED_KINDS))
    for permission, roles in _GRANTS.items():
        _grant(permission, "is_system AND name = ANY(:roles)", roles=list(roles))
    _grant("comments.write", "'users.manage' = ANY(permissions)")
    _grant(
        "templates.manage",
        "'users.manage' = ANY(permissions) AND permissions @> CAST(:held AS text[])",
        held=list(_OLD_EDITOR),
    )


def downgrade() -> None:
    for permission in _GRANTS:
        op.execute(
            sa.text("UPDATE roles SET permissions = array_remove(permissions, :p)").bindparams(
                p=permission
            )
        )
    added = ", ".join(repr(k) for k in _ADDED_KINDS)
    for table in ("notifications", "notification_preferences"):
        op.execute(f"DELETE FROM {table} WHERE kind IN ({added})")  # noqa: S608 - constants
    _set_kinds(_OLD_KINDS)
    for name in (
        "review_due_notified_for",
        "review_soon_notified_for",
        "last_reviewed_by",
        "last_reviewed_at",
        "review_owner_id",
        "review_by",
    ):
        op.drop_column("documents", name)
    op.drop_column("collections", "review_interval_days")
    op.drop_column("sessions", "template_id")
    op.drop_column("sessions", "instructions")
    op.drop_table("session_templates")
    op.drop_table("share_requests")
    op.drop_table("document_comments")
    # A setting of this version means nothing to the previous one.
    op.execute("DELETE FROM instance_settings WHERE key = 'sharing_review_required'")
