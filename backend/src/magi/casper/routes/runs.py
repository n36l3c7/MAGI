"""Steps of answers, decisions on tool calls, verdicts, and the tools themselves.

Reading the steps of an answer follows the answer: withheld from whoever may not read it.
What a tool was asked and returned is shown, besides, only to who holds the permission of the
tool and may read every document behind it (``casper.run_views``).

Deciding on a call that waits needs the ``write`` level in the session, an answer the caller
may read, and for a confirmation ``sessions.tools.approve``, which no API key carries. What is
confirmed is the call as it is stored: the decision names the hash of the arguments shown, and
the first decision wins. Whoever is not shown the arguments does not decide on them.
"""

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal, Self

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import AfterValidator, BaseModel, Field, StringConstraints, model_validator
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import audit, live, permissions, session_access
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.deps import (
    AuthContext,
    DbSession,
    api_error,
    hold_account,
    require,
    require_any,
)
from magi.casper.models import ChatSession, Message, MessageStatus
from magi.casper.routes.chat_sessions import private
from magi.casper.routes.common import Pagination
from magi.casper.routes.sources import MessageContextOut, message_context_out
from magi.casper.run_views import (
    CallStatusName,
    DecisionName,
    HttpTargetOut,
    LimitName,
    StepOut,
    ToolCallOut,
    ToolKindName,
    ToolsName,
    VerdictOut,
    person_out,
    steps_out,
    verdicts_out,
)
from magi.casper.schemas import (
    AskerOut,
    Listing,
    Page,
    StrictModel,
    no_nul,
)
from magi.casper.session_access import Level, SessionAccess, at_least, require_write
from magi.integrations import nik, playbooks
from magi.integrations.models import NIK
from magi.integrations.views import Category, ResultView, TableView, category
from magi.orchestrator import queries, runs, store
from magi.orchestrator.models import (
    WAITING,
    CallDecision,
    CallStatus,
    SessionToolApproval,
    SessionVerdict,
    Severity,
    ToolCallRecord,
    ToolKind,
    ToolSetting,
    Verdict,
)
from magi.orchestrator.queries import Viewer
from magi.orchestrator.tools import BUILTIN, SEPARATOR, Tool, registry

router = APIRouter(tags=["tools"])

Member = Annotated[AuthContext, Depends(require(permissions.SESSIONS_USE))]
Approver = Annotated[AuthContext, Depends(require(permissions.SESSIONS_TOOLS_APPROVE))]
Admin = Annotated[AuthContext, Depends(require(permissions.SETTINGS_MANAGE))]
# Which of the two is needed depends on the source of the tool: see ``_may_set``.
ToolAdmin = Annotated[
    AuthContext,
    Depends(require_any(permissions.SETTINGS_MANAGE, permissions.INTEGRATIONS_MANAGE)),
]

VERDICTS_LIMIT = 100


def _viewer(ctx: AuthContext) -> Viewer:
    return Viewer(
        ctx.user.id, ctx.has(permissions.DOCUMENTS_READ_SHARED), ctx.narrowed, ctx.permissions
    )


def _message_not_found() -> HTTPException:
    return api_error(status.HTTP_404_NOT_FOUND, "message_not_found", "Message not found")


def _call_not_found() -> HTTPException:
    return api_error(status.HTTP_404_NOT_FOUND, "tool_call_not_found", "Tool call not found")


async def _may_read(db: AsyncSession, chat: ChatSession, answer: Message, viewer: Viewer) -> bool:
    """Whether the viewer may read the answer now, also while it is written. Asked after
    what is shown was read: the documents behind it are recorded first."""
    if answer.status == MessageStatus.STREAMING.value:
        asker = (await store.answer_askers(db, [answer.id])).get(answer.id)
        return await runs.running_answer_readable(db, chat, answer, asker, viewer)
    return not await queries.withheld_answers(db, chat, viewer, [answer])


async def _answer(
    db: AsyncSession, ctx: AuthContext, session_id: uuid.UUID, message_id: uuid.UUID
) -> tuple[ChatSession, Message]:
    chat = (await session_access.load(db, ctx, session_id)).chat
    answer = (
        await db.execute(
            select(Message).where(
                Message.id == message_id,
                Message.session_id == session_id,
                Message.role == "assistant",
            )
        )
    ).scalar_one_or_none()
    if answer is None:
        raise _message_not_found()
    return chat, answer


# --- steps -----------------------------------------------------------------------------


class AnswerStepsOut(BaseModel):
    message_id: uuid.UUID
    status: Literal["complete", "streaming", "error", "cancelled"]
    # The caller may not read the answer: nothing else is told.
    withheld: bool = False
    # ``unsupported``: the model cannot use tools. None: none was declared, or an old answer.
    tools: ToolsName | None = None
    limit_reached: LimitName | None = None
    # Empty for answers written before steps were recorded.
    steps: list[StepOut] = []


