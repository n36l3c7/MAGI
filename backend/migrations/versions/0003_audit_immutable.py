"""Audit log immutable at database level.

UPDATE and DELETE on audit_events raise. TRUNCATE (maintenance only) is not
affected. The actor foreign key no longer nulls itself on user deletion: users are
deactivated, never deleted, and an event must keep pointing at its actor.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-20
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_FK = "audit_events_actor_id_fkey"


def upgrade() -> None:
    op.execute(
        """
        CREATE FUNCTION audit_events_immutable() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'audit_events is append-only (% refused)', TG_OP
                USING ERRCODE = 'insufficient_privilege';
        END;
        $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER audit_events_immutable
        BEFORE UPDATE OR DELETE ON audit_events
        FOR EACH ROW EXECUTE FUNCTION audit_events_immutable()
        """
    )
    op.drop_constraint(_FK, "audit_events", type_="foreignkey")
    op.create_foreign_key(_FK, "audit_events", "users", ["actor_id"], ["id"])


def downgrade() -> None:
    op.drop_constraint(_FK, "audit_events", type_="foreignkey")
    op.create_foreign_key(_FK, "audit_events", "users", ["actor_id"], ["id"], ondelete="SET NULL")
    op.execute("DROP TRIGGER audit_events_immutable ON audit_events")
    op.execute("DROP FUNCTION audit_events_immutable()")
