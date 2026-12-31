"""Answers interrupted by the end of the process that wrote them, taken up again.

An interrupted answer goes through these states (``messages.status``, ``message_runs``):

- ``streaming``, with an ``instance_id``: a process writes it. While that process gives signs of
  life (``api_instances.seen_at``) the answer is its own, however long a model is silent;
- ``streaming``, its process gone: it signed off (``instance_id`` null), or was not heard of,
  and the answer not touched, for ``MAGI_CHAT_STREAM_STALE_SECONDS``;
- taken over by ``sweep``: one process claims it (row lock, ``SKIP LOCKED``), gives it a new
  ``claim_id`` and goes on from its last finished step. At most ``MAGI_RUN_AUTO_RESUME_MAX``
  times for each answer;
- ``error`` / ``interrupted`` once those are used up: its steps are kept, and who asked can go
  on from them (``POST .../continue``) until the session goes on with something else, for at
  most ``MAGI_RUN_PARKED_DAYS``;
- ``cancelled``, whatever its process does, once somebody stopped it (``stop_requested_at``).

Whoever lost an answer writes nothing more of it, and starts no tool: each write of a run checks
its claim (``store.hold``). Permissions, limits and the AT Field are those of now, checked where
they always are (``orchestrator.turn``, ``orchestrator.tool_runner``).
"""

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar.registry import ProviderLease, ProviderUnavailable, registry
from magi.casper import floor, instance_settings, live
from magi.casper.audit import AuditAction
from magi.casper.clock import Clock, SystemClock
from magi.casper.models import ChatSession, Message, MessageStatus, SessionVisibility, User
from magi.db import get_sessionmaker
from magi.integrations.models import IntegrationSession
from magi.orchestrator import attachments, checkpoint, store
from magi.orchestrator.models import (
    CallDecision,
    CallStatus,
    MessageRun,
    SessionToolApproval,
    StepStatus,
    ToolCallRecord,
    ToolKind,
)
from magi.orchestrator.pipeline import PastMessage, TurnInput
from magi.orchestrator.turn import Turn, abort_turn

log = logging.getLogger(__name__)

# How often each process looks for interrupted answers.
SWEEP_SECONDS = 10.0
# Taken over at once; the others wait for the next sweep, or for another process.
BATCH = 20


async def sweep(clock: Clock | None = None) -> int:
    """Take over the interrupted answers that go on by themselves, and close the others.
    Returns how many were resumed here."""
    clock = clock or SystemClock()
    settings = instance_settings.effective()
    now = clock.now()
    cutoff = now - timedelta(seconds=settings.chat_stream_stale_seconds)
    claimed: list[tuple[uuid.UUID, uuid.UUID]] = []
    async with get_sessionmaker()() as db:
        closed = await store.close_gone(db, now=now, cutoff=cutoff)
        await store.drop_parked(db, now, now - timedelta(days=settings.run_parked_days))
        most = settings.run_auto_resume_max
        lost = await store.lost_answers(
            db, MessageRun.auto_resumes < most, now=now, cutoff=cutoff, limit=BATCH
        )
        for found in lost:
            if found.stopped or not found.resumable or found.auto_resumes >= most:
                continue
            if not found.released:
                await store.audit_run(db, AuditAction.ANSWER_INTERRUPTED, found.message_id, now)
            claim = await store.take_over(db, found.message_id, now, automatic=True)
            await store.audit_run(
                db, AuditAction.ANSWER_RESUMED, found.message_id, now, automatic=True
            )
            claimed.append((found.message_id, claim))
        await db.commit()
    for message_id in closed:
        await live.answer_closed(message_id, clock)
    for message_id, claim in claimed:
        await start(message_id, claim, clock)
    return len(claimed)


