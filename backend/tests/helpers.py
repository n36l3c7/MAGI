"""Small helpers shared by the API tests."""

import json
import uuid
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.models import AuditEvent, Role
from magi.orchestrator import store


async def audit_events(db: AsyncSession, action: str | None = None) -> list[AuditEvent]:
    stmt = (
        select(AuditEvent)
        .order_by(AuditEvent.at, AuditEvent.id)
        .execution_options(populate_existing=True)
    )
    if action:
        stmt = stmt.where(AuditEvent.action == action)
    return list((await db.execute(stmt)).scalars())


async def set_locality(db: AsyncSession, provider: str, locality: str) -> None:
    """Classify a provider for the TLP policy (the seeded cloud providers are external:
    under the default policy they read only GREEN and CLEAR documents)."""
    await db.execute(
        text("UPDATE providers SET locality = :l WHERE id = :p"), {"l": locality, "p": provider}
    )
    await db.commit()


async def role_id(db: AsyncSession, name: str) -> str:
    return str((await db.execute(select(Role.id).where(Role.name == name))).scalar_one())


def assert_no_secrets(payload: Any, *forbidden: str) -> None:
    """Fail if a serialized payload contains secret-looking keys or any forbidden value."""
    text = json.dumps(payload).lower()
    for key in ("password_hash", "totp_secret", "token_hash", "recovery_code", "code_hash"):
        assert key not in text
    for value in forbidden:
        assert value.lower() not in text


async def record_usage(db: AsyncSession, message_id: uuid.UUID) -> None:
    """Append an answer inserted by hand to the usage ledger, as closing it would."""
    await store.record_usage(db, message_id)
    await db.commit()


def settings_patch(body: dict[str, Any]) -> dict[str, Any]:
    """The body of ``PATCH /settings``: the settings of ``body``, the proof of identity beside
    them."""
    proof = {k: v for k, v in body.items() if k in ("current_password", "mfa_code")}
    return {"settings": {k: v for k, v in body.items() if k not in proof}, **proof}
