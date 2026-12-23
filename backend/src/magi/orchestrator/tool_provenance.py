"""Tool results with restrictions of their own, behind the answers they reached.

Most results are made of documents, whose rules are read from the documents themselves
(``MessageProvenance``). A tool may also return something that is in no document, with a TLP
or a list of providers: those calls are recorded for every answer they may have reached,
directly or through the history sent with it (``MessageToolProvenance``), and checked against
the provider each time the answer, or anything made from it, is about to be sent.
"""

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from magi.melchior import access
from magi.orchestrator.models import MessageToolProvenance, ToolCallRecord


@dataclass(frozen=True, slots=True)
class Result:
    tool: str
    title: str
    tlp: str | None
    providers: tuple[str, ...] | None
    # The provider asked about may receive it.
    allowed: bool


async def of_answers(
    db: AsyncSession, answer_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, set[uuid.UUID]]:
    """The calls behind each answer. Ids only."""
    found: dict[uuid.UUID, set[uuid.UUID]] = {}
    if answer_ids:
        rows = await db.execute(
            select(MessageToolProvenance.message_id, MessageToolProvenance.tool_call_id).where(
                MessageToolProvenance.message_id.in_(list(answer_ids))
            )
        )
        for message_id, call_id in rows.all():
            found.setdefault(message_id, set()).add(call_id)
    return found


async def add(db: AsyncSession, message_id: uuid.UUID, call_ids: Iterable[uuid.UUID]) -> None:
    """Record calls behind an answer (the caller's transaction)."""
    ids = sorted(set(call_ids), key=str)
    if ids:
        await db.execute(
            insert(MessageToolProvenance)
            .values([{"message_id": message_id, "tool_call_id": c} for c in ids])
            .on_conflict_do_nothing()
        )


async def results(
    db: AsyncSession, call_ids: Iterable[uuid.UUID], provider_id: str
) -> dict[uuid.UUID, Result]:
    """The restrictions of each call, and whether ``provider_id`` may receive it, by the TLP
    policy and the locality as they are now."""
    ids = list(set(call_ids))
    if not ids:
        return {}
    # access: internal — restrictions of the results only, never a result
    rows = await db.execute(
        select(
            ToolCallRecord.id,
            ToolCallRecord.tool,
            ToolCallRecord.title,
            ToolCallRecord.result_tlp,
            ToolCallRecord.result_providers,
            or_(
                ToolCallRecord.result_tlp.is_(None),
                access.tlp_allows(provider_id, func.coalesce(ToolCallRecord.result_tlp, "")),
            ),
        ).where(ToolCallRecord.id.in_(ids))
    )
    return {
        call_id: Result(
            tool,
            title,
            tlp,
            None if providers is None else tuple(providers),
            bool(permitted) and (providers is None or provider_id in providers),
        )
        for call_id, tool, title, tlp, providers, permitted in rows.all()
    }
