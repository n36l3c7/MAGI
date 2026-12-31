"""What a playbook of Nik calls: start a session on an incident, ask, follow, stop, reply.

Only the API key of the service user of the integration is let in, with the scope
``integrations.nik.sessions``. That scope is all such a key needs: what it starts then runs with
the rights the service user has now, of those in ``permissions.PLAYBOOK_PERMISSIONS`` alone
(``api_keys.acting_permissions``), and ends when the key is revoked or serves no more. Nothing
here returns what the service user could not read, and nothing here confirms a call that changes
something: that takes a person signed in to MAGI.

Whatever Nik sends (title, question) is text of an incident: quoted in the question, and under the
TLP of the incident, which the model of the session must be admitted for.
"""

import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    Field,
    StringConstraints,
)
from sqlalchemy import func, literal, select
from sqlalchemy.ext.asyncio import AsyncSession

from magi import __version__
from magi.casper import audit, instance_settings, live, notify, permissions, session_access
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.deps import AuthContext, ClockDep, DbSession, api_error, hold_account, require
from magi.casper.models import (
    ChatSession,
    MemberLevel,
    Message,
    MessageStatus,
    SessionMember,
    SessionVisibility,
    TeamAccess,
)
from magi.casper.routes import chat_sessions, messages, runs
from magi.casper.run_views import LimitName, QuestionOut
from magi.casper.schemas import StrictModel, no_nul
from magi.casper.shared_limits import SlidingWindow
from magi.config import get_settings
from magi.integrations import nik, playbooks, results
from magi.integrations.client import ClientError
from magi.integrations.models import Integration, IntegrationAccount, IntegrationRun
from magi.integrations.models import IntegrationSession as Link
from magi.integrations.nik import AccountState, Incident
from magi.melchior import access
from magi.melchior.models import Collection
from magi.orchestrator import export, queries
from magi.orchestrator import runs as run_state
from magi.orchestrator.models import WAITING, SessionCollection, ToolCallRecord, ToolKind
from magi.orchestrator.queries import Viewer
from magi.orchestrator.tools import fingerprint

router = APIRouter(prefix="/integrations/nik", tags=["nik"])

# Of the web application (``frontend/src/app/paths.ts``).
SESSION_PATH = "/sessions/"


# --- who may call ----------------------------------------------------------------------


# Per key, in every process together. Without the database: 429.
requests = SlidingWindow("nik_requests", 240, timedelta(minutes=1))
questions = SlidingWindow("nik_questions", 20, timedelta(minutes=1))


async def _limited(limiter: SlidingWindow, db: AsyncSession, key: uuid.UUID, now: datetime) -> None:
    if (wait := await limiter.take(db, str(key), now)) is not None:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail={"code": "too_many_requests", "message": "Too many requests with this key"},
            headers={"Retry-After": str(wait)},
        )


@dataclass(frozen=True, slots=True)
class Caller:
    # With what the runs of playbooks need of the permissions of the service user, not only the
    # scope of the key.
    ctx: AuthContext
    row: Integration


async def _service_user(
    ctx: Annotated[AuthContext, Depends(require(permissions.NIK_SESSIONS))], db: DbSession
) -> Caller:
    if ctx.api_key is None:
        raise api_error(status.HTTP_403_FORBIDDEN, "api_key_required", "Call this with an API key")
    row = await nik.load(db)
    if row is None or row.service_user_id != ctx.user.id:
        raise api_error(
            status.HTTP_403_FORBIDDEN,
            "not_the_service_user",
            "This key does not belong to the service user of the Nik integration",
        )
    await _limited(requests, db, ctx.api_key.id, ctx.now)
    acting = replace(
        ctx,
        permissions=permissions.for_playbooks(ctx.role.permissions),
        acting=permissions.NIK_SESSIONS,
    )
    return Caller(acting, row)


async def _enabled(caller: Annotated[Caller, Depends(_service_user)]) -> Caller:
    if not caller.row.enabled:
        raise api_error(
            status.HTTP_409_CONFLICT, "integration_disabled", "The Nik integration is off"
        )
    if permissions.SESSIONS_USE not in caller.ctx.permissions:
        raise api_error(
            status.HTTP_403_FORBIDDEN, "permission_denied", "The service user may not use sessions"
        )
    return caller


