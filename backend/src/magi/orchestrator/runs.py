"""Steps, tool calls, decisions and verdicts of answers, as they are stored.

Writes happen in short transactions. A call is decided once: every change of a waiting call
is one conditional ``UPDATE``, so of two people who decide at the same time the second is told
that it is decided. Reads return what is stored; who may see it is decided by the callers,
with ``withheld_calls`` for the results.
"""

import asyncio
import uuid
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from sqlalchemy import and_, exists, func, not_, or_, select, update
from sqlalchemy.dialects.postgresql import distinct_on, insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, undefer

from magi.casper import audit, permissions
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.models import (
    ChatSession,
    Message,
    MessageStatus,
    Role,
    RunLimit,
    SessionVisibility,
    User,
)
from magi.casper.session_access import Level, at_least, effective_level, raw_level, readable_by
from magi.config import Settings
from magi.integrations.models import Integration, IntegrationSession
from magi.melchior.models import DocumentVersion
from magi.orchestrator import queries, store
from magi.orchestrator.models import (
    CallDecision,
    CallStatus,
    MessageProvenance,
    MessageRun,
    MessageStep,
    SessionToolApproval,
    SessionVerdict,
    Severity,
    StepStatus,
    ToolCallDocument,
    ToolCallRecord,
    ToolKind,
    ToolSetting,
    Verdict,
)
from magi.orchestrator.queries import Viewer
from magi.orchestrator.tools import Tool

# --- waking a run that waits -----------------------------------------------------------

_waiting: dict[uuid.UUID, asyncio.Event] = {}


def waiting(call_id: uuid.UUID) -> asyncio.Event:
    """Set when somebody decides the call, in this process or (``live``) in another one. The
    run reads the database again every few seconds anyway."""
    return _waiting.setdefault(call_id, asyncio.Event())


def done_waiting(call_id: uuid.UUID) -> None:
    _waiting.pop(call_id, None)


def wake(call_id: uuid.UUID) -> None:
    if (event := _waiting.get(call_id)) is not None:
        event.set()


# --- steps -----------------------------------------------------------------------------


async def begin_step(
    db: AsyncSession,
    message_id: uuid.UUID,
    step: int,
    *,
    tool_choice: str,
    notice: str,
    limit: RunLimit | None,
    now: datetime,
) -> None:
    """Open a step. The text of the answer starts again: that of the step before is kept with
    it."""
    db.add(
        MessageStep(
            message_id=message_id,
            step=step,
            status=StepStatus.RUNNING.value,
            tool_choice=tool_choice,
            notice=notice,
            started_at=now,
        )
    )
    values: dict[str, Any] = {"content": "", "updated_at": now}
    if limit is not None:
        values["limit_reached"] = limit.value
    await db.execute(
        update(Message)
        .where(Message.id == message_id, Message.status == MessageStatus.STREAMING.value)
        .values(**values)
    )


async def end_step(
    db: AsyncSession, message_id: uuid.UUID, step: int, status: StepStatus, **values: object
) -> None:
    await db.execute(
        update(MessageStep)
        .where(
            MessageStep.message_id == message_id,
            MessageStep.step == step,
            MessageStep.status == StepStatus.RUNNING.value,
        )
        .values(status=status.value, **values)
    )


async def save_text(db: AsyncSession, message_id: uuid.UUID, step: int, text: str) -> None:
    """The text so far of the step being written."""
    await db.execute(
        update(MessageStep)
        .where(
            MessageStep.message_id == message_id,
            MessageStep.step == step,
            MessageStep.status == StepStatus.RUNNING.value,
        )
        .values(text=text)
    )


async def save_usage_event(
    db: AsyncSession, message_id: uuid.UUID, event_id: uuid.UUID | None
) -> None:
    await db.execute(
        update(MessageRun)
        .where(MessageRun.message_id == message_id)
        .values(usage_event_id=event_id)
    )


async def stop_requested(db: AsyncSession, message_id: uuid.UUID) -> bool:
    """Whether somebody stopped the answer, which is not closed yet."""
    found = await db.scalar(
        select(MessageRun.stop_requested_at).where(MessageRun.message_id == message_id)
    )
    return found is not None


