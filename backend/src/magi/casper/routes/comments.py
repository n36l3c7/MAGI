"""Comments on documents: threads with one level of replies.

Whoever may read the document reads its comments, with their authors' names; nobody else
does, their own authors included. What was written while the document was personal, and the
replies to it, is private: only the author of the document ever reads it, moderators
included among those who do not. Every statement joins the document with
``access.comment_open_to``, so a document made personal or deleted closes its comments in the
same moment, and a comment that cannot be read answers 404 like one that does not exist.
Bodies are untrusted plain text: never sent to a model, never indexed.
"""

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Response, status
from pydantic import (
    AfterValidator,
    BaseModel,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)
from sqlalchemy import and_, exists, func, or_, select
from sqlalchemy.orm import aliased

from magi.casper import audit, comments, notify, permissions
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.deps import (
    AuthContext,
    DbSession,
    api_error,
    hold_account,
    require,
    require_any,
)
from magi.casper.routes.common import Pagination
from magi.casper.routes.documents import (
    Reader,
    _can_edit,
    _include_shared,
    _load,
    _no_nul,
    _personal,
)
from magi.casper.schemas import Page, StrictModel
from magi.melchior import access
from magi.melchior.models import Document, DocumentComment, DocumentVersion
from magi.orchestrator import store

router = APIRouter(tags=["comments"])

Writer = Annotated[AuthContext, Depends(require(permissions.COMMENTS_WRITE))]
WriterOrModerator = Annotated[
    AuthContext, Depends(require_any(permissions.COMMENTS_WRITE, permissions.COMMENTS_MODERATE))
]
# The author of the thread, an editor of the document or a moderator: checked on the thread.
Resolver = Annotated[
    AuthContext,
    Depends(
        require_any(
            permissions.COMMENTS_WRITE,
            permissions.COMMENTS_MODERATE,
            permissions.DOCUMENTS_EDIT_SHARED,
            permissions.DOCUMENTS_WRITE_OWN,
        )
    ),
]

MentionIds = Annotated[list[uuid.UUID], Field(max_length=comments.MAX_MENTIONS)]
Body = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=5000)]


class Anchor(StrictModel):
    """The passage a thread is about: the quoted text and what surrounds it."""

    quote: Annotated[str, Field(min_length=1, max_length=1000)]
    prefix: Annotated[str, Field(max_length=200)] = ""
    suffix: Annotated[str, Field(max_length=200)] = ""

    _nul = field_validator("quote", "prefix", "suffix")(_no_nul)


class CommentCreate(StrictModel):
    body: Body
    # The first comment of a thread: this one is a reply.
    parent_id: uuid.UUID | None = None
    anchor: Anchor | None = None
    # Who is told. An id that cannot read the comment is ignored, known or not.
    mention_user_ids: MentionIds = Field(default_factory=list)

    _body = field_validator("body")(_no_nul)

    @model_validator(mode="after")
    def _anchor_on_threads(self) -> "CommentCreate":
        if self.parent_id is not None and self.anchor is not None:
            raise ValueError("a reply has no anchor of its own")
        return self


class CommentPatch(StrictModel):
    body: Body
    # Null or absent: the mentions stay.
    mention_user_ids: MentionIds | None = None

    _body = field_validator("body")(_no_nul)


class MentionOut(BaseModel):
    user_id: uuid.UUID
    display_name: str
    deleted: bool = False


class MentionableOut(BaseModel):
    items: list[MentionOut]


class CommentOut(BaseModel):
    id: uuid.UUID
    document_id: uuid.UUID
    parent_id: uuid.UUID | None
    # The version of the document it was written on.
    version_number: int
    # Read by the author of the document only, whatever its visibility.
    private: bool
    # A deleted comment is listed only while it has replies: no body, no author.
    deleted: bool
    author_id: uuid.UUID | None
    author_display_name: str | None
    author_deleted: bool
    own: bool
    body: str
    anchor: Anchor | None
    mentions: list[MentionOut]
    created_at: datetime
    edited_at: datetime | None
    # Threads only: replies are never resolved.
    resolved_at: datetime | None
    resolved_by_name: str | None
    resolved_by_deleted: bool
    can_edit: bool
    can_delete: bool
    can_resolve: bool


