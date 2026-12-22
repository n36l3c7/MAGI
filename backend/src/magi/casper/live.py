"""Live channel of chat sessions, and the answers running on the server.

Everything here lives in the memory of the one API process (the indexer and the health
monitor are in-process too).

- ``Hub``: per session, the connected subscribers (``GET /sessions/{id}/events``), the
  current draft and the running answer. Publishing never waits: each subscriber has its
  own queue, and one that falls ``QUEUE_LIMIT`` frames or ``QUEUE_BYTES_LIMIT`` bytes
  behind is dropped.
- Drafts are kept in memory only: never stored, logged or audited. They are coalesced: a
  subscriber holds at most one pending draft frame per author, the latest.
- ``LiveTurn``: the sink of a running turn. It fans the turn's events out to the
  asker's own request stream (today's ``phase``/``delta``/... events) and to the
  session's subscribers (``answer.*``). Once the context is assembled, before any text
  exists, it decides for every subscriber whether they may read every document in it
  (the rule ``list_messages`` applies afterwards); a subscriber who may not gets
  ``answer.withheld`` and no text. The documents are the answer's provenance closure:
  its reference items and the provenance of the history answers sent with it. When the
  decision cannot be made, it withholds.
- ``TurnManager``: runs turns as background tasks owned by the process, not by the
  asker's request. Only ``stop`` and shutdown end them early.
- Every subscriber is checked again on each heartbeat with a fresh database read; one
  that fails gets ``revoked`` and its stream ends. Changes of sharing, roles, accounts and
  documents wake the subscribers concerned at once (best effort; the heartbeat is the
  guarantee), and an access generation catches a change that lands between a
  subscriber's access check and its attachment.
"""

import asyncio
import enum
import logging
import uuid
from collections.abc import Coroutine, Iterable
from dataclasses import dataclass, field
from typing import Any

import anyio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar.registry import registry
from magi.casper import api_keys, floor, notification_stream, permissions, standing
from magi.casper.clock import Clock
from magi.casper.floor import FREE, FloorState
from magi.casper.models import ChatSession, Role, User
from magi.casper.session_access import (
    Level,
    at_least,
    effective_level,
    raw_level,
    readable_by,
)
from magi.casper.sse import Emit, sse_comment, sse_event
from magi.config import get_settings
from magi.db import get_sessionmaker
from magi.orchestrator import pipeline, queries, store, suggestions
from magi.orchestrator.pipeline import PreparedContext
from magi.orchestrator.queries import Viewer
from magi.orchestrator.turn import FinishedAnswer, Turn, abort_turn, run_turn

log = logging.getLogger(__name__)

# Frames (and bytes) waiting for one subscriber before it is dropped as too slow.
QUEUE_LIMIT = 1000
QUEUE_BYTES_LIMIT = 2 * 1024 * 1024
# How long stop and shutdown wait for a turn to close its answer.
STOP_WAIT_SECONDS = 10.0
# Entries of the draft rate limit before the expired ones are pruned.
DRAFT_LIMIT_ENTRIES = 10_000

_CLOSE = object()
_RECHECK = object()

STOPPED = {"kind": "cancelled", "message": "The answer was stopped"}


@dataclass(frozen=True, slots=True)
class _Draft:
    """Queue marker: the pending draft of ``author`` goes out here."""

    author: uuid.UUID


class TooManyStreams(Exception):
    """The user has as many live streams open as allowed."""


# (generation of the session, generation of all sessions) when access was last checked.
Mark = tuple[int, int]


class Kind(enum.StrEnum):
    EVENTS = "events"  # GET /sessions/{id}/events
    DIRECT = "direct"  # the asker's own POST /messages stream


