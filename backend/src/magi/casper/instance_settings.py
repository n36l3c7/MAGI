"""Instance settings editable in the web app, stored in ``instance_settings``.

The registry below lists the editable keys. Their type and bounds are read from the
fields of ``magi.config.Settings`` (never copied), so a value is validated exactly like
its environment variable. Everything else in ``Settings`` is read-only: the API says
only whether it is set, never its value.

``effective()`` is the accessor consumers use: the environment settings with the
database overrides applied. It is synchronous and reads a process-wide cache of the
overrides. The cache is loaded at start-up, reloaded at once after a change made here or,
told by ``magi.casper.bus``, by another process, and renewed by ``InstanceSettingsMiddleware``
when it is older than ``CACHE_SECONDS`` (should a message be lost). ``get_settings()``
remains the environment-only view used by everything that is not editable.
"""

import time
from dataclasses import dataclass
from typing import Annotated, Any, Literal, get_args, get_origin

from annotated_types import Ge, Gt, Le, Lt
from pydantic import TypeAdapter, ValidationError
from pydantic.fields import FieldInfo
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.types import ASGIApp, Receive, Scope, Send

from magi.casper.bus import bus
from magi.casper.models import InstanceSetting
from magi.config import OCR_MEMORY_MIN_MB, Settings, get_settings
from magi.db import get_sessionmaker

CACHE_SECONDS = 5.0

SettingType = Literal["int", "float", "bool", "string"]


@dataclass(frozen=True, slots=True)
class Spec:
    key: str
    group: str
    type: SettingType
    min: float | None
    max: float | None
    choices: tuple[str, ...] | None
    adapter: "TypeAdapter[Any]"
    # A value allowed below ``min``: it switches the setting's feature or limit off.
    off_value: int | None = None

    def validate(self, value: Any) -> Any:
        """The value in its stored form; raises ``pydantic.ValidationError``."""
        checked = self.adapter.validate_python(value, strict=True)
        return float(checked) if self.type == "float" else checked


# Editable key -> group. The order is the order of the API list.
_GROUPS: dict[str, str] = {
    "context_token_budget": "context",
    "context_safety_margin": "context",
    "context_retrieved_limit": "context",
    "context_pinned_chunks": "context",
    "context_followup_words": "context",
    "session_max_pinned": "context",
    "chat_history_token_budget": "context",
    "search_rrf_k": "search",
    "search_weight_exact": "search",
    "search_weight_semantic": "search",
    "search_weight_entity": "search",
    "search_branch_limit": "search",
    "search_semantic_min_similarity": "search",
    "rerank_enabled": "search",
    "rerank_model": "search",
    "rerank_top_n": "search",
    "max_upload_mb": "uploads",
    "max_attachment_mb": "uploads",
    "max_unsent_attachment_gb": "uploads",
    "ocr_enabled": "uploads",
    "ocr_max_pages": "uploads",
    "ocr_timeout_seconds": "uploads",
    "ocr_memory_mb": "uploads",
    "floor_idle_seconds": "live",
    "draft_min_interval_ms": "live",
    "draft_max_chars": "live",
    "provider_health_interval_seconds": "system",
    "status_cache_seconds": "system",
    "status_history_days": "system",
    "mail_max_per_hour": "system",
    "model_knowledge_default": "chat",
    "chat_max_tokens": "chat",
    "suggestions_enabled": "chat",
    "answer_language": "chat",
    "history_summary_enabled": "chat",
    "tool_steps_manual": "chat",
    "tool_steps_default": "chat",
    "tool_steps_investigation": "chat",
    "verdict_confidence_floor": "chat",
    "run_max_minutes": "chat",
    "run_context_token_budget": "chat",
    "run_token_budget": "chat",
    "tool_calls_per_step": "chat",
    "tool_result_max_chars": "chat",
    "tool_timeout_seconds": "chat",
    "tool_confirmation_hours": "chat",
    "run_max_wait_hours": "chat",
    "run_auto_resume_max": "chat",
    "run_parked_days": "chat",
    "eval_judge_provider": "evaluation",
    "eval_judge_model": "evaluation",
    "currency": "governance",
    "api_key_max_days": "governance",
    "sharing_review_required": "governance",
    "user_restore_second_approver": "governance",
}

# Tighter lower bounds for a value set in the web app than for the environment: the
# environment may switch the draft rate limit off (tests do), the web app may not.
EDITABLE_MIN: dict[str, int] = {"draft_min_interval_ms": 50}

# Whoever switches these off can do alone what takes two people. Any change needs every
# permission and a fresh proof of identity (``magi.casper.routes.settings``).
RESTORE_APPROVAL = "user_restore_second_approver"
GUARDED: frozenset[str] = frozenset({RESTORE_APPROVAL})

# Keys whose own validator allows "off", or else at least a minimum: (off, minimum), as
# the metadata states them.
_OFF_OR_AT_LEAST: dict[str, tuple[int, int]] = {
    "ocr_memory_mb": (0, OCR_MEMORY_MIN_MB),
    "max_unsent_attachment_gb": (0, 1),
}

# Groups of the read-only settings, by name or prefix.
_READONLY_GROUPS: tuple[tuple[str, str], ...] = (
    ("database_url", "database"),
    ("secret_key", "security"),
    ("environment", "security"),
    ("argon2_", "security"),
    ("trusted_proxies", "security"),
    ("public_url", "security"),
    ("deleted_user_days", "security"),
    ("anthropic_", "providers"),
    ("openai_", "providers"),
    ("ollama_", "providers"),
    ("google_", "providers"),
    ("chat_", "chat"),
    ("unsent_attachment_hours", "uploads"),
    ("attachment_", "uploads"),
    ("live_", "live"),
    ("embed", "embeddings"),
    ("model_cache_dir", "embeddings"),
    ("indexer_", "indexer"),
)
_DEFAULT_READONLY_GROUP = "knowledge"


