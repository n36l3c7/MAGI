"""Live channel of chat sessions, and the answers running on the server.

Each API process serves the streams opened on it and runs the answers asked through it.
Processes tell each other what changed with ids only (``magi.casper.bus``) and read the
rest from the database: a listener sees the same whichever process it is connected to,
except that the text of an answer run elsewhere arrives in larger pieces (as it is saved).

- ``Hub``: per session, the connected subscribers (``GET /sessions/{id}/events``), the
  current draft and the running answer. Publishing never waits: each subscriber has its
  own queue, and one that falls ``QUEUE_LIMIT`` frames or ``QUEUE_BYTES_LIMIT`` bytes
  behind is dropped.
- Drafts are kept only while they are typed: in memory, and in an unlogged table
  (``live_drafts``) for the other processes; never logged or audited. They are coalesced:
  a subscriber holds at most one pending draft frame per author, the latest.
- ``LiveTurn``: the sink of a running turn. It fans the turn's events out to the
  asker's own request stream (today's ``phase``/``delta``/... events) and to the
  session's subscribers (``answer.*``). Once the context is assembled, before any text
  exists, it decides for every subscriber whether they may read every document in it
  (the rule ``list_messages`` applies afterwards); a subscriber who may not gets
  ``answer.withheld`` and no text. The documents are the answer's provenance closure:
  its reference items and the provenance of the history answers sent with it. When the
  decision cannot be made, it withholds. For an answer run by another process the same
  object is a mirror, fed from what that process saves (``sync_answer``): every reader is
  filtered here by the same code.
- Whoever connects gets the whole state (``answer.snapshot``: every phase so far, the
  number of passages, the text), filtered as if they had been listening from the start.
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
from collections.abc import Coroutine, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

import anyio
from sqlalchemy import and_, delete, exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar.registry import registry
from magi.casper import api_keys, floor, notification_stream, notify, permissions, standing
from magi.casper.bus import bus, fresh_instance
from magi.casper.clock import Clock, SystemClock
from magi.casper.floor import FREE, FloorState
from magi.casper.live_models import ApiInstance, LiveAnswer, LiveDraft, LivePresence
from magi.casper.models import (
    Attachment,
    ChatSession,
    MemberLevel,
    Message,
    MessageStatus,
    Role,
    SessionMember,
    TeamAccess,
    User,
)
from magi.casper.run_views import StepOut, steps_out, verdicts_out
from magi.casper.schemas import AskerOut, AttachmentOut, MessageOut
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
from magi.orchestrator import attachments, pipeline, queries, runs, store, suggestions
from magi.orchestrator.models import CallStatus, MessageProvenance, SessionVerdict
from magi.orchestrator.pipeline import PreparedContext
from magi.orchestrator.queries import Viewer
from magi.orchestrator.runs import RunState
from magi.orchestrator.turn import FinishedAnswer, Turn, abort_turn, run_turn

log = logging.getLogger(__name__)

# Frames (and bytes) waiting for one subscriber before it is dropped as too slow.
QUEUE_LIMIT = 1000
QUEUE_BYTES_LIMIT = 2 * 1024 * 1024
# How long stop and shutdown wait for a turn to close its answer. The shutdown comes after
# uvicorn's --timeout-graceful-shutdown (Dockerfile): stop_grace_period in compose.yaml has to
# cover both.
STOP_WAIT_SECONDS = 10.0
REMOTE_STOP_POLL_SECONDS = 0.1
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
    # All they hold, refreshed with it: decides which tool calls they see.
    granted: frozenset[str] = frozenset()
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
    def viewer(self) -> Viewer:
        """Who sees the steps and calls of an answer they may read."""
        return Viewer(self.user_id, self.include_shared, permissions=self.granted)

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
    # (author, text).
    draft: tuple[uuid.UUID, str] | None = None
    turn: "LiveTurn | None" = None
    # The floor as last published, and a counter of publications.
    floor: FloorState = FREE
    floor_seq: int = 0
    timer: asyncio.TimerHandle | None = None
    # People listening through other processes.
    remote: list[dict[str, str]] = field(default_factory=list)
    # Subscribers about to be attached: the room is kept for them.
    connecting: int = 0
    # One reading of what the other processes wrote at a time.
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # The last answer of another process whose end was told here.
    followed: uuid.UUID | None = None

    def listeners(self) -> list[Subscriber]:
        return [s for s in self.subscribers if not s.closed]

    def clock(self) -> Clock:
        return self.subscribers[0].clock if self.subscribers else SystemClock()

    def everyone(self) -> list[Subscriber]:
        """Listeners plus the request streams of the running answer."""
        direct = [s for s in self.turn.direct if not s.closed] if self.turn else []
        return self.listeners() + direct

    def presence(self) -> list[dict[str, str]]:
        """Distinct users with an attached stream (until it is detached), through any
        process."""
        people = {p["user_id"]: p for p in self.remote}
        for mine in self.local_presence():
            known = people.get(mine["user_id"])
            if known is None or _rank(Level(mine["level"])) >= _rank(Level(known["level"])):
                people[mine["user_id"]] = mine
        return list(people.values())

    def local_presence(self) -> list[dict[str, str]]:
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
    except the personal documents acknowledged when the session was shared
    (``ChatSession.acknowledged_authors``: the owner's). The asker always may: retrieval used
    their own permissions (unless they listen through a narrower key, ``narrowed``). Once
    the answer has ``ended`` that is no longer about now: as in ``list_messages``, only the
    owner keeps reading what they asked, a participant is checked like anybody else."""
    own = user_id == turn.asker_id and not narrowed
    if own and not ended:
        return True
    # Read now: the session may have passed to somebody else since the answer started.
    row = (
        await db.execute(
            select(ChatSession, Message.created_at, Message.acknowledged_author_ids)
            .join(Message, Message.session_id == ChatSession.id)
            .where(Message.id == turn.message_id)
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if row is None:
        return False
    chat = row.ChatSession
    if own and user_id == chat.owner_id and chat.owned_at(row.created_at):
        return True
    if turn.document_ids is None:  # pragma: no cover - callers decide only once ready
        return False
    hidden = await queries.documents_hidden_from(
        db,
        turn.document_ids,
        Viewer(user_id, include_shared),
        # The answer keeps those it had when the owner was deleted while it was running.
        acknowledged_authors=(*chat.acknowledged_authors, *(row.acknowledged_author_ids or ())),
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


_WAITS = {
    CallStatus.AWAITING_CONFIRMATION.value: ("confirmation_wanted", "confirmation_decided"),
    CallStatus.AWAITING_ANSWER.value: ("question", "question_answered"),
}
_ENDED = frozenset(
    s.value
    for s in (
        CallStatus.DONE,
        CallStatus.FAILED,
        CallStatus.DENIED,
        CallStatus.CANCELLED,
        CallStatus.EFFECT_UNKNOWN,
    )
)


def _run_changes(
    before: RunState | None, after: RunState
) -> list[tuple[str, int, uuid.UUID | None]]:
    """What to tell between two readings of a run: (event, step, call). The first step is
    told once it called a tool: an answer without tools has nothing to tell."""
    known_steps = {s.row.step: s.row.status for s in before.steps} if before else {}
    known = {c.row.id: c.row.status for s in before.steps for c in s.calls} if before else {}
    events: list[tuple[str, int, uuid.UUID | None]] = []
    several = len(after.steps) > 1
    for step in after.steps:
        number = step.row.step
        if number == 1 and not several and not step.calls:
            continue
        told = known_steps.get(number)
        if number == 1 and before is not None and len(before.steps) == 1:
            told = told if before.steps[0].calls else None
        if told != step.row.status:
            events.append(("step", number, None))
        for call in step.calls:
            old, new = known.get(call.row.id), call.row.status
            if old == new:
                continue
            if old is None:
                events.append(("tool_call", number, call.row.id))
            if new in _WAITS:
                events.append((_WAITS[new][0], number, call.row.id))
            elif old in _WAITS:
                events.append((_WAITS[old][1], number, call.row.id))
            if new in _ENDED:
                events.append(("tool_result", number, call.row.id))
    if after.limit is not None and (before is None or before.limit != after.limit):
        events.append(("limit", after.steps[-1].row.step if after.steps else 1, None))
    return events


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
    # The API key the question was asked with, if any, and ``KeyRef.acting``.
    api_key_id: uuid.UUID | None = None
    acting: str | None = None
    # Document of every retrieved passage, once the context is assembled.
    retrieved: tuple[uuid.UUID, ...] = ()
    asker_name: str = ""
    asker_deleted: bool = False
    # When the answer was started: who joins later shows how long it has been running.
    started_at: datetime | None = None
    # The phases so far, as the asker sees them.
    phases: list[dict[str, Any]] = field(default_factory=list)
    # The answer runs in another process: this object only follows it.
    mirror: bool = False
    # Its steps and calls as last told, a counter of readings, and its last verdict told.
    run: RunState | None = None
    run_version: int = 0
    verdict: uuid.UUID | None = None
    _syncing: asyncio.Lock = field(default_factory=asyncio.Lock)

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

    def _asked(self) -> dict[str, Any]:
        """Who asked, known to every reader of the session."""
        asker = asked_by(self.asker_id, store.Person(self.asker_name, self.asker_deleted))
        return {
            "asker_id": str(self.asker_id),
            "asked_by": None if asker is None else asker.model_dump(mode="json"),
            **self.started(),
        }

    def started(self) -> dict[str, Any]:
        """``started_at`` of ``answer.started``, ``answer.snapshot`` and
        ``answer.withheld``: known to every reader, like the question's time."""
        at = self.started_at
        return {
            "started_at": None if at is None else at.isoformat().replace("+00:00", "Z"),
        }

    async def _share(self, **values: object) -> None:
        """Save what the other processes need, then tell them. They show no text before
        ``document_ids`` is there."""
        if self.mirror or not bus.active:
            return
        try:
            async with get_sessionmaker()() as db:
                await db.execute(
                    update(LiveAnswer)
                    .where(LiveAnswer.message_id == self.message_id)
                    .values(**values)
                )
                await db.commit()
        except Exception as exc:
            log.warning("Could not share a running answer: %s", type(exc).__name__)
        self._tell()

    def _tell(self) -> None:
        if not self.mirror:
            bus.send("answer", s=self.session_id, m=self.message_id)

    async def retire(self) -> None:
        """The answer row is closed: the other processes finish their listeners."""
        if self.mirror or not bus.active:
            return
        try:
            async with get_sessionmaker()() as db:
                # Not that of the process that goes on with it.
                await db.execute(
                    delete(LiveAnswer).where(
                        LiveAnswer.message_id == self.message_id,
                        LiveAnswer.instance_id == bus.id,
                    )
                )
                await db.commit()
        except Exception as exc:  # swept later
            log.warning("Could not retire a running answer: %s", type(exc).__name__)
        self._tell()
        # A next answer may have started elsewhere while this one was being closed.
        self.hub.spawn(sync_answer(self.session_id))

    async def context_ready(self, prepared: PreparedContext) -> None:
        # The provenance closure, not the items alone: history answers sent with the
        # request carry the text of their own sources.
        await self.set_context(
            tuple(sorted(prepared.provenance, key=str)),
            tuple(p.document_id for p in prepared.retrieval.retrieved),
        )
        await self._share(document_ids=list(self.document_ids or ()), retrieved=self.retrieved)

    async def set_context(
        self, document_ids: tuple[uuid.UUID, ...], retrieved: tuple[uuid.UUID, ...]
    ) -> None:
        self.retrieved = retrieved
        self.document_ids = document_ids
        # Subscribers connecting from now on decide for themselves before attaching.
        pending = [s for s in self._listeners() if self.message_id not in s.decisions]
        decided = await _decide_many(self, pending)
        for sub in pending:
            if self.message_id in sub.decisions:  # a heartbeat check decided meanwhile
                continue
            allowed = decided.get(sub, False)
            sub.decisions[self.message_id] = allowed
            if not allowed:
                self._answer("answer.withheld", self.started(), [sub])

    async def publish(self, event: str, data: dict[str, Any]) -> None:
        if event == "phase":
            self.phase = str(data.get("phase"))
            self.phases.append(data)
            self._direct(event, data)
            # Whoever attaches meanwhile finds this phase in their snapshot.
            listeners = self._listeners()
            shown = await self._shown(data, listeners, self._readers())
            for sub in listeners:
                self._answer("answer.phase", shown[sub], [sub])
            await self._share(phases=self.phases)
        elif event == "delta":
            self.parts.append(str(data["text"]))
            self._direct(event, data)
            self._answer("answer.delta", {"text": data["text"]}, self._readers())
        elif event == "reset":
            self.parts.clear()
            self._direct(event, data)
            self._answer("answer.reset", {}, self._readers())
        elif event == "saved":
            self._tell()
        elif event == "run":
            await self.sync_run()
            self._tell()
        elif event == "closed":
            self.grounding = data.get("grounding")
            await self.sync_run()
        elif event in ("done", "error"):
            self.status = "complete" if event == "done" else "error"
            self.terminal = (event, data)

    async def _shown(
        self, data: dict[str, Any], subs: Sequence[Subscriber], readers: Sequence[Subscriber]
    ) -> dict[Subscriber, dict[str, Any]]:
        """A phase as each of ``subs`` may see it, live or on connecting later. ``readers``
        are those already known to be allowed to read the answer."""
        # How many passages the search found is the asker's to know at once; the other
        # readers get, once it is decided that they may read the answer, the number of
        # those from documents they may read themselves.
        plain = {k: v for k, v in data.items() if k != "retrieved_count"}
        if data.get("excluded"):
            visible = await _visible_excluded(
                list(data["excluded"]), [s for s in subs if not self._own(s)]
            )
            return {
                s: data if self._own(s) else {**plain, "excluded": visible.get(s, [])} for s in subs
            }
        if data.get("phase") == "balthasar":
            counts = await _visible_retrieved(self, readers)
            return {
                s: {**plain, **({"retrieved_count": counts[s]} if s in counts else {})}
                for s in subs
            }
        return {s: data if self._own(s) else plain for s in subs}

    async def history_for(self, sub: Subscriber, allowed: bool | None) -> list[dict[str, Any]]:
        """The phases so far, as ``sub`` would have received them from the start."""
        readers = [sub] if allowed else []
        return [(await self._shown(data, [sub], readers))[sub] for data in list(self.phases)]

    # steps and tool calls

    async def sync_run(self) -> None:
        """Tell what changed in the steps and calls since the last time, to each reader as
        they may see it. The documents behind the new state come first: whoever may not read
        one of them any more gets nothing from here on. Raises when they cannot be read:
        nothing may be written then."""
        async with self._syncing:
            async with get_sessionmaker()() as db:
                state = (await runs.load(db, [self.message_id])).get(self.message_id)
                # After the state: the documents behind it are recorded with it.
                # access: internal — ids only: they decide who may read the answer
                found = await db.execute(
                    select(MessageProvenance.document_id).where(
                        MessageProvenance.message_id == self.message_id
                    )
                )
                documents = set(found.scalars())
                verdict = (
                    await db.execute(
                        select(SessionVerdict)
                        .where(SessionVerdict.message_id == self.message_id)
                        .order_by(SessionVerdict.created_at.desc(), SessionVerdict.id)
                        .limit(1)
                    )
                ).scalar_one_or_none()
                stands = await runs.current_verdict(db, self.session_id)
            if state is None:
                return
            await self.grow(documents)
            before, self.run = self.run, state
            changed = _run_changes(before, state)
            new_verdict = verdict is not None and verdict.id != self.verdict
            if verdict is not None:
                self.verdict = verdict.id
            self.run_version += 1
            if not changed and not new_verdict:
                return
            current = verdict is not None and stands is not None and stands.id == verdict.id
            await self._tell_run(state, changed, verdict if new_verdict else None, current)

    async def _tell_run(
        self,
        state: RunState,
        changed: list[tuple[str, int, uuid.UUID | None]],
        verdict: SessionVerdict | None,
        current: bool,
    ) -> None:
        views: dict[Viewer, list[StepOut]] = {}
        subs = [*self.direct, *self._readers()]
        viewers = {sub: sub.viewer for sub in subs}
        async with get_sessionmaker()() as db:
            for viewer in viewers.values():
                if viewer not in views:
                    views[viewer] = (await steps_out(db, [state], viewer, results=False))[0]
            shown = None if verdict is None else (await verdicts_out(db, [verdict]))[0]
        direct = set(self.direct)
        for sub in subs:
            # Decided again while the views were read: it may have lost the answer.
            if sub not in direct and sub.decisions.get(self.message_id) is not True:
                continue
            steps = {s.step: s for s in views[viewers[sub]]}
            for event, number, call_id in changed:
                step = steps[number]
                data: dict[str, Any]
                if event == "limit":
                    data = {"step": number, "limit": state.limit}
                elif call_id is None:
                    data = {"step": step.model_dump(mode="json", exclude={"calls"})}
                else:
                    call = next(c for c in step.calls if c.id == call_id)
                    data = {"call": call.model_dump(mode="json", exclude={"result", "result_view"})}
                self._offer_run(sub, event, data, sub in direct)
            if shown is not None:
                data = {"verdict": shown.model_dump(mode="json"), "current": current}
                self._offer_run(sub, "verdict", data, sub in direct)

    def _offer_run(self, sub: Subscriber, event: str, data: dict[str, Any], direct: bool) -> None:
        if direct:
            sub.offer(sse_event(event, data))
        else:
            self._answer(f"answer.{event}", data, [sub])

    async def grow(self, document_ids: Iterable[uuid.UUID]) -> None:
        """Tools found more documents: every listener is decided again, before anything made
        from them is told or written."""
        if self.document_ids is None or set(document_ids) <= set(self.document_ids):
            return
        grown = set(document_ids) | set(self.document_ids)
        self.document_ids = tuple(sorted(grown, key=str))
        listeners = [s for s in self._listeners() if self.message_id in s.decisions]
        decided = await _decide_many(self, listeners)
        for sub in listeners:
            if sub.decisions.get(self.message_id) is True and not decided.get(sub, False):
                sub.decisions[self.message_id] = False
                self._answer("answer.withheld", self.started(), [sub])

    async def steps_for(self, sub: Subscriber, allowed: bool | None) -> list[dict[str, Any]]:
        """The steps so far, for whoever connects now."""
        run = self.run
        if not allowed or run is None:
            return []
        if len(run.steps) == 1 and not run.steps[0].calls:  # nothing to tell yet
            return []
        async with get_sessionmaker()() as db:
            steps = (await steps_out(db, [run], sub.viewer, results=False))[0]
        return [
            s.model_dump(mode="json", exclude={"calls": {"__all__": {"result", "result_view"}}})
            for s in steps
        ]

    def snapshot(
        self,
        allowed: bool | None,
        phases: list[dict[str, Any]],
        steps: list[dict[str, Any]] | None = None,
    ) -> bytes:
        """What a subscriber connecting now gets: everything so far (``phases`` filtered
        for them), or the withholding."""
        state = {
            "message_id": str(self.message_id),
            **self._asked(),
            "phase": self.phase,
            "phases": phases,
        }
        if allowed is False:
            return sse_event("answer.withheld", state)
        counts = [p["retrieved_count"] for p in phases if "retrieved_count" in p]
        return sse_event(
            "answer.snapshot",
            {
                **state,
                "retrieved_count": counts[-1] if counts else None,
                # Before the decision there is no text yet.
                "text": self.text if allowed else "",
                "steps": (steps or []) if allowed else [],
                "limit": self.run.limit if allowed and self.run is not None else None,
            },
        )

    async def suggest(self, suggestions: Sequence[str]) -> None:
        """Suggestions of the ended answer, for whoever may read it now: decided again,
        because access may have changed since the answer was streamed."""
        listeners = [s for s in self._listeners() if s.decisions.get(self.message_id) is not False]
        allowed = await _decide_many(self, listeners, ended=True)
        self._answer(
            "answer.suggestions",
            {"suggestions": list(suggestions)},
            [s for s in listeners if allowed.get(s) is True],
        )
        if not self.mirror:
            bus.send("suggestions", s=self.session_id, m=self.message_id)

    def leave(self) -> None:
        """The answer goes on in another process, or after a restart: request streams end,
        and nobody is told that it is over."""
        for sub in self.direct:
            sub.end()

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
        if room.subscribers or room.connecting:
            return
        if room.turn is not None and not room.turn.mirror:
            return
        if room.draft is not None and not bus.active:  # nowhere else to find it again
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
        phases: list[dict[str, Any]] | None = None,
        steps: list[dict[str, Any]] | None = None,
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
        self._presence_moved(room)
        sub.offer(sse_event("floor", state.payload()))
        if room.draft is not None:
            author, text = room.draft
            if author == state.holder_id and author != sub.user_id:
                sub.offer(sse_event("draft", {"author_id": str(author), "text": text}))
        if turn is not None:
            sub.offer(turn.snapshot(allowed, phases or [], steps))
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
            self._presence_moved(room)
        self._collect(room)

    def _presence_moved(self, room: Room) -> None:
        """The people listening here changed: the other processes are told."""
        if bus.active:
            self.spawn(share_presence(room.session_id))

    def set_remote_presence(self, session_id: uuid.UUID, people: list[dict[str, str]]) -> None:
        room = self.rooms.get(session_id)
        if room is not None:
            before = room.presence()
            room.remote = people
            self._publish_presence(room, before)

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
            self._presence_moved(room)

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

    def floor_changed(
        self, session_id: uuid.UUID, state: FloorState, clock: Clock, *, relay: bool = True
    ) -> None:
        """Publish the floor if it changed; a draft of anyone but the holder is dropped.
        Schedules the publication of its lapse. ``relay``: this process changed it, and
        tells the others."""
        if relay:
            bus.send("floor", s=session_id)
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
        """After ``floor_changed``, which tells the other processes."""
        room = self.room(session_id)
        room.draft = (author, text) if text else None
        self._publish_draft(session_id, author, text)
        self._collect(room)

    def clear_draft(self, session_id: uuid.UUID, author: uuid.UUID) -> None:
        bus.send("floor", s=session_id)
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
        # A resumed answer is told from the start: who may read it is decided again.
        for sub in room.listeners():
            sub.decisions.pop(live.message_id, None)
        for sub in live.direct:
            self._recheck_if_moved(sub)
        if room.draft is not None:
            self._drop_draft(room)
        self.floor_changed(live.session_id, state, live.clock, relay=False)
        self.publish(live.session_id, sse_event("message", {"message": message}))
        self.publish(
            live.session_id,
            sse_event(
                "answer.started",
                {"message_id": str(live.message_id), **live._asked()},
            ),
        )
        live._tell()

    def turn_ended(self, live: LiveTurn) -> None:
        room = self.rooms.get(live.session_id)
        if room is not None and room.turn is live:
            room.turn = None
            self._collect(room)

    # access changes

    # ``relay`` is False when another process reported the change.

    def session_changed(self, session_id: uuid.UUID, *, members: bool, relay: bool = True) -> None:
        """Called by the session routes after commit. Membership or sharing changes
        re-check every subscriber at once (best effort: the heartbeat check is the
        guarantee) and re-evaluate the floor. A subscriber whose access check ran before
        this call and who attaches after it is checked again (``mark``)."""
        if relay:
            bus.send("session", s=session_id, members=members)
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

    def recheck_user(self, user_id: uuid.UUID, *, relay: bool = True) -> None:
        """The account, role or login sessions of a user changed (after commit): check
        their streams now and whether they may still ask in a running answer."""
        if relay:
            bus.send("user", u=user_id)
        self._bump()
        notification_stream.hub.recheck(user_id)
        for room in list(self.rooms.values()):
            for sub in room.everyone():
                if sub.user_id == user_id:
                    self.spawn(check(sub))
            if room.turn is not None and room.turn.asker_id == user_id:
                self.spawn(enforce_asker(room.session_id))

    def recheck_all(self, *, relay: bool = True) -> None:
        """Permissions of a role changed (after commit): check every stream now, and
        every running answer's asker."""
        if relay:
            bus.send("all")
        self._bump()
        notification_stream.hub.recheck()
        for room in list(self.rooms.values()):
            for sub in room.everyone():
                self.spawn(check(sub))
            if room.turn is not None:
                self.spawn(enforce_asker(room.session_id))

    def recheck_answers(self, *, relay: bool = True) -> None:
        """Visibility or providers of documents or collections changed (after commit):
        check the listeners of every running answer, whose decision may change."""
        if relay:
            bus.send("answers")
        self._bump()
        for room in list(self.rooms.values()):
            if room.turn is not None:
                for sub in room.listeners():
                    self.spawn(check(sub))

    def session_deleted(self, session_id: uuid.UUID, *, relay: bool = True) -> None:
        if relay:
            bus.send("deleted", s=session_id)
        room = self.rooms.get(session_id)
        if room is None:
            return
        for sub in room.everyone():
            sub.revoke()
        if room.turn is not None and not room.turn.mirror:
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
    granted: frozenset[str]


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
    return _Standing(level, permissions.DOCUMENTS_READ_SHARED in granted, granted)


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
    sub.include_shared, sub.granted = standing.include_shared, standing.granted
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
                turn._answer("answer.withheld", turn.started(), [sub])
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
            changed = False
            if answer_of is not None and chat.floor_expires_at is None:
                changed = floor.release(chat, answer_of)
            streaming = await store.has_streaming(db, session_id)
            state = await floor.current(db, chat, clock.now(), streaming=streaming)
            if state.holder_id is None:
                changed = floor.clear(chat) or changed
                await save_draft(db, session_id, None, "")
            await db.commit()
    except Exception as exc:
        log.warning("Could not refresh the floor: %s", type(exc).__name__)
        return
    # Every process times the lapse on its own: only the one that wrote it tells.
    hub.floor_changed(session_id, state, clock, relay=changed)


async def connect(db: AsyncSession, chat: ChatSession, sub: Subscriber) -> None:
    """Attach an events subscriber with its connection frames. The running answer is
    decided for it before it is attached, so it never gets text it may not read."""
    room = hub.room(chat.id)
    room.connecting += 1
    try:
        if bus.active:
            # What the other processes know of this session: not followed while nobody
            # listened here.
            await sync_floor(chat.id)
            await sync_presence(chat.id)
            await sync_answer(chat.id)
        await _connect(db, chat, sub, room)
    finally:
        room.connecting -= 1
        hub._collect(room)


async def _connect(db: AsyncSession, chat: ChatSession, sub: Subscriber, room: Room) -> None:
    turn: LiveTurn | None = None
    allowed: bool | None = None
    state = FREE
    phases: list[dict[str, Any]] = []
    steps: list[dict[str, Any]] = []
    seq = room.floor_seq
    for _ in range(5):
        turn = room.turn
        known = len(turn.phases) if turn is not None else 0
        version = turn.run_version if turn is not None else 0
        documents = turn.document_ids if turn is not None else None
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
        phases = await turn.history_for(sub, allowed) if turn is not None else []
        steps = await turn.steps_for(sub, allowed) if turn is not None else []
        if room.turn is turn and (
            turn is None
            or (
                turn.document_ids == documents
                and len(turn.phases) == known
                and turn.run_version == version
            )
        ):
            break
    else:
        turn = room.turn
        phases, steps = [], []
        allowed = False if turn is not None and turn.document_ids is not None else None
    if room.floor_seq != seq:
        state = room.floor
    # Counted and attached in one step (no await between): concurrent connections of
    # the same user cannot both slip under the cap.
    if sub.kind is Kind.EVENTS and hub.live_streams(sub.user_id) >= (
        get_settings().live_max_streams_per_user
    ):
        raise TooManyStreams
    hub.attach(sub, state, turn, allowed, phases, steps)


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
        if turn.acting is not None:
            granted = await api_keys.acting_permissions(db, caller, turn.acting) or frozenset()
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
    if live is None or live.mirror:  # the process that runs it checks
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
                inp,
                lease,
                finished.text,
                finished.provenance,
                turn.clock.now(),
                finished.attachments,
                finished.calls,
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


async def _tell_finished(message_id: uuid.UUID) -> None:
    """Notify the people of a session a playbook started that its answer ended."""
    try:
        async with get_sessionmaker()() as db:
            await notify.run_finished(db, message_id=message_id)
            await db.commit()
    except Exception as exc:  # nobody awaits this task
        log.warning("Notification of an ended run not recorded: %s", type(exc).__name__)


class TurnManager:
    """Runs turns in the background of the process."""

    def __init__(self) -> None:
        self._running: dict[uuid.UUID, _Running] = {}

    def reset(self) -> None:
        self._running.clear()
        store.running_here.clear()

    @property
    def active(self) -> int:
        """Answers being written by this process now."""
        return len(self._running)

    def running(self, message_id: uuid.UUID) -> bool:
        return message_id in self._running

    def start(self, turn: Turn, live: LiveTurn) -> None:
        entry = _Running(turn, live)
        self._running[turn.message_id] = entry
        store.running_here.add(turn.message_id)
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
        if entry.turn.left:
            live.leave()
            hub.turn_ended(live)
            self._running.pop(entry.turn.message_id, None)
            store.running_here.discard(entry.turn.message_id)
            entry.done.set()
            await live.retire()
            return
        try:
            # The asker's hold of the floor ends with the answer, before it is announced.
            await refresh_floor(live.session_id, live.clock, answer_of=live.asker_id)
        finally:
            live.finish()
            hub.turn_ended(live)
            self._running.pop(entry.turn.message_id, None)
            store.running_here.discard(entry.turn.message_id)
            entry.done.set()
            if live.acting is not None:  # a playbook asked: nobody was watching
                hub.spawn(_tell_finished(live.message_id))
            await live.retire()
        finished = entry.turn.finished
        if finished is not None and finished.has_material and entry.turn.input.suggestions:
            # After the end of the answer: nobody waits for them, and the floor is free.
            hub.spawn(_suggest(entry.turn, finished, live))

    async def stop(self, message_id: uuid.UUID) -> bool:
        """Stop an answer running in this process and wait (bounded) for it to be closed.
        False when it is not running here."""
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
        """The process stops: running answers are left to be resumed (``casper.run_recovery``).
        One that somebody is stopping ends."""
        entries = list(self._running.values())
        for entry in entries:
            entry.turn.suspended = not entry.stop_requested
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
    """Application shutdown: running answers are left to be resumed, their leases released;
    every live stream ends."""
    await manager.shutdown()
    hub.close_all()
    notification_stream.hub.close_all()
    await hub.cancel_tasks()


def reset() -> None:
    """Forget all state (tests, between event loops)."""
    hub.reset()
    notification_stream.hub.reset()
    manager.reset()


def asked_by(user_id: uuid.UUID | None, person: store.Person | None) -> AskerOut | None:
    if user_id is None:
        return None
    person = person or store.Person()
    return AskerOut(id=user_id, display_name=person.display_name, deleted=person.deleted)


def question_payload(
    question: Message, person: store.Person, attached: Sequence[Attachment] = ()
) -> dict[str, Any]:
    """JSON form of a question for the ``message`` event."""
    out = MessageOut.model_validate(question).model_copy(
        update={
            "author_display_name": person.display_name,
            "author_deleted": person.deleted,
            "asked_by": asked_by(question.author_id, person),
            "attachments": [AttachmentOut.model_validate(a) for a in attached],
        }
    )
    return dict(out.model_dump(mode="json"))


# --- the other processes -------------------------------------------------------------


async def save_started(
    db: AsyncSession,
    *,
    message_id: uuid.UUID,
    session_id: uuid.UUID,
    asker_id: uuid.UUID,
    owner_id: uuid.UUID,
    api_key_id: uuid.UUID | None,
) -> None:
    """Record, with the question, that this process runs the answer. The draft it was
    typed as is gone. The caller commits."""
    if not bus.active:
        return
    # Of the process that wrote it before, when it is resumed.
    await db.execute(delete(LiveAnswer).where(LiveAnswer.message_id == message_id))
    db.add(
        LiveAnswer(
            message_id=message_id,
            session_id=session_id,
            instance_id=bus.id,
            asker_id=asker_id,
            owner_id=owner_id,
            api_key_id=api_key_id,
            phases=[],
            retrieved=[],
        )
    )
    await save_draft(db, session_id, None, "")


async def save_draft(
    db: AsyncSession, session_id: uuid.UUID, author: uuid.UUID | None, text: str
) -> None:
    """Keep the draft of the floor holder for the other processes; no ``text`` drops it
    (of ``author``, or of anybody). Under the session row lock; the caller commits."""
    if not bus.active:
        return
    if text and author is not None:
        row = insert(LiveDraft).values(session_id=session_id, author_id=author, text=text)
        await db.execute(
            row.on_conflict_do_update(
                index_elements=[LiveDraft.session_id], set_={"author_id": author, "text": text}
            )
        )
        return
    stmt = delete(LiveDraft).where(LiveDraft.session_id == session_id)
    await db.execute(stmt if author is None else stmt.where(LiveDraft.author_id == author))


async def drop_others_drafts(db: AsyncSession, session_id: uuid.UUID, holder: uuid.UUID) -> None:
    """Forget what anybody but the new ``holder`` of the floor was typing. In the
    transaction that gives it to them."""
    await db.execute(
        delete(LiveDraft).where(LiveDraft.session_id == session_id, LiveDraft.author_id != holder)
    )


async def drop_lost_drafts(db: AsyncSession, chat: ChatSession) -> None:
    """Forget what somebody was typing in ``chat`` once they may not ask in it any more.
    In the transaction that removes them, under the session row lock."""
    await db.flush()
    writer = exists().where(
        SessionMember.session_id == chat.id,
        SessionMember.user_id == LiveDraft.author_id,
        SessionMember.level == MemberLevel.WRITE.value,
    )
    if chat.team_access != TeamAccess.WRITE.value:
        await db.execute(
            delete(LiveDraft).where(
                LiveDraft.session_id == chat.id, LiveDraft.author_id != chat.owner_id, ~writer
            )
        )


async def share_presence(session_id: uuid.UUID) -> None:
    """Write who listens to a session here, and tell the others."""
    if not bus.active:
        return
    try:
        async with get_sessionmaker()() as db:
            # One writer per process and session; the last one writes the latest state.
            await db.execute(
                select(func.pg_advisory_xact_lock(func.hashtext(f"{bus.id}:{session_id}")))
            )
            room = hub.rooms.get(session_id)
            people = room.local_presence() if room is not None else []
            await db.execute(
                delete(LivePresence).where(
                    LivePresence.instance_id == bus.id, LivePresence.session_id == session_id
                )
            )
            for person in people:
                db.add(
                    LivePresence(
                        instance_id=bus.id,
                        session_id=session_id,
                        user_id=uuid.UUID(person["user_id"]),
                        level=person["level"],
                    )
                )
            await db.commit()
    except Exception as exc:  # the session may be gone; the next resync writes it again
        log.info("Could not share who is listening: %s", type(exc).__name__)
        return
    bus.send("presence", s=session_id)


async def sync_presence(session_id: uuid.UUID) -> None:
    async with get_sessionmaker()() as db:
        rows = await db.execute(
            select(LivePresence.user_id, User.display_name, LivePresence.level)
            .join(User, User.id == LivePresence.user_id)
            .join(ApiInstance, ApiInstance.id == LivePresence.instance_id)
            .where(
                LivePresence.session_id == session_id,
                LivePresence.instance_id != bus.id,
                fresh_instance(),
            )
            .order_by(User.display_name, LivePresence.user_id)
        )
        best: dict[uuid.UUID, dict[str, str]] = {}
        for user_id, name, level in rows.all():
            known = best.get(user_id)
            if known is None or _rank(Level(level)) > _rank(Level(known["level"])):
                best[user_id] = {
                    "user_id": str(user_id),
                    "display_name": name,
                    "level": level,
                }
    hub.set_remote_presence(session_id, list(best.values()))


async def sync_floor(session_id: uuid.UUID) -> None:
    """Read the floor and the draft again, after another process changed them."""
    room = hub.rooms.get(session_id)
    if room is None:
        return
    clock = room.clock()
    async with room.lock:
        for _ in range(3):
            seq = room.floor_seq
            async with get_sessionmaker()() as db:
                chat = await db.get(ChatSession, session_id)
                if chat is None:
                    return
                streaming = await store.has_streaming(db, session_id)
                state = await floor.current(db, chat, clock.now(), streaming=streaming)
                # Only the holder's: a draft left by anybody else is not shown.
                text = (
                    await db.execute(
                        select(LiveDraft.text).where(
                            LiveDraft.session_id == session_id,
                            LiveDraft.author_id == state.holder_id,
                        )
                    )
                ).scalar_one_or_none()
            if room.floor_seq == seq:  # else it changed here meanwhile
                break
        else:
            return
        hub.floor_changed(session_id, state, clock, relay=False)
        if hub.rooms.get(session_id) is not room or state.holder_id is None:
            return
        shown = room.draft[1] if room.draft is not None else ""
        if (text or "") != shown:
            hub.set_draft(session_id, state.holder_id, text or "")


async def sync_answer(session_id: uuid.UUID, ended: uuid.UUID | None = None) -> None:
    """Follow the answer another process is writing in a session somebody listens to here:
    feed what it saved since the last time to a mirror ``LiveTurn``, which filters it for
    every listener. ``ended`` is an answer reported by its process: it is shown even when
    it was closed before this process read it."""
    room = hub.rooms.get(session_id)
    if not bus.active or room is None:
        return
    async with room.lock:
        mirror = room.turn
        if mirror is not None:
            if not mirror.mirror or await _follow(mirror):
                return
        if ended == room.followed:
            ended = None
        async with get_sessionmaker()() as db:
            question = await _remote_question(db, session_id, ended)
            if question is None:
                return
            answer, asked = question
            asker_id = answer.run_by_id or asked.author_id
            people = await store.people_of(db, [asked.author_id, asker_id])
            attached = (await attachments.of_questions(db, [asked.id])).get(asked.id, [])
            chat = await db.get(ChatSession, session_id)
            if chat is None or asker_id is None:
                return
            state = await floor.current(db, chat, room.clock().now(), streaming=True)
        if room.turn is not None or hub.rooms.get(session_id) is not room:
            return  # an answer started here meanwhile
        person = people.get(asker_id, store.Person())
        author = people.get(asked.author_id, store.Person())
        started = LiveTurn(
            hub=hub,
            session_id=session_id,
            message_id=answer.id,
            asker_id=asker_id,
            asker_name=person.display_name,
            asker_deleted=person.deleted,
            started_at=answer.created_at,
            owner_id=chat.owner_id,
            clock=room.clock(),
            mirror=True,
        )
        hub.turn_started(started, question_payload(asked, author, attached), state)
        await _follow(started)


async def _remote_question(
    db: AsyncSession, session_id: uuid.UUID, ended: uuid.UUID | None
) -> tuple[Message, Message] | None:
    """(answer, its question) of the answer running in another process, or of ``ended``."""
    running = and_(
        Message.status == MessageStatus.STREAMING.value,
        exists().where(LiveAnswer.message_id == Message.id, LiveAnswer.instance_id != bus.id),
    )
    answer = (
        await db.execute(
            select(Message)
            .where(
                Message.session_id == session_id,
                Message.role == "assistant",
                or_(running, Message.id == ended) if ended is not None else running,
            )
            .order_by(Message.seq.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if answer is None:
        return None
    asked = (
        await db.execute(
            select(Message).where(Message.session_id == session_id, Message.seq == answer.seq - 1)
        )
    ).scalar_one_or_none()
    return None if asked is None else (answer, asked)


async def _follow(turn: LiveTurn) -> bool:
    """Feed a mirror with what was saved since the last time. False once the answer has
    ended (its listeners are told)."""
    # access: internal — ids only: they decide who may read the answer
    behind = (
        select(func.array_agg(MessageProvenance.document_id))
        .where(MessageProvenance.message_id == Message.id)
        .scalar_subquery()
        .label("behind")
    )
    async with get_sessionmaker()() as db:
        # One statement: the text is never newer than the documents that decide on it.
        row = (
            await db.execute(
                select(
                    Message.status,
                    Message.content,
                    Message.error_kind,
                    Message.grounding,
                    LiveAnswer.phases,
                    LiveAnswer.document_ids,
                    LiveAnswer.retrieved,
                    behind,
                )
                .outerjoin(LiveAnswer, LiveAnswer.message_id == Message.id)
                .where(Message.id == turn.message_id)
            )
        ).first()
        documents = None
        # Known once the context is assembled; from then on they are the recorded ones, which
        # tools add to while the answer is written.
        if row is not None and (
            row.document_ids is not None or row.status != MessageStatus.STREAMING.value
        ):
            documents = list(row.behind or ())
    if row is None:  # deleted with its session
        hub.turn_ended(turn)
        return False
    if row.phases is not None and len(row.phases) < len(turn.phases):
        # Another process resumed it: its phases start again.
        turn.phases = []
    for data in (row.phases or [])[len(turn.phases) :]:
        if data.get("phase") == "balthasar" and turn.document_ids is None:
            if documents is None:
                return True
            await turn.set_context(tuple(documents), tuple(row.retrieved or ()))
        await turn.publish("phase", data)
    if documents is not None and turn.document_ids is None:
        await turn.set_context(tuple(documents), tuple(row.retrieved or ()))
    if documents is not None:
        await turn.grow(documents)
        await turn.sync_run()
    if turn.document_ids is not None and row.content != turn.text:
        if not row.content.startswith(turn.text):
            await turn.publish("reset", {})
        if added := row.content[len(turn.text) :]:
            await turn.publish("delta", {"text": added})
    if row.status == MessageStatus.STREAMING.value:
        return True
    await turn.publish("closed", {"grounding": row.grounding})
    if row.status == MessageStatus.COMPLETE.value:
        await turn.publish("done", {})
    elif row.status == MessageStatus.ERROR.value:
        await turn.publish("error", {"kind": row.error_kind or "internal"})
    if (room := hub.rooms.get(turn.session_id)) is not None:
        room.followed = turn.message_id
    # When listeners learn that the answer ended, the floor is free.
    await refresh_floor(turn.session_id, turn.clock)
    turn.finish()
    hub.turn_ended(turn)
    return False


def call_decided(call_id: uuid.UUID) -> None:
    """Somebody decided on a waiting call (after commit): the run goes on at once, wherever
    it runs."""
    runs.wake(call_id)
    bus.send("call", c=call_id)


async def _remote_suggestions(session_id: uuid.UUID, message_id: uuid.UUID) -> None:
    room = hub.rooms.get(session_id)
    if room is None or not room.subscribers:
        return
    async with get_sessionmaker()() as db:
        row = (
            await db.execute(
                select(Message.suggestions, ChatSession)
                .join(ChatSession, ChatSession.id == Message.session_id)
                .where(Message.id == message_id, Message.session_id == session_id)
            )
        ).first()
        asker = (await store.answer_askers(db, [message_id])).get(message_id)
        # access: internal — ids only: they decide who may read the suggestions
        documents = (
            await db.execute(
                select(MessageProvenance.document_id).where(
                    MessageProvenance.message_id == message_id
                )
            )
        ).scalars()
        ids = tuple(documents)
    if row is None or not row.suggestions or asker is None:
        return
    answer = LiveTurn(
        hub=hub,
        session_id=session_id,
        message_id=message_id,
        asker_id=asker,
        owner_id=row.ChatSession.owner_id,
        clock=room.clock(),
        document_ids=ids,
        mirror=True,
    )
    await answer.suggest(row.suggestions)


async def stop_answer(message_id: uuid.UUID) -> bool:
    """Stop a running answer wherever it runs, and wait (bounded) for it to be closed.
    One that waits to be resumed ends too. False when it is not running. The request is recorded
    first: when its process is gone without a word, the answer is closed as soon as that is
    known, and nothing more of it is made (``store.StopRequested``)."""
    try:
        async with get_sessionmaker()() as db:
            stored = await store.request_stop(db, message_id, SystemClock().now())
            await db.commit()
    except Exception as exc:  # this process can still stop what it runs
        if not manager.running(message_id):
            raise
        log.warning("Could not record that an answer was stopped: %s", type(exc).__name__)
        stored = False
    if await manager.stop(message_id):
        return True
    if await _stop_lost(message_id):
        return True
    if not bus.active:
        return stored

    async def running() -> bool:
        async with get_sessionmaker()() as db:
            found = await db.execute(
                select(LiveAnswer.message_id)
                .join(Message, Message.id == LiveAnswer.message_id)
                .join(ApiInstance, ApiInstance.id == LiveAnswer.instance_id)
                .where(
                    LiveAnswer.message_id == message_id,
                    Message.status == MessageStatus.STREAMING.value,
                    fresh_instance(),
                )
            )
            return found.first() is not None

    if not await running():
        return stored
    bus.send("stop", m=message_id)
    with anyio.move_on_after(STOP_WAIT_SECONDS):
        while True:
            if not await running():
                break
            await asyncio.sleep(REMOTE_STOP_POLL_SECONDS)
    return True


async def _stop_lost(message_id: uuid.UUID) -> bool:
    """Close an answer whose process is gone, before it is resumed."""
    now = SystemClock().now()
    cutoff = now - timedelta(seconds=get_settings().chat_stream_stale_seconds)
    async with get_sessionmaker()() as db:
        closed = await store.close_lost(db, [message_id], now=now, cutoff=cutoff)
        await db.commit()
    if not closed:
        return False
    await answer_closed(message_id, SystemClock())
    return True


async def answer_closed(message_id: uuid.UUID, clock: Clock) -> None:
    """An answer nobody wrote any more was closed: its floor is given back, and whoever looks
    at the session reads it again."""
    async with get_sessionmaker()() as db:
        session_id = await db.scalar(select(Message.session_id).where(Message.id == message_id))
    if session_id is None:
        return
    await refresh_floor(session_id, clock)
    hub.session_changed(session_id, members=False)
    bus.send("answer", s=session_id, m=message_id)


async def stop_answers_of(user_id: uuid.UUID, now: datetime) -> None:
    """Stop every answer running for ``user_id``; the ones a crashed process left are
    closed once they are stale."""
    async with get_sessionmaker()() as db:
        ids = await store.user_streaming(db, user_id)
    for message_id in ids:
        await stop_answer(message_id)
    async with get_sessionmaker()() as db:
        cutoff = now - timedelta(seconds=get_settings().chat_stream_stale_seconds)
        await store.close_lost(db, ids, now=now, cutoff=cutoff)
        await db.commit()


async def _on_message(kind: str, data: dict[str, Any]) -> None:
    """What another process reports. Ids only: everything shown is read again here."""
    session_id = uuid.UUID(data["s"]) if "s" in data else None
    if kind == "session" and session_id is not None:
        members = bool(data["members"])
        hub.session_changed(session_id, members=members, relay=False)
        if members:
            await enforce_asker(session_id)
    elif kind == "deleted" and session_id is not None:
        hub.session_deleted(session_id, relay=False)
    elif kind == "user":
        hub.recheck_user(uuid.UUID(data["u"]), relay=False)
    elif kind == "all":
        hub.recheck_all(relay=False)
    elif kind == "answers":
        hub.recheck_answers(relay=False)
    elif kind == "floor" and session_id is not None:
        await sync_floor(session_id)
    elif kind == "presence" and session_id is not None:
        await sync_presence(session_id)
    elif kind == "answer" and session_id is not None:
        await sync_answer(session_id, uuid.UUID(data["m"]))
    elif kind == "suggestions" and session_id is not None:
        await _remote_suggestions(session_id, uuid.UUID(data["m"]))
    elif kind == "stop":
        # Not awaited: closing the answer takes a while, and other messages wait.
        hub.spawn(manager.stop(uuid.UUID(data["m"])))
    elif kind == "call":
        runs.wake(uuid.UUID(data["c"]))
    elif kind == "notifications" and data["c"] in notification_stream.CHANGES:
        notification_stream.hub.publish(
            uuid.UUID(data["u"]), data["c"], [uuid.UUID(i) for i in data["ids"]]
        )
    elif kind == "evaluation":
        notification_stream.hub.run_progressed(uuid.UUID(data["r"]))
    elif kind == "left":
        for room_id in list(hub.rooms):
            await sync_presence(room_id)


async def _on_resync() -> None:
    """Messages may have been missed: everything shown here is read and checked again."""
    hub.recheck_all(relay=False)
    notification_stream.hub.resync()
    for session_id in list(hub.rooms):
        try:
            await share_presence(session_id)
            await sync_floor(session_id)
            await sync_presence(session_id)
            await sync_answer(session_id)
        except Exception as exc:
            log.warning("A session could not be read again: %s", type(exc).__name__)


async def _on_beat() -> None:
    """Follow the answers of other processes even without news (theirs may be gone), and
    drop what nobody needs any more."""
    now = SystemClock().now()
    async with get_sessionmaker()() as db:
        cutoff = now - timedelta(seconds=get_settings().chat_stream_stale_seconds)
        await store.expire_stale(db, now=now, cutoff=cutoff)
        await db.execute(
            delete(LiveAnswer).where(
                ~exists().where(
                    Message.id == LiveAnswer.message_id,
                    Message.status == MessageStatus.STREAMING.value,
                )
            )
        )
        await db.execute(
            delete(LiveDraft).where(
                ~exists().where(
                    ChatSession.id == LiveDraft.session_id,
                    ChatSession.floor_user_id == LiveDraft.author_id,
                    ChatSession.floor_expires_at > now,
                )
            )
        )
        await db.commit()
    for room in list(hub.rooms.values()):
        await sync_presence(room.session_id)
        if room.turn is None or room.turn.mirror:
            await sync_answer(room.session_id)


def connections() -> int:
    """Live streams this process has open: of sessions and of notifications."""
    watching = sum(len(room.subscribers) for room in hub.rooms.values())
    return watching + notification_stream.hub.count()


bus.connections = connections
bus.on_message = _on_message
bus.on_resync = _on_resync
bus.on_beat = _on_beat
