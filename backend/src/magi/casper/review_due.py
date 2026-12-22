"""Tells the review owner of a document (else its author) that its review is near: once in
the ``NOTICE_DAYS`` before ``review_by`` and once from the day itself.

Each notice is claimed on the document in the transaction that notifies, for that date:
several processes never send it twice, a failure is retried at the next sweep, and
another date sends them again.
"""

import logging
import uuid
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import InstrumentedAttribute
from sqlalchemy.sql.elements import ColumnElement

from magi.casper import notify
from magi.db import get_sessionmaker
from magi.melchior.models import Document
from magi.melchior.review import NOTICE_DAYS

log = logging.getLogger(__name__)


def _pending(
    stage: notify.ReviewStage, today: date
) -> tuple[InstrumentedAttribute[date | None], list[ColumnElement[bool]]]:
    """The column that claims the notice, and the documents still waiting for it."""
    if stage == "due":
        sent, when = Document.review_due_notified_for, Document.review_by <= today
    else:
        sent = Document.review_soon_notified_for
        when = Document.review_by.between(
            today + timedelta(days=1), today + timedelta(days=NOTICE_DAYS)
        )
    return sent, [Document.deleted_at.is_(None), when, sent.is_distinct_from(Document.review_by)]


async def _notify_one(stage: notify.ReviewStage, document_id: uuid.UUID, today: date) -> bool:
    sent, waiting = _pending(stage, today)
    async with get_sessionmaker()() as db:
        # access: internal — claims a notice; the recipient is checked by the emitter
        claimed = await db.execute(
            update(Document)
            .where(Document.id == document_id, *waiting)
            # ``updated_at`` as it was: nobody changed the document.
            .values({sent: Document.review_by, Document.updated_at: Document.updated_at})
            .returning(Document.review_by)
        )
        review_by = claimed.scalar_one_or_none()
        if review_by is None:
            return False
        await notify.document_review_due(
            db, document_id=document_id, stage=stage, review_by=review_by
        )
        await db.commit()
    return True


async def notify_reviews(now: datetime | None = None) -> int:
    """Send the notices waiting at ``now``. Returns how many were handled."""
    today = (now or datetime.now(UTC)).date()
    handled = 0
    stages: tuple[notify.ReviewStage, ...] = ("due", "soon")
    for stage in stages:
        _, waiting = _pending(stage, today)
        async with get_sessionmaker()() as db:
            # access: internal — ids to claim one by one; nothing leaves
            found = list((await db.execute(select(Document.id).where(*waiting))).scalars())
        for document_id in found:
            try:
                handled += await _notify_one(stage, document_id, today)
            except Exception as exc:
                log.warning("Review notice failed: %s", type(exc).__name__)
    return handled
