"""Deleting a user (``users.delete``).

Two transactions, with the user's running answers stopped in between:

1. ``close_account``: the account is deactivated, its login sessions and keys revoked. From
   here on nobody acts as the user, and an interruption leaves a deactivated account, on
   which the deletion can be asked again.
2. ``retire``: the row becomes a tombstone, and what the user had in common with others is
   settled. All or nothing.

What was the user's alone is then kept for ``deleted_user_days`` (``UserDeletion``; with 0 it
goes at once). Nobody can use the account, and every predicate asks for the author's or the
owner's account, so none of it shows anywhere: search, lists, citations, counts, exports.
Holders of ``users.manage`` see what is kept (``items``: titles, sizes and dates, never a
content), give the account back (``restore``; it takes two of them, ``magi.casper.user_restore``) or
purge it at once (``purge``); ``sweep`` purges it when its time is over.

Whoever writes something for a user holds their account until the commit, and fails when it
is closed (``deps.hold_account``); a deletion holds it alone. ``sweep`` also clears what
slipped past (an invitation, a preference) and finishes what others left behind: it runs
after a deletion, at start-up and every hour, and changes nothing when there is nothing.
Lock order, here and in every request: accounts, sessions (by id), documents, collections.

Gone with the deletion, for good: login sessions, API keys, second factor, memberships in
other people's sessions with the feedback and the unsent attachments left there, drafts,
pending share requests. Kept, then purged: personal documents (in the trash too) with their
files and private notes, private sessions with their attachments, personal templates, labels
and pins, notifications and preferences. Never touched, with the tombstone as their author:
shared documents, sessions and templates, comments on shared documents, questions in other
people's sessions with their attachments. The audit log and the usage ledger keep the id.

A backup made meanwhile holds what is kept, like the documents in the trash: restoring it
brings back the deletion with its date, and the next sweep purges what is due.

A restored account gets a temporary password and the username it had, or another one if
that was taken meanwhile. It does not get back what passed to somebody else: sessions with a
new owner stay theirs. A session nobody took over is the user's again, archived as it was,
and what they had accepted when sharing it has to be accepted again.

A shared session passes to its longest-standing named participant who may write in it
(``_find_heir``). Without one it is archived; its readers keep it, and a holder of
``users.delete`` may delete it. A transfer shows nobody more than before. Transferred or
archived, answers built on personal documents of the deleted owner are withheld from everyone
from then on: nobody is left to say who may read them
(``ChatSession.acknowledged_author_ids``). Except one that was being written at that moment:
it is shown as if the owner were still there (``Message.acknowledged_author_ids``), its
sources are not. The new owner reads the answers from before as the participant they were
(``ChatSession.owned_at``).

The name disappears from what the model was told (``_forget_name``). It stays in the events
of the audit log, which are never changed, and where people or a model wrote it in a text.

A personal document can still be referred to by an answer that stays: in a shared session
of the user, or in someone else's session when the document was shared for a while. Whether
such an answer is withheld is decided on that reference (``queries.withheld_answers``):
removing it would show the answer to people it was withheld from. So the row of such a
document stays, emptied (no title, text, file, tags; the copies of its text in saved
contexts are erased too), personal to an account nobody can use: nobody can read it, and no
answer built on it becomes readable.
"""

