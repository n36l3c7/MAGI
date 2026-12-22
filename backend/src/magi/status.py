"""System status: three modules and one verdict.

The numbers come from the database and from results the background tasks recorded;
no provider is called while a request is served. The part that does not depend on the
caller is cached for a few seconds.

Disclosure. Everybody with a full session sees each module's status and a written label
(labels never carry counts, ids or names). Holders of ``providers.manage`` or
``settings.manage`` also get the details. Details never name a document, and the
verdict never depends on anyone's personal documents: the shared documents decide it,
and the document numbers shown with the details cover only the documents the caller can
see (shared ones and their own), so another user's personal documents are not counted.
"""

import asyncio
import logging
import shutil
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import anyio.to_thread
from alembic.script import ScriptDirectory
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

import magi
from magi.balthasar.provider_config import ResolvedProvider
from magi.balthasar.registry import registry
from magi.casper import instance_settings
from magi.config import get_settings
from magi.melchior import access, embedding, indexer, rerank
from magi.melchior.models import Document, IndexStatus

log = logging.getLogger(__name__)

Level = Literal["operational", "degraded", "down"]
_ORDER: dict[Level, int] = {"operational": 0, "degraded": 1, "down": 2}
# A shared document waiting longer than this makes Melchior degraded.
PENDING_TOO_OLD_SECONDS = 900.0


@dataclass
class ModuleResult:
    status: Level
    label: str
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class SystemStatus:
    casper: ModuleResult
    melchior: ModuleResult
    balthasar: ModuleResult
    critical: bool
    checked_at: datetime

    @property
    def verdict(self) -> Level:
        return max(
            (self.casper.status, self.melchior.status, self.balthasar.status),
            key=lambda level: _ORDER[level],
        )


# --- Casper ---------------------------------------------------------------------------

_head_cache: list[str | None] = []


def migration_head() -> str | None:
    """The latest revision shipped with this code (None if the scripts are not found)."""
    if not _head_cache:
        head: str | None = None
        for base in (Path.cwd(), Path(magi.__file__).resolve().parents[2]):
            folder = base / "migrations"
            if (folder / "versions").is_dir():
                try:
                    head = ScriptDirectory(str(folder)).get_current_head()
                except Exception:  # unreadable scripts: report "unknown", not an error
                    head = None
                break
        _head_cache.append(head)
    return _head_cache[0]


async def _casper(db: AsyncSession) -> tuple[ModuleResult, bool]:
    try:
        await db.execute(text("SELECT 1"))
        current = (await db.execute(text("SELECT version_num FROM alembic_version"))).scalar()
    except Exception as exc:
        log.warning("Status: database check failed: %s", type(exc).__name__)
        return (
            ModuleResult("down", "The database is not reachable", {"database": "down"}),
            True,
        )
    head = migration_head()
    details: dict[str, Any] = {
        "database": "ok",
        "version": magi.__version__,
        "migrations": {
            "current": current,
            "head": head,
            "up_to_date": None if head is None else current == head,
        },
    }
    if head is not None and current != head:
        return ModuleResult("degraded", "The database schema is not up to date", details), False
    return ModuleResult("operational", "The API and the database are working", details), False


# --- Melchior -------------------------------------------------------------------------


async def _embedding_state(db: AsyncSession) -> tuple[str, dict[str, Any]]:
    """('loaded' | 'not_loaded' | 'mismatch' | 'unavailable' | 'unrecorded', details)."""
    try:
        runner = embedding.get_runner()
    except Exception as exc:
        log.warning("Status: embedding model unavailable: %s", type(exc).__name__)
        return "unavailable", {"state": "unavailable", "model": get_settings().embedding_model}
    details: dict[str, Any] = {"model": runner.model_name, "dimension": runner.dimension}
    recorded = await embedding.recorded_model(db)
    details["recorded_model"] = None if recorded is None else recorded.get("name")
    if recorded is not None and recorded != {
        "name": runner.model_name,
        "dimension": runner.dimension,
    }:
        state = "mismatch"
    elif getattr(runner.embedder, "is_loaded", False):
        state = "loaded"
    else:
        state = "not_loaded"  # downloaded and loaded on first use
    details["state"] = state
    return state, details


async def _shared_queue(db: AsyncSession) -> dict[str, Any]:
    """Pending/indexing/error among *shared* documents: what the verdict is based on."""
    rows = (
        await db.execute(
            select(Document.index_status, func.count(), func.min(Document.updated_at))
            .where(access.shared_live())
            .group_by(Document.index_status)
        )
    ).all()
    counts = {status: int(n) for status, n, _ in rows}
    oldest = next((since for status, _, since in rows if status == IndexStatus.PENDING.value), None)
    age = None if oldest is None else max(0.0, (datetime.now(UTC) - oldest).total_seconds())
    return {"counts": counts, "oldest_pending_age": age}