def _bounds(field: FieldInfo) -> tuple[float | None, float | None]:
    low: float | None = None
    high: float | None = None
    for item in field.metadata:
        if isinstance(item, Ge | Gt):
            low = float(item.ge if isinstance(item, Ge) else item.gt)  # type: ignore[arg-type]
        elif isinstance(item, Le | Lt):
            high = float(item.le if isinstance(item, Le) else item.lt)  # type: ignore[arg-type]
    return low, high


def _kind(field: FieldInfo) -> SettingType:
    annotation = field.annotation
    if get_origin(annotation) is Annotated:  # pragma: no cover - not used by Settings
        annotation = get_args(annotation)[0]
    if annotation is bool:
        return "bool"
    if annotation is int:
        return "int"
    if annotation is float:
        return "float"
    if annotation is str or get_origin(annotation) is Literal:
        return "string"
    raise TypeError(f"Setting {field} has no editable type")  # pragma: no cover


def _build() -> dict[str, Spec]:
    specs: dict[str, Spec] = {}
    for key, group in _GROUPS.items():
        field = Settings.model_fields[key]
        low, high = _bounds(field)
        kind = _kind(field)
        metadata = list(field.metadata)
        if key in EDITABLE_MIN:
            metadata.append(Ge(EDITABLE_MIN[key]))
            low = max(low or 0.0, float(EDITABLE_MIN[key]))
        adapter: TypeAdapter[Any] = TypeAdapter(
            Annotated[field.annotation, *metadata]  # type: ignore[arg-type]
            if metadata
            else field.annotation
        )
        off = None
        if key in _OFF_OR_AT_LEAST:
            off, low = _OFF_OR_AT_LEAST[key]
        choices = None
        if get_origin(field.annotation) is Literal:
            choices = get_args(field.annotation)
        specs[key] = Spec(key, group, kind, low, high, choices, adapter, off)
    return specs


EDITABLE: dict[str, Spec] = _build()


def readonly_keys() -> list[tuple[str, str]]:
    """(key, group) of every setting that cannot be edited here."""
    found: list[tuple[str, str]] = []
    for key in Settings.model_fields:
        if key in EDITABLE:
            continue
        group = next(
            (g for prefix, g in _READONLY_GROUPS if key.startswith(prefix)),
            _DEFAULT_READONLY_GROUP,
        )
        found.append((key, group))
    return found


def is_set(key: str) -> bool:
    """Whether the environment provides a value (never the value)."""
    settings = get_settings()
    if key not in settings.model_fields_set:
        return False
    value = getattr(settings, key)
    return value is not None and value != ""


# --- the cache -------------------------------------------------------------------------

_overrides: dict[str, Any] = {}
_loaded_at: float | None = None
_effective: tuple[Settings, frozenset[tuple[str, Any]], Settings] | None = None


def overrides() -> dict[str, Any]:
    return dict(_overrides)


def effective() -> Settings:
    """The settings in force: environment, then database overrides."""
    global _effective
    base = get_settings()
    frozen = frozenset(_overrides.items())
    if _effective is not None and _effective[0] is base and _effective[1] == frozen:
        return _effective[2]
    merged = base.model_copy(update=dict(_overrides)) if _overrides else base
    _effective = (base, frozen, merged)
    return merged


def base_value(key: str) -> Any:
    """The value without any override: the environment, else the default."""
    return getattr(get_settings(), key)


def reset() -> None:
    """Forget the cached overrides (the next request reloads them)."""
    global _overrides, _loaded_at, _effective
    _overrides = {}
    _loaded_at = None
    _effective = None


async def load(db: AsyncSession) -> dict[str, Any]:
    """Read the overrides from the database into the cache. A stored value that no
    longer validates (bounds changed in code) is ignored."""
    global _overrides, _loaded_at
    rows = (
        await db.execute(
            select(InstanceSetting.key, InstanceSetting.value).where(
                InstanceSetting.key.in_(EDITABLE)
            )
        )
    ).all()
    found: dict[str, Any] = {}
    for key, value in rows:
        try:
            found[key] = EDITABLE[key].validate(value)
        except ValidationError:
            continue
    _overrides = found
    _loaded_at = time.monotonic()
    return dict(found)


async def refresh_if_stale() -> None:
    """Reload the overrides when the cache is older than ``CACHE_SECONDS``, by one
    request at a time (it claims the period first). A database failure keeps what is
    cached (and is not retried before the next period)."""
    global _loaded_at
    now = time.monotonic()
    if _loaded_at is not None and now - _loaded_at < CACHE_SECONDS:
        return
    # Claim the period before awaiting: concurrent requests keep the cached overrides
    # instead of all querying at once (no stampede).
    _loaded_at = now
    try:
        async with get_sessionmaker()() as db:
            await load(db)
    except Exception:
        _loaded_at = time.monotonic()


async def reload_now() -> None:
    """Another process changed a setting. If it cannot be read now, the next request does."""
    global _loaded_at
    _loaded_at = None
    await refresh_if_stale()


async def _changed_there(_: str, __: dict[str, Any]) -> None:
    await reload_now()


bus.handlers["settings"] = _changed_there
bus.resync_hooks.append(reload_now)


class InstanceSettingsMiddleware:
    """Keeps the overrides cache fresh: one cheap query per ``CACHE_SECONDS``."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            await refresh_if_stale()
        await self.app(scope, receive, send)


def current_value(key: str) -> Any:
    return getattr(effective(), key)


def source_of(key: str) -> Literal["database", "environment"]:
    return "database" if key in _overrides else "environment"
