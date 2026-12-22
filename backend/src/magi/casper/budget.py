"""Monthly provider budgets: the warning and the hard stop, checked before a turn.

``enforce`` runs before retrieval, in a transaction of its own: when the provider's
month-to-date cost (``magi.balthasar.costs``) reaches ``warn_at_percent`` of the limit,
the holders of ``providers.manage`` get one ``budget.warning`` per month (the month is
claimed on the budget row with a conditional update, so concurrent turns send one);
when it reaches the limit and ``hard_stop`` is on, ``BudgetExceeded`` is raised and the
turn is refused before anything is stored, searched or sent.

The hard stop counts, on top of the month-to-date cost (the usage ledger), the worst
case of the answers still streaming on the provider: each may still write
``chat_max_tokens`` output tokens at the current output price
(``costs.in_flight_worst_case``). How far the month can end above the limit is then
bounded by:

- the input tokens of the answers that were streaming when the last turn was let in
  (unknown until they close; at most the context budget each);
- turns let in concurrently, between this check and the moment their answer row
  exists (the check takes no lock): at most one answer each, normally a handful;
- answers on a model with no price, which cost 0 here and "unknown" in the reports;
- the model calls around the answers still running (summaries, suggestions, judged
  evaluation): they are short and have no row until they end.

The warning compares the month-to-date cost alone with ``warn_at_percent``.
"""

from datetime import datetime
from decimal import Decimal

from sqlalchemy import or_, update

from magi.balthasar import costs
from magi.balthasar.models import ProviderBudget
from magi.casper import instance_settings, notify
from magi.db import get_sessionmaker

CODE_BUDGET_EXCEEDED = "budget_exceeded"


class BudgetExceeded(Exception):
    def __init__(self, provider_id: str) -> None:
        super().__init__("The provider's monthly budget is exhausted")
        self.provider_id = provider_id


def _percent(spent: Decimal, limit: Decimal) -> int:
    if limit <= 0:
        return 100
    return int(spent * 100 / limit)


async def enforce(provider_id: str, now: datetime) -> None:
    """Send the monthly warning if due; raise ``BudgetExceeded`` on a hard stop."""
    async with get_sessionmaker()() as db:
        budget = await db.get(ProviderBudget, provider_id)
        if budget is None:
            return
        limit = Decimal(budget.monthly_limit)
        spent = await costs.month_to_date_cost(db, provider_id, now)
        month = costs.month_start(now).date()
        if spent * 100 >= limit * budget.warn_at_percent:
            claimed = (
                await db.execute(
                    update(ProviderBudget)
                    .where(
                        ProviderBudget.provider_id == provider_id,
                        or_(
                            ProviderBudget.warned_month.is_(None),
                            ProviderBudget.warned_month != month,
                        ),
                    )
                    # Not an edit of the budget: ``updated_at`` stays.
                    .values(warned_month=month, updated_at=ProviderBudget.updated_at)
                    .returning(ProviderBudget.provider_id)
                )
            ).first()
            if claimed is not None:
                await notify.budget_warning(
                    db,
                    provider_id=provider_id,
                    percent=_percent(spent, limit),
                    month=month.strftime("%Y-%m"),
                )
            await db.commit()
        if not budget.hard_stop:
            return
        in_flight = await costs.in_flight_worst_case(
            db, provider_id, now, instance_settings.effective().chat_max_tokens
        )
        if spent + in_flight >= limit:
            raise BudgetExceeded(provider_id)
