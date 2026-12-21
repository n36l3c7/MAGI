"""``GET /status``: the three modules and one verdict, for any full session."""

from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from magi import status as system_status
from magi.casper import permissions
from magi.casper.deps import AuthContext, DbSession, require_any

router = APIRouter(prefix="/status", tags=["status"])

Level = Literal["operational", "degraded", "down"]

# Any member: a full session whose role grants at least one permission.
Member = Annotated[AuthContext, Depends(require_any(*sorted(permissions.ALL_PERMISSIONS)))]

# Holders of either permission get the details.
DETAIL_PERMISSIONS = (permissions.PROVIDERS_MANAGE, permissions.SETTINGS_MANAGE)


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
    return out