@dataclass(eq=False)
class Subscriber:
    session_id: uuid.UUID
    user_id: uuid.UUID
    display_name: str
    # How the stream was opened: a login session or an API key.
    login_session_id: uuid.UUID | None
    clock: Clock
    kind: Kind
    level: Level
    # The subscriber's ``documents.read_shared``, refreshed at every check.
    include_shared: bool
    # Access generation seen by the last access check (see ``Hub.mark``).
    mark: Mark = (0, 0)
    api_key_id: uuid.UUID | None = None
    queue: asyncio.Queue[object] = field(default_factory=asyncio.Queue)
    # Bytes of the frames waiting in ``queue`` (pending drafts included).
    queued_bytes: int = 0
    # Latest pending draft frame per author; the queue holds one ``_Draft`` marker each.
    drafts: dict[uuid.UUID, bytes] = field(default_factory=dict)
    # Per answer: may this subscriber read it.
    decisions: dict[uuid.UUID, bool] = field(default_factory=dict)
    closed: bool = False

    @property
    def narrowed(self) -> bool:
        """Opened with a key that may not read shared documents: it does not get what the
        same user's own question retrieved with more rights."""
        return self.api_key_id is not None and not self.include_shared

    def _too_slow(self, extra_frames: int, extra_bytes: int) -> bool:
        if (
            self.queue.qsize() + extra_frames > QUEUE_LIMIT
            or self.queued_bytes + extra_bytes > QUEUE_BYTES_LIMIT
        ):
            log.info("Dropping a live subscriber that is too slow")
            self.close()
            return True
        return False

    def offer(self, frame: bytes) -> None:
        """Queue a frame without waiting; a subscriber too far behind is dropped."""
        if self.closed or self._too_slow(1, len(frame)):
            return
        self.queued_bytes += len(frame)
        self.queue.put_nowait(frame)

    def offer_draft(self, author: uuid.UUID, frame: bytes) -> None:
        """Queue a draft frame, replacing a pending one of the same author: a subscriber
        never holds a backlog of drafts."""
        if self.closed:
            return
        pending = self.drafts.get(author)
        if pending is not None:
            if self._too_slow(0, len(frame) - len(pending)):
                return
            self.queued_bytes += len(frame) - len(pending)
            self.drafts[author] = frame
            return
        if self._too_slow(1, len(frame)):
            return
        self.drafts[author] = frame
        self.queued_bytes += len(frame)
        self.queue.put_nowait(_Draft(author))

    def take(self, item: object) -> bytes | None:
        """The bytes a dequeued item stands for (None for a control item)."""
        if isinstance(item, _Draft):
            frame = self.drafts.pop(item.author, None)
        elif isinstance(item, bytes):
            frame = item
        else:
            return None
        if frame is not None:
            self.queued_bytes = max(0, self.queued_bytes - len(frame))
        return frame

    def close(self, final: bytes | None = None) -> None:
        """End the stream: nothing queued so far is sent, only ``final`` if given."""
        if self.closed:
            return
        self.closed = True
        while not self.queue.empty():
            self.queue.get_nowait()
        self.drafts.clear()
        self.queued_bytes = 0
        if final is not None:
            self.queue.put_nowait(final)
        self.queue.put_nowait(_CLOSE)

    def end(self) -> None:
        """End the stream once what is queued has been sent."""
        if self.closed:
            return
        self.closed = True
        self.queue.put_nowait(_CLOSE)

    def revoke(self) -> None:
        self.close(sse_event("revoked", {}))

    def wake(self) -> None:
        """Ask the stream to check this subscriber now."""
        if not self.closed:
            self.queue.put_nowait(_RECHECK)


@dataclass(eq=False)
class Room:
    session_id: uuid.UUID
    subscribers: list[Subscriber] = field(default_factory=list)
    # (author, text); in memory only.
    draft: tuple[uuid.UUID, str] | None = None
    turn: "LiveTurn | None" = None
    # The floor as last published, and a counter of publications.
    floor: FloorState = FREE
    floor_seq: int = 0
    timer: asyncio.TimerHandle | None = None

    def listeners(self) -> list[Subscriber]:
        return [s for s in self.subscribers if not s.closed]

    def everyone(self) -> list[Subscriber]:
        """Listeners plus the request streams of the running answer."""
        direct = [s for s in self.turn.direct if not s.closed] if self.turn else []
        return self.listeners() + direct

    def presence(self) -> list[dict[str, str]]:
        """Distinct users with an attached stream (until it is detached)."""
        people: dict[uuid.UUID, Subscriber] = {}
        for sub in self.subscribers:
            known = people.get(sub.user_id)
            if known is None or _rank(sub.level) > _rank(known.level):
                people[sub.user_id] = sub
        return [
            {"user_id": str(s.user_id), "display_name": s.display_name, "level": s.level.value}
            for s in people.values()
        ]


def _rank(level: Level) -> int:
    return [Level.NONE, Level.READ, Level.WRITE, Level.OWNER].index(level)


# --- decisions -----------------------------------------------------------------------


async def _may_read(
    db: AsyncSession,
    turn: "LiveTurn",
    user_id: uuid.UUID,
    include_shared: bool,
    narrowed: bool = False,
    *,
    ended: bool = False,
) -> bool:
    """Whether ``user_id`` may read the running answer, by the rule ``list_messages``
    applies to saved answers: every document in its context must be readable by them,
    except, for a reader other than the owner, the owner's personal documents
    (acknowledged when the session was shared). The asker always may: retrieval used
    their own permissions (unless they listen through a narrower key, ``narrowed``). Once
    the answer has ``ended`` that is no longer about now: as in ``list_messages``, only the
    owner keeps reading what they asked, a participant is checked like anybody else."""
    if user_id == turn.asker_id and not narrowed and (not ended or user_id == turn.owner_id):
        return True
    if turn.document_ids is None:  # pragma: no cover - callers decide only once ready
        return False
    acknowledged = turn.owner_id if user_id != turn.owner_id else None
    hidden = await queries.documents_hidden_from(
        db, turn.document_ids, Viewer(user_id, include_shared), acknowledged_author=acknowledged
    )
    return not hidden


async def _decide_many(
    turn: "LiveTurn", subs: Iterable[Subscriber], *, ended: bool = False
) -> dict[Subscriber, bool]:
    """One short transaction for all; any failure withholds from everybody concerned."""
    subs = list(subs)
    result = dict.fromkeys(subs, False)
    if not subs:
        return result
    try:
        cache: dict[tuple[uuid.UUID, bool, bool], bool] = {}
        async with get_sessionmaker()() as db:
            for sub in subs:
                key = (sub.user_id, sub.include_shared, sub.narrowed)
                if key not in cache:
                    cache[key] = await _may_read(db, turn, *key, ended=ended)
                result[sub] = cache[key]
    except Exception as exc:
        log.error("Could not decide who may read an answer: %s", type(exc).__name__)
        return dict.fromkeys(subs, False)
    return result


