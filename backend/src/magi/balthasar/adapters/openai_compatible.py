"""Adapter for OpenAI-compatible chat endpoints (Ollama, and later OpenAI itself)."""

import logging
from collections.abc import AsyncIterator, Callable
from urllib.parse import urlsplit, urlunsplit

import httpx2
import openai
from openai import AsyncOpenAI

from magi.balthasar.adapters._errors import kind_for_status, normalize_stop_reason, provider_error
from magi.balthasar.provider_config import ResolvedProvider
from magi.balthasar.types import (
    ChatRequest,
    Done,
    HealthStatus,
    ModelInfo,
    Provider,
    ProviderError,
    ProviderHealth,
    StreamEvent,
    TextDelta,
    Usage,
)

log = logging.getLogger(__name__)

KIND = "openai_compatible"
# The SDK requires a key even for servers that ignore it (Ollama).
PLACEHOLDER_KEY = "not-needed"  # noqa: S105
# Local models can take a while to load before the first token.
TIMEOUT = openai.Timeout(connect=5.0, read=120.0, write=30.0, pool=10.0)
MAX_RETRIES = 1


def normalize_base_url(url: str) -> str:
    """Add ``/v1`` when the configured URL has no path (``http://host:11434``)."""
    parts = urlsplit(url.strip())
    if parts.path in ("", "/"):
        parts = parts._replace(path="/v1")
    return urlunsplit(parts)


def map_error(exc: BaseException) -> ProviderError:
    """Translate an SDK exception; only its type and status code are used."""
    if isinstance(exc, ProviderError):
        return exc
    if isinstance(exc, openai.APIStatusError):
        return provider_error(kind_for_status(exc.status_code))
    if isinstance(exc, openai.APIConnectionError):  # includes timeouts
        return provider_error("unavailable")
    return provider_error("unknown")


class OpenAICompatibleProvider:
    """Reusable for any server speaking the chat completions API.

    A subclass or factory may change ``kind``, the default base URL and the name of
    the token-limit parameter.
    """

    kind = KIND
    default_base_url: str | None = None
    max_tokens_param = "max_tokens"

    def __init__(
        self, config: ResolvedProvider, *, transport: httpx2.AsyncBaseTransport | None = None
    ) -> None:
        base_url = config.base_url.get_secret_value() if config.base_url else self.default_base_url
        self._client = AsyncOpenAI(
            api_key=config.api_key.get_secret_value() if config.api_key else PLACEHOLDER_KEY,
            base_url=normalize_base_url(base_url) if base_url else None,
            timeout=TIMEOUT,
            max_retries=MAX_RETRIES,
            # Redirects are not followed, so a key cannot be forwarded to another host.
            http_client=openai.DefaultAsyncHttpxClient(follow_redirects=False, transport=transport),
        )

    async def list_models(self) -> list[ModelInfo]:
        try:
            return [ModelInfo(id=m.id, display_name=m.id) async for m in self._client.models.list()]
        except Exception as exc:
            log.info("Model listing failed: %s", type(exc).__name__)
            raise map_error(exc) from None

    async def stream(self, request: ChatRequest) -> AsyncIterator[StreamEvent]:
        messages: list[dict[str, str]] = []
        if request.system:
            messages.append({"role": "system", "content": request.system})
        messages.extend({"role": m.role, "content": m.content} for m in request.messages)
        params: dict[str, object] = {
            "model": request.model,
            "messages": messages,
            self.max_tokens_param: request.max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if request.temperature is not None:
            params["temperature"] = request.temperature

        usage: Usage | None = None
        finish_reason: str | None = None
        try:
            raw = await self._client.chat.completions.create(**params)  # type: ignore[call-overload]
            async with raw:
                async for chunk in raw:
                    if chunk.usage is not None:
                        usage = Usage(chunk.usage.prompt_tokens, chunk.usage.completion_tokens)
                    for choice in chunk.choices:
                        if choice.delta.content:
                            yield TextDelta(choice.delta.content)
                        if choice.finish_reason:
                            finish_reason = choice.finish_reason
        except Exception as exc:
            log.info("Stream failed: %s", type(exc).__name__)
            raise map_error(exc) from None
        if usage is not None:
            yield usage
        yield Done(normalize_stop_reason(finish_reason))

    async def health(self) -> ProviderHealth:
        try:
            await self._client.models.list()
        except Exception as exc:
            error = map_error(exc)
            level: HealthStatus = "degraded" if error.kind == "rate_limit" else "down"
            return ProviderHealth(level, error.message)
        return ProviderHealth("ok", "")

    async def aclose(self) -> None:
        await self._client.close()


def factory(
    transport: httpx2.AsyncBaseTransport | None = None,
) -> Callable[[ResolvedProvider], Provider]:
    """A registry factory; ``transport`` lets tests serve canned responses."""

    def build(config: ResolvedProvider) -> Provider:
        return OpenAICompatibleProvider(config, transport=transport)

    return build