import logging
import uuid
from collections.abc import Collection, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import (
    BigInteger,
    and_,
    case,
    cast,
    delete,
    exists,
    false,
    func,
    literal,
    null,
    or_,
    select,
    union_all,
    update,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from magi.casper import (
    audit,
    auth_service,
    live,
    notify,
    permissions,
    session_access,
    user_restore,
)
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.auth_service import AuthServiceError
from magi.casper.live_models import LiveDraft, LivePresence
from magi.casper.mail_models import MailOutbox
from magi.casper.models import (
    AnswerFeedback,
    ApiKey,
    Attachment,
    ChatSession,
    LoginSession,
    MemberLevel,
    Message,
    MessageStatus,
    RecoveryCode,
    Role,
    SessionLabel,
    SessionMember,
    SessionPin,
    SessionTemplate,
    SessionVisibility,
    TeamAccess,
    User,
    UserDeletion,
)
from magi.casper.notification_models import Notification, NotificationPreference
from magi.casper.session_access import has_members
from magi.config import get_settings
from magi.db import get_sessionmaker
from magi.integrations.models import Integration, IntegrationAccount
from magi.melchior import access, storage
from magi.melchior.indexer import collect_entities
from magi.melchior.models import (
    Chunk,
    ChunkEntity,
    Document,
    DocumentComment,
    DocumentEntityOverride,
    DocumentKind,
    DocumentVersion,
    DocumentVisibility,
    IndexStatus,
    ShareRequest,
    ShareRequestStatus,
    VersionChunk,
)
from magi.orchestrator import checkpoint, runs
from magi.orchestrator.models import (
    MessageContext,
    MessageContextItem,
    MessageProvenance,
    SessionSource,
    SessionSummary,
    SessionToolApproval,
    ToolCallDocument,
    ToolCallRecord,
)
from magi.orchestrator.prompt import ASKER_TAG, PREFERENCES_TAG, SUMMARY_TAG
from magi.orchestrator.store import count_user_streaming

log = logging.getLogger(__name__)

DISPLAY_NAME = "Deleted user"
# The least time what is kept of a deleted account stays after a backup was restored.
KEPT_AFTER_RESTORE = timedelta(days=7)
# Longer than a turn: a summary begun before a deletion is saved within this time.
LATE_SUMMARIES = timedelta(hours=1)
CODE_ANSWER_RUNNING = "answer_in_progress"


@dataclass(frozen=True)
class Preview:
    """What a deletion touches, as far as others may know it: material shared with the team
    and the account itself. How many personal documents, private sessions or notes a user
    has is theirs alone."""

    shared_documents: int
    shared_sessions: int
    shared_templates: int
    comments: int
    active_logins: int
    active_keys: int


async def preview(db: AsyncSession, user_id: uuid.UUID, now: datetime) -> Preview:
    async def count(model: type, *conditions: object) -> int:
        stmt = select(func.count()).select_from(model).where(*conditions)  # type: ignore[arg-type]
        return int((await db.execute(stmt)).scalar_one())

    return Preview(
        shared_documents=await count(Document, Document.author_id == user_id, access.shared_live()),
        shared_sessions=await count(
            ChatSession,
            ChatSession.owner_id == user_id,
            ChatSession.visibility == SessionVisibility.SHARED.value,
        ),
        shared_templates=await count(
            SessionTemplate,
            SessionTemplate.owner_id == user_id,
            SessionTemplate.visibility == "shared",
        ),
        comments=int(
            (
                await db.execute(
                    select(func.count())
                    .select_from(DocumentComment)
                    .join(Document, Document.id == DocumentComment.document_id)
                    .where(
                        DocumentComment.author_id == user_id,
                        DocumentComment.deleted_at.is_(None),
                        DocumentComment.written_while_personal.is_(False),
                        access.shared_live(),
                    )
                )
            ).scalar_one()
        ),
        active_logins=await count(
            LoginSession,
            LoginSession.user_id == user_id,
            LoginSession.revoked_at.is_(None),
            LoginSession.expires_at > now,
        ),
        active_keys=await count(
            ApiKey, ApiKey.user_id == user_id, ApiKey.revoked_at.is_(None), ApiKey.expires_at > now
        ),
    )


async def close_account(db: AsyncSession, user: User, actor: User, now: datetime) -> None:
    """Step 1. The user row is locked by the caller, who commits."""
    if user.is_active:
        user.is_active = False
        audit.record(db, actor, AuditAction.USER_DEACTIVATED, AuditTarget.USER, user.id, at=now)
    await auth_service.revoke_user_sessions(db, user.id, now)
    await auth_service.invalidate_recovery(db, user.id, now)
    await auth_service.revoke_user_keys(db, user.id, actor, now, reason="account_deleted")
    await runs.drop_lost_approvals(
        db, SessionToolApproval.approved_by == user.id, actor=actor, now=now
    )


@dataclass(frozen=True)
class Purged:
    # Sessions that are gone, and those whose participants, owner or state changed.
    deleted_sessions: Sequence[uuid.UUID] = ()
    changed_sessions: Sequence[uuid.UUID] = ()


async def retire(db: AsyncSession, user: User, actor: User, now: datetime) -> Purged:
    """Step 2. The caller commits, then calls ``finish``. Raises ``AuthServiceError`` when
    an answer of the user is still being written."""
    # Not against the foreign keys of others (KEY SHARE): who invites this user holds the
    # session that is locked next.
    await db.refresh(user, with_for_update={"key_share": True})
    if user.deleted_at is not None:  # deleted by somebody else meanwhile
        raise AuthServiceError(404, "user_not_found", "User not found")
    if user.is_active:  # reactivated by somebody else since it was closed
        raise AuthServiceError(
            409, "account_reactivated", "The account was reactivated meanwhile; nothing was deleted"
        )
    counts = asdict(await preview(db, user.id, now))
    days = get_settings().deleted_user_days
    kept = None
    if days:
        kept = UserDeletion(
            user_id=user.id,
            username=user.username,
            display_name=user.display_name,
            email=user.email,
            role_id=user.role_id,
            answer_language=user.answer_language,
            personal_instructions=user.personal_instructions,
            deleted_by=actor.id,
            deleted_at=now,
            purge_at=now + timedelta(days=days),
        )
        db.add(kept)
        await db.flush()
    done = await _clear(db, user, actor, now, keep=kept is not None)
    await _wipe_account(db, user, now)
    # Counts of what others could see already: see ``Preview``.
    audit.record(
        db,
        actor,
        AuditAction.USER_DELETED,
        AuditTarget.USER,
        user.id,
        {
            k: v
            for k, v in counts.items()
            if k in ("shared_documents", "shared_sessions", "shared_templates", "comments")
        }
        | ({} if kept is None else {"purge_at": kept.purge_at.isoformat()}),
        at=now,
    )
    await db.flush()
    return done


async def finish(user_id: uuid.UUID, done: Purged, now: datetime) -> None:
    """After the commit of ``retire`` or ``purge``: live listeners, late rows, files."""
    _announce(done)
    await sweep(user_id, now)


# --- while the material is kept ------------------------------------------------------


@dataclass(frozen=True)
class Pending:
    kept: UserDeletion
    role_name: str | None
    deleted_by_name: str | None
    # What restoring or purging takes.
    needed: list[str]
    # None: not for this caller to know.
    items: int | None
    bytes: int | None


@dataclass(frozen=True)
class Item:
    id: uuid.UUID
    kind: str
    title: str
    size: int | None
    created_at: datetime
    updated_at: datetime
    trashed: bool


def _items_of(user_id: uuid.UUID) -> Any:
    """What is kept of a deleted user, as (id, kind, title, size, dates, trashed). The only
    place where something personal is shown to somebody else, and all that is: no content, no
    excerpt, no path to a file."""
    text_size = (
        # access: internal — how long the text is; it does not leave
        select(func.octet_length(DocumentVersion.content))
        .where(DocumentVersion.id == Document.current_version_id)
        .correlate(Document)
        .scalar_subquery()
    )
    attached = (
        select(func.coalesce(func.sum(Attachment.size), 0))
        .where(Attachment.session_id == ChatSession.id, Attachment.removed_at.is_(None))
        .correlate(ChatSession)
        .scalar_subquery()
    )
    return union_all(
        select(
            Document.id.label("id"),
            case((Document.kind == DocumentKind.NATIVE.value, "document"), else_="file").label(
                "kind"
            ),
            Document.title.label("title"),
            cast(func.coalesce(Document.original_size, text_size, 0), BigInteger).label("size"),
            Document.created_at.label("created_at"),
            Document.updated_at.label("updated_at"),
            Document.deleted_at.is_not(None).label("trashed"),
        ).where(access.retained_of(user_id)),
        select(
            ChatSession.id,
            literal("session"),
            ChatSession.title,
            cast(attached, BigInteger),
            ChatSession.created_at,
            ChatSession.updated_at,
            false(),
        ).where(ChatSession.owner_id == user_id, session_access.retained()),
        select(
            SessionTemplate.id,
            literal("template"),
            SessionTemplate.name,
            cast(null(), BigInteger),
            SessionTemplate.created_at,
            SessionTemplate.updated_at,
            false(),
        ).where(
            SessionTemplate.owner_id == user_id,
            SessionTemplate.visibility == "personal",
            SessionTemplate.owner_id.in_(select(UserDeletion.user_id)),
        ),
    ).subquery("kept_items")


def needed_over(role: Role | None) -> list[str]:
    """The permissions that managing a deleted user takes; ``role``: the one they had, None
    when it is gone."""
    return sorted(permissions.ALL_PERMISSIONS) if role is None else list(role.permissions)


async def _measure(db: AsyncSession, user_id: uuid.UUID) -> tuple[int, int]:
    """How many items are kept, and their bytes."""
    found = _items_of(user_id)
    count, size = (
        await db.execute(select(func.count(), func.coalesce(func.sum(found.c.size), 0)))
    ).one()
    return int(count), int(size)


async def pending(
    db: AsyncSession, granted: Collection[str], *, limit: int, offset: int
) -> tuple[list[Pending], int]:
    """The deleted users whose material is still kept, the first to be purged first. How much
    there is, only for those whose role is within ``granted``, the caller's permissions."""
    total = (await db.execute(select(func.count()).select_from(UserDeletion))).scalar_one()
    actor = aliased(User)
    rows = (
        await db.execute(
            select(UserDeletion, Role, actor.display_name)
            .outerjoin(Role, Role.id == UserDeletion.role_id)
            .outerjoin(actor, actor.id == UserDeletion.deleted_by)
            .order_by(UserDeletion.purge_at, UserDeletion.user_id)
            .limit(limit)
            .offset(offset)
        )
    ).all()
    result: list[Pending] = []
    for kept, role, by in rows:
        needed = needed_over(role)
        open_to_caller = set(needed) <= set(granted)
        count, size = await _measure(db, kept.user_id) if open_to_caller else (None, None)
        result.append(Pending(kept, None if role is None else role.name, by, needed, count, size))
    return result, int(total)


async def items(
    db: AsyncSession, user_id: uuid.UUID, actor: User, now: datetime, *, limit: int, offset: int
) -> tuple[list[Item], int]:
    """The kept items of one deleted user. The caller checked that there are any
    (``load_kept``) and that the actor may see them. Looking is audited: the caller commits."""
    found = _items_of(user_id)
    rows = (
        await db.execute(
            select(found)
            .order_by(found.c.updated_at.desc(), found.c.id)
            .limit(limit)
            .offset(offset)
        )
    ).all()
    audit.record(db, actor, AuditAction.USER_DELETION_VIEWED, AuditTarget.USER, user_id, at=now)
    return [Item(*row) for row in rows], (await _measure(db, user_id))[0]


async def load_kept(db: AsyncSession, user_id: uuid.UUID, *, lock: bool = False) -> UserDeletion:
    stmt = select(UserDeletion).where(UserDeletion.user_id == user_id)
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    kept = (await db.execute(stmt)).scalar_one_or_none()
    if kept is None:
        raise AuthServiceError(
            404, "user_deletion_not_found", "Nothing is kept of a deleted user with this id"
        )
    return kept


async def hold_kept(db: AsyncSession, user_id: uuid.UUID) -> tuple[User, UserDeletion]:
    """The tombstone and what is kept of it, locked in the order of the sweep: a restore and
    a purge never both happen."""
    user = (
        await db.execute(
            select(User)
            .where(User.id == user_id)
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    kept = await load_kept(db, user_id, lock=True)
    assert user is not None  # noqa: S101 - the foreign key
    return user, kept


async def purge(
    db: AsyncSession, user: User, kept: UserDeletion, actor: User | None, now: datetime
) -> Purged:
    """Delete for good what is kept (``hold_kept``). The caller commits, then calls
    ``finish``. ``actor`` is None when its time is over."""
    await user_restore.drop(db, user.id, actor, now, user_restore.CAUSE_PURGED)
    done = await _clear(db, user, actor, now, keep=False)
    # How much there was is not said: see ``Preview``.
    audit.record(
        db,
        actor,
        AuditAction.USER_PURGED,
        AuditTarget.USER,
        user.id,
        {"purge_at": kept.purge_at.isoformat(), "early": now < kept.purge_at},
        actor_username="system" if actor is None else None,
        at=now,
    )
    await db.delete(kept)
    await db.flush()
    return done


async def check_restorable(
    db: AsyncSession, kept: UserDeletion, username: str, now: datetime
) -> None:
    if now >= kept.purge_at:
        raise AuthServiceError(
            409, "retention_over", "The time to restore this user is over; it is being purged"
        )
    if await auth_service.get_user_by_username(db, username) is not None:
        raise AuthServiceError(409, "username_taken", "Username already exists")


async def restore(
    db: AsyncSession,
    user: User,
    kept: UserDeletion,
    actor: User,
    now: datetime,
    *,
    role: Role,
    previous_role: Role | None,
    username: str,
    password: str,
    requested_by: str | None = None,
) -> None:
    """Give the account back with what is kept (``hold_kept``). The caller checked that the
    actor may give ``role``, and that they are who they say; it commits. ``previous_role``:
    the one the user had, None when it is gone. ``requested_by``: who asked, when ``actor``
    approved it."""
    await check_restorable(db, kept, username, now)
    try:
        # Of a savepoint: the caller still has something to keep when the name is taken.
        async with db.begin_nested():
            user.username = username
    except IntegrityError as exc:
        raise AuthServiceError(409, "username_taken", "Username already exists") from exc
    # After the name: the password must not be it.
    await auth_service.set_password(user, password, must_change=True)
    user.display_name = kept.display_name
    user.email = kept.email
    user.role_id = role.id
    user.answer_language = kept.answer_language
    user.personal_instructions = kept.personal_instructions
    user.is_active = True
    user.deleted_at = None
    await auth_service.invalidate_recovery(db, user.id, now)
    await db.delete(kept)
    await db.flush()
    details: dict[str, Any] = {"username": username, "role": role.name}
    if previous_role is None or previous_role.id != role.id:
        details["previous_role"] = None if previous_role is None else previous_role.name
    if requested_by is not None:
        details["requested_by"] = requested_by
    audit.record(
        db,
        actor,
        AuditAction.USER_RESTORED,
        AuditTarget.USER,
        user.id,
        details,
        at=now,
    )


def _announce(done: Purged) -> None:
    for session_id in done.deleted_sessions:
        live.hub.session_deleted(session_id)
    for session_id in done.changed_sessions:
        live.hub.session_changed(session_id, members=True)
    live.hub.recheck_answers()


async def postpone_purges(db: AsyncSession, now: datetime) -> int:
    """After a restore: what is kept of a deleted account whose time is over, or almost, would
    be erased as soon as the API starts, before anybody can look at what came back. It stays
    ``KEPT_AFTER_RESTORE`` at least. Returns how many; the caller commits."""
    least = now + KEPT_AFTER_RESTORE
    done = await db.execute(
        update(UserDeletion)
        .where(UserDeletion.purge_at < least)
        .values(purge_at=least)
        .returning(UserDeletion.user_id)
    )
    return len(done.all())


async def sweep(user_id: uuid.UUID | None = None, now: datetime | None = None) -> int:
    """Clear what belongs to deleted accounts (one of them, or all), each in its own
    transaction, then remove the files waiting for it. What is kept of them stays until its
    time is over. Never raises: what fails is tried again at the next sweep. Returns how many
    sessions it touched."""
    now = now or datetime.now(UTC)
    touched = 0
    try:
        async with get_sessionmaker()() as db:
            stmt = select(User.id).where(User.deleted_at.is_not(None)).order_by(User.id)
            if user_id is not None:
                stmt = stmt.where(User.id == user_id)
            tombstones = list((await db.execute(stmt)).scalars())
        for tombstone in tombstones:
            try:
                async with get_sessionmaker()() as db:
                    user = await db.get(User, tombstone, with_for_update={"key_share": True})
                    if user is None or user.deleted_at is None:  # pragma: no cover
                        continue
                    kept = await db.get(UserDeletion, tombstone, with_for_update=True)
                    if kept is not None and kept.purge_at <= now:
                        done = await purge(db, user, kept, None, now)
                    else:
                        if kept is not None:
                            await user_restore.expire(db, tombstone, now)
                        done = await _clear(db, user, None, now, keep=kept is not None)
                    await db.commit()
                if done.deleted_sessions or done.changed_sessions:
                    _announce(done)
                    touched += len(done.deleted_sessions) + len(done.changed_sessions)
            except Exception as exc:
                log.warning("A deleted account could not be swept: %s", type(exc).__name__)
        await storage.run_removals()
    except Exception as exc:
        log.warning("The sweep of deleted accounts failed: %s", type(exc).__name__)
    return touched


async def _clear(
    db: AsyncSession, user: User, actor: User | None, now: datetime, *, keep: bool
) -> Purged:
    """Everything but the account itself; the user row is locked. With ``keep``, only what
    others have a part in: what was the user's alone stays. Can be repeated: on a tombstone it
    finds only what came late. ``actor`` is None for a sweep."""
    questions = select(Message.session_id).where(
        or_(Message.author_id == user.id, Message.run_by_id == user.id)
    )
    await db.execute(
        select(ChatSession.id)
        .where(
            or_(
                ChatSession.owner_id == user.id,
                ChatSession.floor_user_id == user.id,
                ChatSession.id.in_(
                    select(SessionMember.session_id).where(SessionMember.user_id == user.id)
                ),
                ChatSession.id.in_(questions),
            )
        )
        .order_by(ChatSession.id)
        .with_for_update()
    )
    # Read only now: one of them may have passed to this user while the locks were awaited.
    owned = list(
        (
            await db.execute(
                select(ChatSession)
                .where(ChatSession.owner_id == user.id)
                .order_by(ChatSession.id)
                .execution_options(populate_existing=True)
            )
        ).scalars()
    )
    private = [s.id for s in owned if s.visibility == SessionVisibility.PRIVATE.value]
    streaming = exists().where(
        Message.session_id.in_(private), Message.status == MessageStatus.STREAMING.value
    )
    if (
        await count_user_streaming(db, user.id)
        or (await db.execute(select(streaming))).scalar_one()
    ):
        raise AuthServiceError(
            409, CODE_ANSWER_RUNNING, "An answer of this user is still running; try again"
        )

    left, unread = await _leave_sessions(db, user.id)
    kept = private if keep else []
    gone = unread if keep else [*private, *unread]
    changed = [s for s in left if s not in unread]
    for chat in owned:
        if chat.id not in private and await _hand_over(db, chat, actor, now):
            changed.append(chat.id)
    await _forget_name(db, user, kept)
    await _delete_attachments(db, user.id, gone, kept)
    await db.execute(delete(ChatSession).where(ChatSession.id.in_(gone)))
    # access: internal — a pointer to an account that is gone; nothing is read
    await db.execute(
        update(Document)
        .where(Document.review_owner_id == user.id)
        .values(review_owner_id=None, updated_at=Document.updated_at)
    )
    await _delete_traces(db, user.id, kept)
    if keep:
        await _close_to_others(db, user.id, actor, now)
    else:
        await _delete_kept(db, user.id, now)
    return Purged(gone, changed)


async def _close_to_others(
    db: AsyncSession, user_id: uuid.UUID, actor: User | None, now: datetime
) -> None:
    """What let others know of the personal documents that are kept: a request to share one
    that waits for a decision, and the notifications about them."""
    waiting = (
        ShareRequest.requested_by == user_id,
        ShareRequest.status == ShareRequestStatus.PENDING.value,
    )
    # The documents first, as everywhere, so that no decision is under way.
    # access: internal — only locks; nothing read here is returned
    await db.execute(
        select(Document.id)
        .join(ShareRequest, ShareRequest.document_id == Document.id)
        .where(*waiting)
        .order_by(Document.id)
        .with_for_update(of=Document)
    )
    # access: internal — the deleted user's own requests are closed; none is returned
    requests = await db.execute(
        select(ShareRequest).where(*waiting).order_by(ShareRequest.id).with_for_update()
    )
    for request in requests.scalars().all():
        request.status = ShareRequestStatus.WITHDRAWN.value
        request.decided_by = None if actor is None else actor.id
        request.decided_at = now
        audit.record(
            db,
            actor,
            AuditAction.SHARE_REQUEST_WITHDRAWN,
            AuditTarget.SHARE_REQUEST,
            request.id,
            {"version": request.version_number},
            actor_username="system" if actor is None else None,
            at=now,
            personal=False,
        )
    await db.flush()
    personal = select(Document.id).where(access.retained_of(user_id))
    await db.execute(
        delete(Notification).where(
            Notification.user_id != user_id, Notification.document_id.in_(personal)
        )
    )


async def _delete_kept(db: AsyncSession, user_id: uuid.UUID, now: datetime) -> None:
    """What was the user's alone, but for the private sessions."""
    await db.execute(
        delete(SessionTemplate).where(
            SessionTemplate.owner_id == user_id, SessionTemplate.visibility == "personal"
        )
    )
    await _delete_private_notes(db, user_id)
    await storage.ask_removal(db, await _delete_personal_documents(db, user_id, now))
    # The labels' links to sessions go with the labels.
    for model in (Notification, NotificationPreference, SessionLabel, SessionPin):
        await db.execute(delete(model).where(model.user_id == user_id))


async def _delete_attachments(
    db: AsyncSession,
    user_id: uuid.UUID,
    sessions: Sequence[uuid.UUID],
    kept: Sequence[uuid.UUID],
) -> None:
    """The attachments of the sessions about to be deleted, and those the user uploaded
    anywhere without sending them, but for the sessions that are ``kept``: nobody else ever
    saw them. What the user sent in a session that stays belongs to it, like the question it
    came with."""
    paths = await db.execute(
        delete(Attachment)
        .where(
            or_(
                Attachment.session_id.in_(sessions),
                and_(
                    Attachment.author_id == user_id,
                    Attachment.message_id.is_(None),
                    Attachment.session_id.not_in(kept),
                ),
            )
        )
        .returning(Attachment.stored_path)
    )
    await storage.ask_removal(db, [p for p in paths.scalars() if p is not None])


async def _leave_sessions(
    db: AsyncSession, user_id: uuid.UUID
) -> tuple[list[uuid.UUID], list[uuid.UUID]]:
    """Remove the user from other people's sessions: one with nobody else in it is private
    again (``visibility`` is derived). Returns those sessions, and which of them nobody can
    read any more: their owner was deleted before, and can not be restored."""
    left = sorted(
        (
            await db.execute(
                delete(SessionMember)
                .where(SessionMember.user_id == user_id)
                .returning(SessionMember.session_id)
            )
        ).scalars(),
        key=str,
    )
    if not left:
        return [], []
    await db.execute(
        update(ChatSession)
        .where(
            ChatSession.id.in_(left),
            ChatSession.team_access == TeamAccess.NONE.value,
            ~exists().where(SessionMember.session_id == ChatSession.id),
        )
        .values(visibility=SessionVisibility.PRIVATE.value, updated_at=ChatSession.updated_at)
    )
    unread = (
        await db.execute(
            select(ChatSession.id)
            .join(User, User.id == ChatSession.owner_id)
            .where(
                ChatSession.id.in_(left),
                ChatSession.owner_id != user_id,
                ChatSession.visibility == SessionVisibility.PRIVATE.value,
                User.deleted_at.is_not(None),
                User.id.not_in(select(UserDeletion.user_id)),
            )
        )
    ).scalars()
    return left, list(unread)


async def _find_heir(db: AsyncSession, chat: ChatSession) -> uuid.UUID | None:
    """The named participant who has been in the session longest, among those who may write
    in it now."""
    return (
        await db.execute(
            select(SessionMember.user_id)
            .join(User, User.id == SessionMember.user_id)
            .join(Role, Role.id == User.role_id)
            .where(
                SessionMember.session_id == chat.id,
                SessionMember.level == MemberLevel.WRITE.value,
                User.is_active.is_(True),
                User.deleted_at.is_(None),
                Role.permissions.contains(
                    [permissions.SESSIONS_USE, permissions.SESSIONS_COLLABORATE]
                ),
            )
            .order_by(SessionMember.added_at, SessionMember.user_id)
            .limit(1)
        )
    ).scalar_one_or_none()


async def _hand_over(
    db: AsyncSession, chat: ChatSession, actor: User | None, now: datetime
) -> bool:
    """Give a shared session of a deleted user to a participant, or archive it. False when
    there was nothing to do (archived already)."""
    before = chat.owner_id
    heir = await _find_heir(db, chat)
    if accepted := list(chat.acknowledged_authors):
        # The answer being written now ends as it began.
        await db.execute(
            update(Message)
            .where(Message.session_id == chat.id, Message.status == MessageStatus.STREAMING.value)
            .values(acknowledged_author_ids=accepted)
        )
    # What the old owner accepted ends here, heir or not. Never NULL, which would say that
    # the owner accepted.
    chat.acknowledged_author_ids = []
    # Nor do answers go on by themselves because they wanted so: the new owner decides.
    chat.autonomy = False
    if heir is None:
        if chat.archived_at is not None:
            return False
        chat.archived_at = now
    else:
        chat.owner_id = heir
        # No question is added while the session is locked: every message there is comes
        # before the transfer, whatever the clock of the process that wrote it.
        latest = await db.execute(
            select(func.max(Message.created_at)).where(Message.session_id == chat.id)
        )
        chat.owner_transferred_at = max(now, latest.scalar_one() or now)
        await db.execute(
            delete(SessionMember).where(
                SessionMember.session_id == chat.id, SessionMember.user_id == heir
            )
        )
        if chat.team_access == TeamAccess.NONE.value and not await has_members(db, chat.id):
            chat.visibility = SessionVisibility.PRIVATE.value
        await db.flush()
        # Pins and exclusions the new owner could neither see nor undo.
        granted = (
            await db.execute(
                select(Role.permissions).join(User, User.role_id == Role.id).where(User.id == heir)
            )
        ).scalar_one()
        readable = access.readable_in_sessions(
            heir, include_shared=permissions.DOCUMENTS_READ_SHARED in granted
        )
        # access: internal — removes choices about documents the new owner may not read
        await db.execute(
            delete(SessionSource).where(
                SessionSource.session_id == chat.id,
                SessionSource.document_id.not_in(select(Document.id).where(readable)),
            )
        )
        await notify.session_owner_changed(db, session_id=chat.id, user_id=heir)
    audit.record(
        db,
        actor,
        AuditAction.SESSION_OWNER_CHANGED,
        AuditTarget.SESSION,
        chat.id,
        {
            "from": str(before),
            "to": None if heir is None else str(heir),
            "archived": chat.archived_at is not None,
        },
        actor_username="system" if actor is None else None,
        at=now,
        personal=False,
    )
    await db.flush()
    return True


async def _forget_name(db: AsyncSession, user: User, kept: Sequence[uuid.UUID]) -> None:
    """The model was told who asks: the name goes from the saved prompts, and with the
    summaries that may repeat it (they are made again, without it, when needed). Not in the
    user's private sessions while they are ``kept``: nobody else reads them."""
    elsewhere = Message.session_id.not_in(kept)
    questions = select(Message.id).where(Message.author_id == user.id, elsewhere)
    sessions = select(Message.session_id).where(Message.author_id == user.id, elsewhere)
    # access: internal — erases a name, nothing is read
    await db.execute(
        update(MessageContext)
        .where(
            MessageContext.question_message_id.in_(questions),
            MessageContext.user_turn.contains(f"<{ASKER_TAG}>"),
        )
        .values(
            user_turn=func.regexp_replace(
                MessageContext.user_turn, f"<{ASKER_TAG}>[^<]*</{ASKER_TAG}>\n", ""
            )
        )
    )
    # What they decided or replied was given to the model with their name.
    here = select(Message.id).where(elsewhere)
    # access: internal — erases a name, nothing is read
    await db.execute(
        update(ToolCallRecord)
        .where(ToolCallRecord.decided_by == user.id, ToolCallRecord.message_id.in_(here))
        .values(
            result_text=func.regexp_replace(ToolCallRecord.result_text, ' replied_by="[^"]*"', "")
        )
    )
    # Their personal instructions, which only they could read, go from the prompts too: of
    # the answers that were theirs (``store.asked_by``), whoever asked the question.
    others = select(Message.id).where(Message.run_by_id.is_not(None), Message.run_by_id != user.id)
    own = select(Message.id).where(Message.run_by_id == user.id, elsewhere)
    # access: internal — erases text, nothing is read
    await db.execute(
        update(MessageContext)
        .where(
            or_(
                and_(
                    MessageContext.question_message_id.in_(questions),
                    MessageContext.message_id.not_in(others),
                ),
                MessageContext.message_id.in_(own),
            ),
            MessageContext.system_prompt.contains(f"<{PREFERENCES_TAG}>"),
        )
        .values(
            system_prompt=func.regexp_replace(
                MessageContext.system_prompt,
                f"<{PREFERENCES_TAG}>.*</{PREFERENCES_TAG}>",
                "",
            )
        )
    )
    # The contexts running answers were given may hold all of that: they are kept only to
    # resume them.
    await checkpoint.forget(
        db,
        or_(
            Message.session_id.in_(sessions),
            and_(Message.run_by_id == user.id, elsewhere),
            Message.id.in_(
                # access: internal — ids of answers, nothing is read
                select(ToolCallRecord.message_id).where(ToolCallRecord.decided_by == user.id)
            ),
        ),
    )
    old_answers = select(Message.id).where(Message.session_id.in_(sessions))
    # access: internal — erases summaries, nothing is read
    old_summaries = delete(SessionSummary).where(SessionSummary.session_id.in_(sessions))
    if user.deleted_at is not None:
        # A sweep: only what a turn running during the deletion can have written.
        old_answers = old_answers.where(Message.created_at <= user.deleted_at)
        old_summaries = old_summaries.where(
            SessionSummary.created_at <= user.deleted_at + LATE_SUMMARIES
        )
    # access: internal — erases summaries, nothing is read
    await db.execute(
        update(MessageContext)
        .where(
            MessageContext.message_id.in_(old_answers),
            MessageContext.user_turn.startswith(f"<{SUMMARY_TAG}>"),
        )
        .values(
            user_turn=func.regexp_replace(
                MessageContext.user_turn, f"^<{SUMMARY_TAG}>[^<]*</{SUMMARY_TAG}>\\s*", ""
            )
        )
    )
    await db.execute(old_summaries)


async def _delete_private_notes(db: AsyncSession, user_id: uuid.UUID) -> None:
    # access: internal — the deleted user's own private notes; nothing is read
    own_documents = select(Document.id).where(Document.author_id == user_id)
    # access: internal — the deleted user's own private notes; nothing is read
    await db.execute(
        delete(DocumentComment).where(
            DocumentComment.written_while_personal.is_(True),
            or_(
                DocumentComment.author_id == user_id,
                DocumentComment.document_id.in_(own_documents),
            ),
        )
    )


async def _delete_personal_documents(
    db: AsyncSession, user_id: uuid.UUID, now: datetime
) -> list[str]:
    """Delete the user's personal documents, or empty the ones a remaining answer refers
    to. Returns the stored paths of their originals."""
    # access: internal — the deleted user's own personal documents, by author; only their
    # file paths are read
    rows = (
        await db.execute(
            select(Document.id, Document.original_path, access.emptied_document())
            .where(
                Document.author_id == user_id,
                Document.visibility == DocumentVisibility.PERSONAL.value,
            )
            .order_by(Document.id)
            .with_for_update()
        )
    ).all()
    ids = [doc_id for doc_id, _, _ in rows]
    if not ids:
        return []
    # access: internal — ids of the documents chosen above
    entities = set(
        (
            await db.execute(
                select(ChunkEntity.entity_id)
                .join(Chunk, Chunk.id == ChunkEntity.chunk_id)
                .where(Chunk.document_id.in_(ids))
                .union(
                    select(DocumentEntityOverride.entity_id).where(
                        DocumentEntityOverride.document_id.in_(ids)
                    )
                )
            )
        ).scalars()
    )
    # access: internal — ids of the documents chosen above
    referred = set(
        (
            await db.execute(
                select(MessageProvenance.document_id)
                .where(MessageProvenance.document_id.in_(ids))
                .union(
                    select(MessageContextItem.document_id).where(
                        MessageContextItem.document_id.in_(ids)
                    )
                )
            )
        ).scalars()
    )
    # access: internal — ids of the documents chosen above
    versions = select(DocumentVersion.id).where(DocumentVersion.document_id.in_(ids))
    # access: internal — ids of the documents chosen above; everything made from their text
    await db.execute(delete(VersionChunk).where(VersionChunk.version_id.in_(versions)))
    # access: internal — ids of the documents chosen above
    await db.execute(delete(Chunk).where(Chunk.document_id.in_(ids)))
    # access: internal — ids of the documents chosen above
    await db.execute(
        delete(DocumentEntityOverride).where(DocumentEntityOverride.document_id.in_(ids))
    )
    await collect_entities(db, entities)
    # access: internal — ids of the documents chosen above
    await db.execute(delete(Document).where(Document.id.in_(set(ids) - referred)))
    emptied = {doc_id for doc_id, _, done in rows if done}
    # Emptied by an earlier deletion or sweep: nothing left to do, but for copies of their
    # text in a context saved since.
    # access: internal — ids of the documents chosen above
    late = await db.execute(
        select(MessageContextItem.document_id).where(
            MessageContextItem.document_id.in_(emptied),
            or_(MessageContextItem.content != "", MessageContextItem.title != ""),
        )
    )
    if full := (referred - emptied) | set(late.scalars()):
        await _empty_documents(db, full, now)
    return sorted({path for _, path, _ in rows if path})


async def _empty_documents(db: AsyncSession, ids: set[uuid.UUID], now: datetime) -> None:
    """Keep the bare rows of documents that remaining answers refer to."""
    # access: internal — documents of the user being deleted, by id; nothing is read
    await db.execute(
        update(Document)
        .where(Document.id.in_(ids))
        .values(
            title="",
            folder_id=None,
            tags=[],
            current_version_id=None,
            index_status=IndexStatus.READY.value,
            index_error=None,
            index_started_at=None,
            index_heartbeat_at=None,
            original_path=None,
            original_mime=None,
            original_sha256=None,
            original_size=None,
            review_by=None,
            last_reviewed_at=None,
            last_reviewed_by=None,
            deleted_at=func.coalesce(Document.deleted_at, now),
            deleted_by=None,
        )
    )
    # access: internal — whether a saved context still points at the version
    used = exists().where(MessageContextItem.version_id == DocumentVersion.id)
    # access: internal — documents of the user being deleted, by id; nothing is read
    await db.execute(delete(DocumentVersion).where(DocumentVersion.document_id.in_(ids), ~used))
    # access: internal — documents of the user being deleted, by id; nothing is read
    await db.execute(
        update(DocumentVersion)
        .where(DocumentVersion.document_id.in_(ids))
        .values(content="", content_hash="", note=None, ocr=None)
    )
    for model in (DocumentComment, ShareRequest, SessionSource, Notification):
        await db.execute(delete(model).where(model.document_id.in_(ids)))
    # The saved prompts and items hold copies of the text.
    # access: internal — documents of the user being deleted, by id; nothing is read
    holding = select(MessageContextItem.message_id).where(MessageContextItem.document_id.in_(ids))
    # access: internal — erases text, nothing is read
    await db.execute(
        update(MessageContext).where(MessageContext.message_id.in_(holding)).values(user_turn="")
    )
    # access: internal — documents of the user being deleted, by id; nothing is read
    await db.execute(
        update(MessageContextItem)
        .where(MessageContextItem.document_id.in_(ids))
        .values(title="", heading_path="", content="", reasons=[], scores={})
    )
    await checkpoint.forget_documents(db, ids)
    # What tools returned holds copies too. (What the model wrote stays, like its answers.)
    # access: internal — documents of the user being deleted, by id; nothing is read
    behind = select(ToolCallDocument.tool_call_id).where(ToolCallDocument.document_id.in_(ids))
    # access: internal — erases text, nothing is read
    await db.execute(
        update(ToolCallRecord)
        .where(ToolCallRecord.id.in_(behind))
        .values(result_text="", summary="", result_view=None)
    )


async def _delete_traces(db: AsyncSession, user_id: uuid.UUID, kept: Sequence[uuid.UUID]) -> None:
    """The accesses of the account, and what it left in sessions that are not ``kept``. (The
    schema would delete them with the user, but the row stays.)"""
    for model in (RecoveryCode, LoginSession, ApiKey, LivePresence):
        await db.execute(delete(model).where(model.user_id == user_id))
    await db.execute(
        delete(AnswerFeedback).where(
            AnswerFeedback.user_id == user_id,
            AnswerFeedback.message_id.not_in(
                select(Message.id).where(Message.session_id.in_(kept))
            ),
        )
    )
    await db.execute(delete(LiveDraft).where(LiveDraft.author_id == user_id))
    # Their name in another system, and the sessions its playbooks started in their name.
    await db.execute(delete(IntegrationAccount).where(IntegrationAccount.user_id == user_id))
    await db.execute(
        update(Integration)
        .where(Integration.service_user_id == user_id)
        .values(service_user_id=None, updated_at=Integration.updated_at)
    )
    await db.execute(
        update(ChatSession)
        .where(ChatSession.floor_user_id == user_id)
        .values(floor_user_id=None, floor_expires_at=None, updated_at=ChatSession.updated_at)
    )


async def _wipe_account(db: AsyncSession, user: User, now: datetime) -> None:
    """The row becomes a tombstone."""
    # Nothing more is mailed to them.
    await db.execute(delete(MailOutbox).where(MailOutbox.user_id == user.id))
    # A role with few permissions, so that a custom one is not kept in use by a tombstone.
    user.role_id = (
        await db.execute(
            select(Role.id)
            .where(Role.is_system.is_(True), Role.is_admin_role.is_(False))
            .order_by(func.cardinality(Role.permissions), Role.id)
            .limit(1)
        )
    ).scalar_one_or_none() or user.role_id
    user.username = f"deleted-{user.id}"
    user.display_name = DISPLAY_NAME
    user.email = None
    user.password_hash = None
    user.is_active = False
    user.must_change_password = False
    user.failed_logins = 0
    user.locked_until = None
    user.totp_secret_encrypted = None
    user.totp_enabled_at = None
    user.totp_last_step = None
    user.external_issuer = None
    user.external_subject = None
    user.last_login_at = None
    user.answer_language = None
    user.personal_instructions = ""
    user.deleted_at = now