async def release(db: AsyncSession, message_id: uuid.UUID) -> None:
    """This process stops writing the answer: any other one may take it over at once."""
    await db.execute(
        update(MessageRun).where(MessageRun.message_id == message_id).values(instance_id=None)
    )


# --- calls -----------------------------------------------------------------------------


async def change_call(
    db: AsyncSession,
    call_id: uuid.UUID,
    expected: Collection[CallStatus],
    *conditions: Any,
    **values: object,
) -> bool:
    """Change a call that is in one of the ``expected`` states. False if it is not."""
    changed = await db.execute(
        # access: internal — changes the state of one call; only its id is read
        update(ToolCallRecord)
        .where(
            ToolCallRecord.id == call_id,
            ToolCallRecord.status.in_([s.value for s in expected]),
            *conditions,
        )
        .values(**values)
        .returning(ToolCallRecord.id)
    )
    return changed.scalar_one_or_none() is not None


async def decide(
    db: AsyncSession,
    call_id: uuid.UUID,
    decision: CallDecision,
    *,
    user_id: uuid.UUID | None,
    note: str | None,
    now: datetime,
) -> bool:
    """Record what a person decided on a call that waits for a confirmation, or the reply to a
    question (``user_id`` None: of a playbook). False: it does not wait any more (decided,
    expired, stopped)."""
    waiting_for = (
        CallStatus.AWAITING_ANSWER
        if decision in (CallDecision.ANSWER, CallDecision.PLAYBOOK)
        else CallStatus.AWAITING_CONFIRMATION
    )
    status = CallStatus.DENIED if decision is CallDecision.DENY else CallStatus.APPROVED
    # access: internal — whether the answer of the call still runs
    running = exists().where(
        Message.id == ToolCallRecord.message_id, Message.status == MessageStatus.STREAMING.value
    )
    # access: internal — whether a stop was asked for the answer of the call
    stopping = exists().where(
        MessageRun.message_id == ToolCallRecord.message_id,
        MessageRun.stop_requested_at.is_not(None),
    )
    return await change_call(
        db,
        call_id,
        [waiting_for],
        ToolCallRecord.expires_at > now,
        running,
        not_(stopping),
        status=status.value,
        decision=decision.value,
        decision_note=note,
        decided_by=user_id,
        decided_at=now,
    )


async def add_documents(
    db: AsyncSession,
    message_id: uuid.UUID,
    call_id: uuid.UUID,
    document_ids: Iterable[uuid.UUID],
    versions: Mapping[uuid.UUID, uuid.UUID],
) -> None:
    """The documents behind a result, for the call and for the answer (its provenance), with
    the version read where one is known."""
    ids = sorted(set(document_ids), key=str)
    if not ids:
        return
    # access: internal — ids only: a version is kept for its own document and no other
    rows = await db.execute(
        select(DocumentVersion.document_id, DocumentVersion.id).where(
            DocumentVersion.id.in_(set(versions.values()))
        )
    )
    known = {(row[0], row[1]) for row in rows.all()}
    read = {d: v for d, v in versions.items() if (d, v) in known}
    await db.execute(
        # access: internal — records what a result is made of; nothing is read
        insert(ToolCallDocument)
        .values(
            [{"tool_call_id": call_id, "document_id": d, "version_id": read.get(d)} for d in ids]
        )
        .on_conflict_do_nothing()
    )
    await db.execute(
        # access: internal — records what an answer is made of; nothing is read
        insert(MessageProvenance)
        .values([{"message_id": message_id, "document_id": d} for d in ids])
        .on_conflict_do_nothing()
    )


# --- settings and approvals ------------------------------------------------------------


async def tool_settings(db: AsyncSession) -> dict[str, ToolSetting]:
    return {row.name: row for row in (await db.execute(select(ToolSetting))).scalars()}


