"""Tells the owner of an API key, once, that it expires within a week."""

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update

from magi.casper import notify
from magi.casper.models import ApiKey, User
from magi.db import get_sessionmaker

log = logging.getLogger(__name__)

NOTICE = timedelta(days=7)
SWEEP_INTERVAL_SECONDS = 3600.0


async def notify_expiring(now: datetime | None = None) -> int:
    """Notify the owners of the keys that expire within ``NOTICE``. Returns how many keys
    were handled. A key is claimed in the transaction that notifies, so several processes
    never tell the owner twice and a failure is retried at the next sweep."""
    now = now or datetime.now(UTC)
    due = (
        ApiKey.expiry_notified_at.is_(None),
        ApiKey.revoked_at.is_(None),
        ApiKey.expires_at > now,
        ApiKey.expires_at <= now + NOTICE,
    )
    async with get_sessionmaker()() as db:
        found = (
            await db.execute(
                select(ApiKey.id, ApiKey.user_id)
                .join(User, User.id == ApiKey.user_id)
                .where(*due, User.is_active.is_(True))
            )
        ).all()
    handled = 0
    for key_id, user_id in found:
        try:
            async with get_sessionmaker()() as db:
                claimed = await db.execute(
                    update(ApiKey)
                    .where(ApiKey.id == key_id, *due)
                    .values(expiry_notified_at=now)
                    .returning(ApiKey.id)
                )
                if claimed.first() is None:
                    continue
                await notify.api_key_expiring(db, key_id=key_id, user_id=user_id)
                await db.commit()
                handled += 1
        except Exception as exc:
            log.warning("API key expiry notice failed: %s", type(exc).__name__)
    return handled


class ExpirySweep:
    """Background task: a job every ``interval`` seconds, an hour unless said otherwise (first
    run at start), ``notify_expiring`` unless another one is given."""

    def __init__(
        self,
        job: Callable[[], Awaitable[int]] | None = None,
        interval: float = SWEEP_INTERVAL_SECONDS,
    ) -> None:
        self._job = job
        self._interval = interval
        self._task: asyncio.Task[None] | None = None

    async def _loop(self) -> None:
        while True:
            try:
                await (self._job or notify_expiring)()
            except Exception as exc:  # database down, ...
                log.warning("Hourly notice sweep failed: %s", type(exc).__name__)
            await asyncio.sleep(self._interval)

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop(), name="magi-api-key-expiry")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None
