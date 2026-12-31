"""Chat messages: read a session's history, send a message and stream the answer.

Reading follows the session rule (``magi.casper.session_access``). Asking needs the
``write`` level (the owner, or a participant with ``sessions.collaborate``) and the
floor: retrieval then acts with the identity and permissions of whoever asks. The answer
runs on the server (``magi.casper.live``): the asker's stream is one more listener, and
closing it does not stop the answer; only ``stop`` does (wherever the answer runs). The
request's database session is closed before streaming starts.

The last turn may have several variants: asked again, with the question edited, or put to
another model beside the first answer. Each is asked like any question, by whoever asks it:
same level, floor, budget and checks, with its own provider. One variant is active, and the
session goes on from it; the others stay readable and are never sent to a model.
"""

import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar.costs import message_costs
from magi.balthasar.registry import ProviderLease, ProviderUnavailable, registry
from magi.casper import (
    attachments,
    audit,
    budget,
    floor,
    instance_settings,
    live,
    permissions,
    run_recovery,
    session_access,
)
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.bus import bus
from magi.casper.clock import Clock
from magi.casper.deps import AuthContext, ClockDep, DbSession, api_error, hold_account, require
from magi.casper.models import (
    Attachment,
    ChatSession,
    Message,
    MessageStatus,
    SessionVisibility,
    User,
)
from magi.casper.routes.chat_sessions import private, validate_selection
from magi.casper.routes.common import Pagination
from magi.casper.routes.live import AccessMark
from magi.casper.schemas import (
    AttachmentOut,
    CitationOut,
    CompareBody,
    FeedbackSummaryOut,
    Listing,
    MessageCreate,
    MessageEdit,
    MessageOut,
    MyFeedbackOut,
    Page,
    VariantOut,
)
from magi.casper.session_access import Level
from magi.casper.sse import Emit, EventStreamResponse
from magi.integrations.models import IntegrationSession
from magi.orchestrator import attachments as sending
from magi.orchestrator import checkpoint, feedback, runs, store
from magi.orchestrator.pipeline import PastMessage, TurnInput, reads_images
from magi.orchestrator.queries import (
    NOT_REVIEWED,
    Viewer,
    message_citations,
    review_dates,
    withheld_answers,
)
from magi.orchestrator.turn import Turn, abort_turn

router = APIRouter(prefix="/sessions", tags=["messages"])

Member = Annotated[AuthContext, Depends(require(permissions.SESSIONS_USE))]

CODE_STREAM_IN_PROGRESS = "stream_in_progress"
CODE_NOT_STREAMING = "not_streaming"
CODE_STOP_NOT_ALLOWED = "stop_not_allowed"
CODE_MESSAGE_NOT_FOUND = "message_not_found"
CODE_NOT_LAST_TURN = "not_last_turn"


