"""Provider registry: builds adapters by ``kind``, caches them, rebuilds on change.

Adapters register a factory for their kind with ``registry.register_kind``. The
registry reads the ``providers`` row on every lookup and compares a fingerprint of
the resolved configuration, so a change made by any worker is picked up on the next
request. Adapters are leased: a replaced adapter is closed only once the last
stream using it has finished.
"""

import logging
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass

import anyio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar.models import ProviderRow
from magi.balthasar.provider_config import ResolvedProvider, resolve
from magi.balthasar.types import ModelInfo, Provider

log = logging.getLogger(__name__)

ProviderFactory = Callable[[ResolvedProvider], Provider]

MODELS_CACHE_SECONDS = 300.0
FAILED_LIST_CACHE_SECONDS = 10.0


@dataclass(frozen=True)
class KindSpec:
    factory: ProviderFactory | None
    requires_key: bool
    requires_base_url: bool
    # Whether an administrator may point this kind at another server. Cloud kinds keep
    # False so a stored key can never be sent to a host chosen through the API.
    allows_custom_base_url: bool = False
    # Needs a Google Cloud project and location (settings or environment).
    requires_project: bool = False
    # May authenticate with Application Default Credentials when the provider's
    # ``use_adc`` setting is on and no key is stored.
    allows_adc: bool = False


# Requirements of the built-in kinds. Adapters supply the factories.
DEFAULT_KINDS: dict[str, KindSpec] = {
    "claude": KindSpec(factory=None, requires_key=True, requires_base_url=False),
    "openai": KindSpec(factory=None, requires_key=True, requires_base_url=False),
    "gemini": KindSpec(
        factory=None,
        requires_key=True,
        requires_base_url=False,
        requires_project=True,
        allows_adc=True,
    ),
    "openai_compatible": KindSpec(
        factory=None, requires_key=False, requires_base_url=True, allows_custom_base_url=True
    ),
}


