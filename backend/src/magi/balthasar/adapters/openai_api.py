"""OpenAI adapter: the OpenAI-compatible adapter pointed at the official API.

The base URL is fixed. A base URL stored on the provider is ignored on purpose, so the
key can only ever go to OpenAI.
"""

import dataclasses
from collections.abc import Callable

import httpx2

from magi.balthasar.adapters.openai_compatible import OpenAICompatibleProvider
from magi.balthasar.provider_config import ResolvedProvider
from magi.balthasar.types import Provider

KIND = "openai"
BASE_URL = "https://api.openai.com/v1"

# The models endpoint lists everything the account can use. Chat models are recognised
# by family prefix; anything that is not a text chat model is left out.
_CHAT_PREFIXES = ("gpt-", "chatgpt-", "o1", "o3", "o4", "o5")
_NOT_CHAT = (
    "audio",
    "realtime",
    "transcribe",
    "tts",
    "whisper",
    "image",
    "embedding",
    "moderation",
    "dall-e",
    "instruct",
    "search",
    "computer-use",
    "codex",
    "deep-research",
)


# Chat models that do not take function tools.
_NO_TOOLS = ("chatgpt-", "o1-mini", "o1-preview")


def is_chat_model(model_id: str) -> bool:
    name = model_id.lower()
    return name.startswith(_CHAT_PREFIXES) and not any(word in name for word in _NOT_CHAT)


class OpenAIProvider(OpenAICompatibleProvider):
    kind = KIND
    default_base_url = BASE_URL
    # ``max_tokens`` is deprecated and rejected by the newer model families.
    max_tokens_param = "max_completion_tokens"

    def __init__(
        self, config: ResolvedProvider, *, transport: httpx2.AsyncBaseTransport | None = None
    ) -> None:
        if config.api_key is None:
            raise ValueError("The OpenAI adapter needs an API key")
        super().__init__(dataclasses.replace(config, base_url=None), transport=transport)

    @staticmethod
    def accepts_model(model_id: str) -> bool:
        return is_chat_model(model_id)

    @staticmethod
    def tool_support(model_id: str) -> bool | None:
        # The listing says nothing: every chat model but a few old ones takes tools.
        return not model_id.lower().startswith(_NO_TOOLS)


def factory(
    transport: httpx2.AsyncBaseTransport | None = None,
) -> Callable[[ResolvedProvider], Provider]:
    """A registry factory; ``transport`` lets tests serve canned responses."""

    def build(config: ResolvedProvider) -> Provider:
        return OpenAIProvider(config, transport=transport)

    return build
