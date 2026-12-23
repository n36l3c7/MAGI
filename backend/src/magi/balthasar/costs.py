"""Cost of answers: tokens times the price valid when the answer was made.

Every number here comes from the usage ledger (``usage_events``), one row per model call
that reported tokens, appended when the answer closes. It has no foreign key to
messages or sessions: deleting a session or a user never lowers a cost, a report or a
month-to-date total.

Prices are versioned (``model_prices.valid_from``): the price of an answer is the row of
its provider and model with the latest ``valid_from`` not after the answer's
``created_at``. Adding a price never changes the cost of earlier answers. An answer with
no such row (or whose row is an end marker, NULL prices) has an unknown cost:
``answer_cost`` is NULL; month-to-date totals (budgets) count it as 0.

Months are calendar months in UTC.
"""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, literal, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased
from sqlalchemy.sql.elements import ColumnElement

from magi.balthasar.models import ModelCallInFlight, ModelPrice, UsageEvent
from magi.casper.models import Message, MessageStatus

TOKENS_PER_UNIT = 1_000_000


def answer_cost() -> ColumnElement[Decimal | None]:
    """SQL expression: the cost of a ``UsageEvent`` row (correlated to ``UsageEvent``) at
    the price valid when the answer was created; NULL when no price is known. Missing
    token counts count as 0."""
    return _cost_of(UsageEvent, UsageEvent.provider_id)


def _cost_of(row: Any, provider_id: Any) -> ColumnElement[Decimal | None]:
    price = aliased(ModelPrice)
    cost = (
        func.coalesce(row.input_tokens, 0) * price.input_per_million
        + func.coalesce(row.output_tokens, 0) * price.output_per_million
    ) / literal(TOKENS_PER_UNIT)
    return (
        select(cost)
        .where(
            price.provider_id == provider_id,
            price.model == row.model,
            price.valid_from <= row.created_at,
        )
        .order_by(price.valid_from.desc())
        .limit(1)
        .correlate(row)
        .scalar_subquery()
    )


async def message_costs(
    db: AsyncSession, message_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, Decimal]:
    """The cost of each answer itself (not of the calls around it), by the rule of
    ``answer_cost``. One without tokens or a known price is absent."""
    if not message_ids:
        return {}
    rows = await db.execute(
        select(Message.id, _cost_of(Message, Message.provider)).where(
            Message.id.in_(list(message_ids)),
            or_(Message.input_tokens.is_not(None), Message.output_tokens.is_not(None)),
        )
    )
    return {row[0]: Decimal(row[1]) for row in rows.all() if row[1] is not None}


def month_start(now: datetime) -> datetime:
    """Midnight UTC of the first day of ``now``'s month (UTC)."""
    utc = now.astimezone(UTC)
    return utc.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


async def month_to_date_costs(
    db: AsyncSession, now: datetime, provider_ids: list[str] | None = None
) -> dict[str, Decimal]:
    """Provider id -> cost of its answers from the start of ``now``'s month up to
    ``now`` (unknown prices count 0). Providers without answers are absent."""
    stmt = (
        select(UsageEvent.provider_id, func.sum(func.coalesce(answer_cost(), 0)))
        .where(UsageEvent.created_at >= month_start(now), UsageEvent.created_at <= now)
        .group_by(UsageEvent.provider_id)
    )
    if provider_ids is not None:
        stmt = stmt.where(UsageEvent.provider_id.in_(provider_ids))
    rows = (await db.execute(stmt)).all()
    return {str(provider): Decimal(total or 0) for provider, total in rows}


async def month_to_date_cost(db: AsyncSession, provider_id: str, now: datetime) -> Decimal:
    """Cost of the provider's answers this month so far (unknown prices count 0)."""
    return (await month_to_date_costs(db, now, [provider_id])).get(provider_id, Decimal(0))


async def in_flight_worst_case(
    db: AsyncSession, provider_id: str, now: datetime, max_tokens: int
) -> Decimal:
    """The most the provider's calls in flight can add to the ledger in output, whatever
    their purpose: the answers still streaming, ``max_tokens`` each, and the calls around
    them, each with its own limit, at the output price in force ``now`` for the model
    (unknown price: 0). Their input tokens are not known before they end."""

    def output_price(model: Any) -> ColumnElement[Decimal]:
        price = aliased(ModelPrice)
        found = (
            select(price.output_per_million)
            .where(price.provider_id == provider_id, price.model == model, price.valid_from <= now)
            .order_by(price.valid_from.desc())
            .limit(1)
            .scalar_subquery()
        )
        return func.coalesce(found, 0)

    answers = (
        select(func.sum(output_price(Message.model) * max_tokens))
        .where(
            Message.role == "assistant",
            Message.status == MessageStatus.STREAMING.value,
            Message.provider == provider_id,
        )
        .scalar_subquery()
    )
    around = (
        select(func.sum(output_price(ModelCallInFlight.model) * ModelCallInFlight.max_tokens))
        .where(
            ModelCallInFlight.provider_id == provider_id,
            ModelCallInFlight.expires_at > func.now(),
        )
        .scalar_subquery()
    )
    total = (
        await db.execute(select(func.coalesce(answers, 0) + func.coalesce(around, 0)))
    ).scalar_one()
    return Decimal(total) / TOKENS_PER_UNIT