def is_enabled(tool: Tool, setting: ToolSetting | None) -> bool:
    """The tools of another source are off until somebody switches them on; but for the doors to
    them (``tools.catalogue``), which lead only to those that are on."""
    return (not tool.external or bool(tool.catalogue)) if setting is None else setting.enabled


def as_set(tool: Tool, setting: ToolSetting | None) -> Tool:
    """``tool`` with what an administrator made stricter. Never less strict than declared."""
    if setting is None or tool.kind is ToolKind.INTERACTION:
        return tool
    destructive = tool.destructive or setting.force_destructive
    writes = destructive or setting.force_write
    return replace(tool, destructive=destructive, kind=ToolKind.WRITE if writes else tool.kind)


def is_safe(tool: Tool, setting: ToolSetting | None) -> bool:
    """``tool`` as ``as_set`` gives it."""
    return (
        setting is not None
        and setting.safe_fingerprint == tool.fingerprint
        and not tool.destructive
    )


async def may_approve(
    db: AsyncSession, session_id: uuid.UUID, user_id: uuid.UUID, permission: str | None = None
) -> bool:
    """Whether the user may decide on write tools in the session, now; on one that asks for
    ``permission``, if given."""
    row = (
        await db.execute(
            select(Role.permissions, raw_level(user_id))
            .select_from(User)
            .join(Role, Role.id == User.role_id)
            .join(ChatSession, ChatSession.id == session_id)
            .where(User.id == user_id, User.is_active.is_(True), readable_by(user_id))
        )
    ).one_or_none()
    if row is None:
        return False
    granted = permissions.effective(row[0])
    return {
        permissions.SESSIONS_USE,
        permissions.SESSIONS_TOOLS_APPROVE,
        *([permission] if permission else ()),
    } <= granted and at_least(effective_level(row[1], granted), Level.WRITE)


async def approval_of(
    db: AsyncSession, session_id: uuid.UUID, tool: Tool
) -> SessionToolApproval | None:
    """The approval that covers ``tool`` in the session: given to this very definition, by
    somebody who could still give it."""
    if tool.destructive:
        return None
    found = await db.get(SessionToolApproval, (session_id, tool.name))
    if found is None or found.fingerprint != tool.fingerprint:
        return None
    return found if await may_approve(db, session_id, found.approved_by) else None


async def remember_approval(
    db: AsyncSession,
    session_id: uuid.UUID,
    call: ToolCallRecord,
    *,
    user_id: uuid.UUID,
    now: datetime,
) -> None:
    values = {
        "title": call.title,
        "fingerprint": call.fingerprint,
        "approved_by": user_id,
        "approved_at": now,
    }
    await db.execute(
        insert(SessionToolApproval)
        .values(session_id=session_id, tool=call.tool, **values)
        .on_conflict_do_update(
            index_elements=[SessionToolApproval.session_id, SessionToolApproval.tool], set_=values
        )
    )


async def drop_lost_approvals(
    db: AsyncSession, *conditions: Any, actor: User | None, now: datetime
) -> None:
    """Delete the approvals (those that meet ``conditions``) given by somebody who could not
    give them any more: they left the session, or lost the level or the permission. Called by
    whatever takes that away, in its transaction, so that nothing comes back if they do."""
    await db.flush()
    rows = await db.execute(
        select(SessionToolApproval, ChatSession.visibility)
        .join(ChatSession, ChatSession.id == SessionToolApproval.session_id)
        .where(*conditions)
        .order_by(SessionToolApproval.session_id, SessionToolApproval.tool)
    )
    for approval, visibility in rows.all():
        if await may_approve(db, approval.session_id, approval.approved_by):
            continue
        await db.delete(approval)
        audit.record(
            db,
            actor,
            AuditAction.TOOL_APPROVAL_REVOKED,
            AuditTarget.SESSION,
            approval.session_id,
            {
                "tool": approval.tool,
                "approved_by": str(approval.approved_by),
                "reason": "approver_lost_access",
            },
            actor_username="system" if actor is None else None,
            at=now,
            personal=visibility != SessionVisibility.SHARED.value,
        )
    await db.flush()