async def _visible_excluded(
    excluded: list[dict[str, Any]], subs: Iterable[Subscriber]
) -> dict[Subscriber, list[dict[str, Any]]]:
    """The AT Field exclusions each subscriber other than the asker may see: collections
    holding a document they can see (as on the context endpoint). TLP entries count
    documents the asker can read: never shown to anybody else. Nothing on failure."""
    subs = list(subs)
    result: dict[Subscriber, list[dict[str, Any]]] = {s: [] for s in subs}
    excluded = pipeline.collection_entries(excluded)
    if not excluded or not subs:
        return result
    try:
        ids = [uuid.UUID(e["id"]) for e in excluded]
        cache: dict[tuple[uuid.UUID, bool], set[uuid.UUID]] = {}
        async with get_sessionmaker()() as db:
            for sub in subs:
                key = (sub.user_id, sub.include_shared)
                if key not in cache:
                    cache[key] = await queries.visible_collection_ids(db, ids, Viewer(*key))
                result[sub] = [e for e in excluded if uuid.UUID(e["id"]) in cache[key]]
    except Exception as exc:
        log.error("Could not filter the AT Field phase: %s", type(exc).__name__)
        return {s: [] for s in subs}
    return result


async def _visible_retrieved(turn: "LiveTurn", subs: Iterable[Subscriber]) -> dict[Subscriber, int]:
    """How many retrieved passages come from documents each subscriber may read (all of
    them for the asker). Nobody gets a number on failure."""
    subs = list(subs)
    result = {s: len(turn.retrieved) for s in subs if turn._own(s)}
    others = [s for s in subs if s not in result]
    if not others:
        return result
    try:
        cache: dict[tuple[uuid.UUID, bool], set[uuid.UUID]] = {}
        async with get_sessionmaker()() as db:
            for sub in others:
                key = (sub.user_id, sub.include_shared)
                if key not in cache:
                    cache[key] = await queries.readable_documents(db, turn.retrieved, Viewer(*key))
                result[sub] = sum(1 for d in turn.retrieved if d in cache[key])
    except Exception as exc:
        log.error("Could not count the retrieved passages: %s", type(exc).__name__)
        return {}
    return result


# --- running answer ------------------------------------------------------------------