@router.get("/sessions/{session_id}/messages/{message_id}/steps")
async def get_steps(
    session_id: uuid.UUID, message_id: uuid.UUID, ctx: Member, db: DbSession
) -> AnswerStepsOut:
    chat, answer = await _answer(db, ctx, session_id, message_id)
    viewer = _viewer(ctx)
    state = (await runs.load(db, [answer.id], views=True))[answer.id]
    steps = (await steps_out(db, [state], viewer, results=True))[0]
    if not await _may_read(db, chat, answer, viewer):
        return AnswerStepsOut(message_id=answer.id, status=answer.status, withheld=True)  # type: ignore[arg-type]
    return AnswerStepsOut(
        message_id=answer.id,
        status=state.status,  # type: ignore[arg-type]  # database checked, like those below
        tools=state.tools,  # type: ignore[arg-type]
        limit_reached=state.limit,  # type: ignore[arg-type]
        steps=steps,
    )


class NikCallOut(BaseModel):
    """A call to Nik, as ``ToolCallOut`` shows it to the caller. When ``withheld``, the
    arguments, the summary and everything about the result are left out."""

    call_id: uuid.UUID
    message_id: uuid.UUID
    step: int
    ordinal: int
    # When the model asked for it.
    time: datetime
    tool: str
    title: str
    category: Category
    status: CallStatusName
    withheld: bool
    arguments: dict[str, Any]
    summary: str
    decision: DecisionName | None
    decision_note: str | None
    decided_by: AskerOut | None
    decided_at: datetime | None
    error: str | None
    at_field_blocked: bool
    tlp: str | None
    web_url: str | None
    operation: HttpTargetOut | None
    truncated: bool
    result_view: ResultView | None


def _nik_call(message_id: uuid.UUID, call: ToolCallOut, row: ToolCallRecord) -> NikCallOut:
    view = call.result_view
    summary = call.summary
    if not summary and isinstance(view, TableView):
        summary = f"{view.total} rows"
    return NikCallOut(
        call_id=call.id,
        message_id=message_id,
        step=call.step,
        ordinal=call.ordinal,
        time=call.requested_at,
        tool=call.tool,
        title=call.title,
        category=category(row.http_method, row.http_template),
        status=call.status,
        withheld=call.withheld,
        arguments=call.arguments,
        summary=summary,
        decision=call.decision,
        decision_note=call.decision_note,
        decided_by=call.decided_by,
        decided_at=call.decided_at,
        error=call.error,
        at_field_blocked=call.at_field_blocked,
        tlp=call.tlp,
        web_url=call.web_url,
        operation=call.http,
        truncated=call.truncated,
        result_view=view,
    )


async def _not_shown(
    db: AsyncSession, chat: ChatSession, viewer: Viewer, message_ids: set[uuid.UUID]
) -> set[uuid.UUID]:
    """Of ``message_ids``, answers of ``chat``, those the viewer may not read now, and those
    that are not there any more."""
    answers = list(
        (
            await db.execute(
                select(Message)
                .where(Message.id.in_(message_ids))
                .execution_options(populate_existing=True)
            )
        ).scalars()
    )
    ended = [a for a in answers if a.status != MessageStatus.STREAMING.value]
    hidden = await queries.withheld_answers(db, chat, viewer, ended)
    for answer in answers:
        if answer.status == MessageStatus.STREAMING.value:
            if not await _may_read(db, chat, answer, viewer):
                hidden.add(answer.id)
    return hidden | (message_ids - {a.id for a in answers})


