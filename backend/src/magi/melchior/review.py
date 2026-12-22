"""Review dates of documents: what is due and when the next review is.

A document is ``overdue`` from the day after ``review_by``, ``due`` during the
``NOTICE_DAYS`` before it and on the day itself, and ``none`` without a date. Days are UTC.
These conditions select among documents the caller may read: they are no access check.
"""

from datetime import date, timedelta
from typing import Literal

from sqlalchemy.sql.elements import ColumnElement

from magi.melchior.models import Document

ReviewState = Literal["due", "overdue", "none"]

NOTICE_DAYS = 7
MAX_INTERVAL_DAYS = 3650


def condition(state: ReviewState, today: date) -> ColumnElement[bool]:
    if state == "overdue":
        return Document.review_by < today
    if state == "due":
        return Document.review_by.between(today, today + timedelta(days=NOTICE_DAYS))
    return Document.review_by.is_(None)


def is_overdue(review_by: date | None, today: date) -> bool:
    return review_by is not None and review_by < today


def next_date(interval_days: int | None, today: date) -> date | None:
    """When a document reviewed today is due again; None without an interval."""
    return None if interval_days is None else today + timedelta(days=interval_days)