@dataclass(eq=False)
class LiveTurn:
    """Sink of one running turn (``orchestrator.turn.TurnSink``)."""

    hub: "Hub"
    session_id: uuid.UUID
    message_id: uuid.UUID
    asker_id: uuid.UUID
    owner_id: uuid.UUID
    clock: Clock
    phase: str | None = None
    parts: list[str] = field(default_factory=list)
    # Provenance closure of the assembled context; None until it is assembled.
    document_ids: tuple[uuid.UUID, ...] | None = None
    # ``complete``, ``error`` or ``cancelled`` once the answer has ended.
    status: str | None = None
    # The asker's own request stream(s).
    direct: list[Subscriber] = field(default_factory=list)
    # ``done`` or ``error`` as published by the turn, sent by ``finish`` once the floor
    # is released: when listeners learn the answer ended, the floor is free.
    terminal: tuple[str, dict[str, Any]] | None = None
    # Grounding of the closed answer, sent with ``answer.done`` to its readers only.
    grounding: str | None = None
    # The API key the question was asked with, if any.
    api_key_id: uuid.UUID | None = None
    # Document of every retrieved passage, once the context is assembled.
    retrieved: tuple[uuid.UUID, ...] = ()

    @property
    def text(self) -> str:
        return "".join(self.parts)

    def _listeners(self) -> list[Subscriber]:
        room = self.hub.rooms.get(self.session_id)
        return room.listeners() if room else []

    def _readers(self) -> list[Subscriber]:
        return [s for s in self._listeners() if s.decisions.get(self.message_id) is True]

    def _own(self, sub: Subscriber) -> bool:
        """The asker, listening with all their rights."""
        return sub.user_id == self.asker_id and not sub.narrowed

    def _direct(self, event: str, data: dict[str, Any]) -> None:
        frame = sse_event(event, data)
        for sub in self.direct:
            sub.offer(frame)

    def _answer(self, event: str, data: dict[str, Any], subs: Iterable[Subscriber]) -> None:
        frame = sse_event(event, {"message_id": str(self.message_id), **data})
        for sub in subs:
            sub.offer(frame)

    async def context_ready(self, prepared: PreparedContext) -> None:
        # The provenance closure, not the items alone: history answers sent with the
        # request carry the text of their own sources.
        self.document_ids = tuple(sorted(prepared.provenance, key=str))
        self.retrieved = tuple(p.document_id for p in prepared.retrieval.retrieved)
        # Subscribers connecting from now on decide for themselves before attaching.
        pending = [s for s in self._listeners() if self.message_id not in s.decisions]
        decided = await _decide_many(self, pending)
        for sub in pending:
            if self.message_id in sub.decisions:  # a heartbeat check decided meanwhile
                continue
            allowed = decided.get(sub, False)
            sub.decisions[self.message_id] = allowed
            if not allowed:
                self._answer("answer.withheld", {}, [sub])

    async def publish(self, event: str, data: dict[str, Any]) -> None:
        if event == "phase":
            self.phase = str(data.get("phase"))
            self._direct(event, data)
            excluded = data.get("excluded")
            # How many passages the search found is the asker's to know at once; the
            # other readers get, once it is decided that they may read the answer, the
            # number of those from documents they may read themselves.
            plain = {k: v for k, v in data.items() if k != "retrieved_count"}
            if excluded:
                visible = await _visible_excluded(
                    list(excluded), [s for s in self._listeners() if not self._own(s)]
                )
                for sub in self._listeners():
                    if self._own(sub):
                        self._answer("answer.phase", data, [sub])
                    else:
                        shown = {**plain, "excluded": visible.get(sub, [])}
                        self._answer("answer.phase", shown, [sub])
            elif self.phase == "balthasar":
                counts = await _visible_retrieved(self, self._readers())
                for sub in self._listeners():
                    found = {"retrieved_count": counts[sub]} if sub in counts else {}
                    self._answer("answer.phase", {**plain, **found}, [sub])
            else:
                for sub in self._listeners():
                    self._answer("answer.phase", data if self._own(sub) else plain, [sub])
        elif event == "delta":
            self.parts.append(str(data["text"]))
            self._direct(event, data)
            self._answer("answer.delta", {"text": data["text"]}, self._readers())
        elif event == "reset":
            self.parts.clear()
            self._direct(event, data)
            self._answer("answer.reset", {}, self._readers())
        elif event == "closed":
            self.grounding = data.get("grounding")
        elif event in ("done", "error"):
            self.status = "complete" if event == "done" else "error"
            self.terminal = (event, data)

    def snapshot(self, allowed: bool | None) -> bytes:
        """What a subscriber connecting now gets: the text so far, or the withholding."""
        if allowed is False:
            return sse_event("answer.withheld", {"message_id": str(self.message_id)})
        return sse_event(
            "answer.snapshot",
            {
                "message_id": str(self.message_id),
                "asker_id": str(self.asker_id),
                "phase": self.phase,
                # Before the decision there is no text yet.
                "text": self.text if allowed else "",
            },
        )

    async def suggest(self, suggestions: list[str]) -> None:
        """Suggestions of the ended answer, for whoever may read it now: decided again,
        because access may have changed since the answer was streamed."""
        listeners = [s for s in self._listeners() if s.decisions.get(self.message_id) is not False]
        allowed = await _decide_many(self, listeners, ended=True)
        self._answer(
            "answer.suggestions",
            {"suggestions": suggestions},
            [s for s in listeners if allowed.get(s) is True],
        )

    def finish(self) -> None:
        """The answer has ended (its row is closed): last events, request streams end."""
        listeners = self._listeners()
        if self.terminal is None:
            self.status = "cancelled"
            self._direct("error", STOPPED)
        else:
            event, data = self.terminal
            self._direct(event, data)
            if event == "error":
                self._answer("answer.error", {"code": data.get("kind", "internal")}, listeners)
        # The grounding says something about the text: only for those who may read it.
        readers = set(self._readers())
        for sub in listeners:
            grounding = self.grounding if sub in readers else None
            self._answer("answer.done", {"status": self.status, "grounding": grounding}, [sub])
        for sub in self.direct:
            sub.end()


# --- hub -----------------------------------------------------------------------------


