"""Chat sessions: ``sessions.use``. Private to the owner unless explicitly shared.

A session is shared with the whole team (``team_access``), with named members, or
both; who may read it and at which level is decided by ``magi.casper.session_access``.
Everything about a session except asking (model, collections, pins, title, archive,
sharing) stays with its owner.
"""

import uuid
from collections.abc import Sequence
from datetime import timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar import catalog
from magi.balthasar import service as provider_service
from magi.balthasar.registry import ProviderUnavailable, registry
from magi.balthasar.service import MODEL_CHECK_TIMEOUT_SECONDS
from magi.casper import (
    attachments,
    audit,
    instance_settings,
    live,
    notify,
    permissions,
    session_access,
    session_labels,
    session_templates,
)
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.deps import AuthContext, DbSession, api_error, hold_account, require
from magi.casper.models import (
    Attachment,
    ChatSession,
    Message,
    SessionMember,
    SessionVisibility,
    TeamAccess,
    User,
)
from magi.casper.routes.common import Pagination, date_bound
from magi.casper.schemas import (
    ChatSessionCreate,
    ChatSessionCreatedOut,
    ChatSessionOut,
    ChatSessionUpdate,
    IncidentBadge,
    MemberCandidateOut,
    OwnerlessSessionOut,
    Page,
    SessionIncidentOut,
    SessionLabelOut,
    SessionMemberOut,
    SessionMemberPut,
    SessionSearchHitOut,
    SessionSearchOut,
    SessionVerdictBrief,
    TemplateAppliedOut,
)
from magi.casper.session_access import Level, effective_level, raw_level, require_owner
from magi.config import get_settings
from magi.integrations import nik
from magi.integrations.models import IntegrationSession
from magi.melchior import storage
from magi.orchestrator import runs, session_search, store
from magi.orchestrator.models import (
    SessionCollection,
    SessionSource,
    SessionToolApproval,
    SessionVerdict,
    SourceState,
)
from magi.orchestrator.queries import Viewer, personal_source_count

router = APIRouter(prefix="/sessions", tags=["sessions"])

Member = Annotated[AuthContext, Depends(require(permissions.SESSIONS_USE))]
UserDeleter = Annotated[AuthContext, Depends(require(permissions.USERS_DELETE))]

CODE_MEMBER_IS_OWNER = "member_is_owner"
CODE_USER_NOT_FOUND = "user_not_found"
CODE_MEMBER_NOT_FOUND = "member_not_found"

SEARCH_MIN_CHARS = 2
SEARCH_MAX_CHARS = 200
SEARCH_MAX_LIMIT = 50


CODE_WITHOUT_REASONING = "model_without_reasoning"
CODE_STEP_LIMIT_ABOVE_DEFAULT = "step_limit_above_default"


def _viewer(ctx: AuthContext) -> Viewer:
    return Viewer(
        ctx.user.id, ctx.has(permissions.DOCUMENTS_READ_SHARED), ctx.narrowed, ctx.permissions
    )


def _brief(verdict: SessionVerdict) -> SessionVerdictBrief:
    return SessionVerdictBrief(
        verdict=verdict.verdict,  # type: ignore[arg-type]  # database checked, like severity
        confidence=verdict.confidence,
        severity=verdict.severity,  # type: ignore[arg-type]
        set_by="person" if verdict.message_id is None else "model",
    )


def _out(
    chat: ChatSession,
    owner_name: str,
    level: Level,
    *,
    owner_deleted: bool = False,
    mine: session_labels.Mine = session_labels.NOTHING,
    files: attachments.Counts | None = None,
    verdict: SessionVerdict | None = None,
    incident: IntegrationSession | None = None,
) -> ChatSessionOut:
    return ChatSessionOut(
        id=chat.id,
        owner_id=chat.owner_id,
        owner_display_name=owner_name,
        owner_deleted=owner_deleted,
        owned=level is Level.OWNER,
        title=chat.title,
        provider=chat.provider,
        model=chat.model,
        visibility=SessionVisibility(chat.visibility).value,
        team_access=TeamAccess(chat.team_access).value,
        my_level=level.value,  # type: ignore[arg-type]  # never NONE: the session was read
        model_knowledge=chat.model_knowledge,
        suggestions_enabled=chat.suggestions_enabled,
        instructions=chat.instructions,
        answer_language=chat.answer_language,  # type: ignore[arg-type]  # database checked
        reasoning=chat.reasoning,  # type: ignore[arg-type]
        autonomy=chat.autonomy,
        step_limit=chat.step_limit,
        step_allowance=(
            instance_settings.effective().tool_steps_default
            if chat.step_limit is None
            else chat.step_limit
        ),
        verdict=None if verdict is None else _brief(verdict),
        integration=(
            None
            if incident is None
            else SessionIncidentOut(
                kind=incident.kind,  # type: ignore[arg-type]  # of the integrations there are
                incident_id=incident.incident_id,
                incident_number=incident.incident_number,
                incident_url=_incident_url(incident),
            )
        ),
        incident=(
            None
            if incident is None
            else IncidentBadge(
                number=incident.incident_number,
                severity=incident.incident_severity,
                tlp=incident.tlp,
                web_url=_incident_url(incident),
            )
        ),
        labels=[SessionLabelOut(id=i, name=n) for i, n in mine.labels],
        pinned=mine.pinned,
        created_at=chat.created_at,
        updated_at=chat.updated_at,
        archived_at=chat.archived_at,
        owner_transferred_at=chat.owner_transferred_at,
        attachment_count=None if files is None else files.total,
        attachment_inactive_count=None if files is None else files.inactive,
    )


