"""Limits counted in PostgreSQL, so that every API process counts the same ones.

Two kinds. A ``SlidingWindow`` admits at most ``limit`` events of a subject in ``window``; a
``LeaseGate`` lets at most ``size`` holders of a subject in at a time, each with a lease that
it renews, so that a process that dies frees its places.

Both fail closed: when the database cannot be asked, the event or the holder is refused as
when the limit is reached. No connection is held between two questions to the database.

The tables are ``UNLOGGED`` (``live_models``): kept when an API process restarts, emptied by a
database crash, never part of backups.

The sweep (``purge_expired``) keeps at most ``SUBJECTS_PER_NAME`` windows of one limit, so a
flood of distinct subjects (made-up names, many addresses) cannot grow the table without
bound. Beyond it the windows with the fewest events go first, the oldest of them first: a
subject that reached its limit outlives a flood of subjects seen once. A dropped subject
starts counting again from nothing. The question being answered is never affected: ``take``
writes and counts its own row.
"""

import asyncio
import contextlib
import logging
import math
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

import anyio
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.live_models import SharedLease, SharedWindow
from magi.db import get_sessionmaker

log = logging.getLogger(__name__)

PURGE_INTERVAL_SECONDS = 60.0
LEASE_SECONDS = 60.0
# Windows kept for one limit.
SUBJECTS_PER_NAME = 10_000
# How often a holder waiting for a place asks again.
POLL_SECONDS = 0.25

# The row is locked by the conflict, so two processes never count on the same old value.
_TAKE = text(
    """
    INSERT INTO shared_windows AS w (name, subject, hits, admitted, expires_at)
    VALUES (:name, :subject, ARRAY[CAST(:now AS timestamptz)], true, :until)
    ON CONFLICT (name, subject) DO UPDATE SET (hits, admitted, expires_at) = (
        SELECT
            CASE WHEN cardinality(k.hits) < :limit
                THEN k.hits || CAST(:now AS timestamptz) ELSE k.hits END,
            cardinality(k.hits) < :limit,
            CASE WHEN cardinality(k.hits) < :limit THEN :until ELSE w.expires_at END
        FROM (SELECT ARRAY(SELECT h FROM unnest(w.hits) AS h WHERE h > :since) AS hits) AS k
    )
    RETURNING admitted, (SELECT min(h) FROM unnest(hits) AS h)
    """
)


class SlidingWindow:
    """At most ``limit`` events of a subject within ``window``; a refused one is not counted.

    ``now`` is the clock of the caller."""

    def __init__(self, name: str, limit: int, window: timedelta) -> None:
        self.name, self.limit, self.window = name, limit, window

    async def take(self, db: AsyncSession, subject: str, now: datetime) -> int | None:
        """None: counted, go on. Else the seconds to wait. Commits ``db``, which must hold no
        change and no lock of its own."""
        try:
            admitted, oldest = (
                await db.execute(
                    _TAKE,
                    {
                        "name": self.name,
                        "subject": subject,
                        "now": now,
                        "since": now - self.window,
                        "until": now + self.window,
                        "limit": self.limit,
                    },
                )
            ).one()
            await db.commit()
        except Exception as exc:
            log.error("The limit %s could not be checked: %s", self.name, type(exc).__name__)
            with contextlib.suppress(Exception):
                await db.rollback()
            return max(1, math.ceil(self.window.total_seconds()))
        if admitted:
            return None
        return max(1, int((oldest + self.window - now).total_seconds()))


class GateFull(Exception):
    """No place, no room to wait for one, or the database could not be asked."""


def _lease_end() -> object:
    return func.clock_timestamp() + timedelta(seconds=LEASE_SECONDS)


