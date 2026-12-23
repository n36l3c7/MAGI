"""Adapter for OpenAI-compatible chat endpoints (Ollama and similar servers).

The official OpenAI adapter reuses this class with a fixed base URL.
"""

import base64
import logging
from collections.abc import AsyncIterator, Callable
from typing import Any, Final
from urllib.parse import urlsplit, urlunsplit

import httpx2
import openai
from openai import AsyncOpenAI

from magi.balthasar.adapters._errors import kind_for_status, normalize_stop_reason, provider_error
from magi.balthasar.adapters._reasoning import ReasoningStripper
from magi.balthasar.provider_config import ResolvedProvider
from magi.balthasar.types import (
    ChatMessage,
    ChatRequest,
    Done,
    HealthStatus,
    ModelInfo,
    Provider,
    ProviderError,
    ProviderHealth,
    StreamEvent,
    TextDelta,
    TextReset,
    Usage,
)

log = logging.getLogger(__name__)

KIND = "openai_compatible"
# The SDK requires a key even for servers that ignore it (Ollama).
PLACEHOLDER_KEY = "not-needed"  # noqa: S105
# Local models can take a while to load before the first token.
TIMEOUT = openai.Timeout(connect=5.0, read=120.0, write=30.0, pool=10.0)
MAX_RETRIES = 1
# Asks servers that support it (Ollama) not to think at all: without it some reasoning
# models answer with an unopened reasoning block. Servers that reject it get the request
# again without it.
NO_REASONING = {"reasoning_effort": "none"}
# A value every reasoning model of the hosted API accepts.
REASONING: Final = {"reasoning_effort": "high"}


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


def to_content(message: ChatMessage) -> str | list[dict[str, object]]:
    """The images first, then the text. ``detail`` bounds what an image costs (see
    ``magi.balthasar.images``)."""
    if not message.images:
        return message.content
    parts: list[dict[str, object]] = []
    for image in message.images:
        data = base64.b64encode(image.data).decode("ascii")
        parts.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:{image.media_type};base64,{data}", "detail": "high"},
            }
        )
    return [*parts, {"type": "text", "text": message.content}]


class OpenAICompatibleProvider:
    """Reusable for any server speaking the chat completions API.

    A subclass may change ``kind``, the default base URL, the name of the token-limit
    parameter and which listed models are offered.

    Model reasoning is never passed on: ``<think>`` blocks are removed from the text
    (unless the ``strip_reasoning`` setting is off), and the separate reasoning fields
    some servers send (``reasoning_content``, ``reasoning``) are never read.
    """

    kind = KIND
    default_base_url: str | None = None
    max_tokens_param = "max_tokens"

    @staticmethod
    def accepts_model(model_id: str) -> bool:
        return True

    def __init__(
        self, config: ResolvedProvider, *, transport: httpx2.AsyncBaseTransport | None = None
    ) -> None:
        # Only for local servers: the hosted OpenAI API does not offer the setting.
        self._strip_reasoning = config.strip_reasoning and config.kind == KIND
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
            return [
                ModelInfo(id=m.id, display_name=m.id)
                async for m in self._client.models.list()
                if self.accepts_model(m.id)
            ]
        except Exception as exc:
            log.info("Model listing failed: %s", type(exc).__name__)
            raise map_error(exc) from None

    async def stream(self, request: ChatRequest) -> AsyncIterator[StreamEvent]:
        messages: list[dict[str, object]] = []
        if request.system:
            messages.append({"role": "system", "content": request.system})
        messages.extend({"role": m.role, "content": to_content(m)} for m in request.messages)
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
        # Reasoning text is never passed on: a server asked to reason is always filtered.
        local_reasoning = request.reasoning and self.kind == KIND
        stripper = ReasoningStripper() if self._strip_reasoning or local_reasoning else None
        try:
            raw = await self._open(params, request.reasoning)
            async with raw:
                async for chunk in raw:
                    if chunk.usage is not None:
                        details = chunk.usage.completion_tokens_details
                        usage = Usage(
                            chunk.usage.prompt_tokens,
                            chunk.usage.completion_tokens,
                            details.reasoning_tokens if details else None,
                        )
                    for choice in chunk.choices:
                        if choice.delta.content:
                            if stripper is None:
                                yield TextDelta(choice.delta.content)
                                continue
                            fed = stripper.feed(choice.delta.content)
                            if fed.reset:
                                yield TextReset()
                            if fed.text:
                                yield TextDelta(fed.text)
                        if choice.finish_reason:
                            finish_reason = choice.finish_reason
        except Exception as exc:
            log.info("Stream failed: %s", type(exc).__name__)
            raise map_error(exc) from None
        if stripper is not None and (tail := stripper.finish()):
            yield TextDelta(tail)
        if usage is not None:
            yield usage
        yield Done(normalize_stop_reason(finish_reason))

    async def _open(self, params: dict[str, object], reasoning: bool = False) -> Any:
        """Open the stream. With ``reasoning`` ask for it; else with ``strip_reasoning``
        ask for none. On a rejection (400 or 422) ask again without the option."""
        if reasoning:
            option = REASONING
        elif self._strip_reasoning:
            option = NO_REASONING
        else:
            return await self._client.chat.completions.create(**params)  # type: ignore[call-overload]
        try:
            return await self._client.chat.completions.create(**params, **option)  # type: ignore[call-overload]
        except openai.APIStatusError as exc:
            if exc.status_code not in (400, 422):
                raise
        return await self._client.chat.completions.create(**params)  # type: ignore[call-overload]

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
