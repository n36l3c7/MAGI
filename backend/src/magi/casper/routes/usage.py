"""Usage and costs of saved answers, the prices they are costed with and the monthly
budgets of the providers.

Usage is numbers only: counts, tokens and costs grouped by day, provider, model or user.
No title, no text and no session id is ever returned. An answer belongs to the user who
asked the question it replies to. ``usage.read`` shows the whole instance, sessions the
caller cannot read included: that is what the permission means (and why nothing but
numbers is shown).

Cost is tokens times the price valid when the answer was made (``magi.balthasar.costs``);
an answer with no price costs "unknown", and so does every group and total containing one.
"""

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import String, cast, delete, func, literal, select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar import costs
from magi.balthasar.models import ModelPrice, ProviderBudget, ProviderRow, UsageEvent, UsagePurpose
from magi.casper import audit, instance_settings, permissions
from magi.casper.audit import AuditAction, AuditTarget
from magi.casper.deps import AuthContext, DbSession, api_error, hold_account, require, require_any
from magi.casper.models import User
from magi.casper.routes.common import MAX_WINDOW, check_window, date_window
from magi.casper.schemas import StrictModel

router = APIRouter(prefix="/usage", tags=["usage"])

# Any signed-in member: everyone sees their own usage.
Member = Annotated[AuthContext, Depends(require_any(*sorted(permissions.ALL_PERMISSIONS)))]
Reader = Annotated[AuthContext, Depends(require(permissions.USAGE_READ))]
Manager = Annotated[AuthContext, Depends(require(permissions.PROVIDERS_MANAGE))]
# Prices and budgets are read by whoever reads usage or manages providers.
Viewer = Annotated[
    AuthContext,
    Depends(require_any(permissions.USAGE_READ, permissions.PROVIDERS_MANAGE)),
]

CODE_UNKNOWN_PROVIDER = "unknown_provider"
CODE_DUPLICATE = "duplicate_entry"
PRICES_TARGET_ID = "prices"
BUDGETS_TARGET_ID = "budgets"

OwnGroup = Literal["day", "model", "purpose"]
AllGroup = Literal["day", "provider", "model", "user", "purpose"]
Purpose = Literal[
    "answer", "judge", "summary", "suggestions", "eval_answer", "model_check", "interrupted"
]
UNKNOWN_USER = "unknown"


class UsageTotals(BaseModel):
    # Answers to questions asked in sessions, and every model call (those, plus summaries,
    # suggestions and evaluation runs). Tokens and cost cover every call.
    answers: int
    calls: int
    input_tokens: int
    output_tokens: int
    cost: str | None


class UsageItem(UsageTotals):
    key: str
    label: str
    # By user only: the account was deleted.
    deleted: bool = False


class UsageOut(BaseModel):
    items: list[UsageItem]
    totals: UsageTotals
    currency: str


def _money(value: Decimal | None) -> str | None:
    return None if value is None else format(value, "f")


def _window(
    from_: str | None, to: str | None, now: datetime
) -> tuple[datetime | None, datetime | None]:
    """The requested bounds; the current UTC month when neither is given. A window
    longer than five years is refused (422 ``invalid_date``); an open side counts from
    ``now``: a lower bound alone covers up to now, an upper bound alone the five years
    before it."""
    since, until = date_window(from_, to)
    if since is None and until is None:
        since = costs.month_start(now)
        until = (
            since.replace(year=since.year + 1, month=1)
            if since.month == 12
            else since.replace(month=since.month + 1)
        )
    elif until is None:
        check_window(since, max(now, since))  # type: ignore[type-var]
    elif since is None:
        since = until - MAX_WINDOW if until.year > 6 else None
    return since, until


