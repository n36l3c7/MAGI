"""Model providers: listing and models for any session user, configuration for admins."""

import asyncio
import ipaddress
import time
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit, urlunsplit

import anyio
from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, StringConstraints, field_validator, model_validator
from sqlalchemy import any_, exists, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar.models import ProviderRow
from magi.balthasar.provider_config import ResolvedProvider, encrypt_api_key, resolve
from magi.balthasar.registry import ProviderUnavailable, registry
from magi.balthasar.types import ModelInfo, ProviderError, ProviderHealth
from magi.casper import audit, permissions
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.deps import AuthContext, DbSession, api_error, require
from magi.casper.schemas import StrictModel
from magi.melchior.models import Collection, Document

router = APIRouter(prefix="/providers", tags=["providers"])

Member = Annotated[AuthContext, Depends(require(permissions.SESSIONS_USE))]
Manager = Annotated[AuthContext, Depends(require(permissions.PROVIDERS_MANAGE))]

HEALTH_CACHE_SECONDS = 30.0
HEALTH_TIMEOUT_SECONDS = 4.0

HealthLabel = Literal["ok", "degraded", "down", "unknown"]

DisplayName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
ApiKey = Annotated[str, StringConstraints(max_length=2000)]
BaseUrl = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]


class HealthOut(BaseModel):
    status: HealthLabel
    detail: str = ""


class ProviderOut(BaseModel):
    id: str
    display_name: str
    kind: str
    enabled: bool
    configured: bool
    key_source: Literal["database", "environment"] | None
    health: HealthOut
    # Present only for holders of ``providers.manage``.
    base_url: str | None = None
    settings: dict[str, Any] | None = None
    # A stored key exists but cannot be decrypted with the current secret key.
    key_unreadable: bool | None = None


class ModelOut(BaseModel):
    id: str
    display_name: str
    context_window: int | None


