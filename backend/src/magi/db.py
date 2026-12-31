"""Async database engine, session factory and FastAPI dependency."""

import re
from collections.abc import AsyncIterator
from contextlib import suppress
from typing import Any

from sqlalchemy import event, text
from sqlalchemy.engine import ExceptionContext
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from magi.config import get_settings


class Base(DeclarativeBase):
    """Declarative base for all ORM models."""


# asyncpg: "invalid input for query argument $1: 'the value' (expected str, got int)".
_ARGUMENT = re.compile(r"(invalid input for query argument \$\d+).*", re.DOTALL)

_engine: AsyncEngine | None = None
_sessionmaker: async_sessionmaker[AsyncSession] | None = None


def _hide_values(context: ExceptionContext) -> None:
    """The server quotes values in the DETAIL of an error ("Failing row contains (...)"),
    and the driver in its message about an argument. Both would be in a logged traceback,
    where the driver's exception is the cause of SQLAlchemy's."""
    error: BaseException | None = context.original_exception
    while error is not None:
        if getattr(error, "detail", None):
            with suppress(AttributeError):  # read-only where it repeats its cause's
                error.detail = None  # type: ignore[attr-defined]
        if error.args and isinstance(error.args[0], str):
            error.args = (_ARGUMENT.sub(r"\1", error.args[0]), *error.args[1:])
        error = error.__cause__
    wrapped = context.sqlalchemy_exception
    if wrapped is not None:
        wrapped.args = tuple(
            _ARGUMENT.sub(r"\1", a) if isinstance(a, str) else a for a in wrapped.args
        )


# How the connections of MAGI (the API, its commands) show in ``pg_stat_activity``.
APPLICATION_NAME = "magi"


def make_engine(**options: Any) -> AsyncEngine:
    """An engine on the configured database. Every engine is made here: the values of a
    statement (questions, drafts, documents) never appear in an error message or a log."""
    engine = create_async_engine(
        get_settings().async_database_url,
        hide_parameters=True,
        connect_args={"server_settings": {"application_name": APPLICATION_NAME}},
        **options,
    )
    event.listen(engine.sync_engine, "handle_error", _hide_values)
    return engine


def get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        _engine = make_engine(pool_pre_ping=True)
    return _engine


def get_sessionmaker() -> async_sessionmaker[AsyncSession]:
    global _sessionmaker
    if _sessionmaker is None:
        _sessionmaker = async_sessionmaker(get_engine(), expire_on_commit=False)
    return _sessionmaker


async def get_session() -> AsyncIterator[AsyncSession]:
    async with get_sessionmaker()() as session:
        yield session


async def dispose_engine() -> None:
    global _engine, _sessionmaker
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _sessionmaker = None


async def ping() -> None:
    """Run a trivial query; raises if the database is unreachable."""
    async with get_engine().connect() as conn:
        await conn.execute(text("SELECT 1"))
