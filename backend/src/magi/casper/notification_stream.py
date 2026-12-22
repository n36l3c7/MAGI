"""Live channel of a user's own notifications (``GET /notifications/stream``).

Like ``magi.casper.live``, each process serves its own streams and tells the others which
ids changed (``magi.casper.bus``). Whoever adds,
reads or deletes notifications calls ``note`` in the same transaction; the ids reach the
open streams of their owner, and nobody else's, once that transaction is committed
(a rollback drops them). A frame holds ids and the unread count, never a title: what a
notification shows is still computed by ``GET /notifications`` with the reader's rights.

Before every frame, and on every heartbeat, the stream reads its login (or key) and the
unread count again: a revoked one gets ``revoked`` and ends. The heartbeat also catches
what ``note`` cannot see (rows deleted with their session or document, changes made by
a command line): the count is sent whenever it moved.
"""

import asyncio
import logging
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Literal

import anyio
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session, SessionTransaction

from magi.casper import permissions, standing
from magi.casper.bus import bus
from magi.casper.clock import Clock
from magi.casper.notification_models import Notification
from magi.casper.sse import Emit, sse_comment, sse_event
from magi.config import get_settings
from magi.db import get_sessionmaker

log = logging.getLogger(__name__)

Change = Literal["created", "read", "deleted"]
CHANGES: tuple[Change, ...] = ("created", "read", "deleted")
# Ids waiting for one stream; beyond this only the unread count is sent.
MAX_PENDING_IDS = 1000

# Ids in one message to the other processes (a message holds less than 8000 bytes).
RELAY_IDS = 100

_PENDING = "magi.notification_changes"


class TooManyStreams(Exception):
    """The user has as many notification streams open as allowed."""


@dataclass(eq=False)
class Subscriber:
    user_id: uuid.UUID
    # How the stream was opened: a login session or an API key.
    login_session_id: uuid.UUID | None
    api_key_id: uuid.UUID | None
    clock: Clock
    pending: dict[Change, dict[uuid.UUID, None]] = field(
        default_factory=lambda: {c: {} for c in CHANGES}
    )
    # Too many ids were waiting: tell the client to read the list again.
    overflow: bool = False
    # Evaluation runs that moved: sent only to who may read them.
    runs: dict[uuid.UUID, None] = field(default_factory=dict)
    signal: asyncio.Event = field(default_factory=asyncio.Event)
    ended: bool = False

    def add(self, change: Change, ids: Iterable[uuid.UUID]) -> None:
        for item in ids:
            if change == "deleted":
                self.pending["created"].pop(item, None)
                self.pending["read"].pop(item, None)
            self.pending[change][item] = None
        if sum(len(v) for v in self.pending.values()) > MAX_PENDING_IDS:
            self.overflow = True
            for waiting in self.pending.values():
                waiting.clear()
        self.signal.set()

    def take(self) -> tuple[bool, list[tuple[Change, list[str]]]]:
        overflow, self.overflow = self.overflow, False
        out: list[tuple[Change, list[str]]] = []
        for change in CHANGES:
            if self.pending[change]:
                out.append((change, [str(i) for i in self.pending[change]]))
                self.pending[change].clear()
        return overflow, out


class Hub:
    def __init__(self) -> None:
        self._streams: dict[uuid.UUID, list[Subscriber]] = {}

    def attach(self, sub: Subscriber) -> None:
        mine = self._streams.get(sub.user_id, [])
        if len(mine) >= get_settings().live_max_streams_per_user:
            raise TooManyStreams
        self._streams.setdefault(sub.user_id, []).append(sub)

    def detach(self, sub: Subscriber) -> None:
        mine = self._streams.get(sub.user_id, [])
        if sub in mine:
            mine.remove(sub)
        if not mine:
            self._streams.pop(sub.user_id, None)

    def open_streams(self, user_id: uuid.UUID) -> int:
        return len(self._streams.get(user_id, []))

    def publish(self, user_id: uuid.UUID, change: Change, ids: Iterable[uuid.UUID]) -> None:
        ids = list(ids)
        for sub in self._streams.get(user_id, []):
            sub.add(change, ids)

    def run_progressed(self, run_id: uuid.UUID) -> None:
        for subs in self._streams.values():
            for sub in subs:
                sub.runs[run_id] = None
                sub.signal.set()

    def count(self) -> int:
        return sum(len(subs) for subs in self._streams.values())

    def recheck(self, user_id: uuid.UUID | None = None) -> None:
        """Access of a user (or of everybody) changed: their streams check it now."""
        for owner, subs in self._streams.items():
            if user_id is None or owner == user_id:
                for sub in subs:
                    sub.signal.set()

    def resync(self) -> None:
        """Changes may have been missed: every client reads its list again."""
        for subs in self._streams.values():
            for sub in subs:
                sub.overflow = True
                sub.signal.set()

    def close_all(self) -> None:
        for subs in self._streams.values():
            for sub in subs:
                sub.ended = True
                sub.signal.set()

    def reset(self) -> None:
        self._streams.clear()