async def park_all(db: AsyncSession, now: datetime) -> int:
    """After a restore: the processes that wrote these answers are not of this database, and
    what they did since is not known. Each one is left as interrupted, for who asked to continue
    it, or as cancelled when it was being stopped: nothing goes on by itself. Only while no
    process uses the database. Returns how many; the caller commits."""
    rows = await db.execute(
        select(Message.id, MessageRun.stop_requested_at.is_not(None))
        .outerjoin(MessageRun, MessageRun.message_id == Message.id)
        .where(Message.status == MessageStatus.STREAMING.value)
        .order_by(Message.id)
    )
    found = rows.all()
    for message_id, stopped in found:
        if stopped:
            await store.interrupt(db, message_id, now)
            await store.finalize_as_is(db, message_id, MessageStatus.CANCELLED, now)
            await store.close_run(db, [message_id], StepStatus.CANCELLED, now)
        else:
            resumable = await store.resumable(db, message_id)
            await store.park(db, message_id, now, resumable=resumable)
    return len(found)


async def withdraw_approvals(db: AsyncSession) -> tuple[int, int]:
    """After a restore: a write a person allowed may have been made since. One that did not
    start is asked again when its answer is continued (``ToolRunner._take_up``), and nothing is
    allowed for a whole session any more. What a tool marked as safe may do is a setting and
    stays. Returns how many calls and how many approvals; the caller commits."""
    calls = await db.execute(
        # access: internal — takes back what allowed the calls; nothing of them is read
        update(ToolCallRecord)
        .where(
            ToolCallRecord.status == CallStatus.APPROVED.value,
            ToolCallRecord.kind == ToolKind.WRITE.value,
            ToolCallRecord.decision != CallDecision.SAFE.value,
        )
        .values(decision=None, decided_by=None, decided_at=None, decision_note=None)
        .returning(ToolCallRecord.id)
    )
    sessions = await db.execute(
        delete(SessionToolApproval).returning(SessionToolApproval.session_id)
    )
    return len(calls.all()), len(sessions.all())


@dataclass(frozen=True, slots=True)
class _Run:
    turn: Turn
    answer: live.LiveTurn
    question: dict[str, object]
    held: floor.FloorState


async def start(
    message_id: uuid.UUID,
    claim: uuid.UUID,
    clock: Clock,
    *,
    lease: ProviderLease | None = None,
    listener: live.Subscriber | None = None,
) -> None:
    """Go on with an answer this process has just taken over (``store.take_over``). It ends
    when its provider cannot be used any more, as it would have at its next step. When it
    cannot begin for another reason, it is left as interrupted."""
    run: _Run | None = None
    try:
        run = await _load(message_id, claim, clock, lease)
        if listener is not None:
            run.answer.direct.append(listener)
        # What was followed of the process that wrote it is over.
        await live.sync_answer(run.turn.session_id)
        live.hub.turn_started(run.answer, dict(run.question), run.held)
        live.manager.start(run.turn, run.answer)
    except Exception as exc:
        log.warning("An answer could not be resumed: %s", type(exc).__name__)
        if run is not None and live.manager.running(message_id):
            return
        if run is not None:
            live.hub.turn_ended(run.answer)
            run.turn.suspended = True
            await abort_turn(run.turn)
        elif lease is not None:
            await lease.release()
        if listener is not None:
            listener.end()
        gone = isinstance(exc, ProviderUnavailable)
        await _give_up(message_id, claim, clock, unavailable=gone)


async def _give_up(
    message_id: uuid.UUID, claim: uuid.UUID, clock: Clock, *, unavailable: bool
) -> None:
    async with get_sessionmaker()() as db:
        try:
            await store.hold(db, message_id, claim)
        except store.Superseded:
            return
        now = clock.now()
        if unavailable:
            failed = MessageStatus.ERROR
            await store.finalize_as_is(db, message_id, failed, now, error_kind="unavailable")
            await store.close_run(db, [message_id], StepStatus.ERROR, now, error="unavailable")
        else:
            await store.park(db, message_id, now)
        session_id = await db.scalar(select(Message.session_id).where(Message.id == message_id))
        await db.commit()
    if session_id is not None:
        await live.answer_closed(message_id, clock)


