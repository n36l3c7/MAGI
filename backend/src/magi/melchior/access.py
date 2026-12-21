"""Access predicates for documents.

These return SQL conditions. Every query that touches documents, versions, chunks or
entities applies them inside the query, never on loaded rows. Task code that searches
must use ``visible_to`` and ``allowed_for`` in the same ``WHERE``.
"""

import uuid

from sqlalchemy import and_, any_, literal, or_
from sqlalchemy.sql.elements import ColumnElement

from magi.melchior.models import Collection, Document, DocumentVisibility


def visible_to(user_id: uuid.UUID, *, include_shared: bool = True) -> ColumnElement[bool]:
    """Live documents the user may see: shared ones (unless ``include_shared`` is false)
    and their own. A personal document of someone else is never visible, to anybody."""
    own = Document.author_id == user_id
    if include_shared:
        own = or_(own, Document.visibility == DocumentVisibility.SHARED.value)
    return and_(Document.deleted_at.is_(None), own)


def visible_or_own_deleted(
    user_id: uuid.UUID, *, include_shared: bool = True
) -> ColumnElement[bool]:
    """``visible_to`` plus the user's own soft-deleted documents (their trash view)."""
    return or_(
        visible_to(user_id, include_shared=include_shared),
        and_(Document.deleted_at.is_not(None), Document.author_id == user_id),
    )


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


def allowed_for(provider_id: str) -> ColumnElement[bool]:
    """The provider is in the collection's list and, if the document narrows the list,
    in the document's list too. Requires ``Collection`` joined to ``Document``."""
    in_collection = literal(provider_id) == any_(Collection.allowed_providers)
    in_document = or_(
        Document.allowed_providers.is_(None),
        literal(provider_id) == any_(Document.allowed_providers),
    )
    return and_(in_collection, in_document)
