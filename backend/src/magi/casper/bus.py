"""Messages between the API processes, over PostgreSQL ``LISTEN``/``NOTIFY``.

A process that changes something its peers show live (a session, a floor, an answer, a
user's rights, notifications) acts on its own streams first, then sends a message here.
A message holds a kind and ids, never content: each peer reads the database again and
applies the rights of every receiver, exactly as for its own changes.

Nothing depends on a message arriving. A lost connection is opened again and followed by a
full resync, a full queue is replaced by one, and streams keep checking on their
heartbeat. And as a floor, every
``REFRESH_SECONDS`` the caches kept by a process are dropped whatever arrived. A process
that is not started (``start``) neither sends nor receives: one process alone needs none
of this.
"""

import asyncio
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

import anyio
from sqlalchemy import delete, func, literal_column, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.pool import NullPool

from magi.casper.live_models import ApiInstance
from magi.db import get_engine, get_sessionmaker, make_engine

log = logging.getLogger(__name__)

CHANNEL = "magi_live"
RESYNC = "resync"
REFRESH = "refresh"
QUEUE_LIMIT = 10_000
BEAT_SECONDS = 10.0
REFRESH_SECONDS = 60.0
# A process not seen for this long is gone.
FRESH_SECONDS = 45
RECONNECT_SECONDS = (0.5, 1.0, 2.0, 5.0)
DRAIN_SECONDS = 2.0

Handler = Callable[[str, dict[str, Any]], Awaitable[None]]
Hook = Callable[[], Awaitable[None]]
Lost = Callable[[AsyncSession, list[tuple[datetime, datetime]]], Awaitable[None]]


async def _nothing(*_: object) -> None:
    return None