class Hub:
    def __init__(self) -> None:
        self.rooms: dict[uuid.UUID, Room] = {}
        self._tasks: set[asyncio.Task[Any]] = set()
        # Last accepted draft per (session, user), on the monotonic clock.
        self._last_draft: dict[tuple[uuid.UUID, uuid.UUID], float] = {}
        # Access generations: per session (sharing changed) and for all (roles,
        # accounts, documents changed). Kept apart from rooms, which come and go.
        self._generations: dict[uuid.UUID, int] = {}
        self._generation = 0

    def reset(self) -> None:
        for room in self.rooms.values():
            if room.timer is not None:
                room.timer.cancel()
        self.rooms.clear()
        self._tasks.clear()
        self._last_draft.clear()
        self._generations.clear()
        self._generation = 0

    def mark(self, session_id: uuid.UUID) -> Mark:
        """The access generation of a session; taken before an access check, compared
        after the subscriber is attached."""
        return (self._generations.get(session_id, 0), self._generation)

    def _bump(self, session_id: uuid.UUID | None = None) -> None:
        if session_id is None:
            self._generation += 1
        else:
            self._generations[session_id] = self._generations.get(session_id, 0) + 1

    def _recheck_if_moved(self, sub: Subscriber) -> None:
        if sub.mark != self.mark(sub.session_id):
            sub.wake()

    def live_streams(self, user_id: uuid.UUID) -> int:
        """Open events streams of a user, across sessions."""
        return sum(
            1
            for room in self.rooms.values()
            for sub in room.listeners()
            if sub.user_id == user_id and sub.kind is Kind.EVENTS
        )

    def room(self, session_id: uuid.UUID) -> Room:
        found = self.rooms.get(session_id)
        if found is None:
            found = self.rooms[session_id] = Room(session_id)
        return found

    def _collect(self, room: Room) -> None:
        if room.subscribers or room.turn is not None or room.draft is not None:
            return
        if room.floor.holder_id is not None and room.timer is not None:
            return
        if room.timer is not None:
            room.timer.cancel()
        self.rooms.pop(room.session_id, None)

    def spawn(self, coro: Coroutine[Any, Any, Any]) -> None:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # subscribers

    def attach(
        self,
        sub: Subscriber,
        state: FloorState,
        turn: LiveTurn | None,
        allowed: bool | None,
    ) -> None:
        """Register a subscriber and queue the connection frames, in order: presence,
        floor, draft, answer. No await: nothing can slip in between. If access changed
        since the subscriber's check, it is checked again at once."""
        room = self.room(sub.session_id)
        before = room.presence()
        room.subscribers.append(sub)
        if turn is not None and allowed is not None:
            sub.decisions[turn.message_id] = allowed
        after = room.presence()
        presence = sse_event("presence", {"participants": after})
        sub.offer(presence)
        if after != before:
            for other in room.listeners():
                if other is not sub:
                    other.offer(presence)
        sub.offer(sse_event("floor", state.payload()))
        if room.draft is not None:
            author, text = room.draft
            if author == state.holder_id and author != sub.user_id:
                sub.offer(sse_event("draft", {"author_id": str(author), "text": text}))
        if turn is not None:
            sub.offer(turn.snapshot(allowed))
        self._recheck_if_moved(sub)

    def detach(self, sub: Subscriber) -> None:
        sub.closed = True
        room = self.rooms.get(sub.session_id)
        if room is None:
            return
        if room.turn is not None and sub in room.turn.direct:
            room.turn.direct.remove(sub)
        if sub in room.subscribers:
            before = room.presence()
            room.subscribers.remove(sub)
            self._publish_presence(room, before)
        self._collect(room)

    def _publish_presence(self, room: Room, before: list[dict[str, str]]) -> None:
        after = room.presence()
        if after != before:
            frame = sse_event("presence", {"participants": after})
            for sub in room.listeners():
                sub.offer(frame)

    def level_changed(self, sub: Subscriber, level: Level) -> None:
        room = self.rooms.get(sub.session_id)
        before = room.presence() if room else []
        sub.level = level
        sub.offer(sse_event("session", {"reason": "level"}))
        if room is not None:
            self._publish_presence(room, before)

    def publish(
        self, session_id: uuid.UUID, frame: bytes, *, skip_user: uuid.UUID | None = None
    ) -> None:
        room = self.rooms.get(session_id)
        if room is None:
            return
        for sub in room.listeners():
            if sub.user_id != skip_user:
                sub.offer(frame)

    def _publish_draft(self, session_id: uuid.UUID, author: uuid.UUID, text: str) -> None:
        """A draft to everybody but its author, coalesced per author."""
        room = self.rooms.get(session_id)
        if room is None:
            return
        frame = sse_event("draft", {"author_id": str(author), "text": text})
        for sub in room.listeners():
            if sub.user_id != author:
                sub.offer_draft(author, frame)

    # floor and draft

    def draft_allowed(self, session_id: uuid.UUID, user_id: uuid.UUID, interval_ms: int) -> bool:
        """Rate limit of drafts, per user and session (monotonic, in memory)."""
        now = asyncio.get_running_loop().time()
        key = (session_id, user_id)
        last = self._last_draft.get(key)
        if last is not None and (now - last) * 1000 < interval_ms:
            return False
        if len(self._last_draft) >= DRAFT_LIMIT_ENTRIES:
            horizon = now - interval_ms / 1000
            self._last_draft = {k: t for k, t in self._last_draft.items() if t >= horizon}
        self._last_draft[key] = now
        return True

    def floor_changed(self, session_id: uuid.UUID, state: FloorState, clock: Clock) -> None:
        """Publish the floor if it changed; a draft of anyone but the holder is dropped.
        Schedules the publication of its lapse."""
        room = self.room(session_id)
        if state != room.floor:
            room.floor = state
            room.floor_seq += 1
            self.publish(session_id, sse_event("floor", state.payload()))
        if room.draft is not None and room.draft[0] != state.holder_id:
            self._drop_draft(room)
        self._schedule(room, clock)
        self._collect(room)

    def _schedule(self, room: Room, clock: Clock) -> None:
        if room.timer is not None:
            room.timer.cancel()
            room.timer = None
        expires = room.floor.expires_at
        if room.floor.holder_id is None or expires is None:
            return
        # Timed on the injectable clock; a heartbeat check catches the lapse too.
        delay = max((expires - clock.now()).total_seconds(), 0.0) + 0.05
        loop = asyncio.get_running_loop()
        room.timer = loop.call_later(
            delay, lambda: self.spawn(refresh_floor(room.session_id, clock))
        )

    def set_draft(self, session_id: uuid.UUID, author: uuid.UUID, text: str) -> None:
        room = self.room(session_id)
        room.draft = (author, text) if text else None
        self._publish_draft(session_id, author, text)
        self._collect(room)

    def clear_draft(self, session_id: uuid.UUID, author: uuid.UUID) -> None:
        room = self.rooms.get(session_id)
        if room is not None and room.draft is not None and room.draft[0] == author:
            self._drop_draft(room)
            self._collect(room)

    def _drop_draft(self, room: Room) -> None:
        if room.draft is None:
            return
        author = room.draft[0]
        room.draft = None
        self._publish_draft(room.session_id, author, "")

    # answers

    def turn_started(self, live: LiveTurn, message: dict[str, Any], state: FloorState) -> None:
        room = self.room(live.session_id)
        room.turn = live
        for sub in live.direct:
            self._recheck_if_moved(sub)
        if room.draft is not None:
            self._drop_draft(room)
        self.floor_changed(live.session_id, state, live.clock)
        self.publish(live.session_id, sse_event("message", {"message": message}))
        self.publish(
            live.session_id,
            sse_event(
                "answer.started",
                {"message_id": str(live.message_id), "asker_id": str(live.asker_id)},
            ),
        )

    def turn_ended(self, live: LiveTurn) -> None:
        room = self.rooms.get(live.session_id)
        if room is not None and room.turn is live:
            room.turn = None
            self._collect(room)

    # access changes

    def session_changed(self, session_id: uuid.UUID, *, members: bool) -> None:
        """Called by the session routes after commit. Membership or sharing changes
        re-check every subscriber at once (best effort: the heartbeat check is the
        guarantee) and re-evaluate the floor. A subscriber whose access check ran before
        this call and who attaches after it is checked again (``mark``)."""
        self._bump(session_id)
        room = self.rooms.get(session_id)
        if room is None:
            return
        reason = "members" if members else "settings"
        self.publish(session_id, sse_event("session", {"reason": reason}))
        if not members:
            return
        subs = room.everyone()
        for sub in subs:
            self.spawn(check(sub))
        if subs:
            self.spawn(refresh_floor(session_id, subs[0].clock))

    def recheck_user(self, user_id: uuid.UUID) -> None:
        """The account, role or login sessions of a user changed (after commit): check
        their streams now and whether they may still ask in a running answer."""
        self._bump()
        notification_stream.hub.recheck(user_id)
        for room in list(self.rooms.values()):
            for sub in room.everyone():
                if sub.user_id == user_id:
                    self.spawn(check(sub))
            if room.turn is not None and room.turn.asker_id == user_id:
                self.spawn(enforce_asker(room.session_id))

    def recheck_all(self) -> None:
        """Permissions of a role changed (after commit): check every stream now, and
        every running answer's asker."""
        self._bump()
        notification_stream.hub.recheck()
        for room in list(self.rooms.values()):
            for sub in room.everyone():
                self.spawn(check(sub))
            if room.turn is not None:
                self.spawn(enforce_asker(room.session_id))

    def recheck_answers(self) -> None:
        """Visibility or providers of documents or collections changed (after commit):
        check the listeners of every running answer, whose decision may change."""
        self._bump()
        for room in list(self.rooms.values()):
            if room.turn is not None:
                for sub in room.listeners():
                    self.spawn(check(sub))

    def session_deleted(self, session_id: uuid.UUID) -> None:
        room = self.rooms.get(session_id)
        if room is None:
            return
        for sub in room.everyone():
            sub.revoke()
        if room.turn is not None:
            self.spawn(manager.stop(room.turn.message_id))

    def close_all(self) -> None:
        """End every stream once its queued frames are sent."""
        for room in list(self.rooms.values()):
            for sub in room.everyone():
                sub.end()

    async def cancel_tasks(self) -> None:
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