@router.get("/sessions/{session_id}/nik-activity")
async def nik_activity(
    session_id: uuid.UUID, ctx: Member, db: DbSession, page: Pagination
) -> Page[NikCallOut]:
    """Every call to Nik of the answers the caller may read, oldest first."""
    chat = (await session_access.load(db, ctx, session_id)).chat
    viewer = _viewer(ctx)
    found = (
        await db.execute(
            # access: internal — ids only; answers and results are filtered below
            select(ToolCallRecord.id, ToolCallRecord.message_id)
            .join(Message, Message.id == ToolCallRecord.message_id)
            .where(
                Message.session_id == session_id,
                ToolCallRecord.tool.startswith(NIK + SEPARATOR, autoescape=True),
            )
            .order_by(
                ToolCallRecord.requested_at,
                Message.seq,
                ToolCallRecord.step,
                ToolCallRecord.ordinal,
                ToolCallRecord.id,
            )
        )
    ).all()
    hidden_or_gone = await _not_shown(db, chat, viewer, {row[1] for row in found})
    listed = [(call_id, m) for call_id, m in found if m not in hidden_or_gone]
    shown = listed[page.offset : page.offset + page.limit]
    states = await runs.load(
        db, list({m for _, m in shown}), only=[call_id for call_id, _ in shown], views=True
    )
    steps = await steps_out(db, list(states.values()), viewer, results=True)
    calls = {
        call.id: (message_id, call)
        for message_id, of_answer in zip(states, steps, strict=True)
        for step in of_answer
        for call in step.calls
    }
    rows = {c.row.id: c.row for state in states.values() for s in state.steps for c in s.calls}
    # Asked again after what is shown was read: the documents behind it are recorded first.
    lost = await _not_shown(db, chat, viewer, set(states))
    # A session deleted or taken away meanwhile answers like one that never was.
    await session_access.load(db, ctx, session_id)
    items = [
        _nik_call(*calls[call_id], rows[call_id])
        for call_id, m in shown
        if call_id in calls and m not in lost
    ]
    return Page(
        items=items,
        total=len(listed) - (len(shown) - len(items)),
        limit=page.limit,
        offset=page.offset,
    )


class ResultSentOut(BaseModel):
    call_id: uuid.UUID
    tool: str
    # The caller may not read a document behind it: no content.
    withheld: bool
    # Exactly what the model was given.
    content: str | None


class AppendedOut(BaseModel):
    """What one step added to the requests after it."""

    step: int
    # What the model wrote, then the calls it made.
    text: str
    calls: list[ToolCallOut]
    # What the calls returned, in the same order.
    results: list[ResultSentOut]
    # What the server added after them, in the same message ("": nothing).
    notice: str


class ToolDeclarationOut(BaseModel):
    name: str
    description: str
    parameters: dict[str, Any]


class StepContextOut(BaseModel):
    """What the model was sent for one step: ``context``, then ``appended`` in order."""

    step: int
    tool_choice: Literal["auto", "none"]
    tools: list[ToolDeclarationOut]
    # The context of the question, the same for every step. Its items are the sources in the
    # request of this step, those found by tools included.
    context: MessageContextOut
    appended: list[AppendedOut]


@router.get("/sessions/{session_id}/messages/{message_id}/steps/{step}/context")
async def get_step_context(
    session_id: uuid.UUID, message_id: uuid.UUID, step: int, ctx: Member, db: DbSession
) -> StepContextOut:
    chat, answer = await _answer(db, ctx, session_id, message_id)
    viewer = _viewer(ctx)
    state = (await runs.load(db, [answer.id]))[answer.id]
    context, declared = await message_context_out(db, ctx, chat, answer.id, step=step)
    steps = (await steps_out(db, [state], viewer, results=False))[0]
    withheld = await runs.withheld_calls(db, [c for s in state.steps for c in s.calls], viewer)
    # Like any answer, one still being written has no saved context yet: a 404 above.
    if await queries.withheld_answers(db, chat, viewer, [answer]):
        raise api_error(
            status.HTTP_403_FORBIDDEN, "answer_withheld", "You may not read this answer"
        )
    current = next((s for s in state.steps if s.row.step == step), None)
    if current is None:
        raise api_error(status.HTTP_404_NOT_FOUND, "step_not_found", "Step not found")
    # A step that was interrupted left nothing to the ones after it.
    sent = [
        (earlier, shown)
        for earlier, shown in zip(state.steps, steps, strict=True)
        if earlier.row.step < step and not shown.interrupted
    ]
    following = [*(earlier for earlier, _ in sent[1:]), current]
    return StepContextOut(
        step=step,
        tool_choice="none" if current.row.tool_choice == "none" else "auto",
        tools=[ToolDeclarationOut.model_validate(t) for t in declared],
        context=context,
        appended=[
            AppendedOut(
                step=earlier.row.step,
                text=earlier.row.text,
                calls=shown.calls,
                results=[
                    ResultSentOut(
                        call_id=c.row.id,
                        tool=c.row.tool,
                        withheld=c.row.id in withheld,
                        content=None if c.row.id in withheld else c.row.result_text,
                    )
                    for c in earlier.calls
                ],
                notice=after.row.notice,
            )
            for (earlier, shown), after in zip(sent, following, strict=False)
        ],
    )


# --- decisions -------------------------------------------------------------------------


class PendingCallOut(BaseModel):
    session_id: uuid.UUID
    session_title: str
    message_id: uuid.UUID
    call: ToolCallOut


class PendingCallsOut(BaseModel):
    items: list[PendingCallOut]