ServiceUser = Annotated[Caller, Depends(_service_user)]
Playbook = Annotated[Caller, Depends(_enabled)]


# --- ping ------------------------------------------------------------------------------


class PingUser(BaseModel):
    id: uuid.UUID
    username: str
    display_name: str


class PingAccount(BaseModel):
    username: str
    state: AccountState


class PingOut(BaseModel):
    service: Literal["magi"] = "magi"
    version: str
    enabled: bool
    # Whose key this is.
    user: PingUser
    # The account of that user in Nik, as MAGI finds it.
    nik_account: PingAccount
    # False: ``MAGI_PUBLIC_URL`` is not set, and no link to a session is given.
    public_url_set: bool


@router.get("/ping")
async def ping(caller: ServiceUser, db: DbSession) -> PingOut:
    ctx, row = caller.ctx, caller.row
    mapped = (
        await db.execute(
            select(IntegrationAccount.external_username).where(
                IntegrationAccount.integration_id == row.id,
                IntegrationAccount.user_id == ctx.user.id,
            )
        )
    ).scalar_one_or_none()
    person = nik.Person(mapped or ctx.user.username, mapped is not None)
    match = nik.Match("unknown", person.name)
    try:
        to = nik.connection(row)
        found = await nik.catalogue_of(db, row.id)
        await db.commit()
        states = await nik.account_states(to, None if found is None else found[1], [person])
        match = states.get(person, match)
    except ClientError:
        pass
    return PingOut(
        version=__version__,
        enabled=row.enabled,
        user=PingUser(
            id=ctx.user.id, username=ctx.user.username, display_name=ctx.user.display_name
        ),
        nik_account=PingAccount(username=match.username, state=match.state),
        public_url_set=bool(get_settings().public_url),
    )


# --- asking ----------------------------------------------------------------------------

Ref = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=200),
    AfterValidator(no_nul),
]
QuestionText = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=20_000),
    AfterValidator(no_nul),
]
Line = Annotated[str, StringConstraints(max_length=300), AfterValidator(no_nul)]
Steps = Annotated[int, Field(ge=1, le=500)]


def _absent(default: object = None) -> BeforeValidator:
    """For an optional field: a text that is empty or only spaces, as the connector of Nik sends
    for an argument left empty, is the same as not sending the field."""
    return BeforeValidator(
        lambda value: default if isinstance(value, str) and not value.strip() else value
    )


class _Request(StrictModel):
    question: QuestionText
    # The run and the step of the playbook: the same two are the same request. A step repeated in
    # a loop needs an id of its own for each turn of it.
    playbook_run_id: Ref
    playbook_step_id: Ref
    # Fewer steps than MAGI allows, never more.
    max_steps: Annotated[Steps | None, _absent()] = None


class QuestionBody(_Request):
    pass


class StartBody(_Request):
    incident_id: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=100),
        AfterValidator(no_nul),
    ]
    incident_number: Annotated[
        Annotated[int, Field(ge=0)] | Annotated[str, Field(max_length=50)] | None, _absent()
    ] = None
    title: Annotated[Line, _absent("")] = ""
    # MAGI goes on by itself, if the integration allows it.
    autonomy: Annotated[bool, _absent(False)] = False
    # None: those of the integration.
    provider: Annotated[Annotated[str, Field(max_length=64)] | None, _absent()] = None
    model: Annotated[Annotated[str, Field(min_length=1, max_length=200)] | None, _absent()] = None
    # Ids or names. None or empty: all the service user may read.
    collections: Annotated[Annotated[list[Line], Field(max_length=50)] | None, _absent()] = None
    # The TLP can only make it stricter than what MAGI reads from the incident. The other two are
    # used when it cannot read it.
    tlp: Annotated[Annotated[str, Field(max_length=32)] | None, _absent()] = None
    assignee: Annotated[Annotated[str, Field(max_length=150)] | None, _absent()] = None
    incident_url: Annotated[Annotated[str, Field(max_length=2000)] | None, _absent()] = None


class RunStartedOut(BaseModel):
    session_id: uuid.UUID
    run_id: uuid.UUID
    # None: ``MAGI_PUBLIC_URL`` is not set.
    session_url: str | None
    # False: a retry, which returns what the first request started.
    created: bool
    # Whether the answer goes on by itself: asked for, and allowed by the integration.
    autonomy: bool