class ThreadOut(CommentOut):
    # Oldest first.
    replies: list[CommentOut]


class CommentListOut(Page[ThreadOut]):
    # Of the whole document, whatever the filter.
    comment_count: int
    open_threads: int


def _not_found() -> Exception:
    return api_error(status.HTTP_404_NOT_FOUND, "comment_not_found", "Comment not found")


def _denied(message: str = "Permission denied") -> Exception:
    return api_error(status.HTTP_403_FORBIDDEN, "permission_denied", message)


def _readable(ctx: AuthContext) -> Any:
    return access.comment_open_to(ctx.user.id, include_shared=_include_shared(ctx))


async def _names(
    db: DbSession, rows: list[DocumentComment]
) -> dict[uuid.UUID | None, store.Person]:
    """Everybody the comments refer to."""
    ids = {r.author_id for r in rows} | {m for r in rows for m in r.mentions}
    ids |= {r.resolved_by for r in rows if r.resolved_by is not None}
    return await store.people_of(db, ids)


def _fields(
    row: DocumentComment,
    doc: Document,
    ctx: AuthContext,
    names: dict[uuid.UUID | None, store.Person],
) -> dict[str, Any]:
    gone = row.deleted_at is not None
    own = row.author_id == ctx.user.id and not gone
    moderator = ctx.has(permissions.COMMENTS_MODERATE)
    author = names[row.author_id]
    resolver = names.get(row.resolved_by)
    return {
        "id": row.id,
        "document_id": row.document_id,
        "parent_id": row.parent_id,
        "version_number": row.version_number,
        "private": row.written_while_personal,
        "deleted": gone,
        "author_id": None if gone else row.author_id,
        "author_display_name": None if gone else author.display_name,
        "author_deleted": not gone and author.deleted,
        "own": own,
        "body": "" if gone else row.body,
        "anchor": None if gone else row.anchor,
        "mentions": []
        if gone
        else [
            MentionOut(user_id=m, display_name=names[m].display_name, deleted=names[m].deleted)
            for m in row.mentions
            if m in names
        ],
        "created_at": row.created_at,
        "edited_at": row.edited_at,
        "resolved_at": row.resolved_at,
        "resolved_by_name": resolver.display_name if resolver is not None else None,
        "resolved_by_deleted": resolver is not None and resolver.deleted,
        "can_edit": own and ctx.has(permissions.COMMENTS_WRITE),
        "can_delete": not gone and (own or moderator),
        "can_resolve": not gone and row.parent_id is None and _may_resolve(row, doc, ctx),
    }


def _may_resolve(row: DocumentComment, doc: Document, ctx: AuthContext) -> bool:
    return (
        row.author_id == ctx.user.id
        or ctx.has(permissions.COMMENTS_MODERATE)
        or _can_edit(ctx, doc)
    )


async def _one(db: DbSession, ctx: AuthContext, row: DocumentComment, doc: Document) -> CommentOut:
    return CommentOut(**_fields(row, doc, ctx, await _names(db, [row])))


async def _load_comment(
    db: DbSession, ctx: AuthContext, comment_id: uuid.UUID
) -> tuple[DocumentComment, Document]:
    """A live comment the caller may read, locked; else 404."""
    await hold_account(db, ctx)
    found = (
        await db.execute(
            select(DocumentComment, Document)
            .join(Document, Document.id == DocumentComment.document_id)
            .where(
                DocumentComment.id == comment_id,
                DocumentComment.deleted_at.is_(None),
                _readable(ctx),
            )
            .with_for_update(of=DocumentComment)
        )
    ).one_or_none()
    if found is None:
        raise _not_found()
    return found[0], found[1]


def _record(
    db: DbSession,
    ctx: AuthContext,
    action: AuditAction,
    row: DocumentComment,
    doc: Document,
    **details: object,
) -> None:
    # An event of the document, shown like the others: never the text of the comment.
    audit.record(
        db,
        ctx.user,
        action,
        AuditTarget.DOCUMENT,
        doc.id,
        {"comment_id": str(row.id), **details},
        at=ctx.now,
        personal=_personal(doc) or row.written_while_personal,
    )