@router.get("/tool-calls/pending")
async def pending_calls(ctx: Member, db: DbSession) -> PendingCallsOut:
    """The calls that wait for the caller: confirmations they may decide, questions they may
    reply to, in every session, oldest first."""
    rows = (
        await db.execute(
            # access: internal — calls of readable sessions; each filtered by ``_may_read`` below
            select(ToolCallRecord, Message, ChatSession, session_access.raw_level(ctx.user.id))
            .join(Message, Message.id == ToolCallRecord.message_id)
            .join(ChatSession, ChatSession.id == Message.session_id)
            .where(
                ToolCallRecord.status.in_(WAITING),
                ToolCallRecord.expires_at > ctx.now,
                Message.status == MessageStatus.STREAMING.value,
                session_access.readable_by(ctx.user.id),
            )
            .order_by(ToolCallRecord.requested_at, ToolCallRecord.id)
        )
    ).all()
    viewer = _viewer(ctx)
    items: list[PendingCallOut] = []
    for call, answer, chat, raw in rows:
        if not at_least(session_access.effective_level(raw, ctx.permissions), Level.WRITE):
            continue
        confirmation = call.status == CallStatus.AWAITING_CONFIRMATION.value
        if confirmation and not ctx.has(permissions.SESSIONS_TOOLS_APPROVE):
            continue
        shown = await _call_out(db, call, viewer)
        if shown is None or shown.withheld or not await _may_read(db, chat, answer, viewer):
            continue
        items.append(
            PendingCallOut(
                session_id=chat.id, session_title=chat.title, message_id=answer.id, call=shown
            )
        )
    return PendingCallsOut(items=items)


async def _call_out(db: AsyncSession, call: ToolCallRecord, viewer: Viewer) -> ToolCallOut | None:
    state = (await runs.load(db, [call.message_id])).get(call.message_id)
    if state is None:
        return None
    steps = (await steps_out(db, [state], viewer, results=False))[0]
    return next((c for s in steps for c in s.calls if c.id == call.id), None)


Note = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=2000), AfterValidator(no_nul)
]


class DecisionBody(StrictModel):
    decision: Literal["once", "session", "deny"]
    # ``ToolCallOut.arguments_hash`` of the call as it was shown.
    arguments_hash: Annotated[str, StringConstraints(min_length=64, max_length=64)]
    # Given to the model with a refusal.
    note: Note | None = None

    @model_validator(mode="after")
    def _note_of_refusals(self) -> Self:
        if self.note and self.decision != "deny":
            raise ValueError("a note goes with a refusal")
        return self


class ReplyBody(StrictModel):
    # Position among the options, from 0.
    option: Annotated[int, "0-based"] | None = None
    text: Note | None = None

    @model_validator(mode="after")
    def _something(self) -> Self:
        if self.option is None and not self.text:
            raise ValueError("choose an option or write a text")
        return self


async def _waiting_call(
    db: AsyncSession, ctx: AuthContext, session_id: uuid.UUID, call_id: uuid.UUID, kind: ToolKind
) -> tuple[SessionAccess, ToolCallRecord]:
    """A call of the session the caller may decide on. Under the session row lock, as
    changes of its members are. A call they may not see does not exist for them."""
    found = await session_access.load(db, ctx, session_id, lock=True)
    require_write(found)
    row = (
        await db.execute(
            # access: internal — one call by id; shown only after ``_may_read`` below
            select(ToolCallRecord, Message)
            .join(Message, Message.id == ToolCallRecord.message_id)
            .where(ToolCallRecord.id == call_id, Message.session_id == session_id)
        )
    ).one_or_none()
    if row is None:
        raise _call_not_found()
    call, answer = row
    if call.kind != kind.value or not await _may_read(db, found.chat, answer, _viewer(ctx)):
        raise _call_not_found()
    if not runs.may_see(call, _viewer(ctx)):
        raise api_error(
            status.HTTP_403_FORBIDDEN, "tool_call_withheld", "You may not see what this call does"
        )
    return found, call


def _already_decided() -> HTTPException:
    return api_error(
        status.HTTP_409_CONFLICT, "already_decided", "This call does not wait for a decision"
    )


async def _shown(db: AsyncSession, call: ToolCallRecord, viewer: Viewer) -> ToolCallOut:
    shown = await _call_out(db, call, viewer)
    if shown is None:  # pragma: no cover - its answer was just read
        raise _call_not_found()
    return shown


