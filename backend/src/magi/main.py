"""Application factory."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta

from fastapi import FastAPI
from fastapi.openapi.docs import get_redoc_html, get_swagger_ui_html
from fastapi.routing import APIRoute

from magi import __version__, status_history
from magi.backup import guard
from magi.balthasar.adapters import register_all
from magi.balthasar.health import HealthMonitor
from magi.balthasar.registry import registry
from magi.casper import attachments as attachment_files
from magi.casper import (
    instance_settings,
    live,
    mail_outbox,
    recovery,
    run_recovery,
    shared_limits,
    user_deletion,
)
from magi.casper.api_key_expiry import ExpirySweep
from magi.casper.bus import bus
from magi.casper.clock import SystemClock
from magi.casper.errors import ERROR_RESPONSES, install_error_handlers
from magi.casper.health import router as health_router
from magi.casper.review_due import notify_reviews
from magi.casper.routes import api_router, attachments, openapi
from magi.casper.upload_limit import UploadLimitMiddleware
from magi.config import get_settings
from magi.db import dispose_engine, get_sessionmaker
from magi.integrations import nik
from magi.melchior import embedding, evaluation, indexer, rerank
from magi.orchestrator import store, tools

log = logging.getLogger(__name__)


async def close_stale_streams() -> int:
    """Close answers left ``streaming`` by a process that is gone, but for those that are
    resumed (``run_recovery``)."""
    now = SystemClock().now()
    cutoff = now - timedelta(seconds=get_settings().chat_stream_stale_seconds)
    async with get_sessionmaker()() as db:
        closed = await store.expire_stale(db, now=now, cutoff=cutoff)
        await db.commit()
    return closed


async def check_embedding_model() -> None:
    """Log a clear error at start-up if the configured embedding model is not the one
    the index was built with. Indexing and search refuse to run in that case."""
    runner = embedding.get_runner()
    async with get_sessionmaker()() as db:
        try:
            await embedding.verify_model(db, runner.model_name, runner.dimension)
        except embedding.EmbeddingModelMismatch as exc:
            log.error("%s Indexing and search are disabled.", exc)


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    # Before anything reads the database: the process ends here after an unfinished restore.
    guard.refuse_unfinished()
    try:
        await close_stale_streams()
    except Exception as exc:  # the database may not be up yet; requests sweep too
        log.warning("Stale stream sweep skipped: %s", type(exc).__name__)
    try:
        await evaluation.fail_stale_runs()
    except Exception as exc:  # the database may not be up yet
        log.warning("Stale evaluation run sweep skipped: %s", type(exc).__name__)
    try:
        await check_embedding_model()
    except Exception as exc:  # the database may not be up yet; the indexer checks too
        log.warning("Embedding model check skipped: %s", type(exc).__name__)
    await instance_settings.refresh_if_stale()
    worker: indexer.IndexerWorker | None = None
    if get_settings().indexer_enabled:
        worker = indexer.IndexerWorker()
        worker.start()
    monitor = HealthMonitor(
        lambda: instance_settings.effective().provider_health_interval_seconds,
        status_history.Recorder(),
    )
    monitor.start()
    expiry = ExpirySweep()
    expiry.start()
    reviews = ExpirySweep(notify_reviews)
    reviews.start()
    deletions = ExpirySweep(user_deletion.sweep)
    deletions.start()
    unsent = ExpirySweep(attachment_files.expire_unsent)
    unsent.start()
    descriptions = ExpirySweep(nik.refresh_due)
    descriptions.start()
    counters = ExpirySweep(shared_limits.purge_expired, shared_limits.PURGE_INTERVAL_SECONDS)
    counters.start()
    outbox = ExpirySweep(mail_outbox.deliver, mail_outbox.DELIVER_SECONDS)
    outbox.start()
    live.reset()
    bus.start()
    # Once this process is known to the others: it goes on with interrupted answers.
    interrupted = ExpirySweep(run_recovery.sweep, run_recovery.SWEEP_SECONDS)
    interrupted.start()
    yield
    await interrupted.stop()
    # Running answers are left to be resumed while the database is still up.
    await live.shutdown()
    await bus.stop()
    await evaluation.manager.shutdown()
    await monitor.stop()
    await expiry.stop()
    await reviews.stop()
    await deletions.stop()
    await unsent.stop()
    await descriptions.stop()
    await counters.stop()
    await recovery.drain()
    await outbox.stop()
    if worker is not None:
        await worker.stop()
    embedding.close_runner()
    rerank.close_runner()
    await registry.aclose()
    await dispose_engine()


def operation_id(route: APIRoute) -> str:
    """``<tag>_<function>``: stable when a path changes, and what generated clients name their
    methods after."""
    tag = str(route.tags[0]) if route.tags else "api"
    return f"{tag}_{route.name}".replace(" ", "_").replace("-", "_")


def add_documentation_pages(app: FastAPI) -> None:
    """``/docs`` and ``/redoc``: public, empty pages that load the document with the
    browser's own session."""
    url = api_router.prefix + openapi.PATH
    app.add_route(
        "/docs",
        lambda _: get_swagger_ui_html(openapi_url=url, title=app.title),
        include_in_schema=False,
    )
    app.add_route(
        "/redoc",
        lambda _: get_redoc_html(openapi_url=url, title=app.title),
        include_in_schema=False,
    )


def create_app() -> FastAPI:
    get_settings()  # fail fast on invalid configuration
    register_all(registry)
    nik.register(tools.registry)
    app = FastAPI(
        title="MAGI",
        version=__version__,
        lifespan=lifespan,
        # Served to signed-in callers only, by ``routes.openapi``.
        openapi_url=None,
        responses=ERROR_RESPONSES,
        generate_unique_id_function=operation_id,
    )
    install_error_handlers(app)
    app.add_middleware(
        UploadLimitMiddleware,
        path="/api/v1/documents/import",
        max_bytes=lambda: instance_settings.effective().max_upload_mb * 1024 * 1024,
    )
    app.add_middleware(
        UploadLimitMiddleware,
        path="/api/v1/evaluation/cases/import",
        max_bytes=lambda: evaluation.MAX_YAML_BYTES,
    )
    app.add_middleware(
        UploadLimitMiddleware,
        path=attachments.UPLOAD_PATH,
        max_bytes=lambda: instance_settings.effective().max_attachment_mb * 1024 * 1024,
    )
    # Outermost: the overrides are fresh before anything else reads a setting.
    app.add_middleware(instance_settings.InstanceSettingsMiddleware)
    app.include_router(health_router)
    app.include_router(api_router)
    add_documentation_pages(app)
    return app


app = create_app()
