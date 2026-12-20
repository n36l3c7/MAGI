"""Small helpers shared by the API tests."""

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.models import AuditEvent, Role


async def audit_events(db: AsyncSession, action: str | None = None) -> list[AuditEvent]:
    stmt = (
        select(AuditEvent)
        .order_by(AuditEvent.at, AuditEvent.id)
        .execution_options(populate_existing=True)
    )
    if action:
        stmt = stmt.where(AuditEvent.action == action)
    return list((await db.execute(stmt)).scalars())


async def role_id(db: AsyncSession, name: str) -> str:
    return str((await db.execute(select(Role.id).where(Role.name == name))).scalar_one())


def assert_no_secrets(payload: Any, *forbidden: str) -> None:
    """Fail if a serialized payload contains secret-looking keys or any forbidden value."""
    text = json.dumps(payload).lower()
    for key in ("password_hash", "totp_secret", "token_hash", "recovery_code", "code_hash"):
        assert key not in text
    for value in forbidden:
        assert value.lower() not in text
