"""History of the system status: state changes, and uptime computed from them.

``Recorder`` runs after each round of the health monitor. It computes the status, compares
it with the last one it saw and stores a row only for what changed, plus one row per check
the first time it sees it after a start (``from_state`` NULL). While the database is down
the changes wait in memory with their own time and are written when it is back.

A clean stop, or checks switched off, records ``unknown``: nobody was looking. A process
that dies says nothing: when its heartbeat row is found stale, the same is recorded with
the time it was last seen (``record_lost``).

With several API processes each one checks, a change is stored once, and one process
stopping records nothing while another is still looking.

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
from sqlalchemy import delete, func, insert, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from magi import status as system_status
from magi.casper import instance_settings
from magi.casper.bus import bus, others_alive
from magi.casper.live_models import ApiInstance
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
        try:
            async with get_sessionmaker()() as db:
                if await others_alive(db, bus.id):  # they go on looking
                    self._last.clear()
                    self._waiting = []
                    return
        except Exception as exc:
            log.warning("Other processes unknown: %s", type(exc).__name__)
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
                await _lock(db)
                rows = self._waiting
                if await others_alive(db, bus.id):
                    rows = await _not_yet_stored(db, rows)
                if rows:
                    await db.execute(insert(StatusEvent), rows)
                await db.commit()
        except Exception as exc:  # database down: written at a later round
            log.warning("Status history not written yet: %s", type(exc).__name__)
            return
        self._waiting = []


async def _lock(db: AsyncSession) -> None:
    """One writer of the history at a time, until the end of the transaction."""
    await db.execute(select(func.pg_advisory_xact_lock(func.hashtext("magi.status_history"))))


async def _states(db: AsyncSession, until: datetime | None = None) -> dict[Check, str]:
    """The last state stored for every check, at ``until`` if given."""
    stmt = (
        select(StatusEvent.module, StatusEvent.check_name, StatusEvent.to_state)
        .ext(distinct_on(StatusEvent.module, StatusEvent.check_name))
        .order_by(
            StatusEvent.module,
            StatusEvent.check_name,
            StatusEvent.at.desc(),
            StatusEvent.id.desc(),
        )
    )
    if until is not None:
        stmt = stmt.where(StatusEvent.at <= until)
    return {(m, c): state for m, c, state in await db.execute(stmt)}


async def _not_yet_stored(db: AsyncSession, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The changes another process has not stored already."""
    last = await _states(db)
    kept: list[dict[str, Any]] = []
    for row in rows:
        check = (row["module"], row["check_name"])
        if last.get(check) != row["to_state"]:
            kept.append({**row, "from_state": last.get(check)})
            last[check] = row["to_state"]
    return kept


async def record_lost(db: AsyncSession, lost: list[tuple[datetime, datetime]]) -> None:
    """Processes ``(started_at, seen_at)`` that stopped without saying so. Where no other
    process was looking at that moment, a stop is recorded at the time the dead one was
    last seen; one that has started since takes over from its own start."""
    await _lock(db)
    alive = list((await db.execute(select(ApiInstance.started_at))).scalars())
    for _started, seen_at in sorted(lost, key=lambda item: item[1]):
        if any(start <= seen_at for start in alive) or any(
            start <= seen_at < seen for start, seen in lost
        ):
            continue
        rows: list[dict[str, Any]] = []
        found = await db.execute(
            select(StatusEvent.module, StatusEvent.check_name).where(StatusEvent.at > seen_at)
        )
        later = {(module, check) for module, check in found}
        for check, state in (await _states(db, seen_at)).items():
            if state == UNKNOWN:
                continue
            row = {"module": check[0], "check_name": check[1]}
            rows.append(
                row
                | {
                    "at": seen_at,
                    "from_state": state,
                    "to_state": UNKNOWN,
                    "detail": "MAGI stopped unexpectedly",
                }
            )
            if alive and check not in later:
                rows.append(
                    row
                    | {
                        "at": min(alive),
                        "from_state": UNKNOWN,
                        "to_state": state,
                        "detail": "Checked again after a restart",
                    }
                )
        if rows:
            await db.execute(insert(StatusEvent), rows)


bus.on_lost = record_lost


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
