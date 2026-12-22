"""Provider health: one check, recorded on the provider row, refreshed in the background.

Nothing that serves a request calls a provider to learn its health: the API and the
status endpoint read the recorded result. A check is run by the test endpoint, after a
provider is reconfigured, and by ``HealthMonitor`` at a fixed interval for every
provider that is enabled and configured. The recorded detail is one of the fixed safe
messages of the adapters, never a payload.
"""

import asyncio
import contextlib
import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol

import anyio
from sqlalchemy import ColumnElement, and_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from magi.balthasar.models import ProviderRow
from magi.balthasar.provider_config import ResolvedProvider
from magi.balthasar.registry import ProviderUnavailable, registry
from magi.balthasar.types import ProviderError, ProviderHealth
from magi.db import get_sessionmaker

log = logging.getLogger(__name__)

HEALTH_TIMEOUT_SECONDS = 4.0
MAX_DETAIL = 200
DOWN = "down"


async def run_check(config: ResolvedProvider) -> ProviderHealth:
    """Ask the provider. Never raises; every failure is a ``down`` result.

    One check at a time per provider: concurrent callers queue behind the running one.
    """
    try:
        async with registry.outbound_lock(config.id):
            with anyio.fail_after(HEALTH_TIMEOUT_SECONDS):
                async with registry.lease(config) as provider:
                    return await provider.health()
    except TimeoutError:
        return ProviderHealth("down", "The provider did not answer in time")
    except (ProviderUnavailable, ProviderError) as exc:
        return ProviderHealth("down", exc.message)
    except Exception:
        return ProviderHealth("down", "The health check failed")


def _unchanged(provider_id: str, loaded_updated_at: datetime | None) -> ColumnElement[bool]:
    """The row is still the configuration the check was run against."""
    if loaded_updated_at is None:
        return and_(ProviderRow.id == provider_id, ProviderRow.updated_at.is_(None))
    return and_(ProviderRow.id == provider_id, ProviderRow.updated_at == loaded_updated_at)


async def record(
    db: AsyncSession,
    config: ResolvedProvider,
    health: ProviderHealth,
    at: datetime | None = None,
    *,
    actor_id: uuid.UUID | None = None,
) -> None:
    """Store a result on the row without touching ``updated_at`` (not a configuration
    change). Written only if the row still has the ``updated_at`` that ``config`` was
    loaded with: a result about an old configuration is dropped. Does not commit.

    A provider seen ``down`` after being anything else starts an outage: the holders of
    ``providers.manage`` are notified (not ``actor_id``, who ran the check)."""
    from magi.casper import notify

    before = select(ProviderRow.health_status).where(ProviderRow.id == config.id).scalar_subquery()
    previous = (
        await db.execute(
            update(ProviderRow)
            .where(_unchanged(config.id, config.updated_at))
            .values(
                health_status=health.status,
                health_detail=health.detail[:MAX_DETAIL],
                health_checked_at=at or datetime.now(UTC),
                updated_at=ProviderRow.updated_at,
            )
            .returning(before)
        )
    ).one_or_none()
    if previous is not None and health.status == DOWN and previous[0] != DOWN:
        await notify.guarded(
            db,
            "provider.down",
            lambda: notify.provider_down(db, provider_id=config.id, actor_id=actor_id),
        )


async def clear(db: AsyncSession, config: ResolvedProvider) -> None:
    """Forget the recorded result (the configuration it described has changed)."""
    await db.execute(
        update(ProviderRow)
        .where(_unchanged(config.id, config.updated_at))
        .values(
            health_status=None,
            health_detail=None,
            health_checked_at=None,
            updated_at=ProviderRow.updated_at,
        )
    )


async def refresh_all(maker: async_sessionmaker[AsyncSession] | None = None) -> int:
    """Check every enabled, configured provider and record the results."""
    maker = maker or get_sessionmaker()
    async with maker() as db:
        configs = await registry.load_all(db)
        await db.commit()
    targets = [c for c in configs if registry.status(c).usable]
    results = await asyncio.gather(*(run_check(c) for c in targets))
    async with maker() as db:
        for config, result in zip(targets, results, strict=True):
            await record(db, config, result)
        await db.commit()
    return len(targets)


class StatusRecorder(Protocol):
    """Keeps the status history (``magi.status_history.Recorder``)."""

    async def observe(self) -> None: ...

    async def suspend(self, detail: str) -> None: ...


class HealthMonitor:
    """Background task: ``refresh_all`` every ``interval`` seconds (first run at start),
    then ``recorder`` notes what changed in the system status."""

    def __init__(
        self, interval: float | Callable[[], float], recorder: StatusRecorder | None = None
    ) -> None:
        self._recorder = recorder
        # A callable is read before every wait, so a changed setting applies at once
        # (starting the loop, however, needs a non-zero interval at start-up).
        self._interval = interval
        self._task: asyncio.Task[None] | None = None

    async def _loop(self) -> None:
        while True:
            if self.interval > 0:  # a setting changed to 0 pauses the checks
                try:
                    await refresh_all()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # database down, ...
                    log.warning("Provider health refresh failed: %s", type(exc).__name__)
                await self._record(None)
            else:
                await self._record("The checks are switched off")
            await asyncio.sleep(self.interval if self.interval > 0 else 1.0)

    async def _record(self, suspended: str | None) -> None:
        if self._recorder is None:
            return
        try:
            if suspended is None:
                await self._recorder.observe()
            else:
                await self._recorder.suspend(suspended)
        except Exception as exc:
            log.warning("Status history not updated: %s", type(exc).__name__)

    @property
    def interval(self) -> float:
        return float(self._interval() if callable(self._interval) else self._interval)

    def start(self) -> None:
        if self._task is None and self.interval > 0:
            self._task = asyncio.create_task(self._loop(), name="magi-provider-health")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
            await self._record("MAGI was stopped")