def _incident_url(incident: IntegrationSession) -> str | None:
    """None when the Nik it is on is no longer the one of the integration."""
    return None if incident.integration_id is None else incident.incident_url


async def _incidents(
    db: AsyncSession, session_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, IntegrationSession]:
    """Of sessions the caller may read, the incidents they are about."""
    if not session_ids:
        return {}
    rows = await db.execute(
        select(IntegrationSession).where(IntegrationSession.session_id.in_(session_ids))
    )
    return {row.session_id: row for row in rows.scalars()}


async def incident_tlp(db: AsyncSession, ctx: AuthContext, session_id: uuid.UUID) -> str | None:
    """The TLP of the incident a session the caller may read is about, asked for in Nik now; None
    for any other session. Call it first: no transaction is open while Nik answers, so whoever
    calls it loads the session, and what the caller may do, after it."""
    found = await session_access.load(db, ctx, session_id)
    db.expunge(found.chat)
    await db.commit()
    return await nik.tlp_of_session(session_id)


def private(chat: ChatSession) -> bool:
    """Audit events about a private session are shown only to their actor (the owner);
    those of a shared session to every auditor."""
    return chat.visibility != SessionVisibility.SHARED.value


# --- sharing transitions -------------------------------------------------------------


async def _check_first_share(
    db: AsyncSession, ctx: AuthContext, chat: ChatSession, acknowledged: bool
) -> None:
    """Checks before a private session is opened to anybody (team or first member).
    The caller holds the session row lock, as the start of an answer does."""
    # An answer streaming now was built for a private session and may be using
    # personal documents.
    await store.expire_stale(
        db,
        now=ctx.now,
        cutoff=ctx.now - timedelta(seconds=get_settings().chat_stream_stale_seconds),
        session_id=chat.id,
    )
    if await store.has_streaming(db, chat.id):
        raise api_error(
            status.HTTP_409_CONFLICT,
            "stream_in_progress",
            "An answer is streaming in this session; share it once the answer is done",
        )
    # The answers may quote documents that are personal to the owner.
    personal = await personal_source_count(db, chat.id, chat.owner_id)
    if personal and not acknowledged:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={
                "code": "personal_sources_require_acknowledgement",
                "message": (
                    "Answers in this session used personal documents; "
                    "set acknowledge_personal_sources to share it anyway"
                ),
                "personal_sources": personal,
            },
        )
    # A session taken over from a deleted user: its new owner has now accepted it for the
    # personal documents counted above, and only then.
    held = chat.acknowledged_author_ids
    if personal and held is not None and chat.owner_id not in held:
        chat.acknowledged_author_ids = [*held, chat.owner_id]


async def _sync_visibility(
    db: AsyncSession, ctx: AuthContext, chat: ChatSession, *, acknowledged: bool
) -> None:
    """Derive ``visibility`` from team access and members, in the caller's transaction,
    and record the transition. Opening a private session must have passed
    ``_check_first_share`` first."""
    await db.flush()
    shared = chat.team_access != TeamAccess.NONE.value or await session_access.has_members(
        db, chat.id
    )
    wanted = SessionVisibility.SHARED.value if shared else SessionVisibility.PRIVATE.value
    if wanted == chat.visibility:
        return
    chat.visibility = wanted
    audit.record(
        db,
        ctx.user,
        AuditAction.SESSION_SHARED if shared else AuditAction.SESSION_UNSHARED,
        AuditTarget.SESSION,
        chat.id,
        {"acknowledged": acknowledged} if shared else None,
        at=ctx.now,
        # Sharing and unsharing are shown to every auditor.
        personal=False,
    )


async def _drop_lost_approvals(db: AsyncSession, ctx: AuthContext, chat: ChatSession) -> None:
    """Whoever may not approve in the session any more leaves no approval behind."""
    await runs.drop_lost_approvals(
        db, SessionToolApproval.session_id == chat.id, actor=ctx.user, now=ctx.now
    )


def _audit_membership(
    db: AsyncSession,
    ctx: AuthContext,
    chat: ChatSession,
    action: AuditAction,
    details: dict[str, str],
) -> None:
    # Levels and the user id only: never titles or message text. Shown to every auditor,
    # like sharing.
    audit.record(
        db, ctx.user, action, AuditTarget.SESSION, chat.id, details, at=ctx.now, personal=False
    )


# --- provider check ------------------------------------------------------------------


async def validate_selection(db: DbSession, provider_id: str, model: str) -> None:
    """422 unless the provider exists, is enabled and configured, and offers ``model``.

    The model is checked only when the provider can list its models. The read
    transaction is ended before contacting the provider.
    """
    try:
        config = await registry.load(db, provider_id)
        registry.check_usable(config)
    except ProviderUnavailable as exc:
        raise api_error(status.HTTP_422_UNPROCESSABLE_CONTENT, exc.code, exc.message) from None
    finally:
        # Ends the read transaction (commit, not rollback: loaded objects stay usable).
        await db.commit()
    try:
        await provider_service.check_model(config, model)
    except ProviderUnavailable as exc:
        raise api_error(status.HTTP_422_UNPROCESSABLE_CONTENT, exc.code, exc.message) from None


async def calls_tools(db: DbSession, provider_id: str, model: str) -> bool:
    """False only for a model said, or seen, not to call tools. Ends the read transaction
    before the provider is asked."""
    try:
        config = await registry.load(db, provider_id)
    except ProviderUnavailable:
        return True
    finally:
        await db.commit()
    info = await catalog.describe(config, model, seconds=MODEL_CHECK_TIMEOUT_SECONDS)
    return info is None or info.tools is not False


async def _reasons(db: DbSession, provider_id: str, model: str) -> bool:
    """Whether the model can reason, as the provider or an admin says. Ends the read
    transaction before the provider is asked."""
    try:
        config = await registry.load(db, provider_id)
    except ProviderUnavailable:
        return False
    finally:
        await db.commit()
    info = await catalog.describe(config, model, seconds=MODEL_CHECK_TIMEOUT_SECONDS)
    return info is not None and info.reasoning is True


def _without_reasoning() -> Exception:
    return api_error(
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        CODE_WITHOUT_REASONING,
        "The model cannot reason before it answers",
    )


# --- sessions ------------------------------------------------------------------------