@router.post("/sessions/{session_id}/tool-calls/{call_id}/decision")
async def decide_call(
    session_id: uuid.UUID,
    call_id: uuid.UUID,
    body: DecisionBody,
    ctx: Member,
    _approver: Approver,
    db: DbSession,
) -> ToolCallOut:
    """Allow a tool call that changes something, once or for the rest of the session, or
    refuse it."""
    found, call = await _waiting_call(db, ctx, session_id, call_id, ToolKind.WRITE)
    chat = found.chat
    if body.arguments_hash != call.arguments_hash:
        raise api_error(
            status.HTTP_409_CONFLICT, "arguments_changed", "These are not the arguments of the call"
        )
    decision = CallDecision(body.decision)
    if call.destructive and decision is CallDecision.SESSION:
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "destructive_tool",
            "What this tool does cannot be undone: it is confirmed call by call",
        )
    note = body.note or None
    if not await runs.decide(db, call_id, decision, user_id=ctx.user.id, note=note, now=ctx.now):
        raise _already_decided()
    if decision is CallDecision.SESSION:
        await runs.remember_approval(db, chat.id, call, user_id=ctx.user.id, now=ctx.now)
    denied = decision is CallDecision.DENY
    audit.record(
        db,
        ctx.user,
        AuditAction.TOOL_CALL_DENIED if denied else AuditAction.TOOL_CALL_APPROVED,
        AuditTarget.TOOL_CALL,
        call_id,
        {
            "session_id": str(chat.id),
            "message_id": str(call.message_id),
            "tool": call.tool,
            "decision": decision.value,
            "arguments_hash": call.arguments_hash,
        },
        at=ctx.now,
        personal=private(chat),
    )
    await db.commit()
    live.call_decided(call_id)
    return await _shown(db, call, _viewer(ctx))


@router.post("/sessions/{session_id}/tool-calls/{call_id}/answer")
async def answer_question(
    session_id: uuid.UUID, call_id: uuid.UUID, body: ReplyBody, ctx: Member, db: DbSession
) -> ToolCallOut:
    """Reply to a question the model asked: one of its options, a text, or both."""
    return await record_reply(db, ctx, session_id, call_id, body, by_playbook=False)


async def record_reply(
    db: AsyncSession,
    ctx: AuthContext,
    session_id: uuid.UUID,
    call_id: uuid.UUID,
    body: ReplyBody,
    *,
    by_playbook: bool,
) -> ToolCallOut:
    """``by_playbook``: the reply is not of the user behind ``ctx``, nor of anybody else."""
    found, call = await _waiting_call(db, ctx, session_id, call_id, ToolKind.INTERACTION)
    options = list((call.question or {}).get("options", ()))
    if body.option is not None and not 0 <= body.option < len(options):
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "unknown_option", "There is no such option"
        )
    chosen = None if body.option is None else str(options[body.option])
    if by_playbook:
        reply, decision, user_id = (
            playbooks.reply_text(chosen, body.text),
            CallDecision.PLAYBOOK,
            None,
        )
    else:
        reply = "\n".join(part for part in (chosen, body.text) if part)
        decision, user_id = CallDecision.ANSWER, ctx.user.id
    if not await runs.decide(db, call_id, decision, user_id=user_id, note=reply, now=ctx.now):
        raise _already_decided()
    # That there was a reply, never what it says.
    audit.record(
        db,
        ctx.user,
        AuditAction.TOOL_CALL_ANSWERED,
        AuditTarget.TOOL_CALL,
        call_id,
        {
            "session_id": str(session_id),
            "message_id": str(call.message_id),
            "tool": call.tool,
            **({"by": "playbook"} if by_playbook else {}),
        },
        at=ctx.now,
        personal=private(found.chat),
    )
    await db.commit()
    live.call_decided(call_id)
    return await _shown(db, call, _viewer(ctx))


class ToolApprovalOut(BaseModel):
    tool: str
    title: str
    approved_by: AskerOut | None
    approved_at: datetime
    # False: the tool changed since, or who gave it may not give it any more. Asked again.
    active: bool


@router.get("/sessions/{session_id}/tool-approvals")
async def list_approvals(
    session_id: uuid.UUID, ctx: Member, db: DbSession
) -> Listing[ToolApprovalOut]:
    """The tools approved for the rest of the session."""
    await session_access.load(db, ctx, session_id)
    rows = list(
        (
            await db.execute(
                select(SessionToolApproval)
                .where(SessionToolApproval.session_id == session_id)
                .order_by(SessionToolApproval.tool)
            )
        ).scalars()
    )
    people = await store.people_of(db, [r.approved_by for r in rows])
    known = await registry.collect(db, None) if rows else {}
    settings = await runs.tool_settings(db)
    found = []
    for row in rows:
        tool = known.get(row.tool)
        valid = tool is not None and (
            await runs.approval_of(db, session_id, runs.as_set(tool, settings.get(row.tool)))
            is not None
        )
        found.append(
            ToolApprovalOut(
                tool=row.tool,
                title=row.title,
                approved_by=person_out(row.approved_by, people),
                approved_at=row.approved_at,
                active=valid,
            )
        )
    return Listing.of(found)


