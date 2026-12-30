"""The models of a provider as MAGI knows them: what the provider lists, plus the models
an admin added by hand, with the capabilities an admin overrode (``model_settings``).

Everything that asks what a model can do, or whether it exists, goes through here.
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass, replace

import anyio
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar.models import ModelSetting
from magi.balthasar.provider_config import ResolvedProvider
from magi.balthasar.registry import registry
from magi.balthasar.types import ModelInfo
from magi.db import get_sessionmaker

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Model:
    info: ModelInfo
    # Added by hand.
    manual: bool = False
    vision_override: bool | None = None
    reasoning_override: bool | None = None
    tools_override: bool | None = None


async def stored(db: AsyncSession, provider_id: str) -> list[ModelSetting]:
    stmt = (
        select(ModelSetting)
        .where(ModelSetting.provider_id == provider_id)
        .order_by(ModelSetting.created_at, ModelSetting.model_id)
    )
    return list((await db.execute(stmt)).scalars())


async def _stored(provider_id: str) -> list[ModelSetting]:
    async with get_sessionmaker()() as db:
        return await stored(db, provider_id)


def _applied(info: ModelInfo, row: ModelSetting) -> Model:
    # What was seen beats what is listed; what an admin said beats both.
    seen = False if row.tools_refused else info.tools
    info = replace(
        info,
        display_name=row.display_name or info.display_name,
        vision=info.vision if row.vision is None else row.vision,
        reasoning=info.reasoning if row.reasoning is None else row.reasoning,
        tools=seen if row.tools is None else row.tools,
    )
    return Model(info, row.manual, row.vision, row.reasoning, row.tools)


def merge(listed: Sequence[ModelInfo], rows: Sequence[ModelSetting]) -> list[Model]:
    """The listed models with their overrides, then the manual ones not listed. A stored
    override of a model that is neither listed nor manual is left out."""
    by_id = {row.model_id: row for row in rows}
    models = [
        _applied(info, by_id[info.id]) if info.id in by_id else Model(info) for info in listed
    ]
    known = {info.id for info in listed}
    models.extend(
        _applied(ModelInfo(id=row.model_id, display_name=row.model_id), row)
        for row in rows
        if row.manual and row.model_id not in known
    )
    return models


async def list_models(config: ResolvedProvider) -> list[Model]:
    """Raises what the provider's listing raises, unless there are manual models to show
    without it."""
    rows = await _stored(config.id)
    try:
        listed = await registry.list_models(config)
    except Exception as exc:
        if not any(row.manual for row in rows):
            raise
        log.info("Model list of %s unavailable (%s)", config.id, type(exc).__name__)
        listed = []
    return merge(listed, rows)


async def is_manual(provider_id: str, model: str) -> bool:
    return any(row.manual and row.model_id == model for row in await _stored(provider_id))


async def describe(config: ResolvedProvider, model: str, *, seconds: float) -> ModelInfo | None:
    """What is known about ``model``: the provider's listing and what an admin said; None
    when nothing is. Never raises."""
    row = next((r for r in await _stored(config.id) if r.model_id == model), None)
    listed: list[ModelInfo] = []
    try:
        with anyio.fail_after(seconds):
            listed = await registry.list_models(config)
    except Exception as exc:
        log.info("Model information unavailable (%s)", type(exc).__name__)
    info = next((m for m in listed if m.id == model), None)
    if row is None:
        return info
    return _applied(info or ModelInfo(id=model, display_name=model), row).info


async def record_tools_refused(db: AsyncSession, provider_id: str, model: str) -> bool:
    """Remember that the provider refused tools for ``model``; True the first time. The
    caller commits."""
    stmt = (
        insert(ModelSetting)
        .values(provider_id=provider_id, model_id=model, tools_refused=True)
        .on_conflict_do_update(
            index_elements=[ModelSetting.provider_id, ModelSetting.model_id],
            set_={"tools_refused": True},
            where=ModelSetting.tools_refused.is_(False),
        )
        .returning(ModelSetting.model_id)
    )
    return (await db.execute(stmt)).scalar_one_or_none() is not None