def _session_url(session_id: uuid.UUID) -> str | None:
    """The page of the session in the web application. None without ``MAGI_PUBLIC_URL``: the
    address of the request is that of the API, where the web application may not be."""
    base = get_settings().public_url
    return f"{base}{SESSION_PATH}{session_id}" if base else None


def _same(run: IntegrationRun, request_hash: str) -> None:
    if run.request_hash != request_hash:
        raise api_error(
            status.HTTP_409_CONFLICT,
            "request_conflict",
            "This playbook run and step already asked something else",
        )


def _unprocessable(code: str, message: str) -> HTTPException:
    return api_error(status.HTTP_422_UNPROCESSABLE_CONTENT, code, message)


async def _collections(db: AsyncSession, wanted: list[str] | None) -> list[uuid.UUID]:
    found: list[uuid.UUID] = []
    for name in dict.fromkeys(w.strip() for w in wanted or []):
        try:
            condition = Collection.id == uuid.UUID(name)
        except ValueError:
            condition = Collection.name == name
        row = (
            await db.execute(
                select(Collection.id, Collection.archived_at.is_(None))
                .where(condition)
                .with_for_update(read=True)
            )
        ).first()
        if row is None:
            raise _unprocessable("collection_not_found", "Unknown collection")
        if not row[1]:
            raise api_error(
                status.HTTP_409_CONFLICT, "collection_archived", "A collection is archived"
            )
        found.append(row[0])
    return list(dict.fromkeys(found))


async def _incident(row: Integration, incident_id: str) -> Incident | None:
    try:
        return await nik.read_incident(nik.connection(row), incident_id)
    except ClientError:
        return None


async def _ask(
    caller: Caller,
    db: AsyncSession,
    clock: ClockDep,
    run: IntegrationRun,
    text: str,
) -> tuple[uuid.UUID, bool]:
    """Ask the question of ``run``, once: (its answer, whether it was asked now). ``run`` is
    stored, so a retry after a failure here asks again, in the same session."""
    run_id, session_id = run.id, run.session_id

    async def claim(db: AsyncSession, message_id: uuid.UUID) -> None:
        # Under the session row lock, with the question itself.
        stored = await db.get(IntegrationRun, run_id, with_for_update=True, populate_existing=True)
        if stored is None or stored.message_id is not None:
            raise api_error(status.HTTP_409_CONFLICT, "already_asked", "Already asked")
        stored.message_id = message_id

    try:
        answer = await messages.ask_unattended(
            session_id,
            text,
            caller.ctx,
            db,
            clock,
            on_opened=claim,
            max_steps=run.max_steps,
        )
    except HTTPException:
        # The same request twice at once: the other one asked.
        if (asked := await playbooks.answer_of(run_id)) is not None:
            return asked, False
        raise
    return answer, True


async def _count_question(db: AsyncSession, caller: Caller) -> None:
    assert caller.ctx.api_key is not None  # noqa: S101 - ``_service_user``
    await _limited(questions, db, caller.ctx.api_key.id, caller.ctx.now)


async def _checked_tools(db: AsyncSession, provider: str, model: str) -> None:
    """A playbook asks for work on the incident through tools: a model that does not call
    them cannot do it. Ends the transaction."""
    if not await chat_sessions.calls_tools(db, provider, model):
        raise _unprocessable("model_without_tools", "This model does not call tools")


async def _checked_provider(
    db: AsyncSession, caller: Caller, provider: str, tlp: str, incident_id: str
) -> None:
    """The questions hold text of the incident: the provider must be admitted for its TLP."""
    allowed = (await db.execute(select(access.tlp_allows(provider, literal(tlp))))).scalar_one()
    if allowed:
        return
    await hold_account(db, caller.ctx)
    audit.record(
        db,
        caller.ctx.user,
        AuditAction.AT_FIELD_BLOCKED,
        AuditTarget.INTEGRATION,
        caller.row.kind,
        {"provider": provider, "tlp": tlp, "incident_id": incident_id},
        at=caller.ctx.now,
    )
    await db.commit()
    raise api_error(
        status.HTTP_409_CONFLICT,
        "provider_not_allowed",
        "The TLP of the incident does not allow this model provider",
    )