async def _melchior(db: AsyncSession) -> tuple[ModuleResult, bool]:
    state, embedding_details = await _embedding_state(db)
    worker = indexer.current_worker()
    enabled = get_settings().indexer_enabled
    alive = worker is not None and worker.is_alive()
    queue = await _shared_queue(db)
    counts: dict[str, int] = queue["counts"]
    waiting = counts.get(IndexStatus.PENDING.value, 0) > 0
    failed = counts.get(IndexStatus.ERROR.value, 0) > 0
    details: dict[str, Any] = {
        "embedding": embedding_details,
        "indexer": {"enabled": enabled, "alive": alive},
        # Informative only: without its model the search keeps the hybrid order.
        "reranker": rerank.status(),
    }
    critical = False
    if state == "mismatch":
        status: Level = "down"
        label = "The embedding model is not the one the index was built with"
        critical = True
    elif state == "unavailable":
        status, label, critical = "down", "The embedding model is not available", True
    elif enabled and not alive:
        status, label = "degraded", "The indexer is not running"
    elif waiting and not enabled:
        status, label = "degraded", "Documents are waiting and indexing is switched off"
    elif queue["oldest_pending_age"] is not None and (
        queue["oldest_pending_age"] > PENDING_TOO_OLD_SECONDS
    ):
        status, label = "degraded", "Indexing is falling behind"
    elif failed:
        status, label = "degraded", "Some documents could not be indexed"
    else:
        status, label = "operational", "Search and indexing are working"
    return ModuleResult(status, label, details), critical


async def _visible_counts(db: AsyncSession, user_id: uuid.UUID) -> dict[str, Any]:
    """Document numbers for the caller: shared documents and their own. Numbers only."""
    rows = (
        await db.execute(
            select(Document.index_status, func.count(), func.min(Document.updated_at))
            .where(access.visible_to(user_id))
            .group_by(Document.index_status)
        )
    ).all()
    by_status = {status: int(n) for status, n, _ in rows}
    oldest = next((since for status, _, since in rows if status == IndexStatus.PENDING.value), None)
    age = None if oldest is None else max(0.0, (datetime.now(UTC) - oldest).total_seconds())
    return {
        "scope": "shared_and_own",
        "queue": {
            "pending": by_status.get(IndexStatus.PENDING.value, 0),
            "indexing": by_status.get(IndexStatus.INDEXING.value, 0),
            "oldest_pending_age_seconds": None if age is None else round(age, 1),
        },
        "documents": {
            "total": sum(by_status.values()),
            "ready": by_status.get(IndexStatus.READY.value, 0),
            "error": by_status.get(IndexStatus.ERROR.value, 0),
        },
    }


# --- Balthasar ------------------------------------------------------------------------


def _provider_row(config: ResolvedProvider) -> dict[str, Any]:
    state = registry.status(config)
    if not state.configured:
        status, detail = "unconfigured", ""
    elif config.health_status in ("ok", "degraded", "down"):
        status, detail = config.health_status, config.health_detail
    else:
        status, detail = "unknown", ""
    return {
        "id": config.id,
        "display_name": config.display_name,
        "kind": config.kind,
        "configured": state.configured,
        "status": status,
        "detail": detail,
        "checked_at": config.health_checked_at,
    }


def _balthasar(configs: list[ResolvedProvider]) -> tuple[ModuleResult, bool]:
    rows = [_provider_row(c) for c in configs if c.enabled]
    usable = [r for r in rows if r["configured"]]
    working = [r for r in usable if r["status"] != "down"]
    details = {"providers": rows}
    if not working:
        label = "No model provider is usable" if not usable else "No model provider is answering"
        return ModuleResult("down", label, details), True
    if len(working) < len(usable) or any(r["status"] == "degraded" for r in working):
        return ModuleResult("degraded", "Some model providers are not answering", details), False
    return ModuleResult(
        "operational", "The configured model providers are answering", details
    ), False


# --- whole ----------------------------------------------------------------------------


async def compute(db: AsyncSession) -> SystemStatus:
    casper, db_down = await _casper(db)
    if db_down:
        gone = ModuleResult("down", "Unknown: the database is not reachable")
        return SystemStatus(casper, gone, gone, True, datetime.now(UTC))
    melchior, melchior_critical = await _melchior(db)
    configs = await registry.load_all(db)
    balthasar, balthasar_critical = _balthasar(configs)
    return SystemStatus(
        casper, melchior, balthasar, melchior_critical or balthasar_critical, datetime.now(UTC)
    )


_cache: tuple[float, SystemStatus] | None = None
_lock: asyncio.Lock | None = None


def reset_cache() -> None:
    global _cache
    _cache = None


async def current(db: AsyncSession) -> SystemStatus:
    """The status, reused for ``MAGI_STATUS_CACHE_SECONDS``."""
    global _cache, _lock
    ttl = instance_settings.effective().status_cache_seconds
    if ttl <= 0:
        return await compute(db)
    if _lock is None:
        _lock = asyncio.Lock()
    async with _lock:
        now = time.monotonic()
        if _cache is not None and _cache[0] > now:
            return _cache[1]
        result = await compute(db)
        _cache = (now + ttl, result)
        return result


def _disk_usage(path: Path) -> dict[str, int] | None:
    path = path.resolve()
    while not path.exists() and path != path.parent:  # not created before the first import
        path = path.parent
    try:
        usage = shutil.disk_usage(path)
    except OSError as exc:
        log.warning("Status: disk usage unavailable: %s", type(exc).__name__)
        return None
    return {"total_bytes": usage.total, "free_bytes": usage.free}


async def data_disk() -> dict[str, int] | None:
    """Size and free space of the disk holding the data directory."""
    return await anyio.to_thread.run_sync(_disk_usage, get_settings().data_dir)


async def caller_numbers(db: AsyncSession, user_id: uuid.UUID) -> dict[str, Any]:
    return await _visible_counts(db, user_id)