@router.delete(
    "/sessions/{session_id}/tool-approvals/{tool}", status_code=status.HTTP_204_NO_CONTENT
)
async def revoke_approval(session_id: uuid.UUID, tool: str, ctx: Member, db: DbSession) -> Response:
    """Ask again before each call of the tool. Anybody with the ``write`` level may."""
    found = await session_access.load(db, ctx, session_id, lock=True)
    require_write(found)
    removed = await db.execute(
        delete(SessionToolApproval)
        .where(SessionToolApproval.session_id == session_id, SessionToolApproval.tool == tool)
        .returning(SessionToolApproval.approved_by)
    )
    approved_by = removed.scalar_one_or_none()
    if approved_by is None:
        raise api_error(status.HTTP_404_NOT_FOUND, "approval_not_found", "Approval not found")
    audit.record(
        db,
        ctx.user,
        AuditAction.TOOL_APPROVAL_REVOKED,
        AuditTarget.SESSION,
        session_id,
        {"tool": tool, "approved_by": str(approved_by)},
        at=ctx.now,
        personal=private(found.chat),
    )
    await db.commit()
    live.hub.session_changed(session_id, members=False)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- verdict ---------------------------------------------------------------------------


class SessionVerdictOut(BaseModel):
    # The one that stands (``runs.current_verdict``). None: none yet, or the caller may not
    # read the answer that set it.
    current: VerdictOut | None
    # Newest first: those of people, and of the answers the caller may read, whether they
    # stand or not.
    history: list[VerdictOut]
    # The one that stands is not shown to the caller.
    withheld: bool = False


@router.get("/sessions/{session_id}/verdict")
async def get_verdict(session_id: uuid.UUID, ctx: Member, db: DbSession) -> SessionVerdictOut:
    return await _verdicts(db, ctx, (await session_access.load(db, ctx, session_id)).chat)


async def _verdicts(db: AsyncSession, ctx: AuthContext, chat: ChatSession) -> SessionVerdictOut:
    session_id = chat.id
    rows = (
        await db.execute(
            select(SessionVerdict, Message)
            .outerjoin(Message, Message.id == SessionVerdict.message_id)
            .where(SessionVerdict.session_id == session_id)
            .order_by(SessionVerdict.created_at.desc(), SessionVerdict.id)
            .limit(VERDICTS_LIMIT)
        )
    ).all()
    stands = await runs.current_verdict(db, session_id)
    viewer = _viewer(ctx)
    answers = {answer.id: answer for _, answer in rows if answer is not None}
    if stands is not None and stands.message_id is not None and stands.message_id not in answers:
        answers[stands.message_id] = await db.get_one(Message, stands.message_id)
    # None: set by a person, for whoever reads the session.
    readable: set[uuid.UUID | None] = {None}
    readable |= {i for i, a in answers.items() if await _may_read(db, chat, a, viewer)}
    shown = await verdicts_out(db, [v for v, _ in rows if v.message_id in readable])
    told = stands is not None and stands.message_id in readable
    return SessionVerdictOut(
        current=(await verdicts_out(db, [stands]))[0] if stands is not None and told else None,
        history=shown,
        withheld=stands is not None and not told,
    )


class VerdictBody(StrictModel):
    verdict: Verdict
    severity: Severity
    # How sure they are, in percent.
    confidence: Annotated[int, Field(ge=0, le=100)] = 100


@router.put("/sessions/{session_id}/verdict")
async def set_verdict(
    session_id: uuid.UUID, body: VerdictBody, ctx: Member, db: DbSession
) -> SessionVerdictOut:
    """Set or correct the verdict: anybody with the ``write`` level. It stands until somebody
    sets another one, or an answer that begins later does."""
    found = await session_access.load(db, ctx, session_id, lock=True)
    require_write(found)
    db.add(
        SessionVerdict(
            session_id=session_id,
            verdict=body.verdict.value,
            confidence=body.confidence,
            severity=body.severity.value,
            set_by=ctx.user.id,
            created_at=ctx.now,
        )
    )
    audit.record(
        db,
        ctx.user,
        AuditAction.VERDICT_SET,
        AuditTarget.SESSION,
        session_id,
        {
            "by": "person",
            "verdict": body.verdict.value,
            "confidence": body.confidence,
            "severity": body.severity.value,
        },
        at=ctx.now,
        personal=private(found.chat),
    )
    await db.commit()
    live.hub.session_changed(session_id, members=False)
    return await _verdicts(db, ctx, found.chat)


# --- the tools -------------------------------------------------------------------------