@router.post("/sessions", status_code=status.HTTP_201_CREATED)
async def start_session(
    body: StartBody, caller: Playbook, db: DbSession, clock: ClockDep
) -> RunStartedOut:
    """A session of the service user about an incident, with its first question. Answers at once;
    the answer is followed with ``runs/{run_id}``."""
    await _count_question(db, caller)
    row = caller.row
    key = playbooks.request_key(body.playbook_run_id, body.playbook_step_id)
    request_hash = fingerprint(body.model_dump(mode="json", exclude_defaults=True))
    run = await playbooks.find_start(db, row.id, key)
    if run is None:
        run = await _create(body, caller, db, key, request_hash)
    else:
        _same(run, request_hash)
    chat = await _own_session(db, caller, run.session_id)
    link = await db.get(Link, run.session_id)
    assert link is not None  # noqa: S101 - joined just above
    session_id, autonomy = chat.id, chat.autonomy
    created = False
    answer = run.message_id
    if answer is None:
        text = playbooks.question_text(
            link.incident_number, link.incident_id, body.title, body.question
        )
        answer, created = await _ask(caller, db, clock, run, text)
    return RunStartedOut(
        session_id=session_id,
        run_id=answer,
        session_url=_session_url(session_id),
        created=created,
        autonomy=autonomy,
    )


async def _create(
    body: StartBody, caller: Caller, db: AsyncSession, key: str, request_hash: str
) -> IntegrationRun:
    """The session, its link to the incident, its people, and the request that asks for it. If
    the same request got here first, what that one made."""
    ctx, row = caller.ctx, caller.row
    provider = body.provider or row.default_provider
    model = body.model or (row.default_model if provider == row.default_provider else None)
    if not provider or not model:
        raise _unprocessable(
            "model_required", "Name a provider and a model, or set those of the integration"
        )
    # Both end the transaction: other systems are asked with none open.
    await chat_sessions.validate_selection(db, provider, model)
    await _checked_tools(db, provider, model)
    incident = await _incident(row, body.incident_id)
    # An incident that cannot be read counts as the strictest; what the playbook says only adds.
    tlp = results.strictest(
        row.tlp,
        results.STRICTEST if incident is None else incident.tlp,
        None if body.tlp is None else results.tlp_of(body.tlp),
    )
    await _checked_provider(db, caller, provider, tlp, body.incident_id)
    number = str(body.incident_number) if body.incident_number not in (None, "") else None
    if incident is not None and incident.number is not None:
        number = incident.number
    url = (
        (None if incident is None else incident.url)
        or results.own_url(row.base_url, body.incident_url)
        or results.incident_url(row.base_url, body.incident_id)
    )
    assignee = body.assignee if incident is None else incident.assignee

    await hold_account(db, ctx)
    await db.execute(select(func.pg_advisory_xact_lock(func.hashtext(f"nik:{row.id}:{key}"))))
    if (first := await playbooks.find_start(db, row.id, key)) is not None:
        _same(first, request_hash)
        return first
    # The incident was read with no transaction open: it has to be of the same instance still.
    integration_id, origin = row.id, row.base_url
    current = await nik.load(db, lock=True)
    if (
        current is None
        or (current.id, current.base_url) != (integration_id, origin)
        or not current.enabled
    ):
        raise api_error(
            status.HTTP_409_CONFLICT, "integration_disabled", "The Nik integration was changed"
        )
    name = f"#{number} " if number else ""
    chat = ChatSession(
        owner_id=ctx.user.id,
        title=(name + " ".join(body.title.split()) or f"Nik {body.incident_id}")[:300].strip(),
        provider=provider,
        model=model,
        visibility=SessionVisibility.PRIVATE.value,
        team_access=TeamAccess.NONE.value,
        model_knowledge=instance_settings.effective().model_knowledge_default,
        suggestions_enabled=False,
        autonomy=body.autonomy and row.allow_autonomy,
    )
    db.add(chat)
    await db.flush()
    chosen = await _collections(db, body.collections)
    db.add_all(SessionCollection(session_id=chat.id, collection_id=c) for c in chosen)
    db.add(
        playbooks.link(
            chat.id,
            row,
            incident_id=body.incident_id,
            number=number,
            url=url,
            severity=None if incident is None else incident.severity,
            tlp=tlp,
            now=ctx.now,
        )
    )
    run = IntegrationRun(
        integration_id=row.id,
        session_id=chat.id,
        request_key=key,
        request_hash=request_hash,
        starts_session=True,
        max_steps=body.max_steps,
        created_at=ctx.now,
    )
    db.add(run)
    audit.record(
        db,
        ctx.user,
        AuditAction.SESSION_CREATED,
        AuditTarget.SESSION,
        chat.id,
        {
            "provider": provider,
            "model": model,
            "autonomy": chat.autonomy,
            "integration": row.kind,
            "incident_id": body.incident_id,
            "collection_ids": [str(c) for c in chosen],
        },
        at=ctx.now,
        personal=False,
    )
    for user_id in await playbooks.people_for(db, row, assignee):
        db.add(
            SessionMember(
                session_id=chat.id,
                user_id=user_id,
                level=MemberLevel.WRITE.value,
                added_by=ctx.user.id,
                added_at=ctx.now,
            )
        )
        chat_sessions._audit_membership(
            db,
            ctx,
            chat,
            AuditAction.SESSION_MEMBER_ADDED,
            {"user_id": str(user_id), "level": MemberLevel.WRITE.value},
        )
        await db.flush()
        await notify.session_invited(
            db,
            session_id=chat.id,
            user_id=user_id,
            actor_id=ctx.user.id,
            level=MemberLevel.WRITE.value,
        )
    await chat_sessions._sync_visibility(db, ctx, chat, acknowledged=False)
    await db.commit()
    return run


