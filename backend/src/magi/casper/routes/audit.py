"""Audit log, read only: ``audit.read``. There is no write path through the API.

Events about personal documents are shown only to the user who caused them.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import func, or_, select

from magi.casper import permissions
from magi.casper.audit import PERSONAL_KEY, AuditAction, AuditTarget
from magi.casper.deps import AuthContext, DbSession, require
from magi.casper.models import AuditEvent
from magi.casper.routes.common import Pagination, date_bound
from magi.casper.schemas import AuditEventOut, Page

router = APIRouter(prefix="/audit", tags=["audit"])

Reader = Annotated[AuthContext, Depends(require(permissions.AUDIT_READ))]


class AuditCatalogue(BaseModel):
    """The values the ``action`` and ``target_type`` filters accept."""

    actions: list[str]
    target_types: list[str]


@router.get("/actions")
async def list_audit_actions(_: Reader) -> AuditCatalogue:
    return AuditCatalogue(
        actions=sorted(a.value for a in AuditAction),
        target_types=sorted(t.value for t in AuditTarget),
    )


@router.get("")
async def list_audit(
    ctx: Reader,
    db: DbSession,
    page: Pagination,
    actor_id: uuid.UUID | None = None,
    actor: Annotated[str | None, Query(max_length=150, description="Actor username")] = None,
    action: Annotated[str | None, Query(max_length=64)] = None,
    target_type: Annotated[str | None, Query(max_length=64)] = None,
    target_id: Annotated[str | None, Query(max_length=200)] = None,
    from_: Annotated[str | None, Query(alias="from", max_length=40)] = None,
    to: Annotated[str | None, Query(max_length=40)] = None,
) -> Page[AuditEventOut]:
    """``from`` and ``to`` are both included: a date (the whole day, UTC) or a date-time."""
    since, until = date_bound(from_, upper=False), date_bound(to, upper=True)
    # Events about personal documents are visible to their actor only.
    personal = AuditEvent.details[PERSONAL_KEY].as_boolean()
    conditions = [
        or_(func.coalesce(personal, False).is_(False), AuditEvent.actor_id == ctx.user.id)
    ]
    if actor_id is not None:
        conditions.append(AuditEvent.actor_id == actor_id)
    if actor is not None:
        conditions.append(func.lower(AuditEvent.actor_username) == actor.strip().lower())
    if action is not None:
        conditions.append(AuditEvent.action == action)
    if target_type is not None:
        conditions.append(AuditEvent.target_type == target_type)
    if target_id is not None:
        conditions.append(AuditEvent.target_id == target_id)
    if since is not None:
        conditions.append(AuditEvent.at >= since)
    if until is not None:
        conditions.append(AuditEvent.at < until)
    total = (
        await db.execute(select(func.count()).select_from(AuditEvent).where(*conditions))
    ).scalar_one()
    rows = (
        await db.execute(
            select(AuditEvent)
            .where(*conditions)
            .order_by(AuditEvent.at.desc(), AuditEvent.id.desc())
            .limit(page.limit)
            .offset(page.offset)
        )
    ).scalars()
    return Page(
        items=[AuditEventOut.model_validate(e) for e in rows],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )
