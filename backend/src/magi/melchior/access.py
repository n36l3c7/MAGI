"""Access predicates for documents.

These return SQL conditions. Every query that touches documents, versions, chunks or
entities applies them inside the query, never on loaded rows. Task code that searches
must use ``visible_to`` and ``allowed_for`` in the same ``WHERE``.
"""

import uuid
from typing import Any

from sqlalchemy import SQLColumnExpression, and_, any_, case, exists, func, literal, or_, select
from sqlalchemy.orm import InstrumentedAttribute, aliased
from sqlalchemy.sql.elements import ColumnElement

from magi.balthasar.models import ProviderRow, TlpPolicyRow
from magi.balthasar.tlp_policy import LEVEL_COLUMNS, LOCALITY_RANKS, RULE_RANKS
from magi.casper import permissions
from magi.casper.models import Role, User, UserDeletion
from magi.melchior.models import (
    Collection,
    Document,
    DocumentComment,
    DocumentVisibility,
    ShareRequest,
    ShareRequestStatus,
)


def visible_to(
    user_id: uuid.UUID | InstrumentedAttribute[uuid.UUID],
    *,
    include_shared: bool = True,
    include_own_personal: bool = True,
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


def emptied_document() -> ColumnElement[bool]:
    """A personal document kept only as a reference (see ``magi.casper.user_deletion``): on a
    document of a deleted user, nothing else has this shape."""
    return and_(
        Document.visibility == DocumentVisibility.PERSONAL.value,
        Document.deleted_at.is_not(None),
        Document.current_version_id.is_(None),
        Document.original_path.is_(None),
        Document.title == "",
    )


def left_by_deleted_user() -> ColumnElement[bool]:
    """Personal documents whose author was deleted: kept until they are purged, or emptied.
    Every other predicate keeps them from everybody already, because each asks for the
    author's own account and nobody can use it; numbers taken without a predicate leave them
    out with this one."""
    return and_(
        Document.visibility == DocumentVisibility.PERSONAL.value,
        Document.author_id.in_(select(User.id).where(User.deleted_at.is_not(None))),
    )


def retained_of(user_id: uuid.UUID) -> ColumnElement[bool]:
    """The personal documents of a deleted user while they are kept (``UserDeletion``), for
    who manages users: only to list what they are, never to read them."""
    return and_(
        Document.author_id == user_id,
        Document.visibility == DocumentVisibility.PERSONAL.value,
        Document.author_id.in_(select(UserDeletion.user_id)),
    )


def readable_by_account() -> ColumnElement[bool]:
    """``visible_to`` for the accounts of a query instead of one caller: the active
    ``User`` (joined to their ``Role``) may read ``Document`` with the permissions they
    hold now. Decides who can be mentioned, notified or made review owner."""
    read_shared = literal(permissions.DOCUMENTS_READ_SHARED) == any_(Role.permissions)
    write_own = literal(permissions.DOCUMENTS_WRITE_OWN) == any_(Role.permissions)
    return and_(
        User.is_active.is_(True),
        or_(
            and_(read_shared, visible_to(User.id)),
            and_(write_own, visible_to(User.id, include_shared=False)),
        ),
    )


def comment_open_to(
    user_id: uuid.UUID, *, include_shared: bool = True, comment: Any = DocumentComment
) -> ColumnElement[bool]:
    """Comments the user may read (requires ``Document`` joined to ``comment``, the entity or
    an alias of it): those of the documents they may read, without the private ones of
    somebody else's document. A note written while a document was personal stays with the
    author of the document for good, shared later or not."""
    return and_(
        visible_to(user_id, include_shared=include_shared),
        or_(comment.written_while_personal.is_(False), Document.author_id == user_id),
    )


def share_request_open_to(user_id: uuid.UUID, *, review: bool) -> ColumnElement[bool]:
    """Share requests the user may read (requires ``ShareRequest`` joined to its ``Document``):
    their own, and with ``review`` (they hold ``documents.review`` and sharing needs a
    review: ``share_requests.reviewing``) those still pending on a live personal document.
    The second part is the only disclosure of someone else's personal document in the
    application: the author asked for it, it covers the requested version alone, and it ends
    when the request is closed or the document deleted."""
    own = ShareRequest.requested_by == user_id
    if not review:
        return own
    return or_(
        own,
        and_(
            ShareRequest.status == ShareRequestStatus.PENDING.value,
            Document.deleted_at.is_(None),
            Document.visibility == DocumentVisibility.PERSONAL.value,
        ),
    )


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


def lists_allow(provider_id: str) -> ColumnElement[bool]:
    """The provider is in the collection's list and, if the document narrows the list,
    in the document's list too. Requires ``Collection`` joined to ``Document``. Only a
    part of the AT Field: retrieval uses ``allowed_for``."""
    in_collection = literal(provider_id) == any_(Collection.allowed_providers)
    in_document = or_(
        Document.allowed_providers.is_(None),
        literal(provider_id) == any_(Document.allowed_providers),
    )
    return and_(in_collection, in_document)


def _tlp_permits(
    policy: type[TlpPolicyRow],
    locality: ColumnElement[str],
    level: SQLColumnExpression[str] = Document.tlp,
) -> ColumnElement[bool]:
    """The TLP rule: the policy's rule for ``level`` admits ``locality`` (see
    ``tlp_policy.RULE_RANKS``). An unknown level, rule or locality admits nothing."""
    rule = case(
        {level: getattr(policy, column) for level, column in LEVEL_COLUMNS.items()},
        value=level,
    )
    rule_rank = case(RULE_RANKS, value=rule)
    locality_rank = case(LOCALITY_RANKS, value=locality)
    return locality_rank <= rule_rank


def tlp_allows(
    provider_id: str, level: SQLColumnExpression[str] = Document.tlp
) -> ColumnElement[bool]:
    """The TLP policy admits the provider's locality for a TLP level (the document's, or
    that of an attachment: ``Attachment.tlp``), read from ``tlp_policy`` and ``providers`` inside
    the statement (never from a cache). An unknown provider or a missing policy row admits
    nothing. Requires the table of ``level``."""
    provider = aliased(ProviderRow)
    policy = aliased(TlpPolicyRow)
    return exists(
        select(literal(1))
        .select_from(provider)
        .join(policy, policy.id == 1)
        .where(provider.id == literal(provider_id), _tlp_permits(policy, provider.locality, level))  # type: ignore[arg-type]
    )


def allowed_for(provider_id: str) -> ColumnElement[bool]:
    """The AT Field of a document for a provider, as one SQL predicate: the collection
    allows the provider, the document's own list (if any) allows it, and the TLP policy
    allows the provider's locality for the document's TLP level. Requires ``Collection``
    joined to ``Document``."""
    return and_(lists_allow(provider_id), tlp_allows(provider_id))


def tlp_allowed_providers() -> ColumnElement[list[str] | None]:
    """Ids of every provider whose locality the TLP policy admits for the document's
    level (a correlated array; NULL when none). Requires ``Document``. With the lists,
    it makes the document's effective AT Field: the same rule as ``tlp_allows``."""
    provider = aliased(ProviderRow)
    policy = aliased(TlpPolicyRow)
    return (
        select(func.array_agg(provider.id))
        .select_from(provider)
        .join(policy, policy.id == 1)
        .where(_tlp_permits(policy, provider.locality))  # type: ignore[arg-type]
        .scalar_subquery()
    )
