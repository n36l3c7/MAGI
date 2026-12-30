"""Helpers shared by the management routers."""

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Annotated, NoReturn

from fastapi import Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import accounts, auth_service, permissions, user_restore
from magi.casper.auth_service import AuthServiceError
from magi.casper.deps import AuthContext, api_error
from magi.casper.schemas import IdentityConfirmation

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


async def refuse(db: AsyncSession, ctx: AuthContext, exc: AuthServiceError) -> NoReturn:
    await auth_service.settle(db, ctx.user, exc)
    raise_service_error(exc)


async def confirm(db: AsyncSession, ctx: AuthContext, body: IdentityConfirmation) -> None:
    await auth_service.confirm_identity(
        db,
        ctx.user,
        ctx.login_session,
        mfa_required=ctx.mfa_required,
        mfa_code=body.mfa_code,
        current_password=body.current_password,
        now=ctx.now,
    )


async def require_now(db: AsyncSession, ctx: AuthContext, needed: Iterable[str]) -> None:
    """The caller manages users and holds all of ``needed``, read again: their account is
    locked, but their role may have changed since the request was let in."""
    held = await user_restore.held_by(db, ctx.user.id)
    accounts.ensure_within(held, [permissions.USERS_MANAGE, *needed])


async def prove_over_manager(
    db: AsyncSession, ctx: AuthContext, body: IdentityConfirmation, granted: Iterable[str]
) -> None:
    """Who controls a second account that manages users could act as a second person
    (``user_restore``): when what is ``granted`` holds that, the caller proves who they are.
    Before anything else is written, as a wrong proof is committed; their account is locked
    alone."""
    needed = list(granted)
    if permissions.USERS_MANAGE not in needed:
        return
    try:
        await require_now(db, ctx, needed)
        await confirm(db, ctx, body)
    except AuthServiceError as exc:
        await refuse(db, ctx, exc)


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