async def _report(
    db: AsyncSession,
    group: str,
    since: datetime | None,
    until: datetime | None,
    *,
    only_user: uuid.UUID | None = None,
    purpose: str | None = None,
) -> UsageOut:
    """Aggregates of the usage ledger (``usage_events``): deleting a session or a user
    never changes them. A deleted user's usage stays, under the name and id their account
    row keeps (``UNKNOWN_USER`` when there is no row)."""
    cost = costs.answer_cost()
    key: Any
    label: Any
    deleted: Any = literal(False)
    if group == "day":
        key = func.to_char(func.timezone("UTC", UsageEvent.created_at), "YYYY-MM-DD")
        label = key
    elif group == "model":
        key = UsageEvent.model
        label = key
    elif group == "purpose":
        key = UsageEvent.purpose
        label = key
    elif group == "provider":
        key = UsageEvent.provider_id
        label = func.coalesce(ProviderRow.display_name, key)
    else:
        key = func.coalesce(cast(UsageEvent.user_id, String), UNKNOWN_USER)
        label = func.coalesce(User.display_name, UNKNOWN_USER)
        deleted = User.deleted_at.is_not(None)
    stmt: Any = (
        select(
            key.label("key"),
            label.label("label"),
            func.count(UsageEvent.id).filter(UsageEvent.purpose == UsagePurpose.ANSWER.value),
            func.count(UsageEvent.id),
            func.coalesce(func.sum(func.coalesce(UsageEvent.input_tokens, 0)), 0),
            func.coalesce(func.sum(func.coalesce(UsageEvent.output_tokens, 0)), 0),
            func.sum(cost),
            func.count(UsageEvent.id).filter(cost.is_(None)),
            deleted.label("deleted"),
        )
        .select_from(UsageEvent)
        .group_by(key, label, *([deleted] if group == "user" else []))
    )
    if group == "provider":
        stmt = stmt.outerjoin(ProviderRow, ProviderRow.id == UsageEvent.provider_id)
    if group == "user":
        stmt = stmt.outerjoin(User, User.id == UsageEvent.user_id)
    if only_user is not None:
        stmt = stmt.where(UsageEvent.user_id == only_user)
    if purpose is not None:
        stmt = stmt.where(UsageEvent.purpose == purpose)
    if since is not None:
        stmt = stmt.where(UsageEvent.created_at >= since)
    if until is not None:
        stmt = stmt.where(UsageEvent.created_at < until)
    rows = (await db.execute(stmt.order_by(key))).all()
    items: list[UsageItem] = []
    for k, lab, answers, calls, tokens_in, tokens_out, total, unpriced, gone in rows:
        items.append(
            UsageItem(
                key=str(k),
                label=str(lab),
                deleted=gone,
                answers=int(answers),
                calls=int(calls),
                input_tokens=int(tokens_in),
                output_tokens=int(tokens_out),
                cost=None if unpriced else _money(Decimal(total or 0)),
            )
        )
    if group != "day":
        items.sort(key=lambda i: (-i.answers, -i.calls, i.key))
    complete = all(i.cost is not None for i in items)
    totals = UsageTotals(
        answers=sum(i.answers for i in items),
        calls=sum(i.calls for i in items),
        input_tokens=sum(i.input_tokens for i in items),
        output_tokens=sum(i.output_tokens for i in items),
        cost=_money(sum((Decimal(i.cost) for i in items if i.cost is not None), Decimal(0)))
        if complete
        else None,
    )
    return UsageOut(items=items, totals=totals, currency=instance_settings.effective().currency)


FromParam = Annotated[str | None, Query(alias="from", max_length=40)]
ToParam = Annotated[str | None, Query(max_length=40)]


@router.get("/me")
async def my_usage(
    ctx: Member,
    db: DbSession,
    from_: FromParam = None,
    to: ToParam = None,
    group: OwnGroup = "day",
    purpose: Purpose | None = None,
) -> UsageOut:
    since, until = _window(from_, to, ctx.now)
    return await _report(db, group, since, until, only_user=ctx.user.id, purpose=purpose)


@router.get("")
async def instance_usage(
    ctx: Reader,
    db: DbSession,
    from_: FromParam = None,
    to: ToParam = None,
    group: AllGroup = "day",
    purpose: Purpose | None = None,
) -> UsageOut:
    since, until = _window(from_, to, ctx.now)
    return await _report(db, group, since, until, purpose=purpose)


# --- prices -----------------------------------------------------------------------------

Price = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=4)]
Model = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class PriceIn(StrictModel):
    provider_id: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    model: Model
    input_per_million: Price
    output_per_million: Price


class PriceOut(BaseModel):
    """Prices are decimal strings (like usage costs): never a binary float."""

    provider_id: str
    model: str
    input_per_million: str
    output_per_million: str
    valid_from: datetime


class PricesOut(BaseModel):
    items: list[PriceOut]
    currency: str