class Bus:
    def __init__(self) -> None:
        self.id = uuid.uuid4()
        self.active = False
        # Set while messages are being received.
        self.listening = asyncio.Event()
        self.on_message: Handler = _nothing
        # The process may have missed messages: read everything again.
        self.on_resync: Hook = _nothing
        # Caches kept by a process: what drops one, by kind of message, and what drops them
        # all when messages may have been missed.
        self.handlers: dict[str, Handler] = {}
        self.resync_hooks: list[Hook] = []
        self.on_beat: Hook = _nothing
        # Processes that stopped without signing off: (started_at, seen_at) of each.
        self.on_lost: Lost = _nothing
        self.connections: Callable[[], int] = lambda: 0
        self._out: asyncio.Queue[str] = asyncio.Queue()
        self._in: asyncio.Queue[tuple[str, dict[str, Any]]] = asyncio.Queue()
        self._tasks: list[asyncio.Task[None]] = []

    # sending

    def send(self, kind: str, **ids: object) -> None:
        """Tell the other processes, after the change is committed. Never waits."""
        if not self.active:
            return
        if self._out.qsize() >= QUEUE_LIMIT:
            self._empty(self._out)
            kind, ids = RESYNC, {}
        self._out.put_nowait(json.dumps({"o": str(self.id), "k": kind, **ids}, default=str))

    async def _sender(self) -> None:
        while True:
            payload = await self._out.get()
            attempt = 0
            while True:
                try:
                    async with get_engine().begin() as conn:
                        await conn.execute(select(func.pg_notify(CHANNEL, payload)))
                    break
                except Exception as exc:
                    log.warning("A message to the other processes failed: %s", type(exc).__name__)
                    await asyncio.sleep(_pause(attempt))
                    attempt += 1
            self._out.task_done()

    # receiving

    def _received(self, _conn: object, _pid: int, _channel: str, payload: object) -> None:
        try:
            data = json.loads(str(payload))
            origin, kind = data.pop("o"), str(data.pop("k"))
        except (ValueError, KeyError, AttributeError, TypeError):
            log.warning("Ignored a malformed message on %s", CHANNEL)
            return
        if origin == str(self.id):
            return
        self._queue_in(kind, data)

    def _queue_in(self, kind: str, data: dict[str, Any]) -> None:
        if self._in.qsize() >= QUEUE_LIMIT:
            self._empty(self._in)
            kind, data = RESYNC, {}
        self._in.put_nowait((kind, data))

    async def _worker(self) -> None:
        """One message at a time, in order."""
        while True:
            kind, data = await self._in.get()
            try:
                if kind == RESYNC:
                    await self._reload_caches()
                    await self.on_resync()
                elif kind == REFRESH:
                    await self._reload_caches()
                elif kind in self.handlers:
                    await self.handlers[kind](kind, data)
                else:
                    await self.on_message(kind, data)
            except Exception as exc:
                log.warning("Message %s could not be handled: %s", kind, type(exc).__name__)

    async def _reload_caches(self) -> None:
        """Every hook runs: one that fails leaves the others their turn."""
        for hook in self.resync_hooks:
            try:
                await hook()
            except Exception as exc:
                log.warning("A cache could not be reloaded: %s", type(exc).__name__)

    async def _listener(self) -> None:
        attempt = 0
        while True:
            # A connection of its own, never one of the pool.
            engine = make_engine(poolclass=NullPool)
            try:
                async with engine.connect() as conn:
                    raw: Any = (await conn.get_raw_connection()).driver_connection
                    lost = asyncio.Event()
                    raw.add_termination_listener(lambda *_, lost=lost: lost.set())
                    await raw.add_listener(CHANNEL, self._received)
                    await self.register()
                    # Whatever changed while nobody was listening.
                    self._queue_in(RESYNC, {})
                    self.listening.set()
                    attempt = 0
                    while not lost.is_set():
                        with anyio.move_on_after(BEAT_SECONDS):
                            await lost.wait()
                        if not lost.is_set():
                            with anyio.fail_after(BEAT_SECONDS):
                                await raw.execute("SELECT 1")
                log.warning("The connection for live messages was lost")
            except Exception as exc:
                log.warning("Not listening to the other processes: %s", type(exc).__name__)
            finally:
                self.listening.clear()
                await engine.dispose()
            await asyncio.sleep(_pause(attempt))
            attempt += 1

    # presence of the process

    async def register(self) -> bool:
        """Say that this process lives, and forget the ones that do not. True when it was
        not known (or was forgotten)."""
        async with get_sessionmaker()() as db:
            connections = self.connections()
            row = insert(ApiInstance).values(id=self.id, connections=connections)
            created: bool = (
                await db.execute(
                    row.on_conflict_do_update(
                        index_elements=[ApiInstance.id],
                        set_={"seen_at": func.now(), "connections": connections},
                    ).returning(literal_column("xmax = 0"))
                )
            ).scalar_one()
            await self._forget_lost(db)
            await db.commit()
        return created

    async def _forget_lost(self, db: AsyncSession) -> None:
        """Remove the rows of processes not seen any more, and report them: each row is
        removed by one process only. Kept for the next beat if they cannot be reported."""
        try:
            async with db.begin_nested():
                gone = (
                    await db.execute(
                        delete(ApiInstance)
                        .where(~fresh_instance())
                        .returning(ApiInstance.started_at, ApiInstance.seen_at)
                    )
                ).all()
                if gone:
                    await self.on_lost(db, [(started, seen) for started, seen in gone])
        except Exception as exc:
            log.warning("Processes that are gone could not be recorded: %s", type(exc).__name__)

    async def _beat(self) -> None:
        refreshed = time.monotonic()
        while True:
            await asyncio.sleep(BEAT_SECONDS)
            if time.monotonic() - refreshed >= REFRESH_SECONDS:
                refreshed = time.monotonic()
                self._queue_in(REFRESH, {})
            try:
                if await self.register():
                    self._queue_in(RESYNC, {})
                await self.on_beat()
            except Exception as exc:
                log.warning("Live heartbeat failed: %s", type(exc).__name__)

    # life

    def start(self) -> None:
        if self.active:
            return
        self.id = uuid.uuid4()
        self._out, self._in = asyncio.Queue(), asyncio.Queue()
        self.listening = asyncio.Event()
        self.active = True
        loop = asyncio.get_running_loop()
        self._tasks = [
            loop.create_task(job())
            for job in (self._sender, self._worker, self._listener, self._beat)
        ]

    async def stop(self) -> None:
        """Send what is waiting, leave, and stop."""
        if not self.active:
            return
        try:
            async with get_sessionmaker()() as db:
                await db.execute(delete(ApiInstance).where(ApiInstance.id == self.id))
                await db.commit()
            self.send("left")
        except Exception as exc:
            log.warning("Could not sign off: %s", type(exc).__name__)
        with anyio.move_on_after(DRAIN_SECONDS):
            await self._out.join()
        self.active = False
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
        self.listening.clear()

    @staticmethod
    def _empty(queue: asyncio.Queue[Any]) -> None:
        while not queue.empty():
            queue.get_nowait()
            queue.task_done()


def _pause(attempt: int) -> float:
    return RECONNECT_SECONDS[min(attempt, len(RECONNECT_SECONDS) - 1)]


def fresh_instance() -> Any:
    """``ApiInstance`` rows of processes that live, by the clock of the database."""
    return ApiInstance.seen_at > func.now() - text(f"interval '{FRESH_SECONDS} seconds'")


async def others_alive(db: AsyncSession, own: uuid.UUID) -> bool:
    """Whether another process was heard of within the last two heartbeats."""
    recent = ApiInstance.seen_at > func.now() - text(f"interval '{2 * BEAT_SECONDS} seconds'")
    found = await db.execute(select(ApiInstance.id).where(ApiInstance.id != own, recent).limit(1))
    return found.first() is not None


bus = Bus()