class ToolOut(BaseModel):
    name: str
    title: str
    description: str
    # As it is used: stricter than ``declared_kind`` when an administrator said so.
    kind: ToolKindName
    declared_kind: ToolKindName
    force_write: bool
    # Confirmed call by call, never safe. ``declared_destructive``: its source says so.
    destructive: bool
    declared_destructive: bool
    # ``builtin``, or the id of what offers it.
    source: str
    permission: str
    # TLP of what it returns; None: that of the documents behind each result.
    result_tlp: str | None
    # Providers that may receive what it returns; None: no list.
    allowed_providers: list[str] | None
    # The tools of another source are off until they are switched on.
    enabled: bool
    # Write tools: runs without a confirmation.
    safe: bool
    # It was marked safe, then its definition changed: it asks again.
    safe_outdated: bool
    # Switched off because its source changed its definition: switching it on accepts it.
    needs_review: bool
    # Of a tool of Nik, else null: what it was shown as, given back to make it less strict.
    definition: str | None = None
    updated_at: datetime | None
    updated_by: AskerOut | None


class ToolPatch(StrictModel):
    enabled: bool | None = None
    safe: bool | None = None
    # Make it stricter than its source says, or take that back.
    force_write: bool | None = None
    destructive: bool | None = None
    # For a tool of Nik, to switch it on or make it less strict: the one that was shown.
    definition: Annotated[str, Field(max_length=64)] | None = None

    @property
    def loosens(self) -> bool:
        return True in (self.enabled, self.safe) or False in (self.force_write, self.destructive)

    @model_validator(mode="after")
    def _no_null_fields(self) -> Self:
        if any(getattr(self, name) is None for name in self.model_fields_set):
            raise ValueError("null is not accepted")
        return self


async def _tool_out(db: AsyncSession, declared: Tool, setting: ToolSetting | None) -> ToolOut:
    by = None if setting is None else setting.updated_by
    tool = runs.as_set(declared, setting)
    safe = runs.is_safe(tool, setting)
    return ToolOut(
        name=tool.name,
        title=tool.shown,
        description=tool.description,
        kind=tool.kind.value,
        declared_kind=declared.kind.value,
        force_write=setting is not None and setting.force_write,
        destructive=tool.destructive,
        declared_destructive=declared.destructive,
        source=tool.source,
        permission=tool.permission,
        result_tlp=tool.result_tlp,
        allowed_providers=(
            None if tool.allowed_providers is None else sorted(tool.allowed_providers)
        ),
        enabled=runs.is_enabled(tool, setting),
        safe=safe,
        safe_outdated=setting is not None and setting.safe_fingerprint is not None and not safe,
        needs_review=setting is not None and setting.needs_review,
        updated_at=None if setting is None else setting.updated_at,
        updated_by=person_out(by, await store.people_of(db, [by])),
    )


@router.get("/tools")
async def list_tools(ctx: Admin, db: DbSession) -> Listing[ToolOut]:
    """Every tool a model could be offered, but for those of Nik: they are listed and managed at
    ``/integrations/nik/operations``."""
    settings = await runs.tool_settings(db)
    found = await registry.collect(db, None)
    return Listing.of(
        [
            await _tool_out(db, tool, settings.get(name))
            for name, tool in found.items()
            if tool.source != NIK
        ]
    )


def _unprocessable(code: str, message: str) -> HTTPException:
    return api_error(status.HTTP_422_UNPROCESSABLE_CONTENT, code, message)


def _state(tool: Tool, setting: ToolSetting | None) -> dict[str, bool]:
    """What an administrator can change of a tool, as the audit log keeps it."""
    now = runs.as_set(tool, setting)
    return {
        "enabled": runs.is_enabled(now, setting),
        "safe": runs.is_safe(now, setting),
        "force_write": setting is not None and setting.force_write,
        "destructive": now.destructive,
    }


