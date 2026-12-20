"""Instance security settings: ``settings.manage``."""

from typing import Annotated

from fastapi import APIRouter, Depends

from magi.casper import audit, auth_service, permissions
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.deps import AuthContext, DbSession, require
from magi.casper.models import InstanceSetting
from magi.casper.schemas import SecuritySettings

router = APIRouter(prefix="/settings", tags=["settings"])

Manager = Annotated[AuthContext, Depends(require(permissions.SETTINGS_MANAGE))]

SECURITY_TARGET_ID = "security"


@router.get("/security")
async def get_security(_: Manager, db: DbSession) -> SecuritySettings:
    return SecuritySettings(mfa_required_for_all=await auth_service.mfa_required_for_all(db))


@router.put("/security")
async def put_security(body: SecuritySettings, ctx: Manager, db: DbSession) -> SecuritySettings:
    key = auth_service.SETTING_MFA_REQUIRED_FOR_ALL
    row = await db.get(InstanceSetting, key, with_for_update=True)
    old = bool(row.value) if row is not None else False
    if row is None:
        db.add(InstanceSetting(key=key, value=body.mfa_required_for_all, updated_by=ctx.user.id))
    elif old != body.mfa_required_for_all:
        row.value = body.mfa_required_for_all
        row.updated_by = ctx.user.id
    if old != body.mfa_required_for_all:
        audit.record(
            db, ctx.user, AuditAction.SETTINGS_SECURITY_CHANGED, AuditTarget.SETTINGS,
            SECURITY_TARGET_ID,
            {"mfa_required_for_all": {"from": old, "to": body.mfa_required_for_all}},
            at=ctx.now,
        )  # fmt: skip
    await db.commit()
    return body