@router.get("/documents/{doc_id}/comments")
async def list_comments(
    doc_id: uuid.UUID,
    ctx: Reader,
    db: DbSession,
    page: Pagination,
    status: Literal["all", "open", "resolved"] = "all",
) -> CommentListOut:
    """The threads of the document, oldest first, each with its replies. ``total`` counts
    the threads matching the filter."""
    doc = await _load(db, ctx, doc_id)
    reply = aliased(DocumentComment)
    # The place of a deleted thread is kept for the replies the caller may read.
    answered = exists(
        select(reply.id).where(
            reply.parent_id == DocumentComment.id,
            reply.deleted_at.is_(None),
            access.comment_open_to(ctx.user.id, include_shared=_include_shared(ctx), comment=reply),
        )
    )
    conditions = [
        DocumentComment.document_id == doc.id,
        DocumentComment.parent_id.is_(None),
        or_(DocumentComment.deleted_at.is_(None), answered),
        _readable(ctx),
    ]
    if status == "open":
        conditions += [DocumentComment.resolved_at.is_(None), DocumentComment.deleted_at.is_(None)]
    elif status == "resolved":
        conditions.append(DocumentComment.resolved_at.is_not(None))
    total = (
        await db.execute(
            select(func.count())
            .select_from(DocumentComment)
            .join(Document, Document.id == DocumentComment.document_id)
            .where(*conditions)
        )
    ).scalar_one()
    threads = list(
        (
            await db.execute(
                select(DocumentComment)
                .join(Document, Document.id == DocumentComment.document_id)
                .where(*conditions)
                .order_by(DocumentComment.created_at, DocumentComment.id)
                .limit(page.limit)
                .offset(page.offset)
            )
        ).scalars()
    )
    replies = list(
        (
            await db.execute(
                select(DocumentComment)
                .join(Document, Document.id == DocumentComment.document_id)
                .where(
                    DocumentComment.parent_id.in_([t.id for t in threads]),
                    DocumentComment.deleted_at.is_(None),
                    _readable(ctx),
                )
                .order_by(DocumentComment.created_at, DocumentComment.id)
            )
        ).scalars()
    )
    live, open_threads = (
        await db.execute(
            select(
                func.count(),
                func.count().filter(
                    and_(DocumentComment.parent_id.is_(None), DocumentComment.resolved_at.is_(None))
                ),
            )
            .select_from(DocumentComment)
            .join(Document, Document.id == DocumentComment.document_id)
            .where(
                DocumentComment.document_id == doc.id,
                DocumentComment.deleted_at.is_(None),
                _readable(ctx),
            )
        )
    ).one()
    names = await _names(db, [*threads, *replies])
    under: dict[uuid.UUID | None, list[CommentOut]] = {}
    for r in replies:
        under.setdefault(r.parent_id, []).append(CommentOut(**_fields(r, doc, ctx, names)))
    return CommentListOut(
        items=[
            ThreadOut(**_fields(t, doc, ctx, names), replies=under.get(t.id, [])) for t in threads
        ],
        total=total,
        limit=page.limit,
        offset=page.offset,
        comment_count=live,
        open_threads=open_threads,
    )


@router.get("/documents/{doc_id}/mentionable")
async def list_mentionable(
    doc_id: uuid.UUID,
    ctx: Writer,
    db: DbSession,
    q: Annotated[str, Query(max_length=100), AfterValidator(_no_nul)] = "",
    limit: Annotated[int, Query(ge=1, le=comments.MAX_MENTIONS)] = comments.MAX_MENTIONS,
) -> MentionableOut:
    """Who can be mentioned: active users who may read the document, by display name."""
    doc = await _load(db, ctx, doc_id)
    found = await comments.mentionable(db, doc.id, q.strip(), limit)
    return MentionableOut(items=[MentionOut(user_id=uid, display_name=n) for uid, n in found])


