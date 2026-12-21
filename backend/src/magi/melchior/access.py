"""Access predicates for documents.

These return SQL conditions. Every query that touches documents, versions, chunks or
entities applies them inside the query, never on loaded rows. Task code that searches
must use ``visible_to`` and ``allowed_for`` in the same ``WHERE``.
"""

import uuid

from sqlalchemy import and_, any_, literal, or_
from sqlalchemy.sql.elements import ColumnElement

from magi.melchior.models import Collection, Document, DocumentVisibility


def visible_to(
    user_id: uuid.UUID, *, include_shared: bool = True, include_own_personal: bool = True
) -> ColumnElement[bool]:
    """Live documents the user may see: shared ones (unless ``include_shared`` is false)
    and their own. A personal document of someone else is never visible, to anybody.

    ``include_own_personal=False`` leaves out the user's own personal documents too (a
    shared chat session never uses personal material)."""
    own = Document.author_id == user_id
    if not include_own_personal:
        own = and_(own, Document.visibility == DocumentVisibility.SHARED.value)
    if include_shared:
        own = or_(own, Document.visibility == DocumentVisibility.SHARED.value)
    return and_(Document.deleted_at.is_(None), own)


def shared_live() -> ColumnElement[bool]:
    """Live shared documents, with no user: the part of the corpus every member may see.
    For instance-level numbers that must not depend on (or reveal) anyone's personal
    documents."""
    return and_(
        Document.deleted_at.is_(None), Document.visibility == DocumentVisibility.SHARED.value
    )


def visible_or_own_deleted(
    user_id: uuid.UUID, *, include_shared: bool = True
) -> ColumnElement[bool]:
    """``visible_to`` plus the user's own soft-deleted documents (their trash view)."""
    return or_(
        visible_to(user_id, include_shared=include_shared),
        and_(Document.deleted_at.is_not(None), Document.author_id == user_id),
    )


def readable_in_sessions(user_id: uuid.UUID, *, include_shared: bool = True) -> ColumnElement[bool]:
    """Documents whose material the user may read where a session already used it:
    ``visible_to`` without the deletion filter, because a soft-deleted document stays
    consultable from the sessions that cited it. A personal document of someone else
    never qualifies."""
    own = Document.author_id == user_id
    if include_shared:
        own = or_(own, Document.visibility == DocumentVisibility.SHARED.value)
    return own


def own_deleted(user_id: uuid.UUID) -> ColumnElement[bool]:
    return and_(Document.deleted_at.is_not(None), Document.author_id == user_id)


def deleted_for(user_id: uuid.UUID, *, edit_shared: bool) -> ColumnElement[bool]:
    """Soft-deleted documents the user may list and restore: their own, plus shared ones
    when they may edit shared documents. Deleted personal documents of others: never."""
    if not edit_shared:
        return own_deleted(user_id)
    return and_(
        Document.deleted_at.is_not(None),
        or_(
            Document.author_id == user_id,
            Document.visibility == DocumentVisibility.SHARED.value,
        ),
    )


def collection_active() -> ColumnElement[bool]:
    """The collection is not archived: its documents may be retrieved for a chat or a
    search. Requires ``Collection`` joined to ``Document``. Archived collections stay
    readable everywhere else (lists, citations, sources)."""
    return Collection.archived_at.is_(None)


def allowed_for(provider_id: str) -> ColumnElement[bool]:
    """The provider is in the collection's list and, if the document narrows the list,
    in the document's list too. Requires ``Collection`` joined to ``Document``."""
    in_collection = literal(provider_id) == any_(Collection.allowed_providers)
    in_document = or_(
        Document.allowed_providers.is_(None),
        literal(provider_id) == any_(Document.allowed_providers),
    )
    return and_(in_collection, in_document)
