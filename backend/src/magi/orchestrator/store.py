"""Persistence of chat turns. Every function runs in a short transaction.

At most one answer per session is ``streaming``: the partial unique index
``uq_messages_one_streaming`` enforces it across workers. A stream that crashed
leaves its row ``streaming``: once its process is gone for longer than the stale timeout, it
is resumed (``casper.run_recovery``) or closed as ``error`` / ``interrupted``. ``message_runs``
says which process writes an answer; each write of a run checks that it still does (``hold``).
"""

import json
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import (
    ColumnElement,
    Select,
    and_,
    case,
    delete,
    exists,
    func,
    insert,
    not_,
    or_,
    select,
    update,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from magi.balthasar.models import UsageEvent, UsagePurpose
from magi.casper import audit, instance_settings
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.bus import bus
from magi.casper.live_models import ApiInstance
from magi.casper.models import (
    ChatSession,
    Message,
    MessageAttachment,
    MessageStatus,
    SessionVisibility,
    User,
)
from magi.orchestrator import prompt
from magi.orchestrator.history import estimate_tokens
from magi.orchestrator.models import (
    OPEN,
    CallStatus,
    MessageRun,
    MessageStep,
    StepStatus,
    ToolCallRecord,
    ToolKind,
)

STREAMING_INDEX = "uq_messages_one_streaming"
ERROR_INTERRUPTED = "interrupted"


class StreamInProgress(Exception):
    """The session already has an answer streaming."""


@dataclass(frozen=True)
class OpenedTurn:
    user_message_id: uuid.UUID
    assistant_message_id: uuid.UUID


# Answers being written by this process now (``casper.live.TurnManager``).
running_here: set[uuid.UUID] = set()


class Superseded(Exception):
    """Another process took the answer over, or somebody closed it: this one writes nothing
    more of it."""


class StopRequested(Exception):
    """Somebody stopped the answer: nothing more of it begins, and it ends as cancelled."""


@dataclass(frozen=True, slots=True)
class Lost:
    """A ``streaming`` answer nobody writes any more. Its row is locked."""

    message_id: uuid.UUID
    # There is a row in ``message_runs`` (not for answers of before it existed).
    recorded: bool
    # Its process signed off: the interruption is in the activity log already.
    released: bool
    auto_resumes: int
    # Its steps can be gone on from.
    resumable: bool
    # Somebody asked to stop it: it is closed, never resumed.
    stopped: bool


def _unattended_rows(stale: timedelta, cutoff: datetime) -> ColumnElement[bool]:
    """The answers (``Message`` with its ``MessageRun``) whose process is gone: it said so, or
    neither it nor the answer gave a sign of life since ``cutoff``. A process that lives keeps
    its answers, however long a model or a tool is silent."""
    alive = exists().where(
        ApiInstance.id == MessageRun.instance_id,
        ApiInstance.id != bus.id,
        ApiInstance.seen_at > func.now() - stale,
    )
    return and_(
        Message.status == MessageStatus.STREAMING.value,
        Message.id.not_in(list(running_here)),
        or_(
            and_(MessageRun.message_id.is_not(None), MessageRun.instance_id.is_(None)),
            and_(Message.updated_at < cutoff, not_(alive)),
        ),
    )


async def lost_answers(
    db: AsyncSession, *conditions: Any, now: datetime, cutoff: datetime, limit: int | None = None
) -> list[Lost]:
    """The answers nobody writes any more, locked until the caller commits. One that another
    process is taking care of is left out."""
    gone = _unattended_rows(now - cutoff, cutoff)
    joined = MessageRun.message_id == Message.id
    locked = await db.execute(
        select(Message.id)
        .outerjoin(MessageRun, joined)
        .where(gone, *conditions)
        .order_by(Message.updated_at)
        .limit(limit)
        .with_for_update(of=Message, key_share=True, skip_locked=True)
    )
    ids = list(locked.scalars())
    if not ids:
        return []
    # Read again under the lock: another process may have taken it over just before.
    rows = await db.execute(
        select(
            Message.id,
            MessageRun.message_id.is_not(None),
            MessageRun.instance_id.is_(None),
            func.coalesce(MessageRun.auto_resumes, 0),
            _can_go_on(),
            MessageRun.stop_requested_at.is_not(None),
        )
        .outerjoin(MessageRun, joined)
        .where(Message.id.in_(ids), gone)
        .order_by(Message.updated_at)
    )
    return [
        Lost(
            message_id,
            recorded,
            recorded and released,
            resumes,
            recorded and resumable,
            recorded and stopped,
        )
        for message_id, recorded, released, resumes, resumable, stopped in rows.all()
    ]


async def expire_stale(
    db: AsyncSession,
    *,
    now: datetime,
    cutoff: datetime,
    session_id: uuid.UUID | None = None,
) -> int:
    """``close_gone``. Returns how many."""
    return len(await close_gone(db, now=now, cutoff=cutoff, session_id=session_id))


async def close_gone(
    db: AsyncSession,
    *,
    now: datetime,
    cutoff: datetime,
    session_id: uuid.UUID | None = None,
) -> list[uuid.UUID]:
    """Close the ``streaming`` answers whose process is gone (no sign of life since ``cutoff``):
    as cancelled those somebody stopped, as ``interrupted`` the others, but for those that go on
    by themselves (``casper.run_recovery``). Returns them. The caller commits."""
    most = instance_settings.effective().run_auto_resume_max
    conditions = [] if session_id is None else [Message.session_id == session_id]
    lost = [
        found
        for found in await lost_answers(db, *conditions, now=now, cutoff=cutoff)
        if found.stopped or not found.resumable or found.auto_resumes >= most
    ]
    for found in lost:
        if found.recorded and not found.released:
            await audit_run(db, AuditAction.ANSWER_INTERRUPTED, found.message_id, now)
        if found.stopped:
            await _cancel(db, found.message_id, now)
        else:
            await park(db, found.message_id, now, resumable=found.resumable)
    return [found.message_id for found in lost]


async def _lock(db: AsyncSession, message_ids: Sequence[uuid.UUID]) -> None:
    """Lock answers and then their runs until the commit. Always in this order, after any
    document: whoever writes a run, takes it over or closes it waits instead of deadlocking."""
    ids = list(message_ids)
    await db.execute(
        select(Message.id)
        .where(Message.id.in_(ids))
        .order_by(Message.id)
        .with_for_update(key_share=True)
    )
    await db.execute(
        select(MessageRun.message_id)
        .where(MessageRun.message_id.in_(ids))
        .order_by(MessageRun.message_id)
        .with_for_update()
    )


async def _seize(db: AsyncSession, message_id: uuid.UUID, **values: Any) -> uuid.UUID:
    """Take the run from whoever holds it, before anything of it is looked at: what they
    committed is seen from here on, and they commit nothing more. Returns the new claim."""
    await _lock(db, [message_id])
    claim = uuid.uuid4()
    await db.execute(
        update(MessageRun)
        .where(MessageRun.message_id == message_id)
        .values(claim_id=claim, **values)
    )
    return claim


async def _cancel(db: AsyncSession, message_id: uuid.UUID, now: datetime) -> None:
    """End as cancelled an answer nobody writes any more."""
    await _seize(db, message_id, instance_id=None)
    await interrupt(db, message_id, now)
    await finalize_as_is(db, message_id, MessageStatus.CANCELLED, now)
    await close_run(db, [message_id], StepStatus.CANCELLED, now)


async def request_stop(db: AsyncSession, message_id: uuid.UUID, now: datetime) -> bool:
    """Record that somebody stopped an answer, for whoever writes it or would resume it. False
    when it is not being written. The caller commits."""
    await _lock(db, [message_id])
    stored = await db.execute(
        update(MessageRun)
        .where(
            MessageRun.message_id == message_id,
            MessageRun.message_id == Message.id,
            Message.status == MessageStatus.STREAMING.value,
        )
        .values(stop_requested_at=func.coalesce(MessageRun.stop_requested_at, now))
        .returning(MessageRun.message_id)
        .execution_options(synchronize_session=False)
    )
    return stored.first() is not None


async def drop_parked(db: AsyncSession, now: datetime, before: datetime) -> list[uuid.UUID]:
    """Close for good the interrupted answers nobody continued since ``before``: what was kept
    to resume them is erased. The caller commits."""
    rows = await db.execute(
        select(Message.id)
        .join(MessageRun, MessageRun.message_id == Message.id)
        .where(MessageRun.parked_at < before, Message.status != MessageStatus.STREAMING.value)
        .order_by(Message.id)
        .with_for_update(of=Message, key_share=True, skip_locked=True)
    )
    if not (found := list(rows.scalars())):
        return []
    # Read again under the lock: one of them may have been taken up just before.
    still = await db.execute(
        select(MessageRun.message_id).where(
            MessageRun.message_id.in_(found), MessageRun.parked_at < before
        )
    )
    if ids := list(still.scalars()):
        await close_run(db, ids, StepStatus.ERROR, now, error=ERROR_INTERRUPTED)
    return ids


async def park(
    db: AsyncSession, message_id: uuid.UUID, now: datetime, *, resumable: bool = True
) -> None:
    """Close an answer as ``interrupted``. One that is ``resumable`` keeps its steps as they
    are, with the calls that wait for people, for whoever continues it."""
    await _seize(db, message_id, instance_id=None, parked_at=now)
    await interrupt(db, message_id, now)
    await db.execute(
        update(Message)
        .where(Message.id == message_id, Message.status == MessageStatus.STREAMING.value)
        .values(
            status=MessageStatus.ERROR.value,
            error_kind=ERROR_INTERRUPTED,
            completed_at=now,
            updated_at=now,
        )
    )
    if not resumable:
        await close_run(db, [message_id], StepStatus.ERROR, now, error=ERROR_INTERRUPTED)
        return
    await db.execute(
        # access: internal — closes the calls of an interrupted answer; nothing is read
        update(ToolCallRecord)
        .where(
            ToolCallRecord.message_id == message_id,
            ToolCallRecord.status == CallStatus.RUNNING.value,
        )
        .values(status=CallStatus.CANCELLED.value, error=ERROR_INTERRUPTED, completed_at=now)
    )


async def take_over(
    db: AsyncSession, message_id: uuid.UUID, now: datetime, *, automatic: bool
) -> uuid.UUID:
    """This process goes on with an interrupted answer. Returns the claim. The caller commits
    before it starts."""
    claim = await _seize(
        db,
        message_id,
        instance_id=bus.id,
        auto_resumes=MessageRun.auto_resumes + (1 if automatic else 0),
        parked_at=None,
        stop_requested_at=None,
    )
    await interrupt(db, message_id, now)
    await db.execute(
        update(Message)
        .where(Message.id == message_id)
        .values(
            status=MessageStatus.STREAMING.value,
            error_kind=None,
            completed_at=None,
            resumed_at=now,
            updated_at=now,
        )
    )
    return claim


def _can_go_on() -> ColumnElement[bool]:
    """Without a finished step an answer starts again; from one on, the context is needed."""
    done = exists().where(
        MessageStep.message_id == MessageRun.message_id,
        MessageStep.status == StepStatus.COMPLETE.value,
    )
    return or_(MessageRun.checkpoint.is_not(None), not_(done))


async def resumable(db: AsyncSession, message_id: uuid.UUID) -> bool:
    found = await db.execute(
        select(MessageRun.message_id).where(MessageRun.message_id == message_id, _can_go_on())
    )
    return found.first() is not None


async def close_lost(
    db: AsyncSession,
    message_ids: Sequence[uuid.UUID],
    *,
    now: datetime,
    cutoff: datetime,
) -> list[uuid.UUID]:
    """Somebody stopped answers nobody writes any more: they end as cancelled, and are not
    resumed. Returns them. The caller commits."""
    lost = await lost_answers(db, Message.id.in_(list(message_ids)), now=now, cutoff=cutoff)
    ids = [found.message_id for found in lost]
    for message_id in ids:
        await _cancel(db, message_id, now)
    return ids


async def finalize_as_is(
    db: AsyncSession,
    message_id: uuid.UUID,
    status: MessageStatus,
    now: datetime,
    error_kind: str | None = None,
) -> None:
    await db.execute(
        update(Message)
        .where(Message.id == message_id, Message.status == MessageStatus.STREAMING.value)
        .values(status=status.value, error_kind=error_kind, completed_at=now, updated_at=now)
    )


async def interrupt(db: AsyncSession, message_id: uuid.UUID, now: datetime) -> None:
    """The process that wrote the answer is gone: the step being written ends as interrupted,
    with the text saved so far, and a write that was running is ``effect_unknown``. Reads that
    ran are left as they are: they are made again. Calls that wait keep waiting. Only once
    nobody else holds the run (``_seize``, ``hold``)."""
    await _account_cut(db, message_id)
    seen = select(Message.updated_at).where(Message.id == message_id).scalar_subquery()
    text = select(Message.content).where(Message.id == message_id).scalar_subquery()
    await db.execute(
        update(MessageStep)
        .where(
            MessageStep.message_id == message_id,
            MessageStep.status == StepStatus.RUNNING.value,
        )
        .values(
            status=StepStatus.ERROR.value,
            error_kind=ERROR_INTERRUPTED,
            text=case((MessageStep.text == "", text), else_=MessageStep.text),
            completed_at=func.greatest(MessageStep.started_at, seen),
        )
    )
    # access: internal — the writes of an interrupted answer; nothing of a result is read
    rows = await db.execute(
        select(ToolCallRecord.id, ToolCallRecord.tool).where(
            ToolCallRecord.message_id == message_id,
            ToolCallRecord.status == CallStatus.RUNNING.value,
            ToolCallRecord.kind == ToolKind.WRITE.value,
        )
    )
    for call_id, tool in rows.all():
        await effect_unknown(db, message_id, call_id, tool, now)


async def effect_unknown(
    db: AsyncSession, message_id: uuid.UUID, call_id: uuid.UUID, tool: str, now: datetime
) -> str:
    """Record that nobody knows whether a write that was running had its effect. Returns what
    the model is told."""
    body = "The server stopped while the tool ran.\n" + prompt.UNKNOWN_EFFECT
    text = prompt.tool_result(tool, body, error="true")
    await db.execute(
        # access: internal — what the model is told of its own call; nothing is read
        update(ToolCallRecord)
        .where(ToolCallRecord.id == call_id)
        .values(
            status=CallStatus.EFFECT_UNKNOWN.value,
            error=ERROR_INTERRUPTED,
            result_text=text,
            completed_at=now,
        )
    )
    await _audit_unknown(db, message_id, call_id, tool, now)
    return text


async def _account_cut(db: AsyncSession, message_id: uuid.UUID) -> None:
    """What the step that was cut off used is not known: an estimate, kept with the step and
    in the ledger under its own purpose, counts for the budgets and for the limit of the run."""
    cut = (
        await db.execute(
            select(
                MessageStep.step,
                MessageStep.text,
                Message.content,
                Message.provider,
                Message.model,
                Message.created_at,
                MessageRun.checkpoint,
            )
            .join(Message, Message.id == MessageStep.message_id)
            .join(MessageRun, MessageRun.message_id == Message.id)
            .where(
                MessageStep.message_id == message_id,
                MessageStep.status == StepStatus.RUNNING.value,
            )
        )
    ).one_or_none()
    if cut is None:
        return
    sent = 0
    if cut.checkpoint is not None:
        base = json.loads(cut.checkpoint)
        texts = [base["system"], base["user_turn"], *(content for _, content in base["history"])]
        sent = sum(estimate_tokens(text) for text in texts)
    before = await db.execute(
        select(MessageStep.text, MessageStep.model_turn, MessageStep.input_tokens).where(
            MessageStep.message_id == message_id,
            MessageStep.status == StepStatus.COMPLETE.value,
        )
    )
    least = 0
    for text, turn, used in before.all():
        calls = json.loads(turn)["calls"] if turn else []
        sent += estimate_tokens(text) + sum(estimate_tokens(str(c["arguments"])) for c in calls)
        least = max(least, used or 0)
    # access: internal — the sizes of the results this very run was sent; nothing is shown
    results = await db.execute(
        select(ToolCallRecord.result_text).where(
            ToolCallRecord.message_id == message_id, ToolCallRecord.step < cut.step
        )
    )
    sent += sum(estimate_tokens(text or "") for text in results.scalars())
    sent, written = max(sent, least), estimate_tokens(cut.text or cut.content)
    await db.execute(
        update(MessageStep)
        .where(MessageStep.message_id == message_id, MessageStep.step == cut.step)
        .values(input_tokens=sent, output_tokens=written)
    )
    if cut.provider is None:
        return
    db.add(
        UsageEvent(
            provider_id=cut.provider,
            model=cut.model or "",
            user_id=(await answer_askers(db, [message_id])).get(message_id),
            input_tokens=sent,
            output_tokens=written,
            purpose=UsagePurpose.INTERRUPTED.value,
            created_at=cut.created_at,
        )
    )


async def hold(
    db: AsyncSession, message_id: uuid.UUID, claim: uuid.UUID | None, *, begins: bool = False
) -> None:
    """Lock the answer and its run until the commit, if ``claim`` still holds it;
    ``Superseded`` otherwise. In every transaction that writes something of a run, before
    anything else but a lock on documents. ``begins``: something new is about to start (a step,
    a call, a request); ``StopRequested`` when somebody stopped the answer."""
    if claim is None:
        return
    await _lock(db, [message_id])
    held = (
        await db.execute(
            select(MessageRun.claim_id, MessageRun.stop_requested_at).where(
                MessageRun.message_id == message_id
            )
        )
    ).one_or_none()
    if held is None or held.claim_id != claim:
        raise Superseded
    if begins and held.stop_requested_at is not None:
        raise StopRequested


async def audit_run(
    db: AsyncSession,
    action: AuditAction,
    message_id: uuid.UUID,
    now: datetime,
    *,
    actor: User | None = None,
    **details: object,
) -> None:
    """An answer was interrupted or resumed; ``actor`` None: by the server itself."""
    chat = (
        await db.execute(
            select(ChatSession.id, ChatSession.visibility)
            .join(Message, Message.session_id == ChatSession.id)
            .where(Message.id == message_id)
        )
    ).one()
    audit.record(
        db,
        actor,
        action,
        AuditTarget.MESSAGE,
        message_id,
        {"session_id": str(chat.id), "run_id": str(message_id), **details},
        actor_username="system" if actor is None else None,
        at=now,
        personal=chat.visibility == SessionVisibility.PRIVATE.value,
    )


async def _audit_unknown(
    db: AsyncSession, message_id: uuid.UUID, call_id: uuid.UUID, tool: str, now: datetime
) -> None:
    chat = (
        await db.execute(
            select(ChatSession.id, ChatSession.visibility)
            .join(Message, Message.session_id == ChatSession.id)
            .where(Message.id == message_id)
        )
    ).one()
    asker = (await answer_askers(db, [message_id])).get(message_id)
    audit.record(
        db,
        None if asker is None else await db.get(User, asker),
        AuditAction.TOOL_CALL_FINISHED,
        AuditTarget.TOOL_CALL,
        call_id,
        {
            "session_id": str(chat.id),
            "message_id": str(message_id),
            "tool": tool,
            "status": CallStatus.EFFECT_UNKNOWN.value,
            "error": ERROR_INTERRUPTED,
        },
        at=now,
        personal=chat.visibility == SessionVisibility.PRIVATE.value,
    )


async def close_run(
    db: AsyncSession,
    message_ids: Sequence[uuid.UUID],
    status: StepStatus,
    now: datetime,
    *,
    error: str | None = None,
) -> None:
    """Close what is left open of answers that ended: the step being written, and every call
    that waits or runs. In the transaction that closes the answers. Whether a write that was
    running had its effect is not known: ``effect_unknown``."""
    ids = list(message_ids)
    # Whoever wrote them commits nothing more: what they did is seen here.
    await _lock(db, ids)
    await db.execute(
        update(MessageStep)
        .where(MessageStep.message_id.in_(ids), MessageStep.status == StepStatus.RUNNING.value)
        .values(status=status.value, error_kind=error, completed_at=now)
    )
    started = ToolCallRecord.status == CallStatus.RUNNING.value
    rows = await db.execute(
        # access: internal — closes the calls of ended answers; nothing of a result is read
        update(ToolCallRecord)
        .where(ToolCallRecord.message_id.in_(ids), ToolCallRecord.status.in_(OPEN))
        .values(
            status=case(
                (
                    and_(started, ToolCallRecord.kind == ToolKind.WRITE.value),
                    CallStatus.EFFECT_UNKNOWN.value,
                ),
                else_=CallStatus.CANCELLED.value,
            ),
            error=case((started, ERROR_INTERRUPTED), else_=None),
            completed_at=now,
        )
        .returning(
            ToolCallRecord.id,
            ToolCallRecord.message_id,
            ToolCallRecord.tool,
            ToolCallRecord.kind,
            ToolCallRecord.error,
        )
    )
    for call_id, message_id, tool, kind, was_running in rows.all():
        if kind != ToolKind.WRITE.value or was_running is None:
            continue
        await _audit_unknown(db, message_id, call_id, tool, now)
    # What only a next step would need.
    await db.execute(delete(MessageRun).where(MessageRun.message_id.in_(ids)))
    await db.execute(
        update(MessageStep)
        .where(MessageStep.message_id.in_(ids), MessageStep.model_turn.is_not(None))
        .values(model_turn=None)
    )
    # access: internal — erases copies of sources, nothing is read
    await db.execute(
        update(ToolCallRecord)
        .where(ToolCallRecord.message_id.in_(ids), ToolCallRecord.found.is_not(None))
        .values(found=None)
    )


async def _close_interrupted(db: AsyncSession, session_id: uuid.UUID, now: datetime) -> None:
    """The session goes on with something else: its interrupted answers are not resumed any
    more, and nothing of them waits for people."""
    left = await db.execute(
        select(MessageRun.message_id)
        .join(Message, Message.id == MessageRun.message_id)
        .where(Message.session_id == session_id, Message.status != MessageStatus.STREAMING.value)
    )
    if ids := list(left.scalars()):
        await close_run(db, ids, StepStatus.ERROR, now, error=ERROR_INTERRUPTED)


async def session_messages(db: AsyncSession, session_id: uuid.UUID) -> list[Message]:
    stmt = select(Message).where(Message.session_id == session_id).order_by(Message.seq)
    return list((await db.execute(stmt)).scalars())


HISTORY_MAX_ROWS = 200


def turn_start(question_id: uuid.UUID) -> Any:
    """Where the turn of a question begins (a scalar subquery): the position of its first
    variant. The history of a question ends before it, so a variant never reads another."""
    first = aliased(Message)
    asked = aliased(Message)
    return (
        select(first.seq)
        .join(asked, first.id == func.coalesce(asked.replaces_id, asked.id))
        .where(asked.id == question_id)
        .scalar_subquery()
    )


async def recent_complete(
    db: AsyncSession,
    session_id: uuid.UUID,
    *,
    budget: int,
    max_rows: int = HISTORY_MAX_ROWS,
    before: int | None = None,
) -> list[Message]:
    """The newest ``complete`` messages (active variants; ``before``: up to that position,
    excluded), oldest first, enough to fill ``budget`` tokens.

    Loads newest first and stops once the estimated size exceeds the budget (the row
    that crosses it is kept so a pair is never cut in half), with a hard row cap.
    """
    stmt = (
        select(Message)
        .where(
            Message.session_id == session_id,
            Message.status == MessageStatus.COMPLETE.value,
            Message.active,
        )
        .order_by(Message.seq.desc())
        .limit(max_rows)
    )
    if before is not None:
        stmt = stmt.where(Message.seq < before)
    kept: list[Message] = []
    used = 0
    for message in (await db.execute(stmt)).scalars():
        kept.append(message)
        used += estimate_tokens(message.content)
        if used > budget:
            break
    kept.reverse()
    return kept


def _question() -> Any:
    """The user message an answer replies to: the one right before it."""
    return aliased(Message, name="question")


def asked_by(question: Any) -> ColumnElement[uuid.UUID | None]:
    """Whose answer ``Message`` is: who had it written, with their rights and at their
    expense. Who asked ``question``, unless somebody else asked it again."""
    return func.coalesce(Message.run_by_id, question.author_id)


async def count_user_streaming(db: AsyncSession, user_id: uuid.UUID) -> int:
    """Answers currently streaming for ``user_id`` (``asked_by``), in any session."""
    question = _question()
    stmt = (
        select(func.count())
        .select_from(Message)
        .join(
            question,
            and_(question.session_id == Message.session_id, question.seq == Message.seq - 1),
        )
        .where(asked_by(question) == user_id, Message.status == MessageStatus.STREAMING.value)
    )
    return int((await db.execute(stmt)).scalar_one())


async def user_streaming(db: AsyncSession, user_id: uuid.UUID) -> list[uuid.UUID]:
    """The answers streaming for ``user_id`` (``asked_by``)."""
    question = _question()
    stmt = (
        select(Message.id)
        .join(
            question,
            and_(question.session_id == Message.session_id, question.seq == Message.seq - 1),
        )
        .where(asked_by(question) == user_id, Message.status == MessageStatus.STREAMING.value)
    )
    return list((await db.execute(stmt)).scalars())


async def answer_askers(
    db: AsyncSession, answer_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, uuid.UUID | None]:
    """Whose each answer is (``asked_by``; None: unknown)."""
    if not answer_ids:
        return {}
    question = _question()
    rows = await db.execute(
        select(Message.id, asked_by(question))
        .join(
            question,
            and_(question.session_id == Message.session_id, question.seq == Message.seq - 1),
        )
        .where(Message.id.in_(list(answer_ids)))
    )
    return {row[0]: row[1] for row in rows.all()}


async def question_authors(
    db: AsyncSession, answer_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, uuid.UUID | None]:
    """Who asked the question each answer replies to, whoever had it answered: to show it,
    never to decide who may read what (``answer_askers``)."""
    if not answer_ids:
        return {}
    question = _question()
    rows = await db.execute(
        select(Message.id, question.author_id)
        .join(
            question,
            and_(question.session_id == Message.session_id, question.seq == Message.seq - 1),
        )
        .where(Message.id.in_(list(answer_ids)))
    )
    return {row[0]: row[1] for row in rows.all()}


def answers_to(question_ids: Sequence[uuid.UUID]) -> Select[uuid.UUID, Message]:
    """(question id, its answer) of each question."""
    question = _question()
    return (
        select(question.id, Message)
        .join(
            question,
            and_(question.session_id == Message.session_id, question.seq == Message.seq - 1),
        )
        .where(question.id.in_(list(question_ids)))
    )


@dataclass(frozen=True, slots=True)
class Person:
    display_name: str = ""
    # The account was deleted: the name is only a placeholder.
    deleted: bool = False


async def people_of(
    db: AsyncSession, user_ids: Iterable[uuid.UUID | None]
) -> dict[uuid.UUID | None, Person]:
    """Who the users are, by id."""
    ids = {i for i in user_ids if i is not None}
    if not ids:
        return {}
    rows = await db.execute(
        select(User.id, User.display_name, User.deleted_at).where(User.id.in_(ids))
    )
    return {user_id: Person(name, gone is not None) for user_id, name, gone in rows.all()}


async def has_streaming(db: AsyncSession, session_id: uuid.UUID) -> bool:
    stmt = select(Message.id).where(
        Message.session_id == session_id, Message.status == MessageStatus.STREAMING.value
    )
    return (await db.execute(stmt.limit(1))).first() is not None


@dataclass(frozen=True, slots=True)
class LastTurn:
    """The last turn of a session, the only one that takes new variants: the history of
    every later question was built on the variant that was active then."""

    # First question and first answer: what ``replaces_id`` names. ``start``: position.
    question_id: uuid.UUID
    answer_id: uuid.UUID
    start: int
    messages: Sequence[Message]


async def last_turn(db: AsyncSession, session_id: uuid.UUID) -> LastTurn | None:
    """The caller holds the session row lock."""
    newest = (
        await db.execute(
            select(Message)
            .where(Message.session_id == session_id, Message.role == "user")
            .order_by(Message.seq.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if newest is None:
        return None
    first = newest.replaces_id or newest.id
    start = select(Message.seq).where(Message.id == first).scalar_subquery()
    messages = list(
        (
            await db.execute(
                select(Message)
                .where(Message.session_id == session_id, Message.seq >= start)
                .order_by(Message.seq)
            )
        ).scalars()
    )
    if len(messages) < 2:  # pragma: no cover - a question is stored with its answer
        return None
    return LastTurn(messages[0].id, messages[1].id, messages[0].seq, messages)


async def activate(db: AsyncSession, turn: LastTurn, answer: Message | None) -> None:
    """Make ``answer`` and its question the active variant of the turn (None: no variant).
    In two steps: at no moment are two of them active."""
    ids = [m.id for m in turn.messages]
    await db.execute(
        update(Message).where(Message.id.in_(ids), Message.active).values(active=False)
    )
    if answer is not None:
        await db.execute(
            update(Message)
            .where(
                Message.session_id == answer.session_id,
                Message.seq.in_([answer.seq - 1, answer.seq]),
            )
            .values(active=True)
        )


async def open_turn(
    db: AsyncSession,
    chat: ChatSession,
    content: str,
    now: datetime,
    *,
    author_id: uuid.UUID | None = None,
    run_by_id: uuid.UUID | None = None,
    provider: str | None = None,
    model: str | None = None,
    attachment_ids: Sequence[uuid.UUID] = (),
    variant_of: LastTurn | None = None,
    active: bool = True,
    continues_id: uuid.UUID | None = None,
) -> OpenedTurn:
    """Save the user message (asked by ``author_id``, the owner by default) and an empty
    ``streaming`` answer. The caller commits. ``run_by_id``: who has the answer written,
    when it is not the author. ``provider`` and ``model``: the session's by default.
    ``variant_of``: another variant of that turn, in place of the active one or (``active``
    false) beside it. ``continues_id``: the answer, ended by a limit, it goes on from.

    The caller holds the session row lock (``FOR UPDATE``), which serializes
    ``seq`` allocation; the unique constraints are the backstop.
    """
    if await has_streaming(db, chat.id):
        raise StreamInProgress
    await _close_interrupted(db, chat.id, now)
    if variant_of is not None and active:
        await activate(db, variant_of, None)
    last = (
        await db.execute(
            select(func.coalesce(func.max(Message.seq), 0)).where(Message.session_id == chat.id)
        )
    ).scalar_one()
    user = Message(
        session_id=chat.id,
        seq=last + 1,
        role="user",
        author_id=author_id if author_id is not None else chat.owner_id,
        content=content,
        status=MessageStatus.COMPLETE.value,
        provider=provider or chat.provider,
        model=model or chat.model,
        replaces_id=None if variant_of is None else variant_of.question_id,
        active=active,
        created_at=now,
        updated_at=now,
        completed_at=now,
    )
    answer = Message(
        session_id=chat.id,
        seq=last + 2,
        role="assistant",
        run_by_id=run_by_id,
        content="",
        status=MessageStatus.STREAMING.value,
        provider=provider or chat.provider,
        model=model or chat.model,
        replaces_id=None if variant_of is None else variant_of.answer_id,
        active=active,
        # The switch as it is for this turn (read under the session row lock).
        model_knowledge=chat.model_knowledge,
        continues_id=continues_id,
        created_at=now,
        updated_at=now,
    )
    db.add_all([user, answer])
    try:
        await db.flush()
    except IntegrityError as exc:
        if STREAMING_INDEX in str(exc.orig):
            raise StreamInProgress from None
        raise
    db.add_all(
        MessageAttachment(message_id=user.id, attachment_id=attachment_id, ordinal=ordinal)
        for ordinal, attachment_id in enumerate(attachment_ids)
    )
    await db.execute(update(ChatSession).where(ChatSession.id == chat.id).values(updated_at=now))
    return OpenedTurn(user.id, answer.id)


async def save_partial(
    db: AsyncSession,
    message_id: uuid.UUID,
    content: str,
    now: datetime,
) -> None:
    await db.execute(
        update(Message)
        .where(Message.id == message_id, Message.status == MessageStatus.STREAMING.value)
        .values(content=content, updated_at=now)
    )


async def touch(db: AsyncSession, message_id: uuid.UUID, now: datetime) -> None:
    await db.execute(
        update(Message)
        .where(Message.id == message_id, Message.status == MessageStatus.STREAMING.value)
        .values(updated_at=now)
    )


async def finalize(
    db: AsyncSession,
    message_id: uuid.UUID,
    *,
    status: MessageStatus,
    content: str,
    now: datetime,
    stop_reason: str | None = None,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    reasoning_tokens: int | None = None,
    error_kind: str | None = None,
    grounding: str | None = None,
    tools: str | None = None,
    limit_reached: str | None = None,
    usage_event: uuid.UUID | None = None,
) -> bool:
    """Close a ``streaming`` answer. False if it was no longer streaming. ``usage_event``: its
    row of the ledger, written while it ran (``account``)."""
    result = await db.execute(
        update(Message)
        .where(Message.id == message_id, Message.status == MessageStatus.STREAMING.value)
        .values(
            status=status.value,
            content=content,
            stop_reason=stop_reason,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            reasoning_tokens=reasoning_tokens,
            error_kind=error_kind,
            grounding=grounding,
            tools=tools,
            limit_reached=limit_reached,
            completed_at=now,
            updated_at=now,
        )
    )
    closed = bool(result.rowcount)  # type: ignore[attr-defined]
    if closed and (input_tokens is not None or output_tokens is not None):
        await record_usage(db, message_id, usage_event)
    return closed


async def account(
    db: AsyncSession,
    message_id: uuid.UUID,
    usage_event: uuid.UUID | None,
    *,
    input_tokens: int | None,
    output_tokens: int | None,
    reasoning_tokens: int | None,
) -> uuid.UUID | None:
    """The tokens of a running answer so far, in the ledger too: budgets count every step as
    soon as it ends. Returns the row of the ledger, one per answer."""
    await db.execute(
        update(Message)
        .where(Message.id == message_id, Message.status == MessageStatus.STREAMING.value)
        .values(
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            reasoning_tokens=reasoning_tokens,
        )
    )
    return await record_usage(db, message_id, usage_event)


async def save_suggestions(
    db: AsyncSession, message_id: uuid.UUID, suggestions: Sequence[str]
) -> None:
    await db.execute(
        update(Message)
        .where(Message.id == message_id, Message.status == MessageStatus.COMPLETE.value)
        .values(suggestions=list(suggestions))
    )


async def record_usage(
    db: AsyncSession, message_id: uuid.UUID, event_id: uuid.UUID | None = None
) -> uuid.UUID | None:
    """Append the answer to the usage ledger (``usage_events``), in the caller's
    transaction: provider, model, tokens, its creation time and who asked. ``event_id``: its
    row is there already and gets the new tokens. Returns the row."""
    if event_id is not None:
        # Read by subqueries: the two tables have no column to join them on.
        def of_answer(column: Any) -> Any:
            return select(column).where(Message.id == message_id).scalar_subquery()

        await db.execute(
            update(UsageEvent)
            .where(UsageEvent.id == event_id, exists().where(Message.id == message_id))
            .values(
                input_tokens=of_answer(Message.input_tokens),
                output_tokens=of_answer(Message.output_tokens),
                reasoning_tokens=of_answer(Message.reasoning_tokens),
            )
        )
        return event_id
    question = _question()
    added = await db.execute(
        insert(UsageEvent)
        .from_select(
            [
                "provider_id",
                "model",
                "user_id",
                "input_tokens",
                "output_tokens",
                "reasoning_tokens",
                "created_at",
            ],
            select(
                Message.provider,
                func.coalesce(Message.model, ""),
                asked_by(question),
                Message.input_tokens,
                Message.output_tokens,
                Message.reasoning_tokens,
                Message.created_at,
            )
            .outerjoin(
                question,
                and_(question.session_id == Message.session_id, question.seq == Message.seq - 1),
            )
            .where(Message.id == message_id, Message.provider.is_not(None)),
        )
        .returning(UsageEvent.id)
    )
    return added.scalar_one_or_none()
