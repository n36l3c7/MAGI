"""Thinking budgets for the models that take one instead of a reasoning level."""

from typing import Final

from magi.balthasar.types import ReasoningLevel

# The smallest budget the models that need one accept.
MIN_THINKING_BUDGET: Final = 1024
# What a budget always leaves of ``max_tokens`` to the answer itself.
MIN_ANSWER_TOKENS: Final = 256
_PERCENT: Final = {"low": 25, "medium": 50, "high": 75}


def thinking_budget(level: ReasoningLevel, max_tokens: int) -> int | None:
    """The part of ``max_tokens`` for thinking at ``level``; None when it cannot hold both
    the smallest budget and an answer."""
    wanted = max(MIN_THINKING_BUDGET, max_tokens * _PERCENT.get(level, 0) // 100)
    budget = min(wanted, max_tokens - MIN_ANSWER_TOKENS)
    return budget if budget >= MIN_THINKING_BUDGET else None
