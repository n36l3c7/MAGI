"""History of the system status: state changes, and uptime computed from them.

``Recorder`` runs after each round of the health monitor. It computes the status, compares
it with the last one it saw and stores a row only for what changed, plus one row per check
the first time it sees it after a start (``from_state`` NULL). While the database is down
the changes wait in memory with their own time and are written when it is back.

A clean stop, or checks switched off, records ``unknown``: nobody was looking. After a
crash the last state stands until the next start.

Rows hold a state and one of the fixed labels or provider messages, never a document name
or user data. They are pruned after ``MAGI_STATUS_HISTORY_DAYS``, except the newest older
row of each check, which says how the kept period began.
"""

import logging
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import anyio
from sqlalchemy import delete, insert, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from magi import status as system_status
from magi.casper import instance_settings
from magi.casper.models import StatusEvent
from magi.db import get_sessionmaker

log = logging.getLogger(__name__)

MODULE = "module"  # check name of the module itself
MODULES = ("casper", "melchior", "balthasar")
UNKNOWN = "unknown"
PRUNE_INTERVAL_SECONDS = 3600.0
# Changes kept in memory while the database is down; the oldest go first.
MAX_WAITING = 1000
STOP_SECONDS = 5.0
WINDOWS: dict[str, timedelta] = {
    "24h": timedelta(hours=24),
    "7d": timedelta(days=7),
    "30d": timedelta(days=30),
}
_PROVIDER_STATES = {"ok": "operational", "degraded": "degraded", "down": "down"}

Check = tuple[str, str]  # (module, check name)


def observed(snapshot: system_status.SystemStatus) -> dict[Check, tuple[str, str]]:
    """``{check: (state, detail)}`` of a status. Providers that are switched off or not
    configured are not checks."""
    out: dict[Check, tuple[str, str]] = {}
    for name in MODULES:
        module: system_status.ModuleResult = getattr(snapshot, name)
        out[(name, MODULE)] = (module.status, module.label)
    for row in snapshot.balthasar.details.get("providers", []):
        if row["configured"]:
            state = _PROVIDER_STATES.get(row["status"], UNKNOWN)
            out[("balthasar", f"provider:{row['id']}")] = (state, row["detail"] or "")
    return out


class Recorder:
    def __init__(self) -> None:
        self._last: dict[Check, str] = {}
        self._waiting: list[dict[str, Any]] = []
        self._next_prune = 0.0

    async def observe(self, now: datetime | None = None) -> None:
        async with get_sessionmaker()() as db:
            snapshot = await system_status.compute(db)
        now = now or datetime.now(UTC)
        seen = observed(snapshot)
        if snapshot.casper.status != "down":
            # Not told while the database is down: only then is a missing check gone.
            for check in self._last.keys() - seen.keys():
                self._change(check, UNKNOWN, "No longer checked", now)
                del self._last[check]
        for check, (state, detail) in seen.items():
            if self._last.get(check) != state:
                self._change(check, state, detail, now)
                self._last[check] = state
        await self._write()
        if time.monotonic() >= self._next_prune:
            await prune(now)
            self._next_prune = time.monotonic() + PRUNE_INTERVAL_SECONDS

    async def suspend(self, detail: str, now: datetime | None = None) -> None:
        """Nobody is checking from now on."""
        now = now or datetime.now(UTC)
        for check, state in self._last.items():
            if state != UNKNOWN:
                self._change(check, UNKNOWN, detail, now)
        self._last.clear()
        with anyio.move_on_after(STOP_SECONDS):
            await self._write()

    def _change(self, check: Check, state: str, detail: str, now: datetime) -> None:
        self._waiting.append(
            {
                "at": now,
                "module": check[0],
                "check_name": check[1],
                "from_state": self._last.get(check),
                "to_state": state,
                "detail": detail[:200],
            }
        )
        del self._waiting[:-MAX_WAITING]

    async def _write(self) -> None:
        if not self._waiting:
            return
        try:
            async with get_sessionmaker()() as db:
                await db.execute(insert(StatusEvent), self._waiting)
                await db.commit()
        except Exception as exc:  # database down: written at a later round
            log.warning("Status history not written yet: %s", type(exc).__name__)
            return
        self._waiting = []


async def prune(now: datetime) -> int:
    """Delete rows past the retention, keeping the newest of them for each check."""
    cutoff = now - timedelta(days=instance_settings.effective().status_history_days)
    newest = (
        select(StatusEvent.id)
        .where(StatusEvent.at < cutoff)
        .ext(distinct_on(StatusEvent.module, StatusEvent.check_name))
        .order_by(
            StatusEvent.module,
            StatusEvent.check_name,
            StatusEvent.at.desc(),
            StatusEvent.id.desc(),
        )
    )
    async with get_sessionmaker()() as db:
        gone = await db.execute(
            delete(StatusEvent)
            .where(StatusEvent.at < cutoff, StatusEvent.id.not_in(newest))
            .returning(StatusEvent.id)
        )
        count = len(gone.all())
        await db.commit()
    return count


# --- uptime ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Change:
    at: datetime
    state: str


def window_uptime(changes: Sequence[Change], start: datetime, now: datetime) -> dict[str, Any]:
    """Seconds spent in each state between ``start`` and ``now``, from the ordered
    ``changes`` of one check. Time before the first change is unknown. ``percent`` is the
    share of the known time the check was not down; None when nothing is known."""
    seconds = {"operational": 0.0, "degraded": 0.0, "down": 0.0, UNKNOWN: 0.0}
    state, since = UNKNOWN, start
    for change in changes:
        if change.at >= now:
            break
        if change.at > since:
            seconds[state] += (change.at - since).total_seconds()
            since = change.at
        state = change.state
    seconds[state] += max(0.0, (now - since).total_seconds())
    known = seconds["operational"] + seconds["degraded"] + seconds["down"]
    percent = None
    if known > 0:
        percent = round(100 * (known - seconds["down"]) / known, 3)
        if percent == 100 and seconds["down"] > 0:
            percent = 99.999  # an outage never rounds away
    return {
        "percent": percent,
        **{f"{name}_seconds": round(value) for name, value in seconds.items()},
    }


async def uptime(db: AsyncSession, now: datetime) -> dict[str, dict[str, dict[str, Any]]]:
    """``{module: {"24h" | "7d" | "30d": window_uptime}}``."""
    start = now - max(WINDOWS.values())
    columns = (StatusEvent.module, StatusEvent.at, StatusEvent.to_state)
    baseline = await db.execute(
        select(*columns)
        .where(StatusEvent.check_name == MODULE, StatusEvent.at < start)
        .ext(distinct_on(StatusEvent.module))
        .order_by(StatusEvent.module, StatusEvent.at.desc(), StatusEvent.id.desc())
    )
    recent = await db.execute(
        select(*columns)
        .where(StatusEvent.check_name == MODULE, StatusEvent.at >= start)
        .order_by(StatusEvent.at, StatusEvent.id)
    )
    changes: dict[str, list[Change]] = {name: [] for name in MODULES}
    for module, at, state in [*baseline, *recent]:
        changes[module].append(Change(at, state))
    return {
        name: {key: window_uptime(changes[name], now - size, now) for key, size in WINDOWS.items()}
        for name in MODULES
    }
