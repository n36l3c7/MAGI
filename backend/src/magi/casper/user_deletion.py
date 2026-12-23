"""Deleting a user (``users.delete``).

Two transactions, with the user's running answers stopped in between:

1. ``close_account``: the account is deactivated, its login sessions and keys revoked. From
   here on nobody acts as the user, and an interruption leaves a deactivated account, on
   which the deletion can be asked again.
2. ``purge``: everything that was the user's alone is deleted, and the row becomes a
   tombstone. All or nothing.

Whoever writes something for a user holds their account until the commit, and fails when it
is closed (``deps.hold_account``); a deletion holds it alone. ``sweep`` clears what still
slipped past (an invitation, a preference) and finishes what others left behind: it runs
after a deletion, at start-up and every hour, and changes nothing when there is nothing.
Lock order, here and in every request: accounts, sessions (by id), documents, collections.

Deleted: login sessions, API keys, second factor, notifications and preferences, feedback,
memberships in other people's sessions, private sessions with their attachments, attachments
never sent, personal templates, personal
documents (in the trash too) and private notes. Kept, with the tombstone as their author:
shared documents, sessions and templates, comments on shared documents, questions in other
people's sessions with their attachments. The audit log and the usage ledger keep the id.

A shared session passes to its longest-standing named participant who may write in it
(``_find_heir``). Without one it is archived; its readers keep it, and a holder of
``users.delete`` may delete it. A transfer shows nobody more than before. Transferred or
archived, answers built on personal documents of the deleted owner are withheld from everyone
from then on: nobody is
left to say who may read them (``ChatSession.acknowledged_author_ids``). The new owner reads
the answers from before as the participant they were (``ChatSession.owned_at``).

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
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, delete, exists, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import audit, auth_service, live, notify, permissions
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.auth_service import AuthServiceError
from magi.casper.live_models import LiveDraft, LivePresence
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
)
from magi.casper.notification_models import Notification, NotificationPreference
from magi.casper.session_access import has_members
from magi.db import get_sessionmaker
from magi.melchior import access, storage
from magi.melchior.indexer import collect_entities
from magi.melchior.models import (
    Chunk,
    ChunkEntity,
    Document,
    DocumentComment,
    DocumentEntityOverride,
    DocumentVersion,
    DocumentVisibility,
    IndexStatus,
    ShareRequest,
    VersionChunk,
)
from magi.orchestrator.models import (
    MessageContext,
    MessageContextItem,
    MessageProvenance,
    SessionSource,
    SessionSummary,
)
from magi.orchestrator.prompt import ASKER_TAG, PREFERENCES_TAG, SUMMARY_TAG
from magi.orchestrator.store import count_user_streaming

log = logging.getLogger(__name__)

DISPLAY_NAME = "Deleted user"
# Longer than a turn: a summary begun before a deletion is saved within this time.
LATE_SUMMARIES = timedelta(hours=1)
CODE_ANSWER_RUNNING = "answer_in_progress"


@dataclass(frozen=True)
class Preview:
    """What a deletion touches, as far as others may know it: material shared with the team
    and the account itself. How many personal documents, private sessions or notes a user
    has is theirs alone (they are deleted, never counted)."""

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
    await auth_service.revoke_user_keys(db, user.id, actor, now, reason="account_deleted")


@dataclass(frozen=True)
class Purged:
    # Sessions that are gone, and those whose participants, owner or state changed.
    deleted_sessions: Sequence[uuid.UUID] = ()
    changed_sessions: Sequence[uuid.UUID] = ()


async def purge(db: AsyncSession, user: User, actor: User, now: datetime) -> Purged:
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
    done = await _clear(db, user, actor, now)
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
        },
        at=now,
    )
    await db.flush()
    return done


async def finish(user_id: uuid.UUID, done: Purged) -> None:
    """After the commit of ``purge``: live listeners, late rows, files."""
    _announce(done)
    await sweep(user_id)


def _announce(done: Purged) -> None:
    for session_id in done.deleted_sessions:
        live.hub.session_deleted(session_id)
    for session_id in done.changed_sessions:
        live.hub.session_changed(session_id, members=True)
    live.hub.recheck_answers()


async def sweep(user_id: uuid.UUID | None = None) -> int:
    """Clear what belongs to deleted accounts (one of them, or all), each in its own
    transaction, then remove the files waiting for it. Never raises: what fails is tried
    again at the next sweep. Returns how many sessions it touched."""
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
                    done = await _clear(db, user, None, datetime.now(UTC))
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


async def _clear(db: AsyncSession, user: User, actor: User | None, now: datetime) -> Purged:
    """Everything but the account itself; the user row is locked. Can be repeated: on a
    tombstone it finds only what came late. ``actor`` is None for a sweep."""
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
    gone = [*private, *unread]
    changed = [s for s in left if s not in unread]
    for chat in owned:
        if chat.id not in private and await _hand_over(db, chat, actor, now):
            changed.append(chat.id)
    await _forget_name(db, user)
    await _delete_attachments(db, user.id, gone)
    await db.execute(delete(ChatSession).where(ChatSession.id.in_(gone)))
    await db.execute(
        delete(SessionTemplate).where(
            SessionTemplate.owner_id == user.id, SessionTemplate.visibility == "personal"
        )
    )
    await _delete_private_notes(db, user.id)
    await storage.ask_removal(db, await _delete_personal_documents(db, user.id, now))
    # access: internal — a pointer to an account that is gone; nothing is read
    await db.execute(
        update(Document)
        .where(Document.review_owner_id == user.id)
        .values(review_owner_id=None, updated_at=Document.updated_at)
    )
    await _delete_account_rows(db, user.id)
    return Purged(gone, changed)


async def _delete_attachments(
    db: AsyncSession, user_id: uuid.UUID, sessions: Sequence[uuid.UUID]
) -> None:
    """The attachments of the sessions about to be deleted, and those the user uploaded
    anywhere without sending them: nobody else ever saw them. What the user sent in a
    session that stays belongs to it, like the question it came with."""
    paths = await db.execute(
        delete(Attachment)
        .where(
            or_(
                Attachment.session_id.in_(sessions),
                and_(Attachment.author_id == user_id, Attachment.message_id.is_(None)),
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
    read any more: their owner was deleted before."""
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
    # What the old owner accepted ends here, heir or not. Never NULL, which would say that
    # the owner accepted.
    chat.acknowledged_author_ids = []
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