class ProviderUnavailable(Exception):
    """A provider cannot be used. ``code`` and ``message`` are safe to show."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ProviderStatus:
    """What may be shown about a provider: never the key or the base URL."""

    id: str
    kind: str
    display_name: str
    enabled: bool
    configured: bool
    key_source: str | None

    @property
    def usable(self) -> bool:
        return self.enabled and self.configured


class _Entry:
    def __init__(self, fingerprint: str, provider: Provider) -> None:
        self.fingerprint = fingerprint
        self.provider = provider
        self.leases = 0
        self.retired = False


class ProviderLease:
    """An adapter held for the duration of one use. Release exactly once."""

    def __init__(self, registry: "ProviderRegistry", entry: _Entry, config: ResolvedProvider):
        self._registry = registry
        self._entry = entry
        self._released = False
        self.config = config

    @property
    def provider(self) -> Provider:
        return self._entry.provider

    async def release(self) -> None:
        if self._released:
            return
        self._released = True
        await self._registry._release(self._entry)


class ProviderRegistry:
    def __init__(self) -> None:
        self._kinds: dict[str, KindSpec] = dict(DEFAULT_KINDS)
        self._entries: dict[str, _Entry] = {}
        self._models: dict[tuple[str, str], tuple[float, list[ModelInfo]]] = {}
        # Serializes rebuilds so concurrent requests after a change build one adapter.
        self._failures: dict[tuple[str, str], tuple[float, Exception]] = {}
        self._locks: dict[str, anyio.Lock] = {}
        self._build_lock = anyio.Lock()

    # --- kinds -----------------------------------------------------------------------

    def register_kind(
        self,
        kind: str,
        factory: ProviderFactory,
        *,
        requires_key: bool,
        requires_base_url: bool,
        allows_custom_base_url: bool = False,
        requires_project: bool = False,
        allows_adc: bool = False,
    ) -> None:
        """Register (or replace) the adapter factory for ``kind``."""
        self._kinds[kind] = KindSpec(
            factory,
            requires_key,
            requires_base_url,
            allows_custom_base_url,
            requires_project,
            allows_adc,
        )

    def kind_spec(self, kind: str) -> KindSpec | None:
        return self._kinds.get(kind)

    @asynccontextmanager
    async def override_kind(
        self,
        kind: str,
        factory: ProviderFactory,
        *,
        requires_key: bool = False,
        requires_base_url: bool = False,
        allows_custom_base_url: bool | None = None,
    ) -> AsyncIterator[None]:
        """Temporarily replace a kind's factory (tests). Cached adapters are dropped.

        ``allows_custom_base_url`` defaults to the replaced kind's value.
        """
        previous = self._kinds.get(kind)
        if allows_custom_base_url is None:
            allows_custom_base_url = previous.allows_custom_base_url if previous else False
        self._kinds[kind] = KindSpec(
            factory,
            requires_key,
            requires_base_url,
            allows_custom_base_url,
            previous.requires_project if previous else False,
            previous.allows_adc if previous else False,
        )
        await self.invalidate()
        try:
            yield
        finally:
            if previous is None:
                self._kinds.pop(kind, None)
            else:
                self._kinds[kind] = previous
            await self.invalidate()

    # --- configuration ---------------------------------------------------------------

    def is_configured(self, config: ResolvedProvider) -> bool:
        spec = self._kinds.get(config.kind)
        if spec is None or config.key_unreadable:
            return False
        if spec.requires_key and not config.has_key and not (spec.allows_adc and config.use_adc):
            return False
        if spec.requires_project and not (config.project and config.location):
            return False
        return not (spec.requires_base_url and not config.has_base_url)

    def status(self, config: ResolvedProvider) -> ProviderStatus:
        return ProviderStatus(
            id=config.id,
            kind=config.kind,
            display_name=config.display_name,
            enabled=config.enabled,
            configured=self.is_configured(config),
            key_source=config.key_source,
        )

    async def load(self, db: AsyncSession, provider_id: str) -> ResolvedProvider:
        row = (
            await db.execute(select(ProviderRow).where(ProviderRow.id == provider_id))
        ).scalar_one_or_none()
        if row is None:
            raise ProviderUnavailable("unknown_provider", "Unknown provider")
        return resolve(row)

    async def load_all(self, db: AsyncSession) -> list[ResolvedProvider]:
        rows = (await db.execute(select(ProviderRow).order_by(ProviderRow.id))).scalars()
        return [resolve(r) for r in rows]

    def check_usable(self, config: ResolvedProvider) -> None:
        if not config.enabled:
            raise ProviderUnavailable("provider_unavailable", "The provider is disabled")
        if not self.is_configured(config):
            raise ProviderUnavailable("provider_unavailable", "The provider is not configured")

    # --- adapters --------------------------------------------------------------------

    async def acquire(self, config: ResolvedProvider) -> ProviderLease:
        """Lease the adapter for ``config``; build or rebuild it as needed."""
        self.check_usable(config)
        spec = self._kinds.get(config.kind)
        if spec is None or spec.factory is None:
            raise ProviderUnavailable("provider_unavailable", "No adapter for this provider kind")
        fingerprint = config.fingerprint()
        async with self._build_lock:
            entry = self._entries.get(config.id)
            if entry is None or entry.fingerprint != fingerprint:
                if entry is not None:
                    del self._entries[config.id]
                    await self._retire(entry)
                entry = _Entry(fingerprint, spec.factory(config))
                self._entries[config.id] = entry
            entry.leases += 1
        return ProviderLease(self, entry, config)

    @asynccontextmanager
    async def lease(self, config: ResolvedProvider) -> AsyncIterator[Provider]:
        held = await self.acquire(config)
        try:
            yield held.provider
        finally:
            await held.release()

    async def list_models(
        self, config: ResolvedProvider, *, ttl: float = MODELS_CACHE_SECONDS
    ) -> list[ModelInfo]:
        """The provider's models, cached for ``ttl`` seconds per configuration."""
        key = (config.id, config.fingerprint())
        cached = self._models.get(key)
        now = time.monotonic()
        if cached is not None and cached[0] > now:
            return list(cached[1])
        failed = self._failures.get(key)
        if failed is not None and failed[0] > now:
            raise failed[1]
        async with self.outbound_lock(config.id):
            # Another caller may have fetched while this one waited for the lock.
            cached = self._models.get(key)
            if cached is not None and cached[0] > time.monotonic():
                return list(cached[1])
            failed = self._failures.get(key)
            if failed is not None and failed[0] > time.monotonic():
                raise failed[1]
            try:
                async with self.lease(config) as provider:
                    models = await provider.list_models()
            except Exception as exc:
                # A failing list is remembered briefly: callers must not hammer a
                # provider that is down (or that is rejecting the credentials).
                self._failures = {k: v for k, v in self._failures.items() if k[0] != config.id}
                self._failures[key] = (time.monotonic() + FAILED_LIST_CACHE_SECONDS, exc)
                raise
        self._failures = {k: v for k, v in self._failures.items() if k[0] != config.id}
        self._models = {k: v for k, v in self._models.items() if k[0] != config.id}
        self._models[key] = (now + ttl, list(models))
        return list(models)

    def outbound_lock(self, provider_id: str) -> anyio.Lock:
        """The lock that serializes health checks and model listings of one provider."""
        lock = self._locks.get(provider_id)
        if lock is None:
            lock = self._locks[provider_id] = anyio.Lock()
        return lock

    async def invalidate(self, provider_id: str | None = None) -> None:
        """Drop cached adapters and model lists (all, or one provider's)."""
        ids = list(self._entries) if provider_id is None else [provider_id]
        for pid in ids:
            entry = self._entries.pop(pid, None)
            if entry is not None:
                await self._retire(entry)
        if provider_id is None:
            self._models = {}
            self._failures = {}
        else:
            self._models = {k: v for k, v in self._models.items() if k[0] != provider_id}
            self._failures = {k: v for k, v in self._failures.items() if k[0] != provider_id}

    async def aclose(self) -> None:
        await self.invalidate()

    async def _retire(self, entry: _Entry) -> None:
        entry.retired = True
        if entry.leases == 0:
            await self._close(entry)

    async def _release(self, entry: _Entry) -> None:
        entry.leases -= 1
        if entry.retired and entry.leases == 0:
            await self._close(entry)

    @staticmethod
    async def _close(entry: _Entry) -> None:
        try:
            await entry.provider.aclose()
        except Exception as exc:  # an adapter failing to close must not break a request
            log.warning("Provider adapter failed to close: %s", type(exc).__name__)


registry = ProviderRegistry()
