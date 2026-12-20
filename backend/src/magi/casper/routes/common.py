"""Helpers shared by the management routers."""

from typing import Annotated, NoReturn

from fastapi import Depends, Query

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
