"""Application factory."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta

from fastapi import FastAPI

from magi import __version__
from magi.balthasar.adapters import register_all
from magi.balthasar.registry import registry
from magi.casper.clock import SystemClock
from magi.casper.errors import install_error_handlers
from magi.casper.health import router as health_router
from magi.casper.routes import api_router
from magi.config import get_settings
from magi.db import dispose_engine, get_sessionmaker
from magi.orchestrator import store

log = logging.getLogger(__name__)


async def close_stale_streams() -> int:
    """Close answers left ``streaming`` by a crashed process."""
    now = SystemClock().now()
    cutoff = now - timedelta(seconds=get_settings().chat_stream_stale_seconds)
    async with get_sessionmaker()() as db:
        closed = await store.expire_stale(db, now=now, cutoff=cutoff)
        await db.commit()
    return closed


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    try:
        await close_stale_streams()
    except Exception as exc:  # the database may not be up yet; requests sweep too
        log.warning("Stale stream sweep skipped: %s", type(exc).__name__)
    yield
    await registry.aclose()
    await dispose_engine()


def create_app() -> FastAPI:
    get_settings()  # fail fast on invalid configuration
    register_all(registry)
    app = FastAPI(title="MAGI", version=__version__, lifespan=lifespan)
    install_error_handlers(app)
    app.include_router(health_router)
    app.include_router(api_router)
    return app


app = create_app()
