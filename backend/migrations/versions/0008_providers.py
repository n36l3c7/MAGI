"""OpenAI and Gemini providers (seeded disabled and unconfigured), recorded health checks.

``providers`` gains the result of the last health check, so reading it never calls a
provider. The two new rows are inserted only if absent (re-running is harmless) and are
never added to any collection's allowed providers.

Downgrade drops the health columns and removes the two rows only while they are still
untouched: disabled, no key, no base URL, no settings and no session using them.
A row an administrator has configured or a session has used is kept, so no data
(and no foreign key) is lost; the older code reports a kind it cannot build as
unavailable.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-21
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_SEEDED = (("openai", "openai", "OpenAI"), ("gemini", "gemini", "Google Gemini"))


def upgrade() -> None:
    op.add_column("providers", sa.Column("health_status", sa.String(16)))
    op.add_column("providers", sa.Column("health_detail", sa.String(200)))
    op.add_column("providers", sa.Column("health_checked_at", sa.DateTime(timezone=True)))
    for provider_id, kind, display_name in _SEEDED:
        op.execute(
            sa.text(
                "INSERT INTO providers (id, kind, display_name, enabled) "
                "VALUES (:id, :kind, :name, false) ON CONFLICT (id) DO NOTHING"
            ).bindparams(id=provider_id, kind=kind, name=display_name)
        )


def downgrade() -> None:
    op.execute(
        "DELETE FROM providers p WHERE p.id IN ('openai', 'gemini') "
        "AND NOT p.enabled AND p.api_key_encrypted IS NULL AND p.base_url IS NULL "
        "AND p.settings = '{}'::jsonb "
        "AND NOT EXISTS (SELECT 1 FROM sessions s WHERE s.provider = p.id) "
        "AND NOT EXISTS (SELECT 1 FROM collections c WHERE p.id = ANY(c.allowed_providers)) "
        "AND NOT EXISTS (SELECT 1 FROM documents d WHERE p.id = ANY(d.allowed_providers))"
    )
    op.drop_column("providers", "health_checked_at")
    op.drop_column("providers", "health_detail")
    op.drop_column("providers", "health_status")