async def effect_unknown(
    db: AsyncSession, session_id: uuid.UUID, tool: Tool, arguments: dict[str, Any]
) -> bool:
    """Whether this very call was made before in the session and nobody knows how it ended: it
    is not made again unless a person says so."""
    same = ToolCallRecord.tool == tool.name
    if tool.http is not None:
        # The history keeps the name of then; the request is the same under another one.
        method, template = tool.http
        same = or_(
            same,
            and_(
                ToolCallRecord.http_method == method,
                ToolCallRecord.http_template == template,
            ),
        )
    found = await db.execute(
        # access: internal — whether such a call exists; nothing of it is returned
        select(ToolCallRecord.id)
        .join(Message, Message.id == ToolCallRecord.message_id)
        .where(
            Message.session_id == session_id,
            same,
            ToolCallRecord.status == CallStatus.EFFECT_UNKNOWN.value,
            ToolCallRecord.arguments == arguments,
        )
        .limit(1)
    )
    return found.first() is not None


# --- verdict and limits ----------------------------------------------------------------


async def current_verdict(db: AsyncSession, session_id: uuid.UUID) -> SessionVerdict | None:
    return (await current_verdicts(db, [session_id])).get(session_id)


async def current_verdicts(
    db: AsyncSession, session_ids: Collection[uuid.UUID]
) -> dict[uuid.UUID, SessionVerdict]:
    """The verdict of each session: the latest one. One of the model counts while its answer
    is the active variant, and unless a person set theirs after that answer began."""
    if not session_ids:
        return {}
    answer, person = aliased(Message), aliased(SessionVerdict)
    overruled = exists().where(
        person.session_id == SessionVerdict.session_id,
        person.message_id.is_(None),
        person.created_at >= answer.created_at,
    )
    rows = await db.execute(
        select(SessionVerdict)
        .ext(distinct_on(SessionVerdict.session_id))
        .outerjoin(answer, answer.id == SessionVerdict.message_id)
        .where(
            SessionVerdict.session_id.in_(session_ids),
            or_(SessionVerdict.message_id.is_(None), and_(answer.active, not_(overruled))),
        )
        .order_by(
            SessionVerdict.session_id,
            SessionVerdict.created_at.desc(),
            SessionVerdict.step.desc().nulls_first(),
            SessionVerdict.id,
        )
    )
    return {verdict.session_id: verdict for verdict in rows.scalars()}


async def readable_verdicts(
    db: AsyncSession, session_ids: Collection[uuid.UUID], viewer: Viewer
) -> dict[uuid.UUID, SessionVerdict]:
    """``current_verdicts`` of sessions ``viewer`` may read, without those set by an answer
    withheld from them."""
    found = await current_verdicts(db, session_ids)
    # Answers of those sessions, by the rule of the message list.
    rows = await db.execute(
        select(Message, ChatSession, queries.answer_not_withheld(viewer))
        .join(ChatSession, ChatSession.id == Message.session_id)
        .where(Message.id.in_([v.message_id for v in found.values() if v.message_id is not None]))
    )
    readable: set[uuid.UUID | None] = {None}
    for answer, chat, shown in rows.all():
        if answer.status == MessageStatus.STREAMING.value:
            asker = (await store.answer_askers(db, [answer.id])).get(answer.id)
            shown = await running_answer_readable(db, chat, answer, asker, viewer)
        if shown:
            readable.add(answer.id)
    return {session: v for session, v in found.items() if v.message_id in readable}


async def _verdict_of_run(db: AsyncSession, message_id: uuid.UUID) -> SessionVerdict | None:
    """The latest verdict this very answer set, unless a person set one since it began."""
    person = aliased(SessionVerdict)
    overruled = exists().where(
        person.session_id == SessionVerdict.session_id,
        person.message_id.is_(None),
        person.created_at >= Message.created_at,
    )
    return (
        await db.execute(
            select(SessionVerdict)
            .join(Message, Message.id == SessionVerdict.message_id)
            .where(SessionVerdict.message_id == message_id, not_(overruled))
            .order_by(
                SessionVerdict.created_at.desc(), SessionVerdict.step.desc(), SessionVerdict.id
            )
            .limit(1)
        )
    ).scalar_one_or_none()


