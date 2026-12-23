"""What the adapters share about tool calling."""

import json
import re
from typing import Any

from magi.balthasar.types import TOOLS_UNSUPPORTED, ProviderError, ToolCall

# Prefix of the ids made up for calls a provider sent without one.
SYNTHETIC_ID = "magi_call_"

# How providers and local servers (Ollama, vLLM, llama.cpp) say they cannot use tools.
_REFUSAL = re.compile(
    r"does not support (tools|tool use|function)"
    r"|tool choice requires"
    r"|tools? (param |parameter )?(is |are )?not supported"
    r"|tools param requires"
    r"|function calling is not (enabled|supported)",
    re.IGNORECASE,
)


def tool_call(call_id: str, name: str, raw: str) -> ToolCall:
    """A complete call from the arguments as the model wrote them."""
    if not raw.strip():
        return ToolCall(call_id, name, {})
    try:
        arguments: Any = json.loads(raw)
    except (ValueError, RecursionError):
        arguments = None
    if not isinstance(arguments, dict):
        return ToolCall(call_id, name, {}, raw)
    return ToolCall(call_id, name, arguments)


def final_stop_reason(stop_reason: str | None, calls: int, offered: bool) -> str | None:
    """ "tool_use" exactly when there are calls to answer. An answer cut short or
    filtered keeps its reason, so that its calls are not run."""
    if calls and stop_reason not in ("max_tokens", "content_filter"):
        return "tool_use"
    if offered and not calls and stop_reason == "tool_use":
        return "other"  # a malformed or unexpected call: nothing to run
    return stop_reason


def refusal_of_tools(detail: object) -> ProviderError | None:
    """The error to raise when ``detail`` (from the provider, only matched here and never
    copied) says that tools cannot be used."""
    if _REFUSAL.search(str(detail)) is None:
        return None
    return ProviderError("bad_request", "The model does not support tools", TOOLS_UNSUPPORTED)