@router.get("")
async def list_sessions(
    ctx: Member,
    db: DbSession,
    page: Pagination,
    scope: Annotated[Literal["mine", "shared", "all"], Query()] = "all",
    include_archived: bool = False,
    q: Annotated[str | None, Query(max_length=SEARCH_MAX_CHARS)] = None,
    label: uuid.UUID | None = None,
    pinned: bool | None = None,
) -> Page[ChatSessionOut]:
    """``q`` keeps the sessions whose title, or a question or answer the caller may read,
    matches. ``label`` and ``pinned`` are the caller's own; pinned sessions come first."""
    me = ctx.user.id
    conditions: list[object] = [session_access.readable_by(me)]
    if q and (text := q.strip()):
        conditions.append(session_search.matching_sessions(_viewer(ctx), text))
    if scope == "mine":
        conditions.append(session_access.owned_by(me))
    elif scope == "shared":
        # Sessions of others the caller may read.
        conditions.append(session_access.shared_with(me))
    if label is not None:
        conditions.append(session_labels.labelled(me, label))
    if pinned is not None:
        is_pinned = session_labels.pinned_by(me)
        conditions.append(is_pinned if pinned else ~is_pinned)
    if not include_archived:
        conditions.append(ChatSession.archived_at.is_(None))
    total = (
        await db.execute(select(func.count()).select_from(ChatSession).where(*conditions))  # type: ignore[arg-type]
    ).scalar_one()
    rows = (
        await db.execute(
            select(ChatSession, User.display_name, raw_level(me), User.deleted_at)
            .join(User, User.id == ChatSession.owner_id)
            .where(*conditions)  # type: ignore[arg-type]
            .order_by(
                session_labels.pinned_by(me).desc(),
                ChatSession.updated_at.desc(),
                ChatSession.id,
            )
            .limit(page.limit)
            .offset(page.offset)
        )
    ).all()
    ids = [chat.id for chat, *_ in rows]
    mine = await session_labels.of_sessions(db, me, ids)
    verdicts = await runs.readable_verdicts(db, ids, _viewer(ctx))
    incidents = await _incidents(db, ids)
    return Page(
        items=[
            _out(
                chat,
                name,
                effective_level(raw, ctx.permissions),
                owner_deleted=gone is not None,
                mine=mine.get(chat.id, session_labels.NOTHING),
                verdict=verdicts.get(chat.id),
                incident=incidents.get(chat.id),
            )
            for chat, name, raw, gone in rows
        ],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_session(
    body: ChatSessionCreate, ctx: Member, db: DbSession
) -> ChatSessionCreatedOut:
    """A session, from a template if one is given: its values are copied, checked as if the
    caller had chosen each of them now, and never follow the template afterwards."""
    template = None
    if body.template_id is not None:
        template = await session_templates.load(db, ctx, body.template_id)
        if template is None:
            raise api_error(status.HTTP_404_NOT_FOUND, "template_not_found", "Template not found")
    provider, model = body.provider, body.model
    if template is not None and provider is None:
        provider, model = template.provider_id, template.model
    if provider is None or model is None:
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "model_required",
            "The template names no model: choose one",
        )
    await validate_selection(db, provider, model)
    reasoning = body.reasoning or "off"
    if reasoning != "off" and not await _reasons(db, provider, model):
        raise _without_reasoning()
    await hold_account(db, ctx)
    if template is not None:
        # That ended the transaction: the template may have changed or gone meanwhile.
        template = await session_templates.load(db, ctx, template.id)
        if template is None:
            raise api_error(status.HTTP_404_NOT_FOUND, "template_not_found", "Template not found")
    knowledge, suggestions = body.model_knowledge, body.suggestions_enabled
    if template is not None:
        knowledge = template.model_knowledge if knowledge is None else knowledge
        suggestions = template.suggestions_enabled if suggestions is None else suggestions
    chat = ChatSession(
        owner_id=ctx.user.id,
        title=body.title or (template.name if template is not None else ""),
        provider=provider,
        model=model,
        visibility=SessionVisibility.PRIVATE.value,
        team_access=TeamAccess.NONE.value,
        model_knowledge=(
            knowledge
            if knowledge is not None
            else instance_settings.effective().model_knowledge_default
        ),
        suggestions_enabled=True if suggestions is None else suggestions,
        answer_language=body.answer_language,
        reasoning=reasoning,
        instructions=(template.instructions or None) if template is not None else None,
        template_id=template.id if template is not None else None,
    )
    db.add(chat)
    await db.flush()
    taken = None
    if template is not None:
        found = await session_templates.apply(db, ctx, template, provider)
        db.add_all(
            SessionCollection(session_id=chat.id, collection_id=c) for c in found.collection_ids
        )
        db.add_all(
            SessionSource(
                session_id=chat.id,
                document_id=d,
                state=SourceState.PINNED.value,
                set_by=ctx.user.id,
                set_at=ctx.now,
            )
            for d in found.pinned_ids
        )
        taken = TemplateAppliedOut(
            template_id=template.id,
            first_message=template.first_message,
            collections_dropped=found.collections_dropped,
            pins_unavailable=found.pins_unavailable,
            pins_not_allowed=found.pins_not_allowed,
            pins_over_limit=found.pins_over_limit,
        )
    audit.record(
        db,
        ctx.user,
        AuditAction.SESSION_CREATED,
        AuditTarget.SESSION,
        chat.id,
        {
            "provider": chat.provider,
            "model": chat.model,
            "model_knowledge": chat.model_knowledge,
            "suggestions_enabled": chat.suggestions_enabled,
            "answer_language": chat.answer_language,
            "reasoning": chat.reasoning,
            **(
                {
                    "template_id": str(chat.template_id),
                    "collection_ids": [str(c) for c in found.collection_ids],
                    "pinned_document_ids": [str(d) for d in found.pinned_ids],
                }
                if taken is not None
                else {}
            ),
        },
        at=ctx.now,
        personal=True,  # a new session is private
    )
    await db.commit()
    await db.refresh(chat)
    out = _out(chat, ctx.user.display_name, Level.OWNER, files=attachments.Counts())
    return ChatSessionCreatedOut(**out.model_dump(), template=taken)


