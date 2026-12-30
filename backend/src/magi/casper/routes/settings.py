"""Instance security settings: ``settings.manage``."""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Response, status
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ValidationError
from sqlalchemy.dialects.postgresql import insert as pg_insert

from magi.balthasar import service as provider_service
from magi.balthasar.registry import ProviderUnavailable, registry
from magi.casper import audit, auth_service, instance_settings, permissions, share_requests
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.bus import bus
from magi.casper.deps import AuthContext, DbSession, api_error, hold_account, require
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
    await hold_account(db, ctx)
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


# --- settings editable in the web app --------------------------------------------------

CODE_UNKNOWN_SETTING = "unknown_setting"
INSTANCE_TARGET_ID = "instance"
SHARING_REVIEW = "sharing_review_required"


class EditableOut(BaseModel):
    key: str
    group: str
    type: str
    value: Any
    default: Any
    min: float | None
    max: float | None
    choices: list[str] | None
    # Also allowed, below ``min``: it switches the limit off.
    off_value: int | None
    source: str


class ReadonlyOut(BaseModel):
    key: str
    group: str
    set: bool


class InstanceSettingsOut(BaseModel):
    editable: list[EditableOut]
    readonly: list[ReadonlyOut]


def _out() -> InstanceSettingsOut:
    editable = [
        EditableOut(
            key=spec.key,
            group=spec.group,
            type=spec.type,
            value=instance_settings.current_value(spec.key),
            default=instance_settings.base_value(spec.key),
            min=spec.min,
            max=spec.max,
            choices=None if spec.choices is None else list(spec.choices),
            off_value=spec.off_value,
            source=instance_settings.source_of(spec.key),
        )
        for spec in instance_settings.EDITABLE.values()
    ]
    readonly = [
        ReadonlyOut(key=key, group=group, set=instance_settings.is_set(key))
        for key, group in instance_settings.readonly_keys()
    ]
    return InstanceSettingsOut(editable=editable, readonly=readonly)


def _unknown(key: str) -> Exception:
    return api_error(
        status.HTTP_422_UNPROCESSABLE_CONTENT, CODE_UNKNOWN_SETTING, "Unknown or read-only setting"
    )


_JUDGE_KEYS = ("eval_judge_provider", "eval_judge_model")


async def _check_judge(db: DbSession, checked: dict[str, Any]) -> None:
    """A judge saved here is a model that can judge: both keys or neither, the provider
    usable and the model one of its own, as for a chat session. An unchanged pair is not
    checked again. Ends the read transaction before the provider is contacted."""
    before = tuple(instance_settings.current_value(k) for k in _JUDGE_KEYS)
    provider_id, model = (checked.get(k, v) for k, v in zip(_JUDGE_KEYS, before, strict=True))
    if (provider_id, model) == before or not (provider_id or model):
        return
    if not provider_id or not model:
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "judge_incomplete",
            "Choose the provider and the model of the judge together",
        )
    try:
        config = await registry.load(db, provider_id)
        registry.check_usable(config)
        await db.commit()
        await provider_service.check_model(config, model)
    except ProviderUnavailable as exc:
        raise api_error(status.HTTP_422_UNPROCESSABLE_CONTENT, exc.code, exc.message) from None


@router.get("")
async def get_instance_settings(_: Manager, db: DbSession) -> InstanceSettingsOut:
    await instance_settings.load(db)
    return _out()


@router.put("")
async def put_instance_settings(
    body: dict[str, Any], ctx: Manager, db: DbSession
) -> InstanceSettingsOut:
    """Every key is validated first; nothing is stored unless all are valid."""
    for key in body:
        if key not in instance_settings.EDITABLE:
            raise _unknown(key)
    checked: dict[str, Any] = {}
    problems: list[dict[str, Any]] = []
    for key, value in body.items():
        try:
            checked[key] = instance_settings.EDITABLE[key].validate(value)
        except ValidationError as exc:
            first = exc.errors()[0]
            problems.append({"type": first["type"], "loc": ("body", key), "msg": first["msg"]})
    if problems:
        raise RequestValidationError(problems)
    await instance_settings.load(db)
    await _check_judge(db, checked)
    await hold_account(db, ctx)
    changes: list[dict[str, Any]] = []
    for key, value in checked.items():
        before = instance_settings.current_value(key)
        stored = instance_settings.source_of(key) == "database"
        if stored and before == value:
            continue
        stmt = pg_insert(InstanceSetting).values(key=key, value=value, updated_by=ctx.user.id)
        await db.execute(
            stmt.on_conflict_do_update(
                index_elements=[InstanceSetting.key],
                set_={"value": stmt.excluded.value, "updated_by": ctx.user.id},
            )
        )
        changes.append({"key": key, "before": before, "after": value})
    if changes:
        audit.record(
            db, ctx.user, AuditAction.SETTINGS_UPDATED, AuditTarget.SETTINGS,
            INSTANCE_TARGET_ID, {"changes": changes}, at=ctx.now,
        )  # fmt: skip
    if checked.get(SHARING_REVIEW) is False:
        await share_requests.close_all_pending(db, ctx)
    await db.commit()
    bus.send("settings")
    await instance_settings.load(db)
    return _out()


@router.delete("/{key}", status_code=status.HTTP_204_NO_CONTENT)
async def reset_instance_setting(key: str, ctx: Manager, db: DbSession) -> Response:
    if key not in instance_settings.EDITABLE:
        raise _unknown(key)
    await hold_account(db, ctx)
    await instance_settings.load(db)
    row = await db.get(InstanceSetting, key, with_for_update=True)
    if row is not None:
        change = {
            "key": key,
            "before": instance_settings.current_value(key),
            "after": instance_settings.base_value(key),
        }
        await db.delete(row)
        audit.record(
            db, ctx.user, AuditAction.SETTINGS_RESET, AuditTarget.SETTINGS,
            INSTANCE_TARGET_ID, {"changes": [change]}, at=ctx.now,
        )  # fmt: skip
        if key == SHARING_REVIEW and not instance_settings.base_value(key):
            await share_requests.close_all_pending(db, ctx)
    await db.commit()
    bus.send("settings")
    await instance_settings.load(db)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