hub = Hub()


def run_progressed(run_id: uuid.UUID) -> None:
    """An evaluation run moved on: its id to the streams of this process and, through the
    others, of theirs."""
    hub.run_progressed(run_id)
    bus.send("evaluation", r=run_id)


# What reading a run needs (the routes of the evaluation).
_RUN_READERS = frozenset({permissions.EVALUATION_READ, permissions.DOCUMENTS_READ_SHARED})


# --- publishing after commit ----------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Noted:
    transaction: SessionTransaction | None  # the savepoint it was made in, if any
    user_id: uuid.UUID
    change: Change
    id: uuid.UUID


def note(db: AsyncSession, change: Change, rows: Iterable[tuple[uuid.UUID, uuid.UUID]]) -> None:
    """``(user_id, notification_id)`` rows changed in the open transaction of ``db``."""
    session = db.sync_session
    savepoint = session.get_nested_transaction()
    waiting: list[_Noted] = session.info.setdefault(_PENDING, [])
    waiting.extend(_Noted(savepoint, user_id, change, item) for user_id, item in rows)


@event.listens_for(Session, "after_commit")
def _publish(session: Session) -> None:
    if session.in_nested_transaction() or _PENDING not in session.info:
        return  # a savepoint was released: nothing is committed yet
    grouped: dict[tuple[uuid.UUID, Change], list[uuid.UUID]] = {}
    for item in session.info.pop(_PENDING):
        grouped.setdefault((item.user_id, item.change), []).append(item.id)
    for (user_id, change), ids in grouped.items():
        hub.publish(user_id, change, ids)
        for start in range(0, len(ids), RELAY_IDS):
            bus.send(
                "notifications",
                u=user_id,
                c=change,
                ids=[str(i) for i in ids[start : start + RELAY_IDS]],
            )


@event.listens_for(Session, "after_soft_rollback")
def _forget(session: Session, previous: SessionTransaction) -> None:
    waiting: list[_Noted] | None = session.info.get(_PENDING)
    if waiting is None:
        return
    if previous.nested:
        waiting[:] = [w for w in waiting if w.transaction is not previous]
    elif previous.parent is None:
        session.info.pop(_PENDING, None)


# --- the stream -----------------------------------------------------------------------


async def _unread(sub: Subscriber) -> tuple[int, frozenset[str]] | None:
    """The unread count and the permissions in force, or None when the login or key is
    not valid any more (or that cannot be told: fails closed)."""
    try:
        async with get_sessionmaker()() as db:
            granted = await standing.current_permissions(
                db,
                user_id=sub.user_id,
                login_session_id=sub.login_session_id,
                api_key_id=sub.api_key_id,
                now=sub.clock.now(),
            )
            if not granted:  # the routes want at least one permission
                return None
            count = await db.execute(
                select(func.count())
                .select_from(Notification)
                .where(Notification.user_id == sub.user_id, Notification.read_at.is_(None))
            )
            return int(count.scalar_one()), frozenset(granted)
    except Exception as exc:
        log.warning("Notification stream check failed: %s", type(exc).__name__)
        return None


async def pump(sub: Subscriber, emit: Emit) -> None:
    """Producer of a stream already attached to the hub."""
    interval = get_settings().chat_heartbeat_seconds
    next_beat = anyio.current_time() + interval
    sent: int | None = None
    try:
        while True:
            sub.signal.clear()
            if sub.ended:
                return
            overflow, changes = sub.take()
            moved, sub.runs = list(sub.runs), {}
            found = await _unread(sub)
            if found is None:
                await emit(sse_event("revoked", {}))
                return
            unread, granted = found
            if _RUN_READERS <= granted:
                for run_id in moved:
                    await emit(sse_event("evaluation.progress", {"run_id": str(run_id)}))
            if sent is None or overflow or (unread != sent and not changes):
                await emit(sse_event("notifications.sync", {"unread": unread}))
            for change, ids in changes:
                data: dict[str, Any] = {"ids": ids, "unread": unread}
                await emit(sse_event(f"notifications.{change}", data))
            sent = unread
            with anyio.move_on_after(max(0.0, next_beat - anyio.current_time())):
                await sub.signal.wait()
            if anyio.current_time() >= next_beat:
                next_beat = anyio.current_time() + interval
                await emit(sse_comment())
    finally:
        hub.detach(sub)
