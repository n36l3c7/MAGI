"""Shared failure classification for the SDK-based adapters.

The messages are fixed strings: nothing from the provider's response, request or
exception text is ever copied into a ``ProviderError``.
"""

from magi.balthasar.types import ProviderError, ProviderErrorKind

_MESSAGES: dict[ProviderErrorKind, str] = {
    "auth": "The provider rejected the credentials",
    "rate_limit": "The provider rate limit was reached",
    "unavailable": "The provider is unreachable or overloaded",
    "bad_request": "The provider rejected the request",
    "unknown": "The provider request failed",
}


def kind_for_status(status_code: int) -> ProviderErrorKind:
    if status_code in (401, 403):
        return "auth"
    if status_code == 429:
        return "rate_limit"
    if status_code in (400, 404, 413, 422):
        return "bad_request"
    # Redirects are never followed (a key must not travel to another host).
    if status_code in (408, 409) or 300 <= status_code < 400 or status_code >= 500:
        return "unavailable"
    return "unknown"


def provider_error(kind: ProviderErrorKind) -> ProviderError:
    return ProviderError(kind, _MESSAGES[kind])


STOP_REASONS = frozenset(
    {"end_turn", "max_tokens", "stop_sequence", "content_filter", "tool_use", "other"}
)
_STOP_REASON_ALIASES = {
    "stop": "end_turn",
    "length": "max_tokens",
    "tool_calls": "tool_use",
    "function_call": "tool_use",
}


def normalize_stop_reason(raw: str | None) -> str | None:
    """Map a provider's stop reason onto the short list MAGI stores and shows."""
    if raw is None:
        return None
    value = _STOP_REASON_ALIASES.get(raw, raw)
    return value if value in STOP_REASONS else "other"