async def _load(
    message_id: uuid.UUID, claim: uuid.UUID, clock: Clock, lease: ProviderLease | None
) -> _Run:
    settings = instance_settings.effective()
    own = lease is None
    async with get_sessionmaker()() as db:
        answer = await db.get_one(Message, message_id)
        run = await db.get_one(MessageRun, message_id)
        chat = await db.get_one(ChatSession, answer.session_id)
        question = (
            await db.execute(
                select(Message).where(Message.session_id == chat.id, Message.seq == answer.seq - 1)
            )
        ).scalar_one()
        saved = run.input
        asker = await db.get_one(User, uuid.UUID(saved["asker_id"]))
        files = (await attachments.of_questions(db, [question.id])).get(question.id, [])
        previous = await store.recent_complete(
            db,
            chat.id,
            budget=settings.chat_history_token_budget,
            before=await db.scalar(select(store.turn_start(question.id))),
        )
        people = await store.people_of(db, [question.author_id, *(m.author_id for m in previous)])
        author = people.get(question.author_id, store.Person())
        provider = answer.provider or chat.provider
        if lease is None:
            lease = await registry.acquire(await registry.load(db, provider))
        try:
            key = checkpoint.key_of(saved)
            inp = TurnInput(
                session_id=chat.id,
                owner_id=chat.owner_id,
                acknowledged_authors=chat.acknowledged_authors,
                owner_since=chat.owner_transferred_at,
                asker_id=asker.id,
                include_shared=saved["include_shared"],
                provider_id=provider,
                model=answer.model or chat.model,
                provider_kind=lease.config.kind,
                vision=saved["vision"],
                attachment_ids=tuple(a.id for a in files if not a.removed),
                max_tokens=saved["max_tokens"],
                question=question.content,
                question_message_id=question.id,
                previous=[
                    PastMessage(
                        m.id,
                        m.role,
                        m.content,
                        m.status,
                        people.get(m.author_id, store.Person()).display_name,
                        m.seq,
                    )
                    for m in previous
                ],
                session_shared=saved["session_shared"]
                or chat.visibility == SessionVisibility.SHARED.value,
                model_knowledge=(
                    chat.model_knowledge
                    if answer.model_knowledge is None
                    else answer.model_knowledge
                ),
                suggestions=settings.suggestions_enabled and chat.suggestions_enabled,
                instructions=chat.instructions or "",
                answer_language=(
                    chat.answer_language or asker.answer_language or settings.answer_language
                ),
                personal_instructions=asker.personal_instructions,
                reasoning=chat.reasoning,  # type: ignore[arg-type]
                asker_name=author.display_name,
                api_key=key,
                max_steps=saved["max_steps"],
                of_playbook=await db.get(IntegrationSession, chat.id) is not None,
            )
            held = await floor.current(db, chat, clock.now(), streaming=True)
            await live.save_started(
                db,
                message_id=answer.id,
                session_id=chat.id,
                asker_id=asker.id,
                owner_id=chat.owner_id,
                api_key_id=None if key is None else key.id,
            )
            await db.commit()
        except BaseException:
            if own:
                await lease.release()
            raise
        return _Run(
            Turn(
                session_id=chat.id,
                message_id=answer.id,
                lease=lease,
                input=inp,
                clock=clock,
                heartbeat_seconds=settings.chat_heartbeat_seconds,
                claim=claim,
                resumed=True,
            ),
            live.LiveTurn(
                hub=live.hub,
                session_id=chat.id,
                message_id=answer.id,
                asker_id=asker.id,
                asker_name=asker.display_name,
                asker_deleted=asker.deleted_at is not None,
                started_at=answer.created_at,
                owner_id=chat.owner_id,
                clock=clock,
                api_key_id=None if key is None else key.id,
                acting=None if key is None else key.acting,
            ),
            live.question_payload(question, author, files),
            held,
        )


async def of_caller(
    db: AsyncSession, message_id: uuid.UUID, user_id: uuid.UUID, key_id: uuid.UUID | None
) -> bool:
    """Whether the caller may go on with this very run: they are who asked, and give it no
    right it was not started with, nor take one they do not have. Anybody else asks the
    question again, with their own rights."""
    run = await db.get(MessageRun, message_id)
    if run is None or run.input["asker_id"] != str(user_id):
        return False
    key = checkpoint.key_of(run.input)
    # Through a key, only what was asked with that very key.
    allowed = key_id is None or (key is not None and key.id == key_id)
    return allowed and await store.resumable(db, message_id)