async def _own_session(db: AsyncSession, caller: Caller, session_id: uuid.UUID) -> ChatSession:
    """A session this integration started, still of the service user. 404 for any other."""
    chat = (
        await db.execute(
            select(ChatSession)
            .join(Link, Link.session_id == ChatSession.id)
            .where(
                ChatSession.id == session_id,
                session_access.owned_by(caller.ctx.user.id),
                Link.integration_id == caller.row.id,
            )
        )
    ).scalar_one_or_none()
    if chat is None:
        raise api_error(status.HTTP_404_NOT_FOUND, "session_not_found", "Session not found")
    return chat


@router.post("/sessions/{session_id}/questions", status_code=status.HTTP_201_CREATED)
async def ask_question(
    session_id: uuid.UUID,
    body: QuestionBody,
    caller: Playbook,
    db: DbSession,
    clock: ClockDep,
) -> RunStartedOut:
    """Another question in a session a playbook started."""
    await _count_question(db, caller)
    ctx = caller.ctx
    chat = await _own_session(db, caller, session_id)
    autonomy = chat.autonomy
    link = await db.get(Link, session_id)
    assert link is not None  # noqa: S101 - joined just above
    provider, model, incident_id = chat.provider, chat.model, link.incident_id
    text = playbooks.question_text(link.incident_number, incident_id, "", body.question)
    await db.commit()
    tlp = await nik.tlp_of_session(session_id) or results.STRICTEST
    key = playbooks.request_key(body.playbook_run_id, body.playbook_step_id)
    request_hash = fingerprint(body.model_dump(mode="json", exclude_defaults=True))
    asked = await playbooks.find_question(db, session_id, key)
    if asked is None or asked.message_id is None:
        await _checked_tools(db, provider, model)
    await hold_account(db, ctx)
    await db.execute(select(func.pg_advisory_xact_lock(func.hashtext(f"nik:{session_id}:{key}"))))
    run = await playbooks.find_question(db, session_id, key)
    if run is not None:
        _same(run, request_hash)
    if run is None or run.message_id is None:
        await _checked_provider(db, caller, provider, tlp, incident_id)
    if run is None:
        run = IntegrationRun(
            integration_id=caller.row.id,
            session_id=session_id,
            request_key=key,
            request_hash=request_hash,
            starts_session=False,
            max_steps=body.max_steps,
            created_at=ctx.now,
        )
        db.add(run)
        audit.record(
            db,
            ctx.user,
            AuditAction.INTEGRATION_RUN_STARTED,
            AuditTarget.SESSION,
            session_id,
            {"integration": caller.row.kind, "incident_id": incident_id},
            at=ctx.now,
            personal=False,
        )
        await db.flush()
    await db.commit()
    created = False
    answer = run.message_id
    if answer is None:
        answer, created = await _ask(caller, db, clock, run, text)
    return RunStartedOut(
        session_id=session_id,
        run_id=answer,
        session_url=_session_url(session_id),
        created=created,
        autonomy=autonomy,
    )


