"""Mentions in comments.

The author chooses whom to mention among the users who may read the document
(``mentionable``), and the comment carries their ids. An id that names nobody, or somebody
who may not read the comment, is dropped without a word, and an ``@name`` in the text is
only text: neither tells whether an account exists. Login names are never shown.
"""

import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.models import Role, User
from magi.melchior import access
from magi.melchior.models import Document

MAX_MENTIONS = 20


def _readers(document_id: uuid.UUID) -> Select[*tuple[Any, ...]]:
    """Active users who may read the document now."""
    return (
        select(User.id, User.display_name)
        .join(Role, Role.id == User.role_id)
        .join(Document, Document.id == document_id)
        .where(access.readable_by_account())
    )


async def resolve_mentions(
    db: AsyncSession, document_id: uuid.UUID, user_ids: Sequence[uuid.UUID], *, private: bool
) -> list[uuid.UUID]:
    """The users among ``user_ids`` who may read the comment; a private one is read by the
    author of the document only."""
    if not user_ids:
        return []
    stmt = _readers(document_id).where(User.id.in_(list(user_ids)))
    if private:
        stmt = stmt.where(User.id == Document.author_id)
    return [uid for uid, _ in (await db.execute(stmt.order_by(User.id))).all()]


async def mentionable(
    db: AsyncSession, document_id: uuid.UUID, query: str, limit: int
) -> list[tuple[uuid.UUID, str]]:
    """Readers of the document whose display name contains ``query``."""
    stmt = _readers(document_id)
    if query:
        stmt = stmt.where(User.display_name.icontains(query, autoescape=True))
    found = await db.execute(stmt.order_by(User.display_name, User.id).limit(limit))
    return [(uid, name) for uid, name in found.all()]
