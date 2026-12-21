"""Helpers shared by the management routers."""

from datetime import UTC, datetime, timedelta
from typing import Annotated, NoReturn

from fastapi import Depends, Query, status

from magi.casper.auth_service import AuthServiceError
from magi.casper.deps import api_error

DEFAULT_LIMIT = 50
MAX_LIMIT = 200


class PageParams:
    def __init__(
        self,
        limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> None:
        self.limit = limit
        self.offset = offset


Pagination = Annotated[PageParams, Depends()]


def raise_service_error(exc: AuthServiceError) -> NoReturn:
    raise api_error(exc.status_code, exc.code, exc.message) from exc


CODE_INVALID_DATE = "invalid_date"


def date_bound(value: str | None, *, upper: bool) -> datetime | None:
    """A date (``2026-12-01``: the whole day) or a date-time. A lower bound is inclusive;
    the upper bound returned is exclusive. 422 ``invalid_date`` otherwise."""
    if value is None or not value.strip():
        return None
    text = value.strip()
    try:
        if len(text) == 10:
            day = datetime.fromisoformat(text).replace(tzinfo=UTC)
            return day + timedelta(days=1) if upper else day
        moment = datetime.fromisoformat(text)
    except ValueError:
        raise api_error(
            status.HTTP_422_UNPROCESSABLE_CONTENT, CODE_INVALID_DATE, "Not a valid date"
        ) from None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment + timedelta(microseconds=1) if upper else moment