# Cloud metadata endpoints. Loopback and private ranges stay allowed: a local model
# server is the intended use of a custom base URL.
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
    """Whether any collection or document lists the provider as allowed (AT Field)."""
    named = literal(provider_id)
    # access: internal — a yes/no over every allowed list; no document leaves this function
    stmt = select(
        or_(
            exists().where(named == any_(Collection.allowed_providers)),
            exists().where(named == any_(Document.allowed_providers)),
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
        for name in ("enabled", "display_name", "settings"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} cannot be null")
        return self


class TestResultOut(BaseModel):
    __test__ = False  # not a pytest class

    status: HealthLabel
    detail: str


# --- health cache --------------------------------------------------------------------

_health_cache: dict[str, tuple[float, str, ProviderHealth]] = {}


def clear_health_cache(provider_id: str | None = None) -> None:
    if provider_id is None:
        _health_cache.clear()
    else:
        _health_cache.pop(provider_id, None)


async def _run_health(config: ResolvedProvider) -> ProviderHealth:
    try:
        with anyio.fail_after(HEALTH_TIMEOUT_SECONDS):
            async with registry.lease(config) as provider:
                return await provider.health()
    except TimeoutError:
        return ProviderHealth("down", "The provider did not answer in time")
    except ProviderUnavailable as exc:
        return ProviderHealth("down", exc.message)
    except ProviderError as exc:
        return ProviderHealth("down", exc.message)
    except Exception:
        return ProviderHealth("down", "The health check failed")


async def _health(config: ResolvedProvider, *, fresh: bool = False) -> HealthOut:
    status_ = registry.status(config)
    if not status_.enabled:
        return HealthOut(status="unknown", detail="Disabled")
    if not status_.configured:
        return HealthOut(status="unknown", detail="Not configured")
    fingerprint = config.fingerprint()
    now = time.monotonic()
    cached = _health_cache.get(config.id)
    if not fresh and cached is not None and cached[0] > now and cached[1] == fingerprint:
        result = cached[2]
    else:
        result = await _run_health(config)
        _health_cache[config.id] = (now + HEALTH_CACHE_SECONDS, fingerprint, result)
    return HealthOut(status=result.status, detail=result.detail)


def _out(config: ResolvedProvider, health: HealthOut, *, manager: bool) -> ProviderOut:
    status_ = registry.status(config)
    out = ProviderOut(
        id=config.id,
        display_name=config.display_name,
        kind=config.kind,
        enabled=config.enabled,
        configured=status_.configured,
        key_source=config.key_source,
        health=health,
    )
    if manager:
        out.base_url = (
            strip_userinfo(config.base_url.get_secret_value()) if config.base_url else None
        )
        out.settings = dict(config.settings)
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
async def list_providers(ctx: Member, db: DbSession) -> list[ProviderOut]:
    configs = await registry.load_all(db)
    await db.commit()  # no transaction is held while providers are contacted
    healths = await asyncio.gather(*(_health(c) for c in configs))
    manager = ctx.has(permissions.PROVIDERS_MANAGE)
    return [_out(c, h, manager=manager) for c, h in zip(configs, healths, strict=True)]


@router.get("/{provider_id}/models")
async def list_provider_models(provider_id: str, _: Member, db: DbSession) -> list[ModelOut]:
    config = await _load(db, provider_id)
    await db.commit()
    try:
        registry.check_usable(config)
    except ProviderUnavailable as exc:
        raise api_error(status.HTTP_409_CONFLICT, exc.code, exc.message) from None
    models: list[ModelInfo]
    try:
        with anyio.fail_after(HEALTH_TIMEOUT_SECONDS * 2):
            models = await registry.list_models(config)
    except (ProviderError, TimeoutError) as exc:
        message = exc.message if isinstance(exc, ProviderError) else "The provider did not answer"
        raise api_error(status.HTTP_502_BAD_GATEWAY, "provider_unavailable", message) from None
    except Exception:
        raise api_error(
            status.HTTP_502_BAD_GATEWAY, "provider_unavailable", "The provider request failed"
        ) from None
    return [
        ModelOut(id=m.id, display_name=m.display_name, context_window=m.context_window)
        for m in models
    ]


@router.patch("/{provider_id}")
async def update_provider(
    provider_id: str, body: ProviderPatch, ctx: Manager, db: DbSession
) -> ProviderOut:
    row = (
        await db.execute(select(ProviderRow).where(ProviderRow.id == provider_id).with_for_update())
    ).scalar_one_or_none()
    if row is None:
        raise _unknown()
    fields = body.model_fields_set
    changed: list[str] = []
    details: dict[str, object] = {}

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
    new_key = body.api_key if "api_key" in fields and body.api_key else None
    if "base_url" in fields and body.base_url != row.base_url:
        spec = registry.kind_spec(row.kind)
        if body.base_url and not (spec and spec.allows_custom_base_url):
            raise api_error(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "base_url_not_allowed",
                "This provider does not accept a custom base URL",
            )
        # Changing where a provider sends the documents it may read is also a change to
        # what the AT Field lets out: it needs the collection managers' permission.
        if not ctx.has(permissions.COLLECTIONS_MANAGE) and await _named_in_allowed_lists(
            db, row.id
        ):
            raise api_error(
                status.HTTP_403_FORBIDDEN,
                "permission_denied",
                "Changing the address of a provider that collections or documents allow "
                "needs the collections.manage permission",
            )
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
    if new_key is not None:
        row.api_key_encrypted = encrypt_api_key(row.id, new_key)
        if "api_key" not in changed:
            changed.append("api_key")
    elif "api_key" in fields and row.api_key_encrypted is not None:
        row.api_key_encrypted = None
        if "api_key" not in changed:
            changed.append("api_key")
    if "settings" in fields and body.settings is not None and body.settings != row.settings:
        old_settings = dict(row.settings or {})
        details["settings_keys"] = sorted(
            k
            for k in set(old_settings) | set(body.settings)
            if old_settings.get(k) != body.settings.get(k)
        )
        row.settings = body.settings
        changed.append("settings")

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
    config = resolve(row)
    await registry.invalidate(provider_id)
    clear_health_cache(provider_id)
    return _out(config, await _health(config), manager=True)


@router.post("/{provider_id}/test")
async def test_provider(provider_id: str, ctx: Manager, db: DbSession) -> TestResultOut:
    config = await _load(db, provider_id)
    await db.commit()
    health = await _health(config, fresh=True)
    audit.record(
        db,
        ctx.user,
        AuditAction.PROVIDER_TESTED,
        AuditTarget.PROVIDER,
        provider_id,
        {"status": health.status},
        at=ctx.now,
    )
    await db.commit()
    return TestResultOut(status=health.status, detail=health.detail)