async def change_tool(
    db: AsyncSession, ctx: AuthContext, tool: Tool, body: ToolPatch
) -> ToolSetting | None:
    """Apply and audit a change; the caller commits."""
    setting = (
        await db.execute(select(ToolSetting).where(ToolSetting.name == tool.name).with_for_update())
    ).scalar_one_or_none()
    before = _state(tool, setting)
    if tool.catalogue and body.model_fields_set - {"enabled"}:
        raise _unprocessable("not_an_operation", "Set the operations it leads to instead")
    if body.force_write is not None and tool.kind is not ToolKind.READ:
        raise _unprocessable("not_a_read_tool", "Only a tool that reads can be made to ask")
    if body.destructive and tool.kind is ToolKind.INTERACTION:
        raise _unprocessable("not_a_write_tool", "This tool changes nothing outside MAGI")
    if body.destructive is False and tool.destructive:
        raise _unprocessable("declared_destructive", "The source of the tool says it is")
    wanted = ToolSetting(
        name=tool.name,
        enabled=before["enabled"] if body.enabled is None else body.enabled,
        force_write=before["force_write"] if body.force_write is None else body.force_write,
        force_destructive=(
            (setting is not None and setting.force_destructive)
            if body.destructive is None
            else body.destructive
        ),
        safe_fingerprint=None if setting is None else setting.safe_fingerprint,
        # Switching it on is having looked at it.
        needs_review=setting is not None and setting.needs_review and not body.enabled,
        updated_at=ctx.now,
        updated_by=ctx.user.id,
    )
    now = runs.as_set(tool, wanted)
    if body.safe:
        if now.kind is not ToolKind.WRITE:
            raise _unprocessable(
                "not_a_write_tool", "Only a tool that changes something can be marked as safe"
            )
        if now.destructive:
            raise _unprocessable(
                "destructive_tool", "What cannot be undone is confirmed call by call"
            )
    if body.safe is not None:
        wanted.safe_fingerprint = now.fingerprint if body.safe else None
    after = _state(tool, wanted)
    if after == before:
        return setting
    saved = await db.merge(wanted)
    audit.record(
        db,
        ctx.user,
        AuditAction.TOOL_UPDATED,
        AuditTarget.TOOL,
        tool.name,
        {"before": before, "after": after},
        at=ctx.now,
    )
    return saved


def as_shown(shown: str | None, now_is: str | None) -> None:
    """What is allowed is what was looked at: a refresh may have come in between."""
    if shown is None:
        raise _unprocessable("definition_required", "Give the definition that was shown")
    if shown != now_is:
        raise api_error(
            status.HTTP_409_CONFLICT,
            "operation_changed",
            "Nik changed this since it was shown: look at it again",
        )


def _may_set(ctx: AuthContext, source: str) -> None:
    """The tools of a connected system belong to who manages it, the others to who manages the
    settings: neither permission reaches the tools of the other."""
    needed = permissions.INTEGRATIONS_MANAGE if source == NIK else permissions.SETTINGS_MANAGE
    if not ctx.has(needed):
        raise api_error(status.HTTP_403_FORBIDDEN, "permission_denied", "Permission denied")


@router.patch("/tools/{name}")
async def update_tool(name: str, body: ToolPatch, ctx: ToolAdmin, db: DbSession) -> ToolOut:
    """Switch a tool on or off for everybody, let a write tool run without asking, or make a
    tool stricter than its source says. Those of Nik need ``integrations.manage`` and, to be
    switched on or made less strict, the ``definition`` that was shown."""
    source = NIK if name.startswith(NIK + SEPARATOR) else BUILTIN
    _may_set(ctx, source)
    await hold_account(db, ctx)
    operation = None
    if source == NIK:
        # Not while a refresh replaces the operations: the name is looked up afterwards, so
        # nothing is written under one that went or is now of another operation.
        row = await nik.load(db, lock=True)
        found = None if row is None else await nik.catalogue_of(db, row.id)
        operation = None if found is None else found[1].by_name.get(name)
    tool = (await registry.collect(db, None)).get(name)
    if tool is None:
        raise api_error(status.HTTP_404_NOT_FOUND, "tool_not_found", "Tool not found")
    if operation is not None and body.loosens:
        as_shown(body.definition, operation.definition)
    setting = await change_tool(db, ctx, tool, body)
    if operation is not None and body.loosens and setting is not None:
        setting.definition = operation.definition
    await db.commit()
    out = await _tool_out(db, tool, setting)
    return out.model_copy(update={"definition": operation and operation.definition})


class SourcePatch(StrictModel):
    enabled: bool


@router.patch("/tools/sources/{source}")
async def update_source(
    source: str, body: SourcePatch, ctx: Admin, db: DbSession
) -> Listing[ToolOut]:
    """Switch on or off every tool a source offers now. One it offers later starts off, and one
    that has to be looked at again stays off. Not for Nik, whose write tools are switched on one
    by one."""
    await hold_account(db, ctx)
    tools = [t for t in (await registry.collect(db, None)).values() if t.source == source]
    if not tools or source == NIK:
        raise api_error(status.HTTP_404_NOT_FOUND, "source_not_found", "Source not found")
    # In one order, so that two of these never wait for each other.
    patch = ToolPatch(enabled=body.enabled)
    settings = await runs.tool_settings(db)
    for tool in sorted(tools, key=lambda t: t.name):
        known = settings.get(tool.name)
        if body.enabled and known is not None and known.needs_review:
            continue
        if (changed := await change_tool(db, ctx, tool, patch)) is not None:
            settings[tool.name] = changed
    await db.commit()
    return Listing.of([await _tool_out(db, tool, settings.get(tool.name)) for tool in tools])