async def _autonomous(
    db: AsyncSession, session_id: uuid.UUID, granted: frozenset[str], unattended: bool
) -> bool:
    """Whether an answer goes on by itself: the session is set so, its owner may set it so now,
    and so may who has the answer written (``granted``: what they hold now, narrowed to their
    API key, which never carries it). In a session of a playbook the integration says it for the
    owner, and for the playbook that asks (``unattended``)."""
    if not unattended and permissions.SESSIONS_AUTONOMY not in granted:
        return False
    by_integration = await db.execute(
        select(Integration.id)
        .join(IntegrationSession, IntegrationSession.integration_id == Integration.id)
        .join(ChatSession, ChatSession.id == IntegrationSession.session_id)
        .where(
            ChatSession.id == session_id,
            ChatSession.autonomy,
            Integration.enabled,
            Integration.allow_autonomy,
        )
    )
    if by_integration.first() is not None:
        return True
    if unattended:
        return False
    owner = (
        await db.execute(
            select(Role.permissions)
            .join(User, User.role_id == Role.id)
            .join(ChatSession, ChatSession.owner_id == User.id)
            .where(ChatSession.id == session_id, ChatSession.autonomy, User.is_active)
        )
    ).scalar_one_or_none()
    return owner is not None and permissions.SESSIONS_AUTONOMY in permissions.effective(owner)


async def allowance(
    db: AsyncSession,
    session_id: uuid.UUID,
    message_id: uuid.UUID,
    granted: frozenset[str],
    settings: Settings,
    *,
    unattended: bool = False,
) -> int:
    """The steps the answer ``message_id`` may take, by the settings, the rights and the
    verdict it set, as they are now."""
    if not await _autonomous(db, session_id, granted, unattended):
        return settings.tool_steps_manual
    own = await db.scalar(select(ChatSession.step_limit).where(ChatSession.id == session_id))
    if own is not None:
        return own
    verdict = await _verdict_of_run(db, message_id)
    if (
        verdict is not None
        and verdict.verdict == Verdict.TRUE_POSITIVE.value
        and verdict.severity in (Severity.HIGH.value, Severity.CRITICAL.value)
        and verdict.confidence >= settings.verdict_confidence_floor
    ):
        return max(settings.tool_steps_investigation, settings.tool_steps_default)
    return settings.tool_steps_default


# --- reading ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CallState:
    row: ToolCallRecord
    # Documents behind the result: (id, number) of the version read, where it is known.
    documents: Mapping[uuid.UUID, tuple[uuid.UUID, int] | None] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class StepState:
    row: MessageStep
    calls: list[CallState] = field(default_factory=list)


@dataclass(frozen=True, slots=True)
class RunState:
    status: str
    tools: str | None
    limit: str | None
    steps: list[StepState] = field(default_factory=list)