class LeaseGate:
    """At most ``size`` holders of a subject at a time, in every process together; at most
    ``max_waiting`` more waiting. Who waits in another process is not served in order."""

    def __init__(self, name: str) -> None:
        self.name = name

    async def _lock(self, db: AsyncSession, subject: str) -> None:
        """One decision at a time for a subject, until the commit. Removes the dead leases."""
        key = f"gate:{self.name}:{subject}"
        await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(key, 0))))
        await db.execute(
            delete(SharedLease).where(
                SharedLease.name == self.name,
                SharedLease.subject == subject,
                SharedLease.expires_at <= func.clock_timestamp(),
            )
        )

    async def _count(self, db: AsyncSession, subject: str, *, active: bool = False) -> int:
        stmt = select(func.count()).where(
            SharedLease.name == self.name, SharedLease.subject == subject
        )
        if active:
            stmt = stmt.where(SharedLease.active)
        return int((await db.execute(stmt)).scalar_one())

    async def _join(self, subject: str, holder: uuid.UUID, room: int) -> None:
        async with get_sessionmaker()() as db:
            await self._lock(db, subject)
            if await self._count(db, subject) >= room:
                raise GateFull
            db.add(
                SharedLease(
                    id=holder,
                    name=self.name,
                    subject=subject,
                    active=False,
                    expires_at=_lease_end(),
                )
            )
            await db.commit()

    async def _enter(self, subject: str, holder: uuid.UUID, size: int) -> bool:
        async with get_sessionmaker()() as db:
            await self._lock(db, subject)
            if await self._count(db, subject, active=True) >= size:
                await db.commit()
                return False
            row = insert(SharedLease).values(
                id=holder, name=self.name, subject=subject, active=True, expires_at=_lease_end()
            )
            await db.execute(
                row.on_conflict_do_update(
                    index_elements=[SharedLease.id],
                    set_={"active": True, "expires_at": _lease_end()},
                )
            )
            await db.commit()
        return True

    async def _renew(self, holder: uuid.UUID) -> None:
        while True:
            await asyncio.sleep(LEASE_SECONDS / 4)
            try:
                async with get_sessionmaker()() as db:
                    await db.execute(
                        update(SharedLease)
                        .where(SharedLease.id == holder)
                        .values(expires_at=_lease_end())
                    )
                    await db.commit()
            except Exception as exc:
                log.warning("A lease of %s was not renewed: %s", self.name, type(exc).__name__)

    async def _leave(self, holder: uuid.UUID) -> None:
        try:
            async with get_sessionmaker()() as db:
                await db.execute(delete(SharedLease).where(SharedLease.id == holder))
                await db.commit()
        except Exception as exc:  # the lease ends by itself
            log.warning("A lease of %s was not given back: %s", self.name, type(exc).__name__)

    @asynccontextmanager
    async def place(
        self,
        subject: str,
        *,
        size: int,
        max_waiting: int,
        max_wait_seconds: float,
        turn: anyio.CapacityLimiter,
    ) -> AsyncIterator[None]:
        """Hold one of the ``size`` places. ``turn`` (``size`` tokens) queues the callers of
        this process, so that only they ask the database. ``GateFull`` when refused."""
        holder = uuid.uuid4()
        deadline = time.monotonic() + max_wait_seconds
        renewal: asyncio.Task[None] | None = None
        local = False
        try:
            try:
                with anyio.CancelScope(shield=True):
                    await self._join(subject, holder, size + max_waiting)
                renewal = asyncio.create_task(self._renew(holder))
                with anyio.fail_after(max(0.0, deadline - time.monotonic())):
                    await turn.acquire_on_behalf_of(holder)
                local = True
                while True:
                    with anyio.CancelScope(shield=True):
                        entered = await self._enter(subject, holder, size)
                    if entered:
                        break
                    if time.monotonic() >= deadline:
                        raise GateFull
                    await anyio.sleep(POLL_SECONDS)
            except GateFull:
                raise
            except Exception as exc:
                if not isinstance(exc, TimeoutError):
                    log.error("The gate %s could not be asked: %s", self.name, type(exc).__name__)
                raise GateFull from None
            yield
        finally:
            with anyio.CancelScope(shield=True):
                if renewal is not None:
                    renewal.cancel()
                    await asyncio.gather(renewal, return_exceptions=True)
                # The row first: whoever takes the local turn finds the place free.
                await self._leave(holder)
                if local:
                    turn.release_on_behalf_of(holder)


_TRIM = text(
    """
    DELETE FROM shared_windows WHERE (name, subject) IN (
        SELECT name, subject FROM (
            SELECT name, subject, row_number() OVER (
                PARTITION BY name ORDER BY cardinality(hits) DESC, expires_at DESC
            ) AS place FROM shared_windows
        ) AS ranked
        WHERE place > :cap
    )
    RETURNING name
    """
)


async def purge_expired(now: datetime | None = None) -> int:
    """Delete the counters and leases whose time is over, and the counters beyond the cap of
    their limit. Returns how many rows."""
    async with get_sessionmaker()() as db:
        windows = await db.execute(
            delete(SharedWindow)
            .where(SharedWindow.expires_at <= (now or datetime.now(UTC)))
            .returning(SharedWindow.name)
        )
        leases = await db.execute(
            delete(SharedLease)
            .where(SharedLease.expires_at <= func.clock_timestamp())
            .returning(SharedLease.id)
        )
        trimmed = await db.execute(_TRIM, {"cap": SUBJECTS_PER_NAME})
        removed = len(windows.all()) + len(leases.all()) + len(trimmed.all())
        await db.commit()
    return removed