# --- following -------------------------------------------------------------------------


class PendingOut(BaseModel):
    call_id: uuid.UUID
    # ``confirmation``: only a person signed in to MAGI gives it. ``answer``: see ``answer``.
    kind: Literal["confirmation", "answer"]
    # What is waiting to be done, by name.
    title: str
    question: QuestionOut | None = None
    expires_at: datetime | None = None


class RunOut(BaseModel):
    run_id: uuid.UUID
    session_id: uuid.UUID
    session_url: str | None
    # ``waiting``: for one of ``pending``; it goes on by itself after that.
    status: Literal["running", "waiting", "done", "failed", "stopped"]
    # Markdown, once the run is done. None also when the service user may not read it.
    answer: str | None = None
    withheld: bool = False
    # The stricter of the incident's and of everything the answer was built from: what is made
    # of it in Nik has to have it.
    tlp: Literal["clear", "green", "amber", "amber_strict", "red"]
    # Those of the session now.
    verdict: Literal["false_positive", "undetermined", "true_positive"] | None = None
    verdict_confidence: int | None = None
    severity: Literal["low", "medium", "high", "critical"] | None = None
    # Steps taken so far.
    steps: int = 0
    # A limit ended it: the answer is what there was until then.
    limit_reached: LimitName | None = None
    # Why it failed.
    error: str | None = None
    pending: list[PendingOut] = Field(default_factory=list)
    started_at: datetime
    completed_at: datetime | None = None


_ENDED: dict[str, Literal["done", "failed", "stopped"]] = {
    MessageStatus.COMPLETE.value: "done",
    MessageStatus.ERROR.value: "failed",
    MessageStatus.CANCELLED.value: "stopped",
}


