"""Model providers: listing and models for any session user, configuration for admins."""

import ipaddress
import uuid
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit, urlunsplit

import anyio
from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import (
    AfterValidator,
    BaseModel,
    StringConstraints,
    field_validator,
    model_validator,
)
from sqlalchemy import any_, exists, literal, not_, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar import catalog, model_ids, provider_settings
from magi.balthasar import health as health_service
from magi.balthasar.health import HEALTH_TIMEOUT_SECONDS
from magi.balthasar.locality import effective_base_url, host_is_local
from magi.balthasar.models import Locality, ModelSetting, ProviderRow, UsagePurpose
from magi.balthasar.provider_config import ResolvedProvider, encrypt_api_key, resolve
from magi.balthasar.registry import ProviderUnavailable, registry
from magi.balthasar.types import ChatMessage, ChatRequest, ContextItem, ModelInfo, ProviderError
from magi.casper import audit, budget, permissions
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.bus import bus
from magi.casper.deps import AuthContext, DbSession, api_error, hold_account, require
from magi.casper.schemas import (
    Listing,
    StrictModel,
    no_nul,
)
from magi.casper.shared_limits import SlidingWindow
from magi.melchior import access
from magi.melchior.models import Collection, Document
from magi.orchestrator import calls

router = APIRouter(prefix="/providers", tags=["providers"])


async def _provider_changed_there(_: str, data: dict[str, Any]) -> None:
    """Another process changed a provider: drop the adapter (it may hold the old key) and the
    model list kept here. Whether the provider may be used is read from its row every time."""
    await registry.invalidate(data["p"])


bus.handlers["provider"] = _provider_changed_there
bus.resync_hooks.append(registry.invalidate)

Member = Annotated[AuthContext, Depends(require(permissions.SESSIONS_USE))]
# Minimum time between two manual tests of the same provider.
# Between two tests of one provider, in every process together. Without the database: 429.
TEST_COOLDOWN_SECONDS = 5.0

Manager = Annotated[AuthContext, Depends(require(permissions.PROVIDERS_MANAGE))]

HealthLabel = Literal["ok", "degraded", "down", "unknown"]
LocalityLabel = Literal["local", "trusted", "external"]

DisplayName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
# A key, or for Gemini a service-account JSON; each kind has its own tighter limit.
ApiKey = Annotated[str, StringConstraints(max_length=provider_settings.SERVICE_ACCOUNT_MAX_LENGTH)]
BaseUrl = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]


class HealthOut(BaseModel):
    """The last recorded check. ``checked_at`` is null when none has run yet."""

    status: HealthLabel
    detail: str = ""
    checked_at: datetime | None = None


class ProviderOut(BaseModel):
    id: str
    display_name: str
    kind: str
    enabled: bool
    configured: bool
    # The kind needs a stored or environment credential (Gemini may use ADC instead).
    requires_key: bool
    # What the write-only ``api_key`` field takes for this kind.
    credential: Literal["api_key", "service_account"]
    allows_custom_base_url: bool
    key_source: Literal["database", "environment"] | None
    health: HealthOut
    # Where the provider runs, for the TLP policy of the AT Field.
    locality: LocalityLabel
    # Present only for holders of ``providers.manage``.
    base_url: str | None = None
    settings: dict[str, Any] | None = None
    # Names of the settings this kind accepts (the others are rejected).
    setting_keys: list[str] | None = None
    # A stored key exists but cannot be decrypted with the current secret key.
    key_unreadable: bool | None = None


class ModelOut(BaseModel):
    id: str
    display_name: str
    context_window: int | None
    # None: the provider does not say. An admin's override, when there is one.
    vision: bool | None = None
    reasoning: bool | None = None
    # Whether it can call tools; None: not known, it is tried.
    tools: bool | None = None
    # Added by hand: the provider may not list it.
    manual: bool = False
    # What an admin set over the provider's own answer; None: nothing.
    vision_override: bool | None = None
    reasoning_override: bool | None = None
    tools_override: bool | None = None


ModelId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
ModelName = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=200),
    AfterValidator(no_nul),
]
# The call that verifies a model added by hand.
MODEL_CHECK_MAX_TOKENS = 64
MODEL_CHECK_CALL_SECONDS = 30.0


