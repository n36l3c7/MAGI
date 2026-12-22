"""``GET /status``: the three modules and one verdict, for any full session.
``GET /status/history``: their changes of state, for whoever gets the details."""

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import func, select

from magi import status as system_status
from magi import status_history
from magi.casper import live, permissions
from magi.casper.bus import bus, fresh_instance
from magi.casper.deps import AuthContext, DbSession, require_any
from magi.casper.live_models import ApiInstance
from magi.casper.models import StatusEvent
from magi.casper.routes.common import date_bound

router = APIRouter(prefix="/status", tags=["status"])

Level = Literal["operational", "degraded", "down"]

# Any member: a full session whose role grants at least one permission.
Member = Annotated[AuthContext, Depends(require_any(*sorted(permissions.ALL_PERMISSIONS)))]

# Holders of either permission get the details.
DETAIL_PERMISSIONS = (permissions.PROVIDERS_MANAGE, permissions.SETTINGS_MANAGE)


Detailed = Annotated[AuthContext, Depends(require_any(*DETAIL_PERMISSIONS))]

ModuleName = Literal["casper", "melchior", "balthasar"]
State = Literal["operational", "degraded", "down", "unknown"]


class StatusEventOut(BaseModel):
    id: int
    at: datetime
    module: ModuleName
    # ``module`` for the module itself, or ``provider:<id>``.
    check_name: str
    # Null for the first observation after a start.
    from_state: State | None
    to_state: State
    detail: str


class StatusHistoryOut(BaseModel):
    # Newest first.
    items: list[StatusEventOut]
    # Every row the filters match, whatever ``limit``.
    total: int


class ModuleOut(BaseModel):
    status: Level
    # A written reason, always present, never with counts, names or ids.
    label: str
    # Only for holders of ``providers.manage`` or ``settings.manage``; null otherwise.
    details: dict[str, Any] | None = None


class StatusOut(BaseModel):
    verdict: Level
    # True when the system cannot do its job: database down, no usable model provider,
    # or an embedding model that does not match the index.
    critical: bool
    checked_at: datetime
    detailed: bool
    # The process that answered, the API processes running and the live streams open
    # across them. With the details only.
    instance_id: uuid.UUID | None = None
    processes: int | None = None
    live_connections: int | None = None
    casper: ModuleOut
    melchior: ModuleOut
    balthasar: ModuleOut


def _module(result: system_status.ModuleResult, *, detailed: bool) -> ModuleOut:
    return ModuleOut(
        status=result.status, label=result.label, details=result.details if detailed else None
    )


@router.get("")
async def get_status(ctx: Member, db: DbSession) -> StatusOut:
    snapshot = await system_status.current(db)
    detailed = any(ctx.has(p) for p in DETAIL_PERMISSIONS)
    out = StatusOut(
        verdict=snapshot.verdict,
        critical=snapshot.critical,
        checked_at=snapshot.checked_at,
        detailed=detailed,
        casper=_module(snapshot.casper, detailed=detailed),
        melchior=_module(snapshot.melchior, detailed=detailed),
        balthasar=_module(snapshot.balthasar, detailed=detailed),
    )
    if detailed and out.melchior.details is not None and snapshot.casper.status != "down":
        out.melchior.details = out.melchior.details | await system_status.caller_numbers(
            db, ctx.user.id
        )
    if detailed and snapshot.casper.status != "down":
        others, streams = (
            await db.execute(
                select(func.count(), func.coalesce(func.sum(ApiInstance.connections), 0)).where(
                    ApiInstance.id != bus.id, fresh_instance()
                )
            )
        ).one()
        out.instance_id = bus.id
        out.processes = others + 1
        # This process counted now, the others at their last heartbeat.
        out.live_connections = int(streams) + live.connections()
    if detailed and out.casper.details is not None:
        out.casper.details = out.casper.details | {
            "answers_in_progress": live.manager.active,
            "disk": await system_status.data_disk(),
        }
        if snapshot.casper.status != "down":
            uptime = await status_history.uptime(db, ctx.now)
            for name, module in (
                ("casper", out.casper),
                ("melchior", out.melchior),
                ("balthasar", out.balthasar),
            ):
                module.details = (module.details or {}) | {"uptime": uptime[name]}
    return out


@router.get("/history")
async def get_history(
    ctx: Detailed,
    db: DbSession,
    since: str | None = None,
    module: ModuleName | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> StatusHistoryOut:
    conditions = []
    start = date_bound(since, upper=False)
    if start is not None:
        conditions.append(StatusEvent.at >= start)
    if module is not None:
        conditions.append(StatusEvent.module == module)
    total = (
        await db.execute(select(func.count()).select_from(StatusEvent).where(*conditions))
    ).scalar_one()
    rows = (
        await db.execute(
            select(StatusEvent)
            .where(*conditions)
            .order_by(StatusEvent.at.desc(), StatusEvent.id.desc())
            .limit(limit)
        )
    ).scalars()
    return StatusHistoryOut(
        items=[StatusEventOut.model_validate(r, from_attributes=True) for r in rows],
        total=int(total),
    )