hub = Hub()


# --- checks --------------------------------------------------------------------------


@dataclass(frozen=True)
class _Standing:
    level: Level
    include_shared: bool


async def _standing(db: AsyncSession, sub: Subscriber) -> _Standing | None:
    """The subscriber's login and access, read again: the rules of the auth dependency
    (valid, not restricted, active user, ``sessions.use``) and of the session."""
    granted = await standing.current_permissions(
        db,
        user_id=sub.user_id,
        login_session_id=sub.login_session_id,
        api_key_id=sub.api_key_id,
        now=sub.clock.now(),
    )
    return None if granted is None else await _session_standing(db, sub, granted)


async def _session_standing(
    db: AsyncSession, sub: Subscriber, granted: frozenset[str]
) -> _Standing | None:
    if permissions.SESSIONS_USE not in granted:
        return None
    raw = (
        await db.execute(
            select(raw_level(sub.user_id)).where(
                ChatSession.id == sub.session_id, readable_by(sub.user_id)
            )
        )
    ).scalar_one_or_none()
    if raw is None:
        return None
    level = effective_level(raw, granted)
    if level is Level.NONE:
        return None
    return _Standing(level, permissions.DOCUMENTS_READ_SHARED in granted)


async def check(sub: Subscriber) -> bool:
    """Re-validate a subscriber; on failure it is revoked (``revoked``, then the stream
    ends). Fails closed."""
    if sub.closed:
        return False
    mark = hub.mark(sub.session_id)
    room = hub.rooms.get(sub.session_id)
    turn = room.turn if room is not None else None
    verdict: bool | None = None
    try:
        async with get_sessionmaker()() as db:
            standing = await _standing(db, sub)
            if (
                standing is not None
                and sub.kind is Kind.EVENTS
                and turn is not None
                and turn.document_ids is not None
            ):
                verdict = await _may_read(
                    db,
                    turn,
                    sub.user_id,
                    standing.include_shared,
                    sub.api_key_id is not None and not standing.include_shared,
                )
    except Exception as exc:
        log.warning("Live subscriber check failed: %s", type(exc).__name__)
        standing = None
    if standing is None:
        sub.revoke()
        return False
    sub.include_shared = standing.include_shared
    sub.mark = mark
    # Access changed again while this check read the database: once more.
    hub._recheck_if_moved(sub)
    if sub.kind is Kind.DIRECT:
        return True
    if turn is not None and verdict is not None:
        prior = sub.decisions.get(turn.message_id)
        if prior is True and not verdict:
            sub.revoke()
            return False
        if prior is None and room is not None and room.turn is turn:
            sub.decisions[turn.message_id] = verdict
            if not verdict:
                sub.offer(sse_event("answer.withheld", {"message_id": str(turn.message_id)}))
    if standing.level != sub.level:
        hub.level_changed(sub, standing.level)
    if room is not None:
        held = room.floor
        lapsed = held.expires_at is not None and sub.clock.now() >= held.expires_at
        forfeited = held.holder_id == sub.user_id and not at_least(standing.level, Level.WRITE)
        if held.holder_id is not None and (lapsed or forfeited):
            await refresh_floor(sub.session_id, sub.clock)
    return True


