"""Application factory."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from magi import __version__
from magi.casper.health import router as health_router
from magi.db import dispose_engine


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    yield
    await dispose_engine()


def create_app() -> FastAPI:
    app = FastAPI(title="MAGI", version=__version__, lifespan=lifespan)
    app.include_router(health_router)
    return app


app = create_app()
