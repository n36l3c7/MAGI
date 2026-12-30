"""In-app notifications: emitted with the event, rendered with the reader's rights.

Emitting. Each ``*`` function below is called in the transaction of the event it
reports and adds one row per recipient with ``INSERT ... SELECT``: the recipients are
chosen in SQL, and a recipient is skipped when they switched the kind off, when they
are the actor (nobody is told about their own action) or when the account is inactive.
A row holds the kind, the ids and non-sensitive scalars: never a title or any text.
At most ``MAX_PER_USER`` rows are kept per user (the oldest read ones go first).

Reading. ``render`` computes what an item shows at read time, with a bounded number of
queries per page: a title only if the reader may read the target now
(``session_access.readable_by`` for sessions, ``access.visible_to`` for documents), the
answer of a ``feedback.received`` only if it is not withheld from the reader
(``queries.answer_not_withheld``). A target the reader may not read any more gives
``params: {}`` and ``link: None``.
"""

import logging
import uuid
from collections.abc import Awaitable, Callable, Collection, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Any, Literal

from sqlalchemy import (
    Select,
    any_,
    delete,
    exists,
    func,
    insert,
    literal,
    not_,
    or_,
    select,
    union,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

from magi.balthasar.models import ProviderRow
from magi.casper import instance_settings, notification_stream, permissions, session_access
from magi.casper.models import (
    ApiKey,
    ChatSession,
    MemberLevel,
    Message,
    RestoreRequest,
    RestoreRequestStatus,
    Role,
    SessionMember,
    User,
    UserDeletion,
)
from magi.casper.notification_models import (
    PREF_TEAM_SHARED,
    Notification,
    NotificationKind,
    NotificationPreference,
)
from magi.integrations.models import IntegrationRun
from magi.melchior import access
from magi.melchior.eval_models import EvalResult, EvalRun, EvalRunStatus
from magi.melchior.models import Document, DocumentComment, ShareRequest
from magi.orchestrator.feedback import readable_answers
from magi.orchestrator.models import MessageContextItem, SessionSource, SourceState
from magi.orchestrator.queries import Viewer
from magi.orchestrator.store import people_of

log = logging.getLogger(__name__)

MAX_PER_USER = 500
ReviewStage = Literal["soon", "due"]
KINDS: tuple[str, ...] = tuple(k.value for k in NotificationKind)

# The kinds that can also be sent by e-mail, to who switched that on.
MAILABLE: frozenset[NotificationKind] = frozenset(
    {
        NotificationKind.RUN_CONFIRMATION_WANTED,
        NotificationKind.RUN_ANSWER_WANTED,
        NotificationKind.SESSION_INVITED,
        NotificationKind.API_KEY_EXPIRING,
        NotificationKind.DOCUMENT_REVIEW_DUE,
        NotificationKind.SHARE_REQUEST_CREATED,
        NotificationKind.PROVIDER_DOWN,
        NotificationKind.BUDGET_WARNING,
        NotificationKind.USER_RESTORE_REQUESTED,
        NotificationKind.USER_RESTORE_RULE_CHANGED,
    }
)

# Security notices: nobody can switch them off in the app.
ALWAYS_ON: frozenset[NotificationKind] = frozenset({NotificationKind.USER_RESTORE_RULE_CHANGED})

_TARGETS = ("session_id", "message_id", "document_id", "run_id", "provider_id")


# --- emitting ------------------------------------------------------------------------


async def mail_queue(db: AsyncSession, kind: str, rows: list[tuple[uuid.UUID, uuid.UUID]]) -> None:
    """Queue the e-mails of new notifications (``rows``: user id, notification id)."""
    # Imported here: the queue renders notifications with this module.
    from magi.casper import mail_outbox

    await mail_outbox.add_alerts(db, kind, rows)


def _holders(permission: str) -> ColumnElement[bool]:
    """Condition on ``User`` (with ``Role`` joined): the user's role grants it."""
    return literal(permission) == any_(Role.permissions)


async def _emit(
    db: AsyncSession,
    kind: NotificationKind,
    recipients: Select[Any],
    *,
    actor_id: uuid.UUID | None = None,
    permission: str | None = None,
    dedup: Literal["unread", "ever"] | None = None,
    data: dict[str, str | int | bool] | None = None,
    switch: str | None = None,
    **targets: uuid.UUID | str | None,
) -> list[uuid.UUID]:
    """Insert one notification per recipient (``recipients`` selects user ids) and
    return who got one. ``permission``: only holders of it. ``dedup="unread"``: nothing
    for a user who still has an unread one of the same kind about the same targets;
    ``dedup="ever"``: nothing for a user who ever had one of the same kind about the
    same targets from the same actor. ``switch``: a second switch that silences it.
    The recipients' open streams hear of it after commit."""
    unknown = set(targets) - set(_TARGETS)
    if unknown:  # pragma: no cover - programming error
        raise ValueError(f"Unknown notification targets: {sorted(unknown)}")
    found = recipients.subquery("recipients")
    uid = found.c[0]
    conditions: list[ColumnElement[bool]] = [User.is_active.is_(True)]
    if kind not in ALWAYS_ON:
        conditions.append(
            not_(
                exists().where(
                    NotificationPreference.user_id == uid,
                    NotificationPreference.kind == kind.value,
                    NotificationPreference.enabled.is_(False),
                )
            )
        )
    if switch is not None:
        extra = aliased(NotificationPreference)
        conditions.append(
            not_(
                exists().where(extra.user_id == uid, extra.kind == switch, extra.enabled.is_(False))
            )
        )
    if actor_id is not None:
        conditions.append(uid != actor_id)
    if permission is not None:
        conditions.append(_holders(permission))
    values = {k: v for k, v in targets.items() if v is not None}
    if dedup is not None:
        same = [getattr(Notification, k) == v for k, v in values.items()]
        if dedup == "unread":
            same.append(Notification.read_at.is_(None))
        elif actor_id is not None:
            same.append(Notification.actor_id == actor_id)
        conditions.append(
            not_(
                exists().where(
                    Notification.user_id == uid,
                    Notification.kind == kind.value,
                    *same,
                )
            )
        )
    columns: dict[str, Any] = {"user_id": uid, "kind": literal(kind.value)}
    for name, value in values.items():
        if name == "provider_id":
            columns[name] = literal(value)
        else:
            columns[name] = literal(value, PG_UUID(as_uuid=True))
    if actor_id is not None:
        columns["actor_id"] = literal(actor_id, PG_UUID(as_uuid=True))
    if data:
        columns["data"] = literal(data, JSONB)
    chosen = (
        select(*columns.values())
        .select_from(found)
        .join(User, User.id == uid)
        .join(Role, Role.id == User.role_id)
        .where(*conditions)
        .distinct()
    )
    rows = [
        (user_id, notification_id)
        for user_id, notification_id in await db.execute(
            insert(Notification)
            .from_select(list(columns), chosen)
            .returning(Notification.user_id, Notification.id)
        )
    ]
    notification_stream.note(db, "created", rows)
    added = [user_id for user_id, _ in rows]
    if added and kind in MAILABLE:
        await mail_queue(db, kind.value, rows)
    if added:
        await _trim(db, added)
    return added


async def _trim(db: AsyncSession, user_ids: Sequence[uuid.UUID]) -> None:
    """Keep the newest ``MAX_PER_USER`` rows of each user, unread ones first: the
    oldest read rows go first, unread ones only when there are more unread than that.
    Only users above the limit are touched, each under a transaction-scoped advisory
    lock taken in a fixed order (no deadlock between concurrent emitters)."""
    over = list(
        (
            await db.execute(
                select(Notification.user_id)
                .where(Notification.user_id.in_(sorted(set(user_ids))))
                .group_by(Notification.user_id)
                .having(func.count() > MAX_PER_USER)
                .order_by(Notification.user_id)
            )
        ).scalars()
    )
    if not over:
        return
    for user_id in over:
        await db.execute(
            select(func.pg_advisory_xact_lock(func.hashtext(f"notifications:{user_id}")))
        )
    ranked = (
        select(
            Notification.id,
            func.row_number()
            .over(
                partition_by=Notification.user_id,
                order_by=(
                    Notification.read_at.is_(None).desc(),
                    Notification.created_at.desc(),
                    Notification.id.desc(),
                ),
            )
            .label("position"),
        )
        .where(Notification.user_id.in_(over))
        .subquery()
    )
    gone = await db.execute(
        delete(Notification)
        .where(Notification.id.in_(select(ranked.c.id).where(ranked.c.position > MAX_PER_USER)))
        .returning(Notification.user_id, Notification.id)
    )
    notification_stream.note(db, "deleted", [(user_id, item) for user_id, item in gone])


async def guarded(db: AsyncSession, what: str, emit: Callable[[], Awaitable[object]]) -> None:
    """Run an emitter in a savepoint: on a background path (indexer, evaluation, health
    checks) a failed notification is logged and dropped, never the state change it
    reports."""
    try:
        async with db.begin_nested():
            await emit()
    except Exception as exc:
        log.warning("Notification %s not recorded: %s", what, type(exc).__name__)


def _user(user_id: uuid.UUID) -> Select[Any]:
    return select(User.id).where(User.id == user_id)


async def session_invited(
    db: AsyncSession,
    *,
    session_id: uuid.UUID,
    user_id: uuid.UUID,
    actor_id: uuid.UUID,
    level: str,
) -> None:
    """``user_id`` was added to the session as a participant."""
    await _emit(
        db,
        NotificationKind.SESSION_INVITED,
        _user(user_id),
        actor_id=actor_id,
        data={"level": level},
        session_id=session_id,
    )


async def session_team_shared(
    db: AsyncSession, *, session_id: uuid.UUID, actor_id: uuid.UUID, level: str
) -> None:
    """The session was opened to the whole team: an invitation to everybody who can open
    it (``sessions.use``), unless they switched these off (``PREF_TEAM_SHARED``). Its named
    members were invited already."""
    named = exists().where(SessionMember.session_id == session_id, SessionMember.user_id == User.id)
    await _emit(
        db,
        NotificationKind.SESSION_INVITED,
        select(User.id).where(not_(named)),
        actor_id=actor_id,
        permission=permissions.SESSIONS_USE,
        dedup="unread",
        switch=PREF_TEAM_SHARED,
        data={"level": level, "scope": "team"},
        session_id=session_id,
    )


async def session_level_changed(
    db: AsyncSession,
    *,
    session_id: uuid.UUID,
    user_id: uuid.UUID,
    actor_id: uuid.UUID,
    level: str,
) -> None:
    await _emit(
        db,
        NotificationKind.SESSION_LEVEL_CHANGED,
        _user(user_id),
        actor_id=actor_id,
        data={"level": level},
        session_id=session_id,
    )


async def session_owner_changed(
    db: AsyncSession, *, session_id: uuid.UUID, user_id: uuid.UUID
) -> None:
    """``user_id`` is the owner now: the one before was deleted. Who deleted them is not
    said."""
    await _emit(db, NotificationKind.SESSION_OWNER_CHANGED, _user(user_id), session_id=session_id)


async def document_changed(
    db: AsyncSession, *, document_id: uuid.UUID, actor_id: uuid.UUID
) -> None:
    """A new content version of a live shared document: to the owners of the sessions
    that pinned it or whose answers cited it, if they may read shared documents. One
    unread notification per user and document."""
    pinned = (
        select(ChatSession.owner_id)
        .select_from(SessionSource)
        .join(ChatSession, ChatSession.id == SessionSource.session_id)
        .join(Document, Document.id == SessionSource.document_id)
        .where(
            SessionSource.document_id == document_id,
            SessionSource.state == SourceState.PINNED.value,
            access.shared_live(),
        )
    )
    cited = (
        select(ChatSession.owner_id)
        .select_from(MessageContextItem)
        .join(Message, Message.id == MessageContextItem.message_id)
        .join(ChatSession, ChatSession.id == Message.session_id)
        .join(Document, Document.id == MessageContextItem.document_id)
        .where(
            MessageContextItem.document_id == document_id,
            MessageContextItem.cited.is_(True),
            access.shared_live(),
        )
    )
    owners = union(pinned, cited).subquery("owners")
    await _emit(
        db,
        NotificationKind.DOCUMENT_CHANGED,
        select(owners.c[0]),
        actor_id=actor_id,
        permission=permissions.DOCUMENTS_READ_SHARED,
        dedup="unread",
        document_id=document_id,
    )


async def document_index_failed(
    db: AsyncSession, *, document_id: uuid.UUID, author_id: uuid.UUID
) -> None:
    """Indexing of the author's document failed. One unread notification per document."""
    await _emit(
        db,
        NotificationKind.DOCUMENT_INDEX_FAILED,
        _user(author_id),
        dedup="unread",
        document_id=document_id,
    )


async def feedback_received(
    db: AsyncSession,
    *,
    session_id: uuid.UUID,
    message_id: uuid.UUID,
    owner_id: uuid.UUID,
    actor_id: uuid.UUID,
) -> None:
    """Someone else left feedback on an answer of the owner's session: only if the owner
    may read that answer (it is not withheld from them)."""
    granted = (
        await db.execute(
            select(Role.permissions).join(User, User.role_id == Role.id).where(User.id == owner_id)
        )
    ).scalar_one_or_none()
    viewer = Viewer(owner_id, permissions.DOCUMENTS_READ_SHARED in (granted or []))
    owner = (
        select(ChatSession.owner_id)
        .select_from(Message)
        .join(ChatSession, ChatSession.id == Message.session_id)
        .where(
            Message.id == message_id,
            ChatSession.id == session_id,
            ChatSession.owner_id == owner_id,
            *readable_answers(viewer),
        )
    )
    await _emit(
        db,
        NotificationKind.FEEDBACK_RECEIVED,
        owner,
        actor_id=actor_id,
        # Once per answer and author of the feedback: removing and leaving it again
        # does not notify twice.
        dedup="ever",
        session_id=session_id,
        message_id=message_id,
    )


async def provider_down(
    db: AsyncSession, *, provider_id: str, actor_id: uuid.UUID | None = None
) -> None:
    """A provider was seen down: to the holders of ``providers.manage``, unless they
    still have an unread one about it."""
    await _emit(
        db,
        NotificationKind.PROVIDER_DOWN,
        select(User.id),
        actor_id=actor_id,
        permission=permissions.PROVIDERS_MANAGE,
        dedup="unread",
        provider_id=provider_id,
    )


async def model_without_tools(db: AsyncSession, *, provider_id: str, model: str) -> None:
    """A model refused a request with tools and is now used without them: to the holders
    of ``providers.manage``. The caller calls it once, when that is first recorded."""
    await _emit(
        db,
        NotificationKind.PROVIDER_MODEL_WITHOUT_TOOLS,
        select(User.id),
        permission=permissions.PROVIDERS_MANAGE,
        data={"model": model},
        provider_id=provider_id,
    )


async def budget_warning(
    db: AsyncSession, *, provider_id: str, percent: int, month: str
) -> list[uuid.UUID]:
    """A provider's month-to-date cost reached the warning threshold of its budget: to
    the holders of ``providers.manage``. Sent once per month (the caller claims the
    month on the budget row first)."""
    return await _emit(
        db,
        NotificationKind.BUDGET_WARNING,
        select(User.id),
        permission=permissions.PROVIDERS_MANAGE,
        data={"percent": percent, "month": month},
        provider_id=provider_id,
    )


async def evaluation_run_finished(
    db: AsyncSession, *, run_id: uuid.UUID, starter_id: uuid.UUID
) -> None:
    await _emit(
        db,
        NotificationKind.EVALUATION_RUN_FINISHED,
        _user(starter_id),
        run_id=run_id,
    )


async def api_key_expiring(db: AsyncSession, *, key_id: uuid.UUID, user_id: uuid.UUID) -> None:
    """The user's API key expires soon. Sent once per key (the caller claims the key
    first)."""
    await _emit(
        db,
        NotificationKind.API_KEY_EXPIRING,
        _user(user_id),
        data={"api_key_id": str(key_id)},
    )


def _readers(document_id: uuid.UUID, *who: ColumnElement[bool]) -> Select[Any]:
    """Users among ``who`` who may read the document now."""
    return (
        select(User.id)
        .join(Role, Role.id == User.role_id)
        .join(Document, Document.id == document_id)
        .where(*who, access.readable_by_account())
    )


async def comment_added(
    db: AsyncSession,
    *,
    document_id: uuid.UUID,
    comment_id: uuid.UUID,
    thread_id: uuid.UUID | None,
    actor_id: uuid.UUID,
    mentioned: Sequence[uuid.UUID],
) -> None:
    """A comment that is not private was written, in the thread ``thread_id`` when it is a
    reply. Only to users who may read the document, and one notification each: a mention,
    else a reply in a thread they take part in, else a comment on their document."""
    told = await comment_mentions(
        db,
        document_id=document_id,
        comment_id=comment_id,
        actor_id=actor_id,
        mentioned=mentioned,
    )
    data: dict[str, str | int | bool] = {"comment_id": str(comment_id)}
    if thread_id is not None:
        # access: internal — author ids only; the readers among them are chosen below
        taking_part = select(DocumentComment.author_id).where(
            or_(DocumentComment.id == thread_id, DocumentComment.parent_id == thread_id),
            DocumentComment.deleted_at.is_(None),
        )
        told += await _emit(
            db,
            NotificationKind.COMMENT_REPLY,
            _readers(document_id, User.id.in_(taking_part), User.id.not_in(told)),
            actor_id=actor_id,
            data=data,
            document_id=document_id,
        )
    await _emit(
        db,
        NotificationKind.COMMENT_ON_MY_DOCUMENT,
        _readers(document_id, User.id == Document.author_id, User.id.not_in(told)),
        actor_id=actor_id,
        data=data,
        document_id=document_id,
    )


async def comment_mentions(
    db: AsyncSession,
    *,
    document_id: uuid.UUID,
    comment_id: uuid.UUID,
    actor_id: uuid.UUID,
    mentioned: Sequence[uuid.UUID],
) -> list[uuid.UUID]:
    """``mentioned`` were named in a comment. Returns who was told."""
    if not mentioned:
        return []
    return await _emit(
        db,
        NotificationKind.COMMENT_MENTION,
        _readers(document_id, User.id.in_(list(mentioned))),
        actor_id=actor_id,
        data={"comment_id": str(comment_id)},
        document_id=document_id,
    )


async def share_request_created(
    db: AsyncSession, *, request_id: uuid.UUID, document_id: uuid.UUID, actor_id: uuid.UUID
) -> None:
    """A document waits for a sharing decision: to the holders of ``documents.review``."""
    await _emit(
        db,
        NotificationKind.SHARE_REQUEST_CREATED,
        select(User.id),
        actor_id=actor_id,
        permission=permissions.DOCUMENTS_REVIEW,
        data={"share_request_id": str(request_id)},
        document_id=document_id,
    )


async def share_request_decided(
    db: AsyncSession,
    *,
    request_id: uuid.UUID,
    document_id: uuid.UUID,
    requester_id: uuid.UUID,
    actor_id: uuid.UUID,
    status: str,
) -> None:
    await _emit(
        db,
        NotificationKind.SHARE_REQUEST_DECIDED,
        _user(requester_id),
        actor_id=actor_id,
        data={"share_request_id": str(request_id), "status": status},
        document_id=document_id,
    )


async def document_review_due(
    db: AsyncSession, *, document_id: uuid.UUID, stage: ReviewStage, review_by: date
) -> None:
    """The review of a document is near (``soon``) or due: to its review owner, else its
    author, whoever of them may read it now. The caller claims the notice first."""
    for person in (Document.review_owner_id, Document.author_id):
        found = (await db.execute(_readers(document_id, User.id == person))).scalar_one_or_none()
        if found is not None:
            await _emit(
                db,
                NotificationKind.DOCUMENT_REVIEW_DUE,
                _user(found),
                data={"stage": stage, "review_by": review_by.isoformat()},
                document_id=document_id,
            )
            return


def restore_approvers(needed: Collection[str]) -> Select[Any]:
    """Who may decide on a request to restore a deleted user: active, managing users, and
    holding all that is ``needed`` over that user."""
    held = sorted(permissions.effective((permissions.USERS_MANAGE, *needed)))
    return (
        select(User.id)
        .join(Role, Role.id == User.role_id)
        .where(User.is_active.is_(True), Role.permissions.contains(held))
    )


async def user_restore_requested(
    db: AsyncSession, *, request_id: uuid.UUID, actor_id: uuid.UUID, needed: Collection[str]
) -> None:
    """A deleted user waits for a second person to approve their return: to whoever may."""
    await _emit(
        db,
        NotificationKind.USER_RESTORE_REQUESTED,
        restore_approvers(needed),
        actor_id=actor_id,
        data={"restore_request_id": str(request_id)},
    )


async def user_restore_decided(
    db: AsyncSession,
    *,
    deleted_user_id: uuid.UUID,
    requester_id: uuid.UUID,
    actor_id: uuid.UUID | None,
    status: str,
) -> None:
    """How a request to restore a user ended (nobody in particular: it expired)."""
    await _emit(
        db,
        NotificationKind.USER_RESTORE_DECIDED,
        _user(requester_id),
        actor_id=actor_id,
        data={"deleted_user_id": str(deleted_user_id), "status": status},
    )


async def user_restore_rule_changed(
    db: AsyncSession, *, actor_id: uuid.UUID, second_approver: bool
) -> None:
    """Whether a restore takes a second person was changed: to everybody who manages users."""
    await _emit(
        db,
        NotificationKind.USER_RESTORE_RULE_CHANGED,
        select(User.id),
        actor_id=actor_id,
        permission=permissions.USERS_MANAGE,
        data={"status": "on" if second_approver else "off"},
    )


def _people_of_run(message_id: uuid.UUID, *conditions: ColumnElement[bool]) -> Select[Any]:
    """Who may ask in the session of an answer that a playbook asked for; nobody for any other
    answer, whose asker is there."""
    return (
        select(SessionMember.user_id)
        .join(IntegrationRun, IntegrationRun.session_id == SessionMember.session_id)
        .where(
            IntegrationRun.message_id == message_id,
            SessionMember.level == MemberLevel.WRITE.value,
            *conditions,
        )
    )


async def run_waits(
    db: AsyncSession, *, session_id: uuid.UUID, message_id: uuid.UUID, for_answer: bool
) -> None:
    """A run a playbook started waits: for the reply to a question, or for a confirmation (then
    only for who may give it)."""
    await _emit(
        db,
        NotificationKind.RUN_ANSWER_WANTED
        if for_answer
        else NotificationKind.RUN_CONFIRMATION_WANTED,
        _people_of_run(message_id),
        permission=(permissions.SESSIONS_USE if for_answer else permissions.SESSIONS_TOOLS_APPROVE),
        dedup="unread",
        session_id=session_id,
        message_id=message_id,
    )


async def run_finished(db: AsyncSession, *, message_id: uuid.UUID) -> None:
    """A run a playbook started ended, in whatever way."""
    row = (
        await db.execute(
            select(Message.session_id, Message.status)
            .join(IntegrationRun, IntegrationRun.message_id == Message.id)
            .where(Message.id == message_id)
        )
    ).one_or_none()
    if row is not None:
        await _emit(
            db,
            NotificationKind.RUN_FINISHED,
            _people_of_run(message_id),
            permission=permissions.SESSIONS_USE,
            dedup="ever",
            data={"status": row[1]},
            session_id=row[0],
            message_id=message_id,
        )


# --- reading -------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Rendered:
    params: dict[str, str] = field(default_factory=dict)
    link: dict[str, str] | None = None
    # ``actor_name`` is the placeholder of a deleted account.
    actor_deleted: bool = False


RUN_METRICS = ("recall_at_5", "recall_at_10", "mrr", "off_topic_rejection")


def _run_params(run: EvalRun, failed: int) -> dict[str, str]:
    """The outcome of an evaluation run: numbers only, a metric nothing measured is left
    out. A run that did not finish has a status and no figures."""
    # ``outcome``: how the run ended (done, failed, stopped_budget).
    params = {"status": run.status, "outcome": run.status}
    if run.label:
        params["run_label"] = run.label
    if run.status != EvalRunStatus.DONE.value:
        return params
    overall = (run.metrics or {}).get("overall")
    overall = overall if isinstance(overall, dict) else {}
    for key in ("cases", *RUN_METRICS):
        value = overall.get(key)
        if isinstance(value, int | float) and not isinstance(value, bool):
            params[key] = str(value)
    params["failed_cases"] = str(failed)
    return params


async def render(
    db: AsyncSession,
    user_id: uuid.UUID,
    granted: frozenset[str],
    rows: Sequence[Notification],
    *,
    narrowed: bool = False,
) -> dict[uuid.UUID, Rendered]:
    """What each notification shows to ``user_id`` (holding ``granted``) now.
    ``narrowed``: see ``queries.Viewer``."""
    viewer = Viewer(user_id, permissions.DOCUMENTS_READ_SHARED in granted, narrowed)
    # Sessions are shown only to who may use them, documents only to who may read some.
    may_sessions = permissions.SESSIONS_USE in granted
    may_documents = bool(
        {permissions.DOCUMENTS_READ_SHARED, permissions.DOCUMENTS_WRITE_OWN} & granted
    )
    session_ids = (
        {r.session_id for r in rows if r.session_id is not None} if may_sessions else set()
    )
    document_ids = (
        {r.document_id for r in rows if r.document_id is not None} if may_documents else set()
    )
    answer_ids = {
        r.message_id
        for r in rows
        if r.kind == NotificationKind.FEEDBACK_RECEIVED.value
        and r.message_id is not None
        and may_sessions
    }
    actor_ids = {r.actor_id for r in rows if r.actor_id is not None}
    provider_ids = {r.provider_id for r in rows if r.provider_id is not None}
    run_ids = {r.run_id for r in rows if r.run_id is not None}

    sessions: dict[uuid.UUID, str] = {}
    if session_ids:
        sessions = {
            sid: title
            for sid, title in (
                await db.execute(
                    select(ChatSession.id, ChatSession.title).where(
                        ChatSession.id.in_(list(session_ids)),
                        session_access.readable_by(user_id),
                    )
                )
            ).all()
        }
    documents: dict[uuid.UUID, str] = {}
    if document_ids:
        documents = {
            did: title
            for did, title in (
                await db.execute(
                    select(Document.id, Document.title).where(
                        Document.id.in_(list(document_ids)),
                        access.visible_to(user_id, include_shared=viewer.include_shared),
                    )
                )
            ).all()
        }
    # A private comment is known to the author of its document only.
    comments: set[str] = set()
    comment_ids = {str(r.data["comment_id"]) for r in rows if r.data.get("comment_id")}
    if comment_ids and may_documents:
        comments = {
            str(cid)
            for cid in (
                await db.execute(
                    select(DocumentComment.id)
                    .join(Document, Document.id == DocumentComment.document_id)
                    .where(
                        DocumentComment.id.in_([uuid.UUID(c) for c in comment_ids]),
                        access.comment_open_to(user_id, include_shared=viewer.include_shared),
                    )
                )
            ).scalars()
        }
    answers: set[uuid.UUID] = set()
    if answer_ids:
        answers = set(
            (
                await db.execute(
                    select(Message.id)
                    .join(ChatSession, ChatSession.id == Message.session_id)
                    .where(Message.id.in_(list(answer_ids)), *readable_answers(viewer))
                )
            ).scalars()
        )
    # The name is never stored with a notification: a deleted user has only a placeholder.
    actors = await people_of(db, actor_ids)
    providers: dict[str, str] = {}
    if provider_ids and permissions.PROVIDERS_MANAGE in granted:
        providers = {
            pid: name
            for pid, name in (
                await db.execute(
                    select(ProviderRow.id, ProviderRow.display_name).where(
                        ProviderRow.id.in_(list(provider_ids))
                    )
                )
            ).all()
        }
    runs: dict[uuid.UUID, dict[str, str]] = {}
    if run_ids and permissions.EVALUATION_READ in granted:
        failed = (
            select(func.count())
            .select_from(EvalResult)
            .where(EvalResult.run_id == EvalRun.id, EvalResult.passed.is_(False))
            .scalar_subquery()
        )
        runs = {
            run.id: _run_params(run, int(n))
            for run, n in (
                await db.execute(select(EvalRun, failed).where(EvalRun.id.in_(list(run_ids))))
            ).all()
        }

    keys: dict[str, str] = {}
    key_ids = {
        r.data.get("api_key_id") for r in rows if r.kind == NotificationKind.API_KEY_EXPIRING.value
    }
    if key_ids and permissions.API_KEYS_USE in granted:
        keys = {
            str(kid): name
            for kid, name in (
                await db.execute(
                    select(ApiKey.id, ApiKey.name).where(
                        ApiKey.id.in_([uuid.UUID(k) for k in key_ids if isinstance(k, str)]),
                        ApiKey.user_id == user_id,
                    )
                )
            ).all()
        }

    requests: set[str] = set()
    request_ids = {r.data.get("share_request_id") for r in rows} - {None}
    if request_ids:
        requests = {
            str(rid)
            for rid in (
                await db.execute(
                    select(ShareRequest.id)
                    .join(Document, Document.id == ShareRequest.document_id)
                    .where(
                        ShareRequest.id.in_([uuid.UUID(str(k)) for k in request_ids]),
                        access.share_request_open_to(
                            user_id,
                            review=permissions.DOCUMENTS_REVIEW in granted
                            and instance_settings.effective().sharing_review_required,
                        ),
                    )
                )
            ).scalars()
        }

    # Requests to restore a user: the waiting ones, and the names of the deleted users.
    waiting: dict[str, tuple[uuid.UUID, str]] = {}
    kept_names: dict[str, str] = {}
    restored_names: dict[str, str] = {}
    restore_ids = {r.data.get("restore_request_id") for r in rows} - {None}
    gone_ids = [uuid.UUID(str(i)) for i in {r.data.get("deleted_user_id") for r in rows} - {None}]
    if permissions.USERS_MANAGE in granted:
        if restore_ids:
            found = await db.execute(
                select(RestoreRequest.id, UserDeletion.user_id, UserDeletion.display_name)
                .join(UserDeletion, UserDeletion.user_id == RestoreRequest.user_id)
                .where(
                    RestoreRequest.id.in_([uuid.UUID(str(k)) for k in restore_ids]),
                    RestoreRequest.status == RestoreRequestStatus.PENDING.value,
                )
            )
            waiting = {str(rid): (uid, name) for rid, uid, name in found.all()}
        if gone_ids:
            kept = await db.execute(
                select(UserDeletion.user_id, UserDeletion.display_name).where(
                    UserDeletion.user_id.in_(gone_ids)
                )
            )
            kept_names = {str(uid): name for uid, name in kept.all()}
            back = await people_of(db, gone_ids)
            restored_names = {str(u): p.display_name for u, p in back.items() if not p.deleted}

    def one(r: Notification) -> Rendered:
        kind = r.kind
        person = actors.get(r.actor_id)
        actor = None if person is None else person.display_name
        if kind in (
            NotificationKind.SESSION_INVITED.value,
            NotificationKind.SESSION_OWNER_CHANGED.value,
            NotificationKind.SESSION_LEVEL_CHANGED.value,
        ):
            if r.session_id not in sessions:
                return Rendered()
            params = {"session_title": sessions[r.session_id]}
            if actor is not None:
                params["actor_name"] = actor
            for key in ("level", "scope"):
                if isinstance(r.data.get(key), str):
                    params[key] = r.data[key]
            return Rendered(params, {"type": "session", "id": str(r.session_id)})
        if kind in (
            NotificationKind.RUN_CONFIRMATION_WANTED.value,
            NotificationKind.RUN_ANSWER_WANTED.value,
            NotificationKind.RUN_FINISHED.value,
        ):
            if r.session_id not in sessions:
                return Rendered()
            params = {"session_title": sessions[r.session_id]}
            if isinstance(r.data.get("status"), str):
                params["status"] = r.data["status"]
            link = {"type": "session", "id": str(r.session_id), "message_id": str(r.message_id)}
            return Rendered(params, link)
        if kind == NotificationKind.FEEDBACK_RECEIVED.value:
            if r.session_id not in sessions:
                return Rendered()
            params = {"session_title": sessions[r.session_id]}
            link = {"type": "session", "id": str(r.session_id)}
            # Who left feedback, and on which answer, only with an answer they may read.
            if r.message_id in answers:
                link["message_id"] = str(r.message_id)
                if actor is not None:
                    params["actor_name"] = actor
            return Rendered(params, link)
        if kind in (
            NotificationKind.DOCUMENT_CHANGED.value,
            NotificationKind.DOCUMENT_INDEX_FAILED.value,
            NotificationKind.DOCUMENT_REVIEW_DUE.value,
            NotificationKind.COMMENT_MENTION.value,
            NotificationKind.COMMENT_REPLY.value,
            NotificationKind.COMMENT_ON_MY_DOCUMENT.value,
        ):
            comment_id = r.data.get("comment_id")
            if r.document_id not in documents or (comment_id and comment_id not in comments):
                return Rendered()
            params = {"document_title": documents[r.document_id]}
            if actor is not None:
                params["actor_name"] = actor
            for key in ("stage", "review_by"):
                if isinstance(r.data.get(key), str):
                    params[key] = r.data[key]
            link = {"type": "document", "id": str(r.document_id)}
            if isinstance(comment_id, str):
                link["comment_id"] = comment_id
            return Rendered(params, link)
        if kind in (
            NotificationKind.SHARE_REQUEST_CREATED.value,
            NotificationKind.SHARE_REQUEST_DECIDED.value,
        ):
            request_id = str(r.data.get("share_request_id"))
            if request_id not in requests:
                return Rendered()
            # A reviewer learns the title from the request itself, where reading is
            # recorded: it is here only for who may read the document anyway.
            params = {}
            if r.document_id in documents:
                params["document_title"] = documents[r.document_id]
            if actor is not None:
                params["actor_name"] = actor
            if isinstance(r.data.get("status"), str):
                params["status"] = r.data["status"]
            return Rendered(params, {"type": "share_request", "id": request_id})
        if kind == NotificationKind.USER_RESTORE_REQUESTED.value:
            request = waiting.get(str(r.data.get("restore_request_id")))
            if request is None:
                return Rendered()
            params = {"user_name": request[1]}
            if actor is not None:
                params["actor_name"] = actor
            return Rendered(params, {"type": "user_deletion", "id": str(request[0])})
        if kind == NotificationKind.USER_RESTORE_DECIDED.value:
            if permissions.USERS_MANAGE not in granted:
                return Rendered()
            gone = str(r.data.get("deleted_user_id"))
            params = {"status": str(r.data.get("status"))}
            name = kept_names.get(gone) or restored_names.get(gone)
            if name is not None:
                params["user_name"] = name
            if actor is not None:
                params["actor_name"] = actor
            there = {"type": "user_deletion", "id": gone} if gone in kept_names else None
            return Rendered(params, there)
        if kind == NotificationKind.USER_RESTORE_RULE_CHANGED.value:
            if permissions.USERS_MANAGE not in granted:
                return Rendered()
            params = {"status": str(r.data.get("status"))}
            if actor is not None:
                params["actor_name"] = actor
            return Rendered(params)
        if kind == NotificationKind.PROVIDER_MODEL_WITHOUT_TOOLS.value:
            if r.provider_id not in providers:
                return Rendered()
            return Rendered(
                {"provider_name": providers[r.provider_id], "model": str(r.data.get("model", ""))},
                {"type": "provider", "id": str(r.provider_id)},
            )
        if kind == NotificationKind.PROVIDER_DOWN.value:
            if r.provider_id not in providers:
                return Rendered()
            return Rendered(
                {"provider_name": providers[r.provider_id]},
                {"type": "provider", "id": str(r.provider_id)},
            )
        if kind == NotificationKind.BUDGET_WARNING.value:
            if r.provider_id not in providers:
                return Rendered()
            params = {"provider_name": providers[r.provider_id]}
            for key in ("percent", "month"):
                value = r.data.get(key)
                if isinstance(value, int | str) and not isinstance(value, bool):
                    params[key] = str(value)
            return Rendered(params, {"type": "provider", "id": str(r.provider_id)})
        if kind == NotificationKind.EVALUATION_RUN_FINISHED.value:
            if r.run_id not in runs:
                return Rendered()
            return Rendered(runs[r.run_id], {"type": "run", "id": str(r.run_id)})
        if kind == NotificationKind.API_KEY_EXPIRING.value:
            key_id = str(r.data.get("api_key_id"))
            if key_id not in keys:
                return Rendered()
            return Rendered({"key_name": keys[key_id]}, {"type": "api_keys", "id": key_id})
        return Rendered()  # pragma: no cover - every kind is handled above

    shown = {r.id: one(r) for r in rows}
    for r in rows:
        person = actors.get(r.actor_id)
        if person is not None and person.deleted and "actor_name" in shown[r.id].params:
            shown[r.id] = replace(shown[r.id], actor_deleted=True)
    return shown