async def load(
    db: AsyncSession,
    message_ids: Sequence[uuid.UUID],
    *,
    only: Collection[uuid.UUID] | None = None,
    views: bool = False,
) -> dict[uuid.UUID, RunState]:
    """The steps and calls of each answer, unfiltered: every caller decides who sees them.
    ``only``: of the calls, these. ``views``: with ``result_view``, for who shows results."""
    ids = list(message_ids)
    if not ids:
        return {}
    fresh = {"populate_existing": True}
    answers = await db.execute(
        select(Message.id, Message.status, Message.tools, Message.limit_reached).where(
            Message.id.in_(ids)
        )
    )
    result = {row[0]: RunState(row[1], row[2], row[3]) for row in answers.all()}
    steps = (
        await db.execute(
            select(MessageStep)
            .where(MessageStep.message_id.in_(ids))
            .order_by(MessageStep.message_id, MessageStep.step)
            .execution_options(**fresh)
        )
    ).scalars()
    by_step: dict[tuple[uuid.UUID, int], StepState] = {}
    for step in steps:
        state = by_step[(step.message_id, step.step)] = StepState(step)
        result[step.message_id].steps.append(state)
    # access: internal — results are filtered by ``withheld_calls`` before they are shown
    wanted = select(ToolCallRecord).where(ToolCallRecord.message_id.in_(ids))
    if only is not None:
        wanted = wanted.where(ToolCallRecord.id.in_(only))
    if views:
        wanted = wanted.options(undefer(ToolCallRecord.result_view))
    calls = list(
        (
            await db.execute(
                wanted.order_by(ToolCallRecord.step, ToolCallRecord.ordinal).execution_options(
                    **fresh
                )
            )
        ).scalars()
    )
    # access: internal — ids only: they decide who may see a result
    links = await db.execute(
        select(
            ToolCallDocument.tool_call_id,
            ToolCallDocument.document_id,
            DocumentVersion.id,
            DocumentVersion.number,
        )
        .outerjoin(DocumentVersion, DocumentVersion.id == ToolCallDocument.version_id)
        .where(ToolCallDocument.tool_call_id.in_([c.id for c in calls]))
    )
    documents: dict[uuid.UUID, dict[uuid.UUID, tuple[uuid.UUID, int] | None]] = {}
    for call_id, document_id, version_id, number in links.all():
        version = None if version_id is None else (version_id, number)
        documents.setdefault(call_id, {})[document_id] = version
    for call in calls:
        if (found := by_step.get((call.message_id, call.step))) is not None:
            found.calls.append(CallState(call, documents.get(call.id, {})))
    return result


async def sizes(
    db: AsyncSession, message_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, tuple[int, int]]:
    """(steps, tool calls) of each answer. For whoever may read the answers."""
    ids = list(message_ids)
    if not ids:
        return {}
    calls = (
        # access: internal — counts for whoever may read the answers
        select(func.count())
        .where(ToolCallRecord.message_id == MessageStep.message_id)
        .correlate(MessageStep)
        .scalar_subquery()
    )
    rows = await db.execute(
        select(MessageStep.message_id, func.count(), calls)
        .where(MessageStep.message_id.in_(ids))
        .group_by(MessageStep.message_id)
    )
    return {row[0]: (int(row[1]), int(row[2])) for row in rows.all()}


async def withheld_calls(
    db: AsyncSession, calls: Iterable[CallState], viewer: Viewer
) -> set[uuid.UUID]:
    """Of ``calls``, those with a document behind them that ``viewer`` may not read now, and
    those of a tool whose permission they do not hold. No exception for anybody: this is about
    what tools return, not about an answer."""
    calls = list(calls)
    wanted = {d for call in calls for d in call.documents}
    readable = await queries.readable_documents(db, list(wanted), viewer)
    return {
        call.row.id
        for call in calls
        if not call.documents.keys() <= readable or not may_see(call.row, viewer)
    }


def may_see(call: ToolCallRecord, viewer: Viewer) -> bool:
    """Whether ``viewer`` holds the permission of the tool: what it works on is only for them."""
    return not call.permission or call.permission in viewer.permissions


async def running_answer_readable(
    db: AsyncSession, chat: ChatSession, message: Message, asker: uuid.UUID | None, viewer: Viewer
) -> bool:
    """Whether ``viewer`` may read an answer while it is written, as the live channel
    decides it: by the documents behind it so far. Read what is shown before asking this:
    the documents are recorded before anything made from them."""
    if viewer.user_id == asker and not viewer.narrowed:
        return True
    # access: internal — ids only: they decide who may read the answer
    documents = await db.execute(
        select(MessageProvenance.document_id).where(MessageProvenance.message_id == message.id)
    )
    begun = await db.execute(
        select(MessageStep.step).where(MessageStep.message_id == message.id).limit(1)
    )
    if begun.first() is None:  # its sources are not known yet
        return False
    return not await queries.documents_hidden_from(
        db,
        list(documents.scalars()),
        viewer,
        acknowledged_authors=(
            *chat.acknowledged_authors,
            *(message.acknowledged_author_ids or ()),
        ),
    )