async def refresh_floor(
    session_id: uuid.UUID, clock: Clock, *, answer_of: uuid.UUID | None = None
) -> None:
    """Read the floor under the row lock, clear a hold that lapsed or was forfeited (and,
    with ``answer_of``, that user's hold for an answer that ended), and publish it."""
    try:
        async with get_sessionmaker()() as db:
            chat = (
                await db.execute(
                    select(ChatSession).where(ChatSession.id == session_id).with_for_update()
                )
            ).scalar_one_or_none()
            if chat is None:
                return
            if answer_of is not None and chat.floor_expires_at is None:
                floor.release(chat, answer_of)
            streaming = await store.has_streaming(db, session_id)
            state = await floor.current(db, chat, clock.now(), streaming=streaming)
            if state.holder_id is None:
                floor.clear(chat)
            await db.commit()
    except Exception as exc:
        log.warning("Could not refresh the floor: %s", type(exc).__name__)
        return
    hub.floor_changed(session_id, state, clock)


async def connect(db: AsyncSession, chat: ChatSession, sub: Subscriber) -> None:
    """Attach an events subscriber with its connection frames. The running answer is
    decided for it before it is attached, so it never gets text it may not read."""
    room = hub.room(chat.id)
    turn: LiveTurn | None = None
    allowed: bool | None = None
    state = FREE
    seq = room.floor_seq
    for _ in range(5):
        turn = room.turn
        ready = turn is not None and turn.document_ids is not None
        seq = room.floor_seq
        await db.refresh(chat, ["floor_user_id", "floor_expires_at"])
        state = await floor.current(db, chat, sub.clock.now(), streaming=turn is not None)
        allowed = None
        if turn is not None and ready:
            try:
                allowed = await _may_read(db, turn, sub.user_id, sub.include_shared, sub.narrowed)
            except Exception as exc:
                log.error("Could not decide who may read an answer: %s", type(exc).__name__)
                allowed = False
        if room.turn is turn and (turn is None or (turn.document_ids is not None) == ready):
            break
    else:
        turn = room.turn
        allowed = False if turn is not None and turn.document_ids is not None else None
    if room.floor_seq != seq:
        state = room.floor
    # Counted and attached in one step (no await between): concurrent connections of
    # the same user cannot both slip under the cap.
    if sub.kind is Kind.EVENTS and hub.live_streams(sub.user_id) >= (
        get_settings().live_max_streams_per_user
    ):
        hub._collect(room)
        raise TooManyStreams
    hub.attach(sub, state, turn, allowed)


async def pump(sub: Subscriber, emit: Emit) -> None:
    """Producer of a subscriber's stream: queued frames, a keep-alive and a check on
    every heartbeat interval."""
    interval = get_settings().chat_heartbeat_seconds
    next_check = anyio.current_time() + interval
    try:
        while True:
            item: object
            remaining = next_check - anyio.current_time()
            if remaining <= 0:
                item = None
            else:
                item = None
                with anyio.move_on_after(remaining):
                    item = await sub.queue.get()
            if item is _CLOSE:
                return
            if item is None or item is _RECHECK:
                if item is None:
                    next_check = anyio.current_time() + interval
                    await emit(sse_comment())
                await check(sub)  # on failure queues ``revoked`` and the end
                continue
            frame = sub.take(item)
            if frame is not None:
                await emit(frame)
    finally:
        hub.detach(sub)


async def _may_ask(db: AsyncSession, turn: "LiveTurn") -> bool:
    """Whether the asker of ``turn`` may still ask in the session, read fresh: active
    account (and usable key), ``sessions.use``, and the ``write`` level (or the owner)."""
    session_id, user_id = turn.session_id, turn.asker_id
    if turn.api_key_id is not None:
        caller = await api_keys.current(db, turn.api_key_id, turn.clock.now())
        if caller is None:
            return False
        granted = caller.permissions
    else:
        row = (
            await db.execute(
                select(Role.permissions)
                .join(User, User.role_id == Role.id)
                .where(User.id == user_id, User.is_active.is_(True))
            )
        ).first()
        if row is None:
            return False
        granted = permissions.effective(row[0])
    if permissions.SESSIONS_USE not in granted:
        return False
    raw = (
        await db.execute(
            select(raw_level(user_id)).where(ChatSession.id == session_id, readable_by(user_id))
        )
    ).scalar_one_or_none()
    return raw is not None and at_least(effective_level(raw, granted), Level.WRITE)


