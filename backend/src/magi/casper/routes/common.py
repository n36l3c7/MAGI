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

# For lists that used to come whole, and are short in practice.
LIST_DEFAULT_LIMIT = 200
LIST_MAX_LIMIT = 500


class ListParams(PageParams):
    def __init__(
        self,
        limit: Annotated[int, Query(ge=1, le=LIST_MAX_LIMIT)] = LIST_DEFAULT_LIMIT,
        offset: Annotated[int, Query(ge=0)] = 0,
    ) -> None:
        super().__init__(limit, offset)


ListPagination = Annotated[ListParams, Depends()]


def raise_service_error(exc: AuthServiceError) -> NoReturn:
    raise api_error(exc.status_code, exc.code, exc.message) from exc


CODE_INVALID_DATE = "invalid_date"
# The longest window a report or a search may cover.
MAX_WINDOW = timedelta(days=5 * 366)


def _invalid(message: str = "Not a valid date") -> Exception:
    return api_error(status.HTTP_422_UNPROCESSABLE_CONTENT, CODE_INVALID_DATE, message)


def date_bound(value: str | None, *, upper: bool) -> datetime | None:
    """A date (``2026-12-01``: the whole day) or a date-time. A lower bound is inclusive;
    the upper bound returned is exclusive. 422 ``invalid_date`` otherwise, including a
    bound that overflows the calendar (``9999-12-31`` as an upper bound)."""
    if value is None or not value.strip():
        return None
    text = value.strip()
    try:
        if len(text) == 10:
            day = datetime.fromisoformat(text).replace(tzinfo=UTC)
            return day + timedelta(days=1) if upper else day
        moment = datetime.fromisoformat(text)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        moment = moment.astimezone(UTC)
        return moment + timedelta(microseconds=1) if upper else moment
    except (ValueError, OverflowError):
        raise _invalid() from None


def date_window(from_: str | None, to: str | None) -> tuple[datetime | None, datetime | None]:
    """Both bounds (``date_bound``); 422 ``invalid_date`` when the window is longer than
    ``MAX_WINDOW`` (usage reports)."""
    since, until = date_bound(from_, upper=False), date_bound(to, upper=True)
    check_window(since, until)
    return since, until


def check_window(since: datetime | None, until: datetime | None) -> None:
    if since is not None and until is not None and until - since > MAX_WINDOW:
        raise _invalid("The period may cover at most five years")