@router.post("/documents/{doc_id}/comments", status_code=status.HTTP_201_CREATED)
async def create_comment(
    doc_id: uuid.UUID, body: CommentCreate, ctx: Writer, db: DbSession
) -> CommentOut:
    # Locked: who may read the document cannot change between the check and the comment.
    doc = await _load(db, ctx, doc_id, lock=True)
    private = _personal(doc)
    if body.parent_id is not None:
        parent, parent_doc = await _load_comment(db, ctx, body.parent_id)
        if parent_doc.id != doc.id:
            raise _not_found()
        if parent.parent_id is not None:
            raise api_error(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                "nested_reply",
                "Reply to the first comment of the thread",
            )
        private = private or parent.written_while_personal
    # access: authorized — the document was loaded and locked above
    version = (
        await db.execute(
            select(DocumentVersion.number).where(DocumentVersion.id == doc.current_version_id)
        )
    ).scalar_one()
    row = DocumentComment(
        document_id=doc.id,
        version_number=version,
        parent_id=body.parent_id,
        author_id=ctx.user.id,
        body=body.body,
        anchor=None if body.anchor is None else body.anchor.model_dump(),
        written_while_personal=private,
        mentions=await comments.resolve_mentions(
            db, doc.id, body.mention_user_ids, private=private
        ),
        created_at=ctx.now,
    )
    db.add(row)
    await db.flush()
    _record(db, ctx, AuditAction.COMMENT_CREATED, row, doc, reply=body.parent_id is not None)
    # Nobody but its writer, the author of the document, can read a private one.
    if not private:
        await notify.comment_added(
            db,
            document_id=doc.id,
            comment_id=row.id,
            thread_id=row.parent_id,
            actor_id=ctx.user.id,
            mentioned=row.mentions,
        )
    await db.commit()
    return await _one(db, ctx, row, doc)


@router.patch("/comments/{comment_id}")
async def update_comment(
    comment_id: uuid.UUID, body: CommentPatch, ctx: Writer, db: DbSession
) -> CommentOut:
    """Edit one's own comment. Users mentioned for the first time are told."""
    row, doc = await _load_comment(db, ctx, comment_id)
    if row.author_id != ctx.user.id:
        raise _denied("Only its author can edit a comment")
    known = list(row.mentions)
    mentions = known
    if body.mention_user_ids is not None:
        mentions = await comments.resolve_mentions(
            db, doc.id, body.mention_user_ids, private=row.written_while_personal
        )
    if body.body != row.body or set(mentions) != set(known):
        row.body = body.body
        row.edited_at = ctx.now
        row.mentions = mentions
        _record(db, ctx, AuditAction.COMMENT_EDITED, row, doc)
        await notify.comment_mentions(
            db,
            document_id=doc.id,
            comment_id=row.id,
            actor_id=ctx.user.id,
            mentioned=[m for m in mentions if m not in known],
        )
        await db.commit()
    return await _one(db, ctx, row, doc)


@router.delete("/comments/{comment_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_comment(comment_id: uuid.UUID, ctx: WriterOrModerator, db: DbSession) -> Response:
    row, doc = await _load_comment(db, ctx, comment_id)
    own = row.author_id == ctx.user.id
    if not own and not ctx.has(permissions.COMMENTS_MODERATE):
        raise _denied("Only its author or a moderator can delete a comment")
    row.deleted_at = ctx.now
    _record(db, ctx, AuditAction.COMMENT_DELETED, row, doc, own=own)
    await db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


async def _set_resolved(
    db: DbSession, ctx: AuthContext, comment_id: uuid.UUID, resolved: bool
) -> CommentOut:
    row, doc = await _load_comment(db, ctx, comment_id)
    if row.parent_id is not None:
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "not_a_thread", "Replies are not resolved"
        )
    if not _may_resolve(row, doc, ctx):
        raise _denied("Only its author, an editor of the document or a moderator can do this")
    if resolved != (row.resolved_at is not None):
        row.resolved_at = ctx.now if resolved else None
        row.resolved_by = ctx.user.id if resolved else None
        action = AuditAction.COMMENT_RESOLVED if resolved else AuditAction.COMMENT_REOPENED
        _record(db, ctx, action, row, doc)
        await db.commit()
    return await _one(db, ctx, row, doc)


@router.post("/comments/{comment_id}/resolve")
async def resolve_comment(comment_id: uuid.UUID, ctx: Resolver, db: DbSession) -> CommentOut:
    return await _set_resolved(db, ctx, comment_id, True)


@router.post("/comments/{comment_id}/reopen")
async def reopen_comment(comment_id: uuid.UUID, ctx: Resolver, db: DbSession) -> CommentOut:
    return await _set_resolved(db, ctx, comment_id, False)