async def enforce_asker(session_id: uuid.UUID) -> None:
    """Stop the running answer of a session if its asker may no longer ask there (removed,
    unshared, level lowered to read, permission or account gone, API key revoked): it ends
    as cancelled.
    Best effort: the second barrier checks the asker again before anything is sent."""
    room = hub.rooms.get(session_id)
    live = room.turn if room is not None else None
    if live is None or (live.asker_id == live.owner_id and live.api_key_id is None):
        return
    try:
        async with get_sessionmaker()() as db:
            allowed = await _may_ask(db, live)
    except Exception as exc:
        log.warning("Could not check the asker of a running answer: %s", type(exc).__name__)
        allowed = False
    if not allowed:
        await manager.stop(live.message_id)


# --- turns ---------------------------------------------------------------------------


@dataclass(eq=False)
class _Running:
    turn: Turn
    live: LiveTurn
    scope: anyio.CancelScope | None = None
    stop_requested: bool = False
    task: asyncio.Task[None] | None = None
    done: asyncio.Event = field(default_factory=asyncio.Event)


async def _suggest(turn: Turn, finished: FinishedAnswer, live: LiveTurn) -> None:
    """Ask for follow-up questions, save them with the answer, tell its readers."""
    inp = turn.input
    try:
        async with get_sessionmaker()() as db:
            config = await registry.load(db, inp.provider_id)
        lease = await registry.acquire(config)
        try:
            found = await suggestions.generate(
                inp, lease, finished.text, finished.provenance, turn.clock.now()
            )
        finally:
            with anyio.CancelScope(shield=True):
                await lease.release()
        if not found:
            return
        async with get_sessionmaker()() as db:
            await store.save_suggestions(db, turn.message_id, found)
            await db.commit()
        await live.suggest(found)
    except Exception as exc:  # nobody awaits this task
        log.warning("Suggestions failed: %s", type(exc).__name__)


class TurnManager:
    """Runs turns in the background of the process."""

    def __init__(self) -> None:
        self._running: dict[uuid.UUID, _Running] = {}

    def reset(self) -> None:
        self._running.clear()

    @property
    def active(self) -> int:
        """Answers being written by this process now."""
        return len(self._running)

    def running(self, message_id: uuid.UUID) -> bool:
        return message_id in self._running

    def start(self, turn: Turn, live: LiveTurn) -> None:
        entry = _Running(turn, live)
        self._running[turn.message_id] = entry
        entry.task = asyncio.get_running_loop().create_task(self._run(entry))

    async def _run(self, entry: _Running) -> None:
        try:
            if entry.stop_requested:
                await abort_turn(entry.turn)
            else:
                with anyio.CancelScope() as scope:
                    entry.scope = scope
                    if entry.stop_requested:
                        scope.cancel()
                    await run_turn(entry.turn, entry.live)
        except Exception as exc:  # nobody awaits this task: log, never raise
            log.error("A turn ended abnormally: %s", type(exc).__name__)
        finally:
            with anyio.CancelScope(shield=True):
                await self._ended(entry)

    async def _ended(self, entry: _Running) -> None:
        live = entry.live
        try:
            # The asker's hold of the floor ends with the answer, before it is announced.
            await refresh_floor(live.session_id, live.clock, answer_of=live.asker_id)
        finally:
            live.finish()
            hub.turn_ended(live)
            self._running.pop(entry.turn.message_id, None)
            entry.done.set()
        finished = entry.turn.finished
        if finished is not None and finished.has_material and entry.turn.input.suggestions:
            # After the end of the answer: nobody waits for them, and the floor is free.
            hub.spawn(_suggest(entry.turn, finished, live))

    async def stop(self, message_id: uuid.UUID) -> bool:
        """Stop a running answer and wait (bounded) for it to be closed. False when it is
        not running here."""
        entry = self._running.get(message_id)
        if entry is None:
            return False
        entry.stop_requested = True
        if entry.scope is not None:
            entry.scope.cancel()
        with anyio.move_on_after(STOP_WAIT_SECONDS):
            await entry.done.wait()
        return True

    async def shutdown(self) -> None:
        entries = list(self._running.values())
        for entry in entries:
            entry.stop_requested = True
            if entry.scope is not None:
                entry.scope.cancel()
        with anyio.move_on_after(STOP_WAIT_SECONDS):
            for entry in entries:
                await entry.done.wait()
        for entry in entries:
            if entry.task is not None and not entry.task.done():
                entry.task.cancel()


manager = TurnManager()


async def shutdown() -> None:
    """Application shutdown: running answers are stopped (closed as cancelled, leases
    released), every live stream ends."""
    await manager.shutdown()
    hub.close_all()
    notification_stream.hub.close_all()
    await hub.cancel_tasks()


def reset() -> None:
    """Forget all state (tests, between event loops)."""
    hub.reset()
    notification_stream.hub.reset()
    manager.reset()


def message_payload(message: Any) -> dict[str, Any]:
    """JSON form of a ``MessageOut`` for the ``message`` event."""
    return dict(message.model_dump(mode="json"))
