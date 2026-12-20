"""Session history sent to the model, under a token budget."""

import math
from collections.abc import Callable, Sequence
from typing import Protocol

from magi.balthasar.types import ChatMessage

TokenEstimator = Callable[[str], int]


def estimate_tokens(text: str) -> int:
    """Rough estimate: four characters per token."""
    return math.ceil(len(text) / 4)


class StoredMessage(Protocol):
    @property
    def role(self) -> str: ...

    @property
    def content(self) -> str: ...

    @property
    def status(self) -> str: ...


def build_history(
    previous: Sequence[StoredMessage],
    question: str,
    *,
    budget: int,
    system: str | None = None,
    estimate: TokenEstimator = estimate_tokens,
) -> list[ChatMessage]:
    """Previous ``complete`` turns plus the new question, oldest dropped first.

    Only answered exchanges are kept: a user message whose answer failed or was
    cancelled is dropped, so roles always alternate and the list starts with a
    user message. The new question is always included, even over budget.
    """
    pairs: list[tuple[str, str]] = []
    pending_user: str | None = None
    for message in previous:
        complete = message.status == "complete"
        if message.role == "user":
            # A newer question replaces an earlier unanswered one.
            pending_user = message.content if complete else None
        elif message.role == "assistant":
            # An answer belongs to the question right before it; a failed or
            # cancelled answer leaves that question unanswered.
            if complete and pending_user is not None:
                pairs.append((pending_user, message.content))
            pending_user = None

    used = estimate(question) + (estimate(system) if system else 0)
    kept: list[tuple[str, str]] = []
    for user_text, assistant_text in reversed(pairs):
        cost = estimate(user_text) + estimate(assistant_text)
        if used + cost > budget:
            break
        used += cost
        kept.append((user_text, assistant_text))
    kept.reverse()

    history: list[ChatMessage] = []
    for user_text, assistant_text in kept:
        history.append(ChatMessage(role="user", content=user_text))
        history.append(ChatMessage(role="assistant", content=assistant_text))
    history.append(ChatMessage(role="user", content=question))
    return history