async def _current_prices(db: AsyncSession, now: datetime) -> dict[tuple[str, str], ModelPrice]:
    """The row in force for each provider and model; an end marker (NULL prices) means
    no price."""
    rows = (
        (
            await db.execute(
                select(ModelPrice)
                .where(ModelPrice.valid_from <= now)
                .order_by(ModelPrice.provider_id, ModelPrice.model, ModelPrice.valid_from.desc())
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )
    latest: dict[tuple[str, str], ModelPrice] = {}
    for row in rows:  # newest first within a pair
        latest.setdefault((row.provider_id, row.model), row)
    return {
        pair: r
        for pair, r in latest.items()
        if r.input_per_million is not None and r.output_per_million is not None
    }


async def _prices_out(db: AsyncSession, now: datetime) -> PricesOut:
    current = await _current_prices(db, now)
    items = [
        PriceOut(
            provider_id=p,
            model=m,
            input_per_million=_text(row.input_per_million or Decimal(0)) or "0",
            output_per_million=_text(row.output_per_million or Decimal(0)) or "0",
            valid_from=row.valid_from,
        )
        for (p, m), row in sorted(current.items())
    ]
    return PricesOut(items=items, currency=instance_settings.effective().currency)


@router.get("/prices")
async def get_prices(ctx: Viewer, db: DbSession) -> PricesOut:
    return await _prices_out(db, ctx.now)


async def _known_providers(db: AsyncSession) -> set[str]:
    return set((await db.execute(select(ProviderRow.id))).scalars())


def _unknown_provider(provider_id: str) -> Exception:
    return api_error(422, CODE_UNKNOWN_PROVIDER, f"Unknown provider: {provider_id[:64]}")


def _text(value: Decimal | None, places: str = "0.0001") -> str | None:
    return None if value is None else format(Decimal(value).quantize(Decimal(places)), "f")


@router.put("/prices")
async def put_prices(body: list[PriceIn], ctx: Manager, db: DbSession) -> PricesOut:
    """Replace the price list. A changed price is a new row valid from now (the past
    keeps its price); a pair left out ends its price (an end marker row); unchanged
    pairs are not touched."""
    await hold_account(db, ctx)
    wanted: dict[tuple[str, str], PriceIn] = {}
    known = await _known_providers(db)
    for entry in body:
        if entry.provider_id not in known:
            raise _unknown_provider(entry.provider_id)
        pair = (entry.provider_id, entry.model)
        if pair in wanted:
            raise api_error(422, CODE_DUPLICATE, "A provider and model appear twice")
        wanted[pair] = entry
    now = ctx.now
    current = await _current_prices(db, now)
    changes: list[dict[str, Any]] = []

    async def write(pair: tuple[str, str], inp: Decimal | None, out: Decimal | None) -> None:
        latest = (
            await db.execute(
                select(ModelPrice)
                .where(ModelPrice.provider_id == pair[0], ModelPrice.model == pair[1])
                .order_by(ModelPrice.valid_from.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if latest is not None and latest.valid_from >= now:
            # Two edits at the same instant: the later one wins; nothing before ``now``
            # is ever rewritten.
            latest.input_per_million, latest.output_per_million = inp, out
            latest.created_by = ctx.user.id
            return
        db.add(
            ModelPrice(
                provider_id=pair[0],
                model=pair[1],
                input_per_million=inp,
                output_per_million=out,
                valid_from=now,
                created_by=ctx.user.id,
            )
        )

    for pair, entry in wanted.items():
        old = current.get(pair)
        if (
            old is not None
            and old.input_per_million == entry.input_per_million
            and old.output_per_million == entry.output_per_million
        ):
            continue
        await write(pair, entry.input_per_million, entry.output_per_million)
        changes.append(
            {
                "provider_id": pair[0],
                "model": pair[1],
                "before": None
                if old is None
                else {
                    "input_per_million": _text(old.input_per_million),
                    "output_per_million": _text(old.output_per_million),
                },
                "after": {
                    "input_per_million": _text(entry.input_per_million),
                    "output_per_million": _text(entry.output_per_million),
                },
            }
        )
    for pair, old in current.items():
        if pair in wanted:
            continue
        await write(pair, None, None)
        changes.append(
            {
                "provider_id": pair[0],
                "model": pair[1],
                "before": {
                    "input_per_million": _text(old.input_per_million),
                    "output_per_million": _text(old.output_per_million),
                },
                "after": None,
            }
        )
    if changes:
        audit.record(
            db, ctx.user, AuditAction.PRICES_UPDATED, AuditTarget.SETTINGS,
            PRICES_TARGET_ID, {"changes": changes}, at=now,
        )  # fmt: skip
    await db.flush()
    out = await _prices_out(db, now)
    await db.commit()
    return out


# --- budgets ----------------------------------------------------------------------------


class BudgetIn(StrictModel):
    provider_id: Annotated[str, StringConstraints(min_length=1, max_length=64)]
    monthly_limit: Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2)]
    warn_at_percent: Annotated[int, Field(ge=1, le=100)] = 80
    hard_stop: bool = False


class BudgetOut(BaseModel):
    """Money as decimal strings (like usage costs)."""

    provider_id: str
    monthly_limit: str
    warn_at_percent: int
    hard_stop: bool
    month_to_date: str


class BudgetsOut(BaseModel):
    items: list[BudgetOut]
    currency: str


async def _budgets_out(db: AsyncSession, now: datetime) -> BudgetsOut:
    rows = (
        (
            await db.execute(
                select(ProviderBudget)
                .order_by(ProviderBudget.provider_id)
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )
    spent = await costs.month_to_date_costs(db, now, [r.provider_id for r in rows])
    return BudgetsOut(
        items=[
            BudgetOut(
                provider_id=r.provider_id,
                monthly_limit=_text(r.monthly_limit, "0.01") or "0.00",
                warn_at_percent=r.warn_at_percent,
                hard_stop=r.hard_stop,
                month_to_date=_money(spent.get(r.provider_id, Decimal(0))) or "0",
            )
            for r in rows
        ],
        currency=instance_settings.effective().currency,
    )


def _budget_state(row: ProviderBudget | BudgetIn | None) -> dict[str, Any] | None:
    if row is None:
        return None
    return {
        "monthly_limit": _text(row.monthly_limit, "0.01"),
        "warn_at_percent": row.warn_at_percent,
        "hard_stop": bool(row.hard_stop),
    }


@router.get("/budgets")
async def get_budgets(ctx: Viewer, db: DbSession) -> BudgetsOut:
    return await _budgets_out(db, ctx.now)


@router.put("/budgets")
async def put_budgets(body: list[BudgetIn], ctx: Manager, db: DbSession) -> BudgetsOut:
    """Replace the budgets: a provider left out has its budget removed."""
    await hold_account(db, ctx)
    known = await _known_providers(db)
    wanted: dict[str, BudgetIn] = {}
    for entry in body:
        if entry.provider_id not in known:
            raise _unknown_provider(entry.provider_id)
        if entry.provider_id in wanted:
            raise api_error(422, CODE_DUPLICATE, "A provider appears twice")
        wanted[entry.provider_id] = entry
    existing = {
        r.provider_id: r
        for r in (await db.execute(select(ProviderBudget).with_for_update())).scalars()
    }
    changes: list[dict[str, Any]] = []
    for provider_id, entry in wanted.items():
        row = existing.get(provider_id)
        after = _budget_state(entry)
        before = _budget_state(row)
        if row is None:
            db.add(
                ProviderBudget(
                    provider_id=provider_id,
                    monthly_limit=entry.monthly_limit,
                    warn_at_percent=entry.warn_at_percent,
                    hard_stop=entry.hard_stop,
                    updated_by=ctx.user.id,
                )
            )
        elif before != after:
            row.monthly_limit = entry.monthly_limit
            row.warn_at_percent = entry.warn_at_percent
            row.hard_stop = entry.hard_stop
            row.updated_by = ctx.user.id
        else:
            continue
        changes.append({"provider_id": provider_id, "before": before, "after": after})
    for provider_id, row in existing.items():
        if provider_id not in wanted:
            changes.append(
                {"provider_id": provider_id, "before": _budget_state(row), "after": None}
            )
            await db.execute(
                delete(ProviderBudget).where(ProviderBudget.provider_id == provider_id)
            )
    if changes:
        audit.record(
            db, ctx.user, AuditAction.BUDGETS_UPDATED, AuditTarget.SETTINGS,
            BUDGETS_TARGET_ID, {"changes": changes}, at=ctx.now,
        )  # fmt: skip
    await db.flush()
    out = await _budgets_out(db, ctx.now)
    await db.commit()
    return out