class ModelAdd(StrictModel):
    model_id: ModelId
    display_name: ModelName | None = None
    vision: bool | None = None
    reasoning: bool | None = None
    tools: bool | None = None


class ModelPatch(StrictModel):
    """A field left out is unchanged; null goes back to what the provider says."""

    display_name: ModelName | None = None
    vision: bool | None = None
    reasoning: bool | None = None
    tools: bool | None = None


def _model_out(model: catalog.Model) -> ModelOut:
    return ModelOut(
        id=model.info.id,
        display_name=model.info.display_name,
        context_window=model.info.context_window,
        vision=model.info.vision,
        reasoning=model.info.reasoning,
        tools=model.info.tools,
        manual=model.manual,
        vision_override=model.vision_override,
        reasoning_override=model.reasoning_override,
        tools_override=model.tools_override,
    )


# Cloud metadata endpoints. Loopback and private ranges stay allowed: a local model
# server is the intended use of a custom base URL.
# From the most to the least trusted.
LOCALITY_ORDER: tuple[str, ...] = ("local", "trusted", "external")

FORBIDDEN_HOSTS = frozenset({"metadata.google.internal", "metadata", "instance-data"})


def _is_forbidden_host(host: str) -> bool:
    name = host.strip("[]").rstrip(".").lower()
    if name in FORBIDDEN_HOSTS:
        return True
    try:
        address = ipaddress.ip_address(name.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped is not None:
        address = address.ipv4_mapped
    return address.is_link_local


def strip_userinfo(url: str) -> str:
    """The URL without ``user:password@``; credentials are never shown."""
    parts = urlsplit(url)
    if "@" not in parts.netloc:
        return url
    return urlunsplit(parts._replace(netloc=parts.netloc.rpartition("@")[2]))


async def _named_in_allowed_lists(db: AsyncSession, provider_id: str) -> bool:
    """Whether any collection or document lists the provider as allowed (AT Field). What a
    deleted user left does not count, and does not need to: its collection has to allow the
    provider too, and that counts."""
    named = literal(provider_id)
    # access: internal — a yes/no over every allowed list; no document leaves this function
    stmt = select(
        or_(
            exists().where(named == any_(Collection.allowed_providers)),
            exists().where(
                named == any_(Document.allowed_providers), not_(access.left_by_deleted_user())
            ),
        )
    )
    return bool((await db.execute(stmt)).scalar_one())


def _url_for_audit(url: str | None) -> str | None:
    return None if url is None else strip_userinfo(url)


class ProviderPatch(StrictModel):
    enabled: bool | None = None
    display_name: DisplayName | None = None
    # ``""`` or null clears the stored value (the environment applies again).
    base_url: BaseUrl | None = None
    # Write-only. ``""`` clears the stored key.
    api_key: ApiKey | None = None
    settings: dict[str, Any] | None = None
    locality: LocalityLabel | None = None

    @field_validator("base_url")
    @classmethod
    def _check_url(cls, value: str | None) -> str | None:
        if not value:
            return None
        parts = urlsplit(value)
        if (
            parts.scheme not in ("http", "https")
            or not parts.hostname
            or "@" in parts.netloc
            or parts.query
            or parts.fragment
        ):
            raise ValueError("base_url must be an http(s) URL without credentials or query")
        if _is_forbidden_host(parts.hostname):
            raise ValueError("base_url points at a host that is not allowed")
        return value

    @model_validator(mode="after")
    def _no_null_required_fields(self) -> "ProviderPatch":
        for name in ("enabled", "display_name", "settings", "locality"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self


class TestResultOut(BaseModel):
    __test__ = False  # not a pytest class

    status: HealthLabel
    detail: str
    checked_at: datetime | None = None


# --- health --------------------------------------------------------------------------


def recorded_health(config: ResolvedProvider) -> HealthOut:
    """What to show for a provider: its last recorded check, never a live call."""
    status_ = registry.status(config)
    if not status_.enabled:
        return HealthOut(status="unknown", detail="Disabled")
    if not status_.configured:
        return HealthOut(status="unknown", detail="Not configured")
    if config.health_status not in ("ok", "degraded", "down"):
        return HealthOut(status="unknown", detail="Not checked yet")
    return HealthOut(
        status=config.health_status,  # type: ignore[arg-type]
        detail=config.health_detail,
        checked_at=config.health_checked_at,
    )


async def _check_and_record(
    db: DbSession, config: ResolvedProvider, *, actor_id: uuid.UUID | None = None
) -> None:
    """Run a check now and record it (or forget the old one when it cannot run)."""
    if registry.status(config).usable:
        await health_service.record(
            db, config, await health_service.run_check(config), actor_id=actor_id
        )
    else:
        await health_service.clear(db, config)
    await db.commit()


def _out(config: ResolvedProvider, *, manager: bool) -> ProviderOut:
    status_ = registry.status(config)
    spec = registry.kind_spec(config.kind)
    out = ProviderOut(
        id=config.id,
        display_name=config.display_name,
        kind=config.kind,
        enabled=config.enabled,
        configured=status_.configured,
        requires_key=bool(spec and spec.requires_key),
        credential=(
            "service_account"
            if config.kind in provider_settings.SERVICE_ACCOUNT_KINDS
            else "api_key"
        ),
        allows_custom_base_url=bool(spec and spec.allows_custom_base_url),
        key_source=config.key_source,
        health=recorded_health(config),
        locality=config.locality,  # type: ignore[arg-type]  # checked by the database
    )
    if manager:
        out.base_url = (
            strip_userinfo(config.base_url.get_secret_value()) if config.base_url else None
        )
        out.settings = dict(config.settings)
        out.setting_keys = sorted(provider_settings.SETTINGS_SCHEMAS.get(config.kind, {}))
        out.key_unreadable = config.key_unreadable
    return out


def _unknown() -> Exception:
    return api_error(status.HTTP_404_NOT_FOUND, "provider_not_found", "Provider not found")


async def _load(db: DbSession, provider_id: str) -> ResolvedProvider:
    try:
        return await registry.load(db, provider_id)
    except ProviderUnavailable:
        raise _unknown() from None


# --- endpoints -----------------------------------------------------------------------


@router.get("")
async def list_providers(ctx: Member, db: DbSession) -> Listing[ProviderOut]:
    configs = await registry.load_all(db)
    await db.commit()
    manager = ctx.has(permissions.PROVIDERS_MANAGE)
    return Listing.of([_out(c, manager=manager) for c in configs])


async def _usable(db: DbSession, provider_id: str) -> ResolvedProvider:
    """The provider, ready to be asked; ends the read transaction."""
    config = await _load(db, provider_id)
    await db.commit()
    try:
        registry.check_usable(config)
    except ProviderUnavailable as exc:
        raise api_error(status.HTTP_409_CONFLICT, exc.code, exc.message) from None
    return config


async def _models(config: ResolvedProvider) -> list[catalog.Model]:
    try:
        with anyio.fail_after(HEALTH_TIMEOUT_SECONDS * 2):
            return await catalog.list_models(config)
    except (ProviderError, TimeoutError) as exc:
        message = exc.message if isinstance(exc, ProviderError) else "The provider did not answer"
        raise api_error(status.HTTP_502_BAD_GATEWAY, "provider_unavailable", message) from None
    except Exception:
        raise api_error(
            status.HTTP_502_BAD_GATEWAY, "provider_unavailable", "The provider request failed"
        ) from None


@router.get("/{provider_id}/models")
async def list_provider_models(provider_id: str, _: Member, db: DbSession) -> Listing[ModelOut]:
    config = await _usable(db, provider_id)
    return Listing.of([_model_out(m) for m in await _models(config)])


async def _no_documents() -> list[ContextItem]:
    return []


async def _verify_model(config: ResolvedProvider, model: str, ctx: AuthContext) -> None:
    """One minimal call with no content of anybody: 422 unless the model answers it. It
    counts like any other: refused over the provider's budget, and in the usage ledger."""
    request = ChatRequest(
        model=model,
        system=None,
        messages=[ChatMessage(role="user", content="Reply with OK.")],
        max_tokens=MODEL_CHECK_MAX_TOKENS,
    )
    try:
        lease = await registry.acquire(config)
        try:
            await calls.complete(
                lease,
                request,
                _no_documents,
                purpose=UsagePurpose.MODEL_CHECK,
                user_id=ctx.user.id,
                now=ctx.now,
                timeout_seconds=MODEL_CHECK_CALL_SECONDS,
            )
        finally:
            await lease.release()
        return
    except budget.BudgetExceeded:
        raise api_error(
            status.HTTP_409_CONFLICT,
            budget.CODE_BUDGET_EXCEEDED,
            "The monthly budget of this provider is exhausted",
        ) from None
    except ProviderError as exc:
        failed = exc.message
    raise api_error(status.HTTP_422_UNPROCESSABLE_CONTENT, "model_check_failed", failed)


def _model_audit(
    db: DbSession,
    ctx: AuthContext,
    action: AuditAction,
    provider_id: str,
    details: dict[str, object],
) -> None:
    audit.record(db, ctx.user, action, AuditTarget.PROVIDER, provider_id, details, at=ctx.now)


def _model_exists() -> Exception:
    return api_error(
        status.HTTP_409_CONFLICT, "model_exists", "The provider already has this model"
    )


def _model_not_found() -> Exception:
    return api_error(status.HTTP_404_NOT_FOUND, "model_not_found", "Model not found")


@router.post("/{provider_id}/models", status_code=status.HTTP_201_CREATED)
async def add_model(provider_id: str, body: ModelAdd, ctx: Manager, db: DbSession) -> ModelOut:
    """A model the provider does not list, verified with one minimal call."""
    config = await _usable(db, provider_id)
    if not model_ids.is_valid(config.kind, body.model_id):
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "invalid_model",
            "The model id is not acceptable",
        )
    listed: list[ModelInfo] = []
    try:
        with anyio.fail_after(HEALTH_TIMEOUT_SECONDS * 2):
            listed = await registry.list_models(config)
    except Exception:
        # A provider that lists nothing is why a model may be added by hand.
        listed = []
    if any(m.id == body.model_id for m in listed) or await catalog.is_manual(
        provider_id, body.model_id
    ):
        raise _model_exists()
    await _verify_model(config, body.model_id, ctx)

    await hold_account(db, ctx)
    row = await db.get(ModelSetting, (provider_id, body.model_id), with_for_update=True)
    if row is None:
        row = ModelSetting(provider_id=provider_id, model_id=body.model_id)
        db.add(row)
    elif row.manual:
        raise _model_exists()
    row.manual = True
    row.display_name, row.vision, row.reasoning = body.display_name, body.vision, body.reasoning
    row.tools, row.tools_refused = body.tools, False
    _model_audit(
        db,
        ctx,
        AuditAction.PROVIDER_MODEL_ADDED,
        provider_id,
        {
            "model": body.model_id,
            "vision": body.vision,
            "reasoning": body.reasoning,
            "tools": body.tools,
        },
    )
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise _model_exists() from None
    return _model_out(catalog.merge([], [row])[0])


@router.patch("/{provider_id}/models/{model_id:path}")
async def update_model(
    provider_id: str, model_id: str, body: ModelPatch, ctx: Manager, db: DbSession
) -> ModelOut:
    """Override what a model can do (``vision``, ``reasoning``, ``tools``), or rename it.
    Sending ``tools`` also forgets that the provider once refused them."""
    config = await _usable(db, provider_id)
    known = {m.info.id: m for m in await _models(config)}
    if model_id not in known:
        raise _model_not_found()
    await hold_account(db, ctx)
    row = await db.get(ModelSetting, (provider_id, model_id), with_for_update=True)
    if row is None:
        row = ModelSetting(provider_id=provider_id, model_id=model_id, manual=False)
        db.add(row)
    changed: dict[str, object] = {}
    for name in sorted(body.model_fields_set):
        value = getattr(body, name)
        if value != getattr(row, name):
            setattr(row, name, value)
            changed[name] = value
    if "tools" in body.model_fields_set and row.tools_refused:
        row.tools_refused = False
        changed["tools"] = body.tools
    unset = (row.display_name, row.vision, row.reasoning, row.tools) == (None, None, None, None)
    if not row.manual and unset and not row.tools_refused:
        if row in db.new:
            db.expunge(row)
        else:
            await db.delete(row)
    if changed:
        _model_audit(
            db,
            ctx,
            AuditAction.PROVIDER_MODEL_UPDATED,
            provider_id,
            {"model": model_id, **changed},
        )
    await db.commit()
    return _model_out({m.info.id: m for m in await _models(config)}[model_id])


@router.delete("/{provider_id}/models/{model_id:path}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_model(provider_id: str, model_id: str, ctx: Manager, db: DbSession) -> Response:
    """Remove a model added by hand. Sessions that use it keep its id."""
    await _load(db, provider_id)
    await hold_account(db, ctx)
    row = await db.get(ModelSetting, (provider_id, model_id), with_for_update=True)
    if row is None or not row.manual:
        raise _model_not_found()
    await db.delete(row)
    _model_audit(db, ctx, AuditAction.PROVIDER_MODEL_REMOVED, provider_id, {"model": model_id})
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.patch("/{provider_id}")
async def update_provider(
    provider_id: str, body: ProviderPatch, ctx: Manager, db: DbSession
) -> ProviderOut:
    await hold_account(db, ctx)
    row = (
        await db.execute(select(ProviderRow).where(ProviderRow.id == provider_id).with_for_update())
    ).scalar_one_or_none()
    if row is None:
        raise _unknown()
    fields = body.model_fields_set
    changed: list[str] = []
    details: dict[str, object] = {}

    new_settings: dict[str, Any] | None = None
    if "settings" in fields and body.settings is not None:
        try:
            new_settings = provider_settings.validate_settings(row.kind, body.settings)
        except ValueError as exc:
            raise api_error(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid_settings", str(exc)
            ) from None
    new_key: str | None = None
    if "api_key" in fields and body.api_key:
        try:
            new_key = provider_settings.validate_credentials(row.kind, body.api_key)
        except provider_settings.InvalidCredentials as exc:
            raise api_error(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid_provider_credentials", str(exc)
            ) from None

    if "enabled" in fields and body.enabled is not None and body.enabled != row.enabled:
        details["enabled"] = {"before": row.enabled, "after": body.enabled}
        row.enabled = body.enabled
        changed.append("enabled")
    if (
        "display_name" in fields
        and body.display_name is not None
        and body.display_name != row.display_name
    ):
        row.display_name = body.display_name
        changed.append("display_name")
    destination_moved = False
    if "base_url" in fields and body.base_url != row.base_url:
        spec = registry.kind_spec(row.kind)
        if body.base_url and not (spec and spec.allows_custom_base_url):
            raise api_error(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "base_url_not_allowed",
                "This provider does not accept a custom base URL",
            )
        await _require_destination_right(db, ctx, row.id, "address")
        details["base_url"] = {
            "before": _url_for_audit(row.base_url),
            "after": _url_for_audit(body.base_url),
        }
        row.base_url = body.base_url
        changed.append("base_url")
        if new_key is None and row.api_key_encrypted is not None:
            # A stored key must never follow a new destination: set it again.
            row.api_key_encrypted = None
            changed.append("api_key")
    if new_key is not None or ("api_key" in fields and row.api_key_encrypted is not None):
        # Other credentials make documents go out as another identity: for a provider
        # that collections or documents allow, that is the collection managers' call.
        await _require_destination_right(db, ctx, row.id, "credentials")
    if new_key is not None:
        row.api_key_encrypted = encrypt_api_key(row.id, new_key)
        if "api_key" not in changed:
            changed.append("api_key")
    elif "api_key" in fields and row.api_key_encrypted is not None:
        row.api_key_encrypted = None
        if "api_key" not in changed:
            changed.append("api_key")
    if new_settings is not None and new_settings != row.settings:
        old_settings = dict(row.settings or {})
        moved = provider_settings.destination_changes(old_settings, new_settings)
        if moved:
            destination_moved = True
            # Project and location decide where documents are sent, like the base URL.
            await _require_destination_right(db, ctx, row.id, "project or location")
        if old_settings.get("use_adc") != new_settings.get("use_adc"):
            await _require_destination_right(db, ctx, row.id, "credentials")
        for key in ("project", "location", "use_adc"):
            if old_settings.get(key) != new_settings.get(key):
                details[key] = {"before": old_settings.get(key), "after": new_settings.get(key)}
        details["settings_keys"] = sorted(
            k
            for k in set(old_settings) | set(new_settings)
            if old_settings.get(k) != new_settings.get(k)
        )
        row.settings = new_settings
        changed.append("settings")
    destination_moved = destination_moved or "base_url" in changed
    _apply_locality(ctx, row, body, fields, destination_moved, changed, details)

    if changed:
        row.updated_by = ctx.user.id
        audit.record(
            db,
            ctx.user,
            AuditAction.PROVIDER_UPDATED,
            AuditTarget.PROVIDER,
            row.id,
            {"changed": changed, **details},
            at=ctx.now,
        )
    await db.commit()
    await db.refresh(row)
    await registry.invalidate(provider_id)
    bus.send("provider", p=provider_id)
    if changed:
        # What was recorded described the old configuration: check the new one now.
        await _check_and_record(db, resolve(row), actor_id=ctx.user.id)
        await db.refresh(row)
    return _out(resolve(row), manager=True)


CODE_LOCALITY_NOT_LOCAL = "locality_not_local"


def _apply_locality(
    ctx: AuthContext,
    row: ProviderRow,
    body: ProviderPatch,
    fields: set[str],
    destination_moved: bool,
    changed: list[str],
    details: dict[str, object],
) -> None:
    """Locality, decided on the destination as it stands after this request.

    ``local`` needs a base URL whose host is local (``locality.host_is_local``), for
    everybody. Moving towards local lets more TLP levels out: it always needs
    ``collections.manage`` too. A new destination (base URL, project or location) that
    is not local resets the locality to ``external`` unless this request sets it; a
    ``trusted`` decision is never carried over to a new destination silently."""
    url_local = host_is_local(effective_base_url(row.id, row.base_url))
    explicit = body.locality if "locality" in fields else None
    if explicit == Locality.LOCAL.value and not url_local:
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            CODE_LOCALITY_NOT_LOCAL,
            "Only a provider whose base URL points at a local host can be local",
        )
    if explicit is not None:
        if explicit == row.locality:
            return
        if LOCALITY_ORDER.index(explicit) < LOCALITY_ORDER.index(row.locality) and not ctx.has(
            permissions.COLLECTIONS_MANAGE
        ):
            raise api_error(
                status.HTTP_403_FORBIDDEN,
                "permission_denied",
                "Moving a provider towards local needs the collections.manage permission",
            )
        details["locality"] = {"before": row.locality, "after": explicit}
        row.locality = explicit
        changed.append("locality")
    elif destination_moved and not url_local and row.locality != Locality.EXTERNAL.value:
        details["locality"] = {
            "before": row.locality,
            "after": Locality.EXTERNAL.value,
            "reset": "destination_changed",
        }
        row.locality = Locality.EXTERNAL.value
        changed.append("locality")


async def _require_destination_right(
    db: DbSession, ctx: AuthContext, provider_id: str, what: str
) -> None:
    """Moving where a provider sends documents is also a change to what the AT Field lets
    out, when a collection or document allows the provider: it needs the collection
    managers' permission."""
    if not ctx.has(permissions.COLLECTIONS_MANAGE) and await _named_in_allowed_lists(
        db, provider_id
    ):
        raise api_error(
            status.HTTP_403_FORBIDDEN,
            "permission_denied",
            f"Changing the {what} of a provider that collections or documents allow "
            "needs the collections.manage permission",
        )


@router.post("/{provider_id}/test")
async def test_provider(provider_id: str, ctx: Manager, db: DbSession) -> TestResultOut:
    """Check the provider now (a model-list call) and record the result."""
    config = await _load(db, provider_id)
    await db.commit()
    cooldown = SlidingWindow("provider_test", 1, timedelta(seconds=TEST_COOLDOWN_SECONDS))
    if await cooldown.take(db, provider_id, datetime.now(UTC)) is not None:
        previous = recorded_health(config)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={
                "code": "too_many_requests",
                "message": "This provider was tested a moment ago",
                "last": {
                    "status": previous.status,
                    "detail": previous.detail,
                    "checked_at": previous.checked_at.isoformat() if previous.checked_at else None,
                },
            },
            headers={"Retry-After": str(int(TEST_COOLDOWN_SECONDS))},
        )
    await _check_and_record(db, config, actor_id=ctx.user.id)
    await hold_account(db, ctx)
    stmt = (
        select(ProviderRow)
        .where(ProviderRow.id == provider_id)
        .execution_options(populate_existing=True)
    )
    checked = recorded_health(resolve((await db.execute(stmt)).scalar_one()))
    audit.record(
        db,
        ctx.user,
        AuditAction.PROVIDER_TESTED,
        AuditTarget.PROVIDER,
        provider_id,
        {"status": checked.status},
        at=ctx.now,
    )
    await db.commit()
    return TestResultOut(
        status=checked.status, detail=checked.detail, checked_at=checked.checked_at
    )