# Declared before ``/{session_id}``: "ownerless" must not be taken for a session id.
@router.get("/ownerless")
async def list_ownerless_sessions(
    ctx: UserDeleter, db: DbSession, page: Pagination
) -> Page[OwnerlessSessionOut]:
    """The sessions of deleted users that nobody took over, for whoever may delete them.
    They may not read them: no title, nothing of what they hold."""
    total = (
        await db.execute(
            select(func.count()).select_from(ChatSession).where(session_access.of_deleted_owner())
        )
    ).scalar_one()
    # Ids, dates and counts only: the caller may delete these sessions, not read them.
    rows = (
        await db.execute(
            select(
                ChatSession.id,
                ChatSession.archived_at,
                select(func.count())
                .select_from(SessionMember)
                .where(SessionMember.session_id == ChatSession.id)
                .scalar_subquery(),
                select(func.count())
                .select_from(Message)
                .where(Message.session_id == ChatSession.id)
                .scalar_subquery(),
            )
            .where(session_access.of_deleted_owner())
            .order_by(ChatSession.created_at, ChatSession.id)
            .limit(page.limit)
            .offset(page.offset)
        )
    ).all()
    return Page(
        items=[
            OwnerlessSessionOut(id=i, archived_at=archived, members=m, messages=n)
            for i, archived, m, n in rows
        ],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )


# Declared before ``/{session_id}``: "search" must not be taken for a session id.
@router.get("/search")
async def search_sessions(
    ctx: Member,
    db: DbSession,
    q: Annotated[str, Query(min_length=SEARCH_MIN_CHARS, max_length=SEARCH_MAX_CHARS)],
    owner: Annotated[Literal["mine", "shared", "all"], Query()] = "all",
    from_: Annotated[str | None, Query(alias="from", max_length=40)] = None,
    to: Annotated[str | None, Query(max_length=40)] = None,
    limit: Annotated[int, Query(ge=1, le=SEARCH_MAX_LIMIT)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> SessionSearchOut:
    """Questions and answers matching ``q`` in the sessions the caller may read. Answers
    withheld from the caller never match and are not counted."""
    parsed = session_search.parse(q.strip())
    if len(q.strip()) < SEARCH_MIN_CHARS or parsed.empty:
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "invalid_query",
            "The query has nothing to search for",
        )
    since = date_bound(from_, upper=False)
    until = date_bound(to, upper=True)
    viewer = Viewer(ctx.user.id, ctx.has(permissions.DOCUMENTS_READ_SHARED), ctx.narrowed)
    hits, total = await session_search.search_sessions(
        db,
        viewer,
        parsed,
        owner=owner,
        since=since,
        until=until,
        limit=limit,
        offset=offset,
    )
    return SessionSearchOut(
        items=[
            SessionSearchHitOut(
                session_id=h.session_id,
                title=h.title,
                message_id=h.message_id,
                role=h.role,  # type: ignore[arg-type]
                created_at=h.created_at,
                snippet=h.snippet,
                rank=h.rank,
            )
            for h in hits
        ],
        total=total,
    )


@router.get("/{session_id}")
async def get_session(session_id: uuid.UUID, ctx: Member, db: DbSession) -> ChatSessionOut:
    found = await session_access.load(db, ctx, session_id)
    mine = await session_labels.of_sessions(db, ctx.user.id, [session_id])
    verdicts = await runs.readable_verdicts(db, [session_id], _viewer(ctx))
    return _out(
        found.chat,
        found.owner_name,
        found.level,
        owner_deleted=found.owner_deleted,
        mine=mine.get(session_id, session_labels.NOTHING),
        files=await attachments.count_sent(db, session_id),
        verdict=verdicts.get(session_id),
        incident=(await _incidents(db, [session_id])).get(session_id),
    )


@router.patch("/{session_id}")
async def update_session(
    session_id: uuid.UUID, body: ChatSessionUpdate, ctx: Member, db: DbSession
) -> ChatSessionOut:
    fields = body.model_fields_set
    # Whether the model that will answer can reason; asked only when it matters.
    reasons = True
    if fields & {"provider", "model", "reasoning"}:
        current = (await session_access.load(db, ctx, session_id)).chat
        require_owner(current, ctx)
        provider = body.provider if body.provider is not None else current.provider
        model = body.model if body.model is not None else current.model
        moved = (provider, model) != (current.provider, current.model)
        if fields & {"provider", "model"}:
            await validate_selection(db, provider, model)
        asked = body.reasoning not in (None, "off")
        if asked or (body.reasoning is None and moved and current.reasoning != "off"):
            reasons = await _reasons(db, provider, model)
        if asked and not reasons:
            raise _without_reasoning()
    found = await session_access.load(db, ctx, session_id, lock=True)
    chat = found.chat
    require_owner(chat, ctx)
    autonomy_changed = body.autonomy is not None and body.autonomy != chat.autonomy
    if autonomy_changed and body.autonomy and not ctx.has(permissions.SESSIONS_AUTONOMY):
        raise api_error(
            status.HTTP_403_FORBIDDEN, "permission_denied", "You do not have this permission"
        )
    # Sending the value it already has changes nothing and asks for nothing: one set by an
    # administrator stays when others edit the session.
    limit_changed = "step_limit" in fields and body.step_limit != chat.step_limit
    if limit_changed:
        if not ctx.has(permissions.SESSIONS_AUTONOMY):
            raise api_error(
                status.HTTP_403_FORBIDDEN, "permission_denied", "You do not have this permission"
            )
        if (
            body.step_limit is not None
            and body.step_limit > instance_settings.effective().tool_steps_default
            and not ctx.has(permissions.SETTINGS_MANAGE)
        ):
            raise api_error(
                status.HTTP_403_FORBIDDEN,
                CODE_STEP_LIMIT_ABOVE_DEFAULT,
                "Only who manages the settings may set more steps than the instance allows",
            )

    # Sharing wanted after this request. ``visibility`` is the legacy switch.
    team_access = chat.team_access
    clear_members = False
    if "team_access" in fields and body.team_access is not None:
        team_access = body.team_access
    elif "visibility" in fields and body.visibility is not None:
        if body.visibility == SessionVisibility.SHARED.value:
            if team_access == TeamAccess.NONE.value:
                team_access = TeamAccess.READ.value
        else:
            team_access = TeamAccess.NONE.value
            clear_members = True
    acknowledged = False
    if chat.visibility == SessionVisibility.PRIVATE.value and team_access != TeamAccess.NONE.value:
        await _check_first_share(db, ctx, chat, body.acknowledge_personal_sources)
        acknowledged = body.acknowledge_personal_sources

    # Titles are not written to the log: they may describe private work.
    updated: list[str] = []
    if "title" in fields and body.title is not None and body.title != chat.title:
        chat.title = body.title
        updated.append("title")
    before = {"provider": chat.provider, "model": chat.model}
    if "provider" in fields and body.provider is not None:
        chat.provider = body.provider
    if "model" in fields and body.model is not None:
        chat.model = body.model
    after = {"provider": chat.provider, "model": chat.model}
    if after != before:
        audit.record(
            db,
            ctx.user,
            AuditAction.SESSION_MODEL_CHANGED,
            AuditTarget.SESSION,
            chat.id,
            {"before": before, "after": after},
            at=ctx.now,
            personal=private(chat),
        )
    knowledge_changed = (
        "model_knowledge" in fields
        and body.model_knowledge is not None
        and body.model_knowledge != chat.model_knowledge
    )
    if knowledge_changed:
        assert body.model_knowledge is not None  # noqa: S101 - checked just above
        chat.model_knowledge = body.model_knowledge
        updated.append("model_knowledge")
    if (
        body.suggestions_enabled is not None
        and body.suggestions_enabled != chat.suggestions_enabled
    ):
        chat.suggestions_enabled = body.suggestions_enabled
        updated.append("suggestions_enabled")
    if "answer_language" in fields and body.answer_language != chat.answer_language:
        chat.answer_language = body.answer_language
        updated.append("answer_language")
    wanted = chat.reasoning if body.reasoning is None else body.reasoning
    # A change to a model that cannot reason switches it off.
    if not reasons:
        wanted = "off"
    if wanted != chat.reasoning:
        chat.reasoning = wanted
        updated.append("reasoning")
    if autonomy_changed:
        chat.autonomy = bool(body.autonomy)
        updated.append("autonomy")
    if limit_changed:
        chat.step_limit = body.step_limit
        updated.append("step_limit")
    if "archived" in fields and body.archived is not None:
        if body.archived and chat.archived_at is None:
            chat.archived_at = ctx.now
            updated.append("archived")
        elif not body.archived and chat.archived_at is not None:
            chat.archived_at = None
            updated.append("archived")
    if updated:
        audit.record(
            db,
            ctx.user,
            AuditAction.SESSION_UPDATED,
            AuditTarget.SESSION,
            chat.id,
            {
                "changed": updated,
                "archived": chat.archived_at is not None,
                **({"model_knowledge": chat.model_knowledge} if knowledge_changed else {}),
                **(
                    {"suggestions_enabled": chat.suggestions_enabled}
                    if "suggestions_enabled" in updated
                    else {}
                ),
                **(
                    {"answer_language": chat.answer_language}
                    if "answer_language" in updated
                    else {}
                ),
                **({"reasoning": chat.reasoning} if "reasoning" in updated else {}),
                **({"autonomy": chat.autonomy} if autonomy_changed else {}),
                **({"step_limit": chat.step_limit} if limit_changed else {}),
            },
            at=ctx.now,
            personal=private(chat),
        )

    sharing_changed = team_access != chat.team_access or clear_members
    if team_access != chat.team_access:
        _audit_membership(
            db,
            ctx,
            chat,
            AuditAction.SESSION_TEAM_ACCESS_CHANGED,
            {"before": chat.team_access, "after": team_access},
        )
        opened = chat.team_access == TeamAccess.NONE.value
        chat.team_access = team_access
        if opened:
            await notify.session_team_shared(
                db, session_id=chat.id, actor_id=ctx.user.id, level=team_access
            )
    if clear_members:
        removed = (
            await db.execute(
                delete(SessionMember)
                .where(SessionMember.session_id == chat.id)
                .returning(SessionMember.user_id, SessionMember.level)
            )
        ).all()
        for user_id, level in sorted(removed, key=lambda r: str(r[0])):
            _audit_membership(
                db,
                ctx,
                chat,
                AuditAction.SESSION_MEMBER_REMOVED,
                {"user_id": str(user_id), "level": level},
            )
    if sharing_changed:
        await live.drop_lost_drafts(db, chat)
        await _drop_lost_approvals(db, ctx, chat)
    await _sync_visibility(db, ctx, chat, acknowledged=acknowledged)
    if sharing_changed:
        await attachments.drop_unreachable(db, chat, ctx.user, ctx.now)
    await db.commit()
    if sharing_changed:
        await storage.run_removals()
    # Live listeners refetch; a sharing change re-checks each of them at once.
    live.hub.session_changed(chat.id, members=sharing_changed)
    if sharing_changed:
        # Unsharing or lowering the team level stops an answer its asker may no longer ask.
        await live.enforce_asker(chat.id)
    await db.refresh(chat)
    mine = await session_labels.of_sessions(db, ctx.user.id, [chat.id])
    verdicts = await runs.readable_verdicts(db, [chat.id], _viewer(ctx))
    return _out(
        chat,
        found.owner_name,
        found.level,
        mine=mine.get(chat.id, session_labels.NOTHING),
        files=await attachments.count_sent(db, chat.id),
        verdict=verdicts.get(chat.id),
        incident=(await _incidents(db, [chat.id])).get(chat.id),
    )


@router.delete("/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_session(session_id: uuid.UUID, ctx: Member, db: DbSession) -> Response:
    """The owner deletes their session. A session whose owner was deleted, and that nobody
    could take over, is deleted by a holder of ``users.delete``: that is all they get,
    whether they may read it or not."""
    chat = None
    if ctx.has(permissions.USERS_DELETE):
        await hold_account(db, ctx)
        chat = (
            await db.execute(
                select(ChatSession)
                .where(ChatSession.id == session_id, session_access.of_deleted_owner())
                .with_for_update(of=ChatSession)
            )
        ).scalar_one_or_none()
    ownerless = chat is not None
    if chat is None:
        chat = (await session_access.load(db, ctx, session_id, lock=True)).chat
        require_owner(chat, ctx)
    audit.record(
        db,
        ctx.user,
        AuditAction.SESSION_DELETED,
        AuditTarget.SESSION,
        chat.id,
        {"owner_deleted": True} if ownerless else None,
        at=ctx.now,
        personal=private(chat),
    )
    files = await db.execute(select(Attachment.stored_path).where(Attachment.session_id == chat.id))
    await storage.ask_removal(db, [p for p in files.scalars() if p is not None])
    await db.delete(chat)
    await db.commit()
    live.hub.session_deleted(session_id)
    await storage.run_removals()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- members -------------------------------------------------------------------------


@router.get("/{session_id}/members")
async def list_members(session_id: uuid.UUID, ctx: Member, db: DbSession) -> list[SessionMemberOut]:
    chat = (await session_access.load(db, ctx, session_id)).chat
    require_owner(chat, ctx)
    rows = (
        await db.execute(
            select(SessionMember, User.display_name, User.deleted_at)
            .join(User, User.id == SessionMember.user_id)
            .where(SessionMember.session_id == chat.id)
            .order_by(func.lower(User.display_name), User.id)
        )
    ).all()
    return [
        SessionMemberOut(
            user_id=m.user_id,
            display_name=name,
            deleted=gone is not None,
            level=m.level,  # type: ignore[arg-type]
            added_at=m.added_at,
        )
        for m, name, gone in rows
    ]


@router.put("/{session_id}/members/{user_id}")
async def put_member(
    session_id: uuid.UUID,
    user_id: uuid.UUID,
    body: SessionMemberPut,
    ctx: Member,
    db: DbSession,
) -> SessionMemberOut:
    """Invite a user with a level, or change the level of a member."""
    chat = (await session_access.load(db, ctx, session_id, lock=True)).chat
    require_owner(chat, ctx)
    if user_id == chat.owner_id:
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            CODE_MEMBER_IS_OWNER,
            "The owner always has access to their session",
        )
    target = (
        await db.execute(
            select(User.display_name).where(User.id == user_id, User.is_active.is_(True))
        )
    ).one_or_none()
    if target is None:
        # Missing and deactivated accounts get the same answer.
        raise api_error(status.HTTP_404_NOT_FOUND, CODE_USER_NOT_FOUND, "User not found")
    member = (
        await db.execute(
            select(SessionMember).where(
                SessionMember.session_id == chat.id, SessionMember.user_id == user_id
            )
        )
    ).scalar_one_or_none()
    acknowledged = False
    if member is None:
        if chat.visibility == SessionVisibility.PRIVATE.value:
            await _check_first_share(db, ctx, chat, body.acknowledge_personal_sources)
            acknowledged = body.acknowledge_personal_sources
        member = SessionMember(
            session_id=chat.id,
            user_id=user_id,
            level=body.level,
            added_by=ctx.user.id,
            added_at=ctx.now,
        )
        db.add(member)
        _audit_membership(
            db,
            ctx,
            chat,
            AuditAction.SESSION_MEMBER_ADDED,
            {"user_id": str(user_id), "level": body.level},
        )
        await notify.session_invited(
            db, session_id=chat.id, user_id=user_id, actor_id=ctx.user.id, level=body.level
        )
    elif member.level != body.level:
        _audit_membership(
            db,
            ctx,
            chat,
            AuditAction.SESSION_MEMBER_LEVEL_CHANGED,
            {"user_id": str(user_id), "before": member.level, "after": body.level},
        )
        member.level = body.level
        await notify.session_level_changed(
            db, session_id=chat.id, user_id=user_id, actor_id=ctx.user.id, level=body.level
        )
    await live.drop_lost_drafts(db, chat)
    await _drop_lost_approvals(db, ctx, chat)
    await _sync_visibility(db, ctx, chat, acknowledged=acknowledged)
    out = SessionMemberOut(
        user_id=user_id,
        display_name=target[0],
        level=body.level,
        added_at=member.added_at,
    )
    await db.commit()
    live.hub.session_changed(chat.id, members=True)
    # Lowered to read: a running answer of theirs stops (as cancelled).
    await live.enforce_asker(chat.id)
    return out


@router.delete("/{session_id}/members/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_member(
    session_id: uuid.UUID, user_id: uuid.UUID, ctx: Member, db: DbSession
) -> Response:
    chat = (await session_access.load(db, ctx, session_id, lock=True)).chat
    require_owner(chat, ctx)
    level = (
        await db.execute(
            delete(SessionMember)
            .where(SessionMember.session_id == chat.id, SessionMember.user_id == user_id)
            .returning(SessionMember.level)
        )
    ).scalar_one_or_none()
    if level is None:
        raise api_error(status.HTTP_404_NOT_FOUND, CODE_MEMBER_NOT_FOUND, "Member not found")
    _audit_membership(
        db,
        ctx,
        chat,
        AuditAction.SESSION_MEMBER_REMOVED,
        {"user_id": str(user_id), "level": level},
    )
    await live.drop_lost_drafts(db, chat)
    await _drop_lost_approvals(db, ctx, chat)
    await _sync_visibility(db, ctx, chat, acknowledged=False)
    await attachments.drop_unreachable(db, chat, ctx.user, ctx.now)
    await db.commit()
    await storage.run_removals()
    live.hub.session_changed(chat.id, members=True)
    # Removed: a running answer of theirs stops (as cancelled).
    await live.enforce_asker(chat.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _like_pattern(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


@router.get("/{session_id}/member-candidates")
async def member_candidates(
    session_id: uuid.UUID,
    ctx: Member,
    db: DbSession,
    page: Pagination,
    q: Annotated[str | None, Query(max_length=100)] = None,
) -> Page[MemberCandidateOut]:
    """Active users the owner of this session may invite, by display name."""
    chat = (await session_access.load(db, ctx, session_id)).chat
    require_owner(chat, ctx)
    conditions = [User.is_active.is_(True), User.id != chat.owner_id]
    if q is not None and q.strip():
        conditions.append(User.display_name.ilike(_like_pattern(q.strip()), escape="\\"))
    total = (
        await db.execute(select(func.count()).select_from(User).where(*conditions))
    ).scalar_one()
    rows = (
        await db.execute(
            select(User.id, User.display_name)
            .where(*conditions)
            .order_by(func.lower(User.display_name), User.id)
            .limit(page.limit)
            .offset(page.offset)
        )
    ).all()
    return Page(
        items=[MemberCandidateOut(id=row[0], display_name=row[1]) for row in rows],
        total=total,
        limit=page.limit,
        offset=page.offset,
    )