@router.get("/{session_id}/messages")
async def list_messages(
    session_id: uuid.UUID, ctx: Member, db: DbSession, page: Pagination
) -> Page[MessageOut]:
    chat = (await session_access.load(db, ctx, session_id)).chat
    total = (
        await db.execute(
            select(func.count())
            .select_from(Message)
            .where(Message.session_id == session_id, Message.active)
        )
    ).scalar_one()
    messages = list(
        (
            await db.execute(
                select(Message)
                .where(Message.session_id == session_id, Message.active)
                .order_by(Message.seq)
                .limit(page.limit)
                .offset(page.offset)
            )
        ).scalars()
    )
    return Page(
        items=await _rendered(db, ctx, chat, messages),
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


async def _variants(
    db: AsyncSession, chat: ChatSession, viewer: Viewer, answers: Sequence[Message]
) -> dict[uuid.UUID, list[VariantOut]]:
    """The answers of the turns of ``answers`` that have more than one, by the first."""
    firsts = {m.replaces_id or m.id for m in answers}
    later = list(
        (
            await db.execute(
                select(Message.replaces_id).where(Message.replaces_id.in_(firsts)).distinct()
            )
        ).scalars()
    )
    if not later:
        return {}
    rows = list(
        (
            await db.execute(
                select(Message)
                .where(or_(Message.id.in_(later), Message.replaces_id.in_(later)))
                .order_by(Message.seq)
            )
        ).scalars()
    )
    # The question of an answer is the message right before it.
    asked = {
        row[0]: row[1]
        for row in (
            await db.execute(
                select(Message.seq, Message.id).where(
                    Message.session_id == chat.id, Message.seq.in_([m.seq - 1 for m in rows])
                )
            )
        ).all()
    }
    withheld = await withheld_answers(db, chat, viewer, rows)
    found: dict[uuid.UUID, list[VariantOut]] = {}
    for m in rows:
        found.setdefault(m.replaces_id or m.id, []).append(
            VariantOut.model_validate(
                {
                    "id": m.id,
                    "question_id": asked[m.seq - 1],
                    "provider": None if m.id in withheld else m.provider,
                    "model": None if m.id in withheld else m.model,
                    "status": m.status,
                    "created_at": m.created_at,
                    "active": m.active,
                }
            )
        )
    return found


async def _rendered(
    db: AsyncSession, ctx: AuthContext, chat: ChatSession, messages: Sequence[Message]
) -> list[MessageOut]:
    """Messages of a session the caller may read, as they may see them."""
    authors = {
        row[0]: (row[1], row[2] is not None)
        for row in (
            await db.execute(
                select(User.id, User.display_name, User.deleted_at).where(
                    User.id.in_({m.author_id for m in messages if m.author_id is not None})
                )
            )
        ).all()
    }
    # The question of the first answer may be on the page before.
    askers = await store.question_authors(db, [m.id for m in messages if m.role == "assistant"])
    askers |= {m.id: m.author_id for m in messages if m.role == "user"}
    people = await store.people_of(db, [*askers.values(), *(m.run_by_id for m in messages)])
    viewer = Viewer(ctx.user.id, ctx.has(permissions.DOCUMENTS_READ_SHARED), ctx.narrowed)
    answers = [m.id for m in messages if m.role == "assistant"]
    # Citations come back filtered for the caller in SQL: a personal source of the
    # owner never shows up for someone else reading a shared session.
    cited = await message_citations(db, answers, viewer)
    reviews = await review_dates(
        db, {c.document_id for sources in cited.values() for c in sources}, viewer
    )
    attached = await sending.of_questions(db, [m.id for m in messages if m.role == "user"])
    variants = await _variants(db, chat, viewer, [m for m in messages if m.role == "assistant"])
    # Answers withheld from this reader (see ``queries.withheld_answers``).
    redacted = await withheld_answers(db, chat, viewer, messages)
    costs = await message_costs(db, [a for a in answers if a not in redacted])
    currency = instance_settings.effective().currency
    statuses = await _file_statuses(db, chat, viewer, attached)
    sizes = await runs.sizes(db, [a for a in answers if a not in redacted])
    mine, counts = await feedback.mine_and_counts(
        db, [a for a in answers if a not in redacted], ctx.user.id
    )

    def files(m: Message) -> list[AttachmentOut]:
        return [
            AttachmentOut.model_validate(a).model_copy(
                update={"status": statuses.get((m.id, a.id))}
            )
            for a in attached.get(m.id, [])
        ]

    def out(m: Message) -> MessageOut:
        author = authors.get(m.author_id) if m.author_id is not None else None
        base = MessageOut.model_validate(m).model_copy(
            update={
                "author_display_name": None if author is None else author[0],
                "author_deleted": author is not None and author[1],
                "attachments": files(m),
                "variants": variants.get(m.replaces_id or m.id, []),
                "asked_by": live.asked_by(askers.get(m.id), people.get(askers.get(m.id))),
                "regenerated_by": live.asked_by(m.run_by_id, people.get(m.run_by_id)),
            }
        )
        if m.id in redacted:
            # Nothing that tells the size, timing or ending of the withheld text.
            return base.model_copy(
                update={
                    "content": "",
                    "citations": [],
                    "redacted": True,
                    "input_tokens": None,
                    "output_tokens": None,
                    "reasoning_tokens": None,
                    "stop_reason": None,
                    "error_kind": None,
                    "completed_at": None,
                    "provider": None,
                    "model": None,
                    "grounding": None,
                    "model_knowledge": None,
                    "suggestions": [],
                    "tools": None,
                    "limit_reached": None,
                    "continues_id": None,
                    "resumed_at": None,
                    "my_feedback": None,
                    "feedback_summary": None,
                }
            )
        steps, calls = sizes.get(m.id, (0, 0))
        update: dict[str, Any] = {"step_count": steps, "tool_call_count": calls}
        if (cost := costs.get(m.id)) is not None:
            update |= {"cost": format(cost, "f"), "currency": currency}
        if m.role == "assistant" and m.status == MessageStatus.COMPLETE.value:
            own = mine.get(m.id)
            up, down = counts.get(m.id, (0, 0))
            update["feedback_summary"] = FeedbackSummaryOut(up=up, down=down)
            if own is not None:
                update["my_feedback"] = MyFeedbackOut.model_validate(
                    {"rating": own.rating, "reasons": list(own.reasons), "note": own.note}
                )
        return base.model_copy(
            update={
                **update,
                "citations": [
                    CitationOut(
                        label=c.label,
                        document_id=c.document_id,
                        version=c.version,
                        title=c.title,
                        heading_path=c.heading_path,
                        **reviews.get(c.document_id, NOT_REVIEWED).payload(ctx.now.date()),
                    )
                    for c in cited.get(m.id, [])
                ],
            }
        )

    return [out(m) for m in messages]


async def _file_statuses(
    db: AsyncSession,
    chat: ChatSession,
    viewer: Viewer,
    attached: Mapping[uuid.UUID, Sequence[Attachment]],
) -> dict[tuple[uuid.UUID, uuid.UUID], str]:
    """What became of the files of each question, for those whose answer the viewer may read:
    like the rest of what was sent to the model."""
    if not attached:
        return {}
    answers = [
        (row[0], row[1]) for row in (await db.execute(store.answers_to(list(attached)))).all()
    ]
    withheld = await withheld_answers(db, chat, viewer, [answer for _, answer in answers])
    readable = [question_id for question_id, answer in answers if answer.id not in withheld]
    return await sending.statuses_of(db, readable)


def _message_not_found() -> Exception:
    return api_error(status.HTTP_404_NOT_FOUND, CODE_MESSAGE_NOT_FOUND, "Message not found")


@router.get("/{session_id}/messages/{message_id}/variants")
async def list_variants(
    session_id: uuid.UUID, message_id: uuid.UUID, ctx: Member, db: DbSession
) -> Listing[MessageOut]:
    """Every question and answer of the turn of ``message_id``, oldest first, under the
    same rules as the message list."""
    chat = (await session_access.load(db, ctx, session_id)).chat
    first = func.coalesce(Message.replaces_id, Message.id)
    asked = (
        await db.execute(
            select(Message.role, Message.seq, first).where(
                Message.id == message_id, Message.session_id == session_id
            )
        )
    ).one_or_none()
    if asked is None:
        raise _message_not_found()
    role, seq, own_first = asked
    # The other half of the same variant: the answer after a question, and the reverse.
    beside = seq + 1 if role == "user" else seq - 1
    other_first = (
        await db.execute(
            select(first).where(Message.session_id == session_id, Message.seq == beside)
        )
    ).scalar_one_or_none()
    rows = await db.execute(
        select(Message)
        .where(Message.session_id == session_id, first.in_([own_first, other_first]))
        .order_by(Message.seq)
    )
    return Listing.of(await _rendered(db, ctx, chat, list(rows.scalars())))


STREAM: dict[int | str, dict[str, Any]] = {
    200: {"content": {"text/event-stream": {}}, "description": "Answer stream"}
}


@router.post("/{session_id}/messages", response_class=Response, responses=STREAM)
async def post_message(
    session_id: uuid.UUID,
    body: MessageCreate,
    mark: AccessMark,
    ctx: Member,
    db: DbSession,
    clock: ClockDep,
) -> Response:
    ask = _Ask(content=body.content, attachment_ids=body.attachment_ids)
    return await _ask(session_id, ask, mark, ctx, db, clock)


@router.post(
    "/{session_id}/messages/{message_id}/regenerate", response_class=Response, responses=STREAM
)
async def regenerate_answer(
    session_id: uuid.UUID,
    message_id: uuid.UUID,
    mark: AccessMark,
    ctx: Member,
    db: DbSession,
    clock: ClockDep,
) -> Response:
    """Ask the question of an answer of the last turn again, to the session's model. The new
    answer takes the place of the active one."""
    ask = _Ask(variant_of=message_id, action=AuditAction.ANSWER_REGENERATED)
    return await _ask(session_id, ask, mark, ctx, db, clock)


@router.post("/{session_id}/messages/{message_id}/edit", response_class=Response, responses=STREAM)
async def edit_question(
    session_id: uuid.UUID,
    message_id: uuid.UUID,
    body: MessageEdit,
    mark: AccessMark,
    ctx: Member,
    db: DbSession,
    clock: ClockDep,
) -> Response:
    """Ask a question of the last turn again with another text. The new question and answer
    take the place of the active ones."""
    ask = _Ask(
        content=body.content,
        attachment_ids=body.attachment_ids,
        variant_of=message_id,
        action=AuditAction.QUESTION_EDITED,
    )
    return await _ask(session_id, ask, mark, ctx, db, clock)


@router.post(
    "/{session_id}/messages/{message_id}/compare", response_class=Response, responses=STREAM
)
async def compare_answer(
    session_id: uuid.UUID,
    message_id: uuid.UUID,
    body: CompareBody,
    mark: AccessMark,
    ctx: Member,
    db: DbSession,
    clock: ClockDep,
) -> Response:
    """Put the question of an answer of the last turn to another model, beside the active
    answer, which stays the active one."""
    session_access.require_write(await session_access.load(db, ctx, session_id))
    await validate_selection(db, body.provider, body.model)
    ask = _Ask(
        variant_of=message_id,
        action=AuditAction.ANSWER_COMPARED,
        provider=body.provider,
        model=body.model,
        active=False,
    )
    return await _ask(session_id, ask, mark, ctx, db, clock)


CONTINUE_QUESTION = (
    "Continue from where you stopped. Do not repeat what you already found: carry on with the "
    "steps that are missing, then conclude."
)


@router.post(
    "/{session_id}/messages/{message_id}/continue", response_class=Response, responses=STREAM
)
async def continue_answer(
    session_id: uuid.UUID,
    message_id: uuid.UUID,
    mark: AccessMark,
    ctx: Member,
    db: DbSession,
    clock: ClockDep,
) -> Response:
    """Go on from the last answer of the session. One that a limit ended gets a new allowance
    of steps: a new question and answer, asked by the caller like any other. One that a restart
    of the server interrupted is resumed from its steps, with what is left of its limits, for who
    asked it; for anybody else its question is asked again."""
    mine = await _resume(session_id, message_id, mark, ctx, db, clock)
    if mine is not None:
        return _listen(mine)
    ask = _Ask(continues=message_id, action=AuditAction.ANSWER_CONTINUED)
    return await _ask(session_id, ask, mark, ctx, db, clock)


@router.post("/{session_id}/messages/{message_id}/activate")
async def activate_answer(
    session_id: uuid.UUID, message_id: uuid.UUID, ctx: Member, db: DbSession, clock: ClockDep
) -> Listing[MessageOut]:
    """Go on from another variant of the last turn. Returns the turn, like ``variants``."""
    found = await session_access.load(db, ctx, session_id, lock=True)
    session_access.require_write(found)
    chat = found.chat
    if chat.archived_at is not None:
        raise api_error(status.HTTP_409_CONFLICT, "session_archived", "The session is archived")
    streaming = await store.has_streaming(db, chat.id)
    held = await floor.current(db, chat, clock.now(), streaming=streaming)
    if held.holder_id not in (None, ctx.user.id):
        raise floor.FloorTaken(held).http()
    turn, answer = await _variant_target(db, chat.id, message_id, "assistant")
    if streaming:
        raise _stream_in_progress()
    if not answer.active:
        await store.activate(db, turn, answer)
        audit.record(
            db,
            ctx.user,
            AuditAction.ANSWER_ACTIVATED,
            AuditTarget.MESSAGE,
            answer.id,
            {"session_id": str(chat.id), "provider": answer.provider, "model": answer.model},
            at=ctx.now,
            personal=private(chat),
        )
        await db.commit()
        # Whoever is listening reads the messages again.
        live.hub.session_changed(chat.id, members=False)
        for message in turn.messages:
            await db.refresh(message)
    return Listing.of(await _rendered(db, ctx, chat, turn.messages))


def _stream_in_progress() -> Exception:
    return api_error(
        status.HTTP_409_CONFLICT,
        CODE_STREAM_IN_PROGRESS,
        "An answer is already streaming in this session",
    )


async def _variant_target(
    db: AsyncSession, session_id: uuid.UUID, message_id: uuid.UUID, role: str
) -> tuple[store.LastTurn, Message]:
    """The last turn, and the question or answer of it with this id. Under the session row
    lock."""
    turn = await store.last_turn(db, session_id)
    for message in turn.messages if turn is not None else ():
        if message.id == message_id and message.role == role and turn is not None:
            return turn, message
    exists = await db.execute(
        select(Message.id).where(
            Message.id == message_id, Message.session_id == session_id, Message.role == role
        )
    )
    if exists.scalar_one_or_none() is None:
        raise _message_not_found()
    raise api_error(
        status.HTTP_409_CONFLICT,
        CODE_NOT_LAST_TURN,
        "Only the last question of a session can be asked again",
    )


@dataclass(frozen=True, slots=True)
class _Ask:
    """What is asked. Without ``variant_of``: a new question."""

    # None: the text (the attachments) of the question of ``variant_of``.
    content: str | None = None
    attachment_ids: Sequence[uuid.UUID] | None = None
    # A question of the last turn when it is edited, else an answer of it.
    variant_of: uuid.UUID | None = None
    action: AuditAction | None = None
    # None: the session's.
    provider: str | None = None
    model: str | None = None
    # False: beside the active variant, not in its place.
    active: bool = True
    # The answer, ended by a limit, to go on from.
    continues: uuid.UUID | None = None
    max_steps: int | None = None
    on_opened: "OnOpened | None" = None


@dataclass(frozen=True, slots=True)
class _Vision:
    provider: str
    model: str
    reads: bool | None

    def of(self, provider: str, model: str) -> bool | None:
        """Unknown when the session changed model in the meantime."""
        return self.reads if (self.provider, self.model) == (provider, model) else None


async def _look_up_vision(
    db: AsyncSession, ctx: AuthContext, session_id: uuid.UUID, ask: _Ask
) -> _Vision:
    """Whether the model reads images, asked only for a session that holds some. The
    provider may be slow to answer: no lock and no connection are held meanwhile."""
    chat = (await session_access.load(db, ctx, session_id)).chat
    provider, model = ask.provider or chat.provider, ask.model or chat.model
    config = None
    if await sending.has_images(db, session_id):
        try:
            config = await registry.load(db, provider)
        except ProviderUnavailable:  # refused below, with its reason
            config = None
    await db.commit()
    return _Vision(provider, model, None if config is None else await reads_images(config, model))


async def _continuation(
    db: AsyncSession, chat: ChatSession, ctx: AuthContext, message_id: uuid.UUID
) -> tuple[str, Message | None]:
    """The question that goes on from an answer a limit ended: the active one of the last turn.
    One that did not complete (the budget ran out) is not in the history the model reads: its
    question, returned too, is asked again. Under the session row lock."""
    turn, answer = await _variant_target(db, chat.id, message_id, "assistant")
    if not answer.active:
        raise api_error(
            status.HTTP_409_CONFLICT, CODE_NOT_LAST_TURN, "Only the active answer can be continued"
        )
    if answer.status == MessageStatus.STREAMING.value:
        raise _stream_in_progress()
    viewer = Viewer(ctx.user.id, ctx.has(permissions.DOCUMENTS_READ_SHARED), ctx.narrowed)
    if await withheld_answers(db, chat, viewer, [answer]):
        raise api_error(
            status.HTTP_403_FORBIDDEN, "answer_withheld", "You may not read this answer"
        )
    if answer.limit_reached is None and answer.error_kind != store.ERROR_INTERRUPTED:
        raise api_error(
            status.HTTP_409_CONFLICT, "nothing_to_continue", "No limit ended this answer"
        )
    if answer.status == MessageStatus.COMPLETE.value:
        return CONTINUE_QUESTION, None
    asked = next(m for m in turn.messages if m.seq == answer.seq - 1)
    return asked.content, asked


# Called in the transaction that stores a question, with the id of its answer.
OnOpened = Callable[[AsyncSession, uuid.UUID], Awaitable[None]]


async def _ask(
    session_id: uuid.UUID,
    ask: _Ask,
    mark: live.Mark,
    ctx: AuthContext,
    db: AsyncSession,
    clock: Clock,
) -> Response:
    _, mine = await _begin(session_id, ask, mark, ctx, db, clock)
    assert mine is not None  # noqa: S101 - there is a mark
    return _listen(mine)


def _listen(mine: live.Subscriber) -> Response:
    async def stream(emit: Emit) -> None:
        await live.pump(mine, emit)

    async def gone() -> None:
        live.hub.detach(mine)

    return EventStreamResponse(stream, on_abort=gone)


async def _resume(
    session_id: uuid.UUID,
    message_id: uuid.UUID,
    mark: live.Mark,
    ctx: AuthContext,
    db: AsyncSession,
    clock: Clock,
) -> live.Subscriber | None:
    """Go on with an interrupted answer of the caller, under the rules of a new question. None
    when the answer is not one (nothing was changed): it is continued like any other."""
    settings = instance_settings.effective()
    lease: ProviderLease | None = None
    try:
        await hold_account(db, ctx, alone=True)
        found = await session_access.load(db, ctx, session_id, lock=True)
        session_access.require_write(found)
        chat = found.chat
        key_id = None if ctx.api_key is None else ctx.api_key.id
        now = clock.now()
        await store.expire_stale(
            db,
            now=now,
            cutoff=now - timedelta(seconds=settings.chat_stream_stale_seconds),
            session_id=chat.id,
        )
        answer = await db.get(Message, message_id, populate_existing=True)
        if (
            answer is None
            or answer.session_id != chat.id
            or answer.error_kind != store.ERROR_INTERRUPTED
            or not await run_recovery.of_caller(db, message_id, ctx.user.id, key_id)
        ):
            await db.commit()
            return None
        if chat.archived_at is not None:
            raise api_error(status.HTTP_409_CONFLICT, "session_archived", "The session is archived")
        # The active answer of the last turn, which the caller may read.
        await _continuation(db, chat, ctx, message_id)
        if await store.has_streaming(db, chat.id):
            raise _stream_in_progress()
        provider = answer.provider or chat.provider
        try:
            lease = await registry.acquire(await registry.load(db, provider))
        except ProviderUnavailable as exc:
            raise api_error(status.HTTP_409_CONFLICT, exc.code, exc.message) from None
        try:
            await budget.enforce(provider, now)
        except budget.BudgetExceeded:
            raise api_error(
                status.HTTP_409_CONFLICT,
                budget.CODE_BUDGET_EXCEEDED,
                "The monthly budget of this provider is exhausted",
            ) from None
        if await store.count_user_streaming(db, ctx.user.id) >= settings.chat_max_streams_per_user:
            raise api_error(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "too_many_streams",
                "Too many answers are streaming at the moment; wait for one to finish",
            )
        try:
            await floor.claim(db, chat, ctx.user.id, now, until=None)
        except floor.FloorTaken as exc:
            raise exc.http() from None
        claim = await store.take_over(db, message_id, now, automatic=False)
        await store.audit_run(
            db, AuditAction.ANSWER_RESUMED, message_id, now, actor=ctx.user, automatic=False
        )
        await db.commit()
    except BaseException:
        if lease is not None:
            await lease.release()
        raise
    finally:
        await db.close()
    mine = _listener(session_id, mark, ctx, found.level, clock)
    await run_recovery.start(message_id, claim, clock, lease=lease, listener=mine)
    return mine


def _listener(
    session_id: uuid.UUID, mark: live.Mark, ctx: AuthContext, level: Level, clock: Clock
) -> live.Subscriber:
    """The stream of the request that asks."""
    return live.Subscriber(
        session_id=session_id,
        user_id=ctx.user.id,
        display_name=ctx.user.display_name,
        login_session_id=None if ctx.login is None else ctx.login.id,
        api_key_id=None if ctx.api_key is None else ctx.api_key.id,
        clock=clock,
        kind=live.Kind.DIRECT,
        level=level,
        include_shared=ctx.has(permissions.DOCUMENTS_READ_SHARED),
        granted=ctx.permissions,
        mark=mark,
    )


async def ask_unattended(
    session_id: uuid.UUID,
    content: str,
    ctx: AuthContext,
    db: AsyncSession,
    clock: Clock,
    *,
    on_opened: OnOpened,
    max_steps: int | None = None,
) -> uuid.UUID:
    """Ask a new question under every rule of ``POST .../messages``, with nobody listening.
    Returns the id of the answer, which goes on by itself. What ``on_opened`` raises undoes the
    question."""
    ask = _Ask(content=content, on_opened=on_opened, max_steps=max_steps)
    return (await _begin(session_id, ask, None, ctx, db, clock))[0]


async def _begin(
    session_id: uuid.UUID,
    ask: _Ask,
    mark: live.Mark | None,
    ctx: AuthContext,
    db: AsyncSession,
    clock: Clock,
) -> tuple[uuid.UUID, live.Subscriber | None]:
    """Store the question and start its answer. With ``mark``, the caller listens to it."""
    settings = instance_settings.effective()
    lease: ProviderLease | None = None
    try:
        vision = await _look_up_vision(db, ctx, session_id, ask)
        # Serializes concurrent starts of the same user across sessions (the cap below).
        await hold_account(db, ctx, alone=True)
        found = await session_access.load(db, ctx, session_id, lock=True)
        session_access.require_write(found)
        chat = found.chat
        if chat.archived_at is not None:
            raise api_error(status.HTTP_409_CONFLICT, "session_archived", "The session is archived")
        provider, model = ask.provider or chat.provider, ask.model or chat.model
        try:
            config = await registry.load(db, provider)
            lease = await registry.acquire(config)
        except ProviderUnavailable as exc:
            raise api_error(status.HTTP_409_CONFLICT, exc.code, exc.message) from None

        now = clock.now()
        # Before anything is stored, searched or sent: a provider over its monthly
        # budget with the hard stop on takes no new question.
        try:
            await budget.enforce(provider, now)
        except budget.BudgetExceeded:
            raise api_error(
                status.HTTP_409_CONFLICT,
                budget.CODE_BUDGET_EXCEEDED,
                "The monthly budget of this provider is exhausted",
            ) from None
        await store.expire_stale(
            db,
            now=now,
            cutoff=now - timedelta(seconds=settings.chat_stream_stale_seconds),
            session_id=chat.id,
        )
        # One streaming answer per session and a cap per asking user.
        if await store.count_user_streaming(db, ctx.user.id) >= settings.chat_max_streams_per_user:
            raise api_error(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "too_many_streams",
                "Too many answers are streaming at the moment; wait for one to finish",
            )
        turn_before: store.LastTurn | None = None
        content = ask.content or ""
        carried: list[Attachment] = []
        # A question asked again as it was stays its author's; the answer is the caller's.
        author_id, author = ctx.user.id, store.Person(ctx.user.display_name)
        if ask.continues is not None:
            content, again = await _continuation(db, chat, ctx, ask.continues)
            if again is not None:
                files = (await sending.of_questions(db, [again.id])).get(again.id, [])
                carried = [a for a in files if not a.removed]
                if again.author_id is not None:
                    author_id = again.author_id
                    author = (await store.people_of(db, [author_id])).get(author_id, author)
        if ask.variant_of is not None:
            role = "user" if ask.action is AuditAction.QUESTION_EDITED else "assistant"
            turn_before, target = await _variant_target(db, chat.id, ask.variant_of, role)
            asked = target
            if role == "assistant":
                asked = next(m for m in turn_before.messages if m.seq == target.seq - 1)
            content = ask.content or asked.content
            files = (await sending.of_questions(db, [asked.id])).get(asked.id, [])
            carried = [a for a in files if not a.removed]
            if role == "assistant" and asked.author_id is not None:
                author_id = asked.author_id
                author = (await store.people_of(db, [author_id])).get(author_id, store.Person())
        chosen = (
            carried
            if ask.attachment_ids is None
            else await attachments.choose(
                db, chat.id, ctx.user.id, ask.attachment_ids, already=carried
            )
        )
        await attachments.check_sendable(
            db, chat.id, chosen, provider, config.kind, vision.of(provider, model)
        )
        previous = await store.recent_complete(
            db,
            chat.id,
            budget=settings.chat_history_token_budget,
            before=None if turn_before is None else turn_before.start,
        )
        try:
            opened = await store.open_turn(
                db,
                chat,
                content,
                now,
                author_id=author_id,
                run_by_id=None if author_id == ctx.user.id else ctx.user.id,
                provider=provider,
                model=model,
                attachment_ids=[a.id for a in chosen],
                variant_of=turn_before,
                active=ask.active,
                continues_id=ask.continues,
            )
        except store.StreamInProgress:
            raise _stream_in_progress() from None
        # One writer at a time: the floor is taken if free, and kept for the answer.
        try:
            held, _ = await floor.claim(db, chat, ctx.user.id, now, until=None)
        except floor.FloorTaken as exc:
            raise exc.http() from None
        question = await db.get(Message, opened.user_message_id)
        assert question is not None  # noqa: S101 - flushed by open_turn
        # From now on they are seen by whoever reads the session.
        await db.execute(
            update(Attachment)
            .where(Attachment.id.in_([a.id for a in chosen]), Attachment.message_id.is_(None))
            .values(message_id=question.id)
        )
        if ask.action is not None:
            audit.record(
                db,
                ctx.user,
                ask.action,
                AuditTarget.MESSAGE,
                opened.assistant_message_id,
                {
                    "session_id": str(chat.id),
                    **(
                        {"variant_of": str(ask.variant_of)}
                        if ask.continues is None
                        else {"continues": str(ask.continues)}
                    ),
                    # Who asked the question; the actor is who had it answered (again).
                    "asked_by": str(author_id),
                    "provider": provider,
                    "model": model,
                },
                at=ctx.now,
                personal=private(chat),
            )
        message = live.question_payload(question, author, chosen)
        people = await store.people_of(db, [m.author_id for m in previous])
        await live.save_started(
            db,
            message_id=opened.assistant_message_id,
            session_id=chat.id,
            asker_id=ctx.user.id,
            owner_id=chat.owner_id,
            api_key_id=None if ctx.api_key is None else ctx.api_key.id,
        )
        claim = uuid.uuid4()
        checkpoint.open_run(
            db,
            opened.assistant_message_id,
            claim,
            bus.id,
            checkpoint.asked_with(
                asker_id=ctx.user.id,
                include_shared=ctx.has(permissions.DOCUMENTS_READ_SHARED),
                session_shared=chat.visibility == SessionVisibility.SHARED.value,
                api_key=ctx.key_ref,
                max_tokens=settings.chat_max_tokens,
                max_steps=ask.max_steps,
                vision=vision.of(provider, model),
            ),
        )
        if ask.on_opened is not None:
            await ask.on_opened(db, opened.assistant_message_id)
        of_playbook = await db.get(IntegrationSession, chat.id) is not None
        await db.commit()
        turn_input = TurnInput(
            session_id=chat.id,
            owner_id=chat.owner_id,
            acknowledged_authors=chat.acknowledged_authors,
            owner_since=chat.owner_transferred_at,
            # Retrieval acts as whoever asks, with their own permissions.
            asker_id=ctx.user.id,
            include_shared=ctx.has(permissions.DOCUMENTS_READ_SHARED),
            provider_id=provider,
            model=model,
            provider_kind=config.kind,
            vision=vision.of(provider, model),
            attachment_ids=tuple(a.id for a in chosen),
            max_tokens=settings.chat_max_tokens,
            question=content,
            question_message_id=opened.user_message_id,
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
            # Read under the session row lock, which sharing also takes: a session cannot
            # become shared while this answer streams (sharing waits, then refuses).
            session_shared=chat.visibility == SessionVisibility.SHARED.value,
            model_knowledge=chat.model_knowledge,
            suggestions=settings.suggestions_enabled and chat.suggestions_enabled,
            instructions=chat.instructions or "",
            answer_language=(
                chat.answer_language or ctx.user.answer_language or settings.answer_language
            ),
            personal_instructions=ctx.user.personal_instructions,
            reasoning=chat.reasoning,  # type: ignore[arg-type]
            asker_name=author.display_name,
            api_key=ctx.key_ref,
            max_steps=ask.max_steps,
            of_playbook=of_playbook,
        )
    except BaseException:
        if lease is not None:
            await lease.release()
        raise
    finally:
        # Nothing below may hold a pooled connection while the provider streams.
        await db.close()

    turn = Turn(
        session_id=session_id,
        message_id=opened.assistant_message_id,
        lease=lease,
        input=turn_input,
        clock=clock,
        heartbeat_seconds=settings.chat_heartbeat_seconds,
        claim=claim,
    )
    answer = live.LiveTurn(
        hub=live.hub,
        session_id=session_id,
        message_id=opened.assistant_message_id,
        asker_id=ctx.user.id,
        asker_name=ctx.user.display_name,
        started_at=now,
        owner_id=turn_input.owner_id,
        clock=clock,
        api_key_id=None if ctx.api_key is None else ctx.api_key.id,
        acting=ctx.acting,
    )
    mine = None if mark is None else _listener(session_id, mark, ctx, found.level, clock)
    if mine is not None:
        answer.direct.append(mine)
    try:
        # An answer of another process that ended just now is closed for the listeners first.
        await live.sync_answer(session_id)
        live.hub.turn_started(answer, message, held)
        live.manager.start(turn, answer)
    except BaseException:
        if not live.manager.running(turn.message_id):
            live.hub.turn_ended(answer)
            await abort_turn(turn)
            await answer.retire()
        raise
    return opened.assistant_message_id, mine


@router.post("/{session_id}/messages/{message_id}/stop", status_code=status.HTTP_204_NO_CONTENT)
async def stop_message(
    session_id: uuid.UUID, message_id: uuid.UUID, ctx: Member, db: DbSession
) -> Response:
    """Stop a running answer: its asker or the session owner. It ends as cancelled."""
    try:
        found = await session_access.load(db, ctx, session_id)
        role = (
            await db.execute(
                select(Message.role).where(
                    Message.id == message_id, Message.session_id == session_id
                )
            )
        ).scalar_one_or_none()
        if role != "assistant":
            raise _message_not_found()
        if not found.owned:
            askers = await store.answer_askers(db, [message_id])
            if askers.get(message_id) != ctx.user.id:
                raise api_error(
                    status.HTTP_403_FORBIDDEN,
                    CODE_STOP_NOT_ALLOWED,
                    "Only who asked or the session owner can stop this answer",
                )
    finally:
        await db.close()
    if not await live.stop_answer(message_id):
        raise api_error(status.HTTP_409_CONFLICT, CODE_NOT_STREAMING, "The answer is not running")
    return Response(status_code=status.HTTP_204_NO_CONTENT)
