"""What a session template may hold and what a new session takes from it.

A template gives nobody access to anything. Its collections and pinned documents are
checked when they are written, for whoever writes them, and again at every use, for whoever
uses them, with the rules of choosing them by hand. What does not pass is left out and
only counted: the name or id of a document is never given to who cannot read it.

A shared template holds shared documents only. A document made personal or deleted later
stays in the list, unused, and is counted for who may edit the template.
"""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from magi.casper import instance_settings, permissions
from magi.casper.deps import AuthContext
from magi.casper.models import SessionTemplate
from magi.melchior import access
from magi.melchior.models import Collection, Document

PERSONAL = "personal"
SHARED = "shared"
MAX_INSTRUCTIONS_CHARS = 4000


def readable_by(user_id: uuid.UUID) -> ColumnElement[bool]:
    """Templates in use the user may see: their own and the shared ones."""
    return and_(
        SessionTemplate.archived_at.is_(None),
        or_(SessionTemplate.owner_id == user_id, SessionTemplate.visibility == SHARED),
    )


def may_edit(ctx: AuthContext, template: SessionTemplate) -> bool:
    if template.visibility == SHARED:
        return ctx.has(permissions.TEMPLATES_MANAGE)
    return template.owner_id == ctx.user.id and ctx.has(permissions.SESSIONS_USE)


def _visible(ctx: AuthContext, *, shared: bool) -> ColumnElement[bool]:
    """Documents ``ctx`` may read, among those a template of that kind may hold."""
    mine = access.visible_to(ctx.user.id, include_shared=ctx.has(permissions.DOCUMENTS_READ_SHARED))
    return and_(mine, access.shared_live()) if shared else mine


async def readable_documents(
    db: AsyncSession, ctx: AuthContext, ids: Sequence[uuid.UUID], *, shared: bool
) -> dict[uuid.UUID, str]:
    """Titles of the documents among ``ids`` that a template (``shared`` or personal) may
    hold for the caller."""
    if not ids:
        return {}
    found = await db.execute(
        select(Document.id, Document.title).where(
            Document.id.in_(list(ids)), _visible(ctx, shared=shared)
        )
    )
    return {did: title for did, title in found.all()}


async def active_collections(db: AsyncSession, ids: Sequence[uuid.UUID]) -> set[uuid.UUID]:
    """The collections among ``ids`` that exist and are not archived. Share-locked: none
    is deleted while it is being chosen."""
    if not ids:
        return set()
    found = await db.execute(
        select(Collection.id)
        .where(Collection.id.in_(list(ids)), Collection.archived_at.is_(None))
        .with_for_update(read=True)
    )
    return set(found.scalars())


@dataclass(slots=True)
class Applied:
    collection_ids: list[uuid.UUID] = field(default_factory=list)
    pinned_ids: list[uuid.UUID] = field(default_factory=list)
    collections_dropped: int = 0
    pins_unavailable: int = 0
    pins_not_allowed: int = 0
    pins_over_limit: int = 0


async def apply(
    db: AsyncSession, ctx: AuthContext, template: SessionTemplate, provider_id: str
) -> Applied:
    """The collections and pins a new session of the caller, on ``provider_id``, takes from
    a template they may read."""
    active = await active_collections(db, template.collection_ids)
    result = Applied(collection_ids=[c for c in template.collection_ids if c in active])
    result.collections_dropped = len(template.collection_ids) - len(result.collection_ids)
    if not template.pinned_document_ids:
        return result
    allowed_now = and_(access.allowed_for(provider_id), access.collection_active())
    usable = {
        did: bool(allowed)
        for did, allowed in (
            await db.execute(
                select(Document.id, allowed_now)
                .join(Collection, Collection.id == Document.collection_id)
                .where(
                    Document.id.in_(template.pinned_document_ids),
                    _visible(ctx, shared=template.visibility == SHARED),
                )
            )
        ).all()
    }
    limit = instance_settings.effective().session_max_pinned
    for did in template.pinned_document_ids:
        if did not in usable:
            result.pins_unavailable += 1
        elif not usable[did]:
            result.pins_not_allowed += 1
        elif len(result.pinned_ids) >= limit:
            result.pins_over_limit += 1
        else:
            result.pinned_ids.append(did)
    return result


async def load(
    db: AsyncSession, ctx: AuthContext, template_id: uuid.UUID, *, lock: bool = False
) -> SessionTemplate | None:
    stmt = select(SessionTemplate).where(
        SessionTemplate.id == template_id, readable_by(ctx.user.id)
    )
    if lock:
        stmt = stmt.with_for_update()
    # The last committed state, also when an earlier statement loaded it already.
    stmt = stmt.execution_options(populate_existing=True)
    return (await db.execute(stmt)).scalar_one_or_none()