async def _own_run(
    db: AsyncSession, caller: Caller, run_id: uuid.UUID
) -> tuple[Message, ChatSession]:
    """A run a playbook started. 404 for any other."""
    row = (
        await db.execute(
            select(Message, ChatSession)
            .join(IntegrationRun, IntegrationRun.message_id == Message.id)
            .join(ChatSession, ChatSession.id == Message.session_id)
            .where(
                Message.id == run_id,
                IntegrationRun.integration_id == caller.row.id,
                session_access.owned_by(caller.ctx.user.id),
            )
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if row is None:
        raise api_error(status.HTTP_404_NOT_FOUND, "run_not_found", "Run not found")
    return row[0], row[1]


async def _run_out(db: AsyncSession, caller: Caller, run_id: uuid.UUID) -> RunOut:
    """What the service user may read of a run a playbook started, with the TLP the incident has
    now: Nik is asked with no transaction open, and the run is read after it."""
    _, chat = await _own_run(db, caller, run_id)
    await db.commit()
    of_incident = await nik.tlp_of_session(chat.id) or results.STRICTEST
    return await _run_state(db, caller, run_id, of_incident)


async def _run_state(
    db: AsyncSession, caller: Caller, run_id: uuid.UUID, of_incident: str
) -> RunOut:
    ctx = caller.ctx
    message, chat = await _own_run(db, caller, run_id)
    viewer = Viewer(
        ctx.user.id,
        ctx.has(permissions.DOCUMENTS_READ_SHARED),
        # As for a narrowed key: also the answers they asked for are checked against what they
        # may read now, because these leave MAGI.
        True,
        ctx.permissions,
    )
    out = RunOut(
        run_id=message.id,
        session_id=chat.id,
        session_url=_session_url(chat.id),
        status=_ENDED.get(message.status, "running"),
        started_at=message.created_at,
        completed_at=message.completed_at,
        tlp=results.STRICTEST,  # type: ignore[arg-type]  # one of them
    )
    running = message.status == MessageStatus.STREAMING.value
    if not running and await queries.withheld_answers(db, chat, viewer, [message]):
        return out.model_copy(update={"withheld": True})
    waiting: list[PendingOut] = []
    # Stopped, and not closed yet because its process is gone: nothing of it waits any more.
    if running and not await run_state.stop_requested(db, message.id):
        rows = await db.execute(
            # access: internal — calls of a run of the caller, shown below by ``may_see``
            select(ToolCallRecord)
            .where(ToolCallRecord.message_id == message.id, ToolCallRecord.status.in_(WAITING))
            .order_by(ToolCallRecord.step, ToolCallRecord.ordinal)
        )
        for call in rows.scalars():
            asks = call.kind == ToolKind.INTERACTION.value
            seen = run_state.may_see(call, viewer)
            waiting.append(
                PendingOut(
                    call_id=call.id,
                    kind="answer" if asks else "confirmation",
                    title=call.title if seen else "",
                    question=QuestionOut(**call.question)
                    if asks and seen and call.question
                    else None,
                    expires_at=call.expires_at,
                )
            )
    behind = await export.tlp_of_answer(db, message.id, viewer)
    verdict = (await run_state.readable_verdicts(db, [chat.id], viewer)).get(chat.id)
    steps, _ = (await run_state.sizes(db, [message.id])).get(message.id, (0, 0))
    return out.model_copy(
        update={
            "status": "waiting" if waiting else out.status,
            "tlp": results.strictest(of_incident, behind),
            "answer": message.content if out.status == "done" else None,
            "verdict": None if verdict is None else verdict.verdict,
            "verdict_confidence": None if verdict is None else verdict.confidence,
            "severity": None if verdict is None else verdict.severity,
            "steps": steps,
            "limit_reached": message.limit_reached,
            "error": message.error_kind,
            "pending": waiting,
        }
    )


@router.get("/runs/{run_id}")
async def get_run(run_id: uuid.UUID, caller: Playbook, db: DbSession) -> RunOut:
    """How a run goes, to be asked again until ``status`` is ``done``, ``failed`` or
    ``stopped``."""
    return await _run_out(db, caller, run_id)


@router.post("/runs/{run_id}/stop")
async def stop_run(run_id: uuid.UUID, caller: Playbook, db: DbSession) -> RunOut:
    """Stop a run. One that ended stays as it is. ``status`` is what became of it: one whose
    process is gone stays ``running``, with nothing more made of it, until that is known and it
    is closed as ``stopped``. ``409 stop_failed``: it still runs."""
    message, chat = await _own_run(db, caller, run_id)
    if message.status != MessageStatus.STREAMING.value:
        return await _run_out(db, caller, run_id)
    await hold_account(db, caller.ctx)
    audit.record(
        db,
        caller.ctx.user,
        AuditAction.INTEGRATION_RUN_STOPPED,
        AuditTarget.MESSAGE,
        run_id,
        {"integration": caller.row.kind, "session_id": str(chat.id)},
        at=caller.ctx.now,
        personal=False,
    )
    await db.commit()
    stopped = await live.stop_answer(run_id)
    out = await _run_out(db, caller, run_id)
    if not stopped and out.status in ("running", "waiting"):
        raise api_error(status.HTTP_409_CONFLICT, "stop_failed", "The run could not be stopped")
    return out


class AnswerBody(runs.ReplyBody):
    option: Annotated[int | None, _absent()] = None
    text: Annotated[runs.Note | None, _absent()] = None
    # None: the one question that waits.
    call_id: Annotated[uuid.UUID | None, _absent()] = None


@router.post("/runs/{run_id}/answer")
async def answer_run(
    run_id: uuid.UUID, body: AnswerBody, caller: Playbook, db: DbSession
) -> RunOut:
    """Reply to a question of the model: recorded as the reply of a playbook, not of a person, and
    untrusted but for the choice of an option. A confirmation is never given here."""
    # Only to find the question: nothing of it is told, so Nik is not asked for the TLP.
    out = await _run_state(db, caller, run_id, results.STRICTEST)
    asked = [p.call_id for p in out.pending if p.kind == "answer"]
    if body.call_id is not None:
        asked = [c for c in asked if c == body.call_id]
    if len(asked) != 1:
        raise api_error(
            status.HTTP_409_CONFLICT, "no_question", "No such question waits for a reply"
        )
    reply = runs.ReplyBody(option=body.option, text=body.text)
    await runs.record_reply(db, caller.ctx, out.session_id, asked[0], reply, by_playbook=True)
    return await _run_out(db, caller, run_id)
