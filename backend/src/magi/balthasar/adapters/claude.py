"""Claude adapter on the official ``anthropic`` SDK (async streaming)."""

import logging
from collections.abc import AsyncIterator, Callable

import anthropic
import httpx2
from anthropic import AsyncAnthropic

from magi.balthasar.adapters._errors import kind_for_status, normalize_stop_reason, provider_error
from magi.balthasar.provider_config import ResolvedProvider
from magi.balthasar.types import (
    ChatRequest,
    Done,
    HealthStatus,
    ModelInfo,
    Provider,
    ProviderError,
    ProviderErrorKind,
    ProviderHealth,
    StreamEvent,
    TextDelta,
    Usage,
)

log = logging.getLogger(__name__)

KIND = "claude"
# The read timeout applies between received chunks of a stream.
TIMEOUT = anthropic.Timeout(connect=5.0, read=60.0, write=30.0, pool=10.0)
MAX_RETRIES = 1
MODELS_PAGE_SIZE = 100


_ERROR_TYPES: dict[str, ProviderErrorKind] = {
    "authentication_error": "auth",
    "permission_error": "auth",
    "rate_limit_error": "rate_limit",
    "overloaded_error": "unavailable",
    "api_error": "unavailable",
    "timeout_error": "unavailable",
    "invalid_request_error": "bad_request",
    "not_found_error": "bad_request",
}


def _kind_for_error_type(body: object) -> ProviderErrorKind:
    error = body.get("error") if isinstance(body, dict) else None
    error_type = error.get("type") if isinstance(error, dict) else None
    return _ERROR_TYPES.get(error_type, "unknown") if isinstance(error_type, str) else "unknown"


def map_error(exc: BaseException) -> ProviderError:
    """Translate an SDK exception; only its type and status code are used."""
    if isinstance(exc, ProviderError):
        return exc
    if isinstance(exc, anthropic.APIStatusError):
        if exc.status_code < 300:  # an ``error`` event inside a 200 stream
            return provider_error(_kind_for_error_type(exc.body))
        return provider_error(kind_for_status(exc.status_code))
    if isinstance(exc, anthropic.APIConnectionError):  # includes timeouts
        return provider_error("unavailable")
    return provider_error("unknown")


class ClaudeProvider:
    kind = KIND

    def __init__(
        self, config: ResolvedProvider, *, transport: httpx2.AsyncBaseTransport | None = None
    ) -> None:
        if config.api_key is None:
            raise ValueError("The Claude adapter needs an API key")
        # A stored base URL is ignored on purpose: the key only ever goes to Anthropic.
        # Redirects are not followed, so the key cannot be forwarded to another host.
        self._client = AsyncAnthropic(
            api_key=config.api_key.get_secret_value(),
            timeout=TIMEOUT,
            max_retries=MAX_RETRIES,
            http_client=anthropic.DefaultAsyncHttpxClient(
                follow_redirects=False, transport=transport
            ),
        )

    async def list_models(self) -> list[ModelInfo]:
        models: list[ModelInfo] = []
        try:
            async for m in self._client.models.list(limit=MODELS_PAGE_SIZE):
                models.append(
                    ModelInfo(
                        id=m.id,
                        display_name=m.display_name or m.id,
                        context_window=m.max_input_tokens,
                    )
                )
        except Exception as exc:
            log.info("Claude model listing failed: %s", type(exc).__name__)
            raise map_error(exc) from None
        return models

    async def stream(self, request: ChatRequest) -> AsyncIterator[StreamEvent]:
        params: dict[str, object] = {
            "model": request.model,
            "max_tokens": request.max_tokens,
            "messages": [{"role": m.role, "content": m.content} for m in request.messages],
        }
        if request.system:
            params["system"] = request.system
        if request.temperature is not None:
            # Not a named parameter of the current SDK (some models reject it), so it
            # travels in the body, and only when the request asks for it.
            params["extra_body"] = {"temperature": request.temperature}

        input_tokens: int | None = None
        output_tokens: int | None = None
        stop_reason: str | None = None
        try:
            raw = await self._client.messages.create(stream=True, **params)  # type: ignore[call-overload]
            async with raw:
                async for event in raw:
                    if event.type == "message_start":
                        input_tokens = event.message.usage.input_tokens
                        output_tokens = event.message.usage.output_tokens
                    elif event.type == "content_block_delta":
                        if event.delta.type == "text_delta" and event.delta.text:
                            yield TextDelta(event.delta.text)
                    elif event.type == "message_delta":
                        stop_reason = event.delta.stop_reason
                        if event.usage.output_tokens is not None:
                            output_tokens = event.usage.output_tokens
                        if event.usage.input_tokens is not None:
                            input_tokens = event.usage.input_tokens
        except Exception as exc:
            log.info("Claude stream failed: %s", type(exc).__name__)
            raise map_error(exc) from None
        if input_tokens is not None or output_tokens is not None:
            yield Usage(input_tokens, output_tokens)
        yield Done(normalize_stop_reason(stop_reason))

    async def health(self) -> ProviderHealth:
        try:
            await self._client.models.list(limit=1)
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
        return ClaudeProvider(config, transport=transport)

    return build