async def _forget_name(db: AsyncSession, user: User) -> None:
    """The model was told who asks: the name goes from the saved prompts, and with the
    summaries that may repeat it (they are made again, without it, when needed)."""
    questions = select(Message.id).where(Message.author_id == user.id)
    sessions = select(Message.session_id).where(Message.author_id == user.id)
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
    # Their personal instructions, which only they could read, go from the prompts too: of
    # the answers that were theirs (``store.asked_by``), whoever asked the question.
    others = select(Message.id).where(Message.run_by_id.is_not(None), Message.run_by_id != user.id)
    own = select(Message.id).where(Message.run_by_id == user.id)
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


async def _delete_account_rows(db: AsyncSession, user_id: uuid.UUID) -> None:
    """What the schema would delete with the user is deleted here, because the row stays."""
    for model in (
        RecoveryCode,
        LoginSession,
        ApiKey,
        AnswerFeedback,
        Notification,
        NotificationPreference,
        LivePresence,
        # The labels' links to sessions go with the labels.
        SessionLabel,
        SessionPin,
    ):
        await db.execute(delete(model).where(model.user_id == user_id))
    await db.execute(delete(LiveDraft).where(LiveDraft.author_id == user_id))
    await db.execute(
        update(ChatSession)
        .where(ChatSession.floor_user_id == user_id)
        .values(floor_user_id=None, floor_expires_at=None, updated_at=ChatSession.updated_at)
    )


async def _wipe_account(db: AsyncSession, user: User, now: datetime) -> None:
    """The row becomes a tombstone."""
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
