"""Adapter for OpenAI-compatible chat endpoints (Ollama and similar servers).

The official OpenAI adapter reuses this class with a fixed base URL.
"""

import base64
import dataclasses
import json
import logging
import uuid
from collections.abc import AsyncIterator, Callable
from typing import Any, Final
from urllib.parse import urlsplit, urlunsplit

import anyio
import httpx2
import openai
from openai import AsyncOpenAI

from magi.balthasar.adapters._errors import kind_for_status, normalize_stop_reason, provider_error
from magi.balthasar.adapters._reasoning import ReasoningStripper
from magi.balthasar.adapters._tools import (
    SYNTHETIC_ID,
    final_stop_reason,
    refusal_of_tools,
    tool_call,
)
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
    ReasoningLevel,
    StreamEvent,
    TextDelta,
    TextReset,
    ToolCall,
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
# Asking a local server what each of its models can do (Ollama): all of it together, and
# how many at a time.
SHOW_SECONDS: Final = 3.0
SHOW_AT_ONCE: Final = 4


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


def to_messages(message: ChatMessage) -> list[dict[str, object]]:
    """One message of the conversation; each tool result is a message of its own."""
    if message.tool_calls:
        return [
            {
                "role": "assistant",
                "content": message.content or None,
                "tool_calls": [
                    {
                        "id": c.id,
                        "type": "function",
                        "function": {"name": c.name, "arguments": json.dumps(c.arguments)},
                    }
                    for c in message.tool_calls
                ],
            }
        ]
    if not message.tool_results:
        return [{"role": message.role, "content": to_content(message)}]
    # There is no error flag in this API: the text says it.
    out: list[dict[str, object]] = [
        {
            "role": "tool",
            "tool_call_id": r.call_id,
            "content": f"Error: {r.content}" if r.is_error else r.content,
        }
        for r in message.tool_results
    ]
    if message.content or message.images:
        out.append({"role": message.role, "content": to_content(message)})
    return out


class _Calls:
    """The tool calls of one answer, put together from their fragments."""

    def __init__(self) -> None:
        self._calls: list[dict[str, str]] = []
        self._by_index: dict[object, dict[str, str]] = {}

    def add(self, fragment: Any) -> None:
        call = self._by_index.get(fragment.index)
        # Some servers give every call the same index: a new id is a new call.
        if call is None or (fragment.id and call["id"] and fragment.id != call["id"]):
            call = {"id": "", "name": "", "arguments": ""}
            self._calls.append(call)
            self._by_index[fragment.index] = call
        if fragment.id:
            call["id"] = fragment.id
        if fragment.function is not None:
            if fragment.function.name:
                call["name"] = fragment.function.name
            if fragment.function.arguments:
                call["arguments"] += fragment.function.arguments

    def finish(self) -> list[ToolCall]:
        out: list[ToolCall] = []
        seen: set[str] = set()
        for call in self._calls:
            call_id = call["id"]
            if not call_id or call_id in seen:
                call_id = f"{SYNTHETIC_ID}{uuid.uuid4().hex}"
            seen.add(call_id)
            out.append(tool_call(call_id, call["name"], call["arguments"]))
        return out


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

    @staticmethod
    def tool_support(model_id: str) -> bool | None:
        return None  # local servers do not say, and it depends on the model

    def __init__(
        self, config: ResolvedProvider, *, transport: httpx2.AsyncBaseTransport | None = None
    ) -> None:
        # Only for local servers: the hosted OpenAI API does not offer the setting.
        self._strip_reasoning = config.strip_reasoning and config.kind == KIND
        base_url = config.base_url.get_secret_value() if config.base_url else self.default_base_url
        root = normalize_base_url(base_url).rstrip("/") if base_url else ""
        # Ollama's own API sits beside the compatible one.
        self._show_url = (
            f"{root.removesuffix('/v1')}/api/show"
            if self.kind == KIND and root.endswith("/v1")
            else None
        )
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
            models = [
                ModelInfo(id=m.id, display_name=m.id, tools=self.tool_support(m.id))
                async for m in self._client.models.list()
                if self.accepts_model(m.id)
            ]
        except Exception as exc:
            log.info("Model listing failed: %s", type(exc).__name__)
            raise map_error(exc) from None
        return await self._declared_tools(models)

    async def _declared_tools(self, models: list[ModelInfo]) -> list[ModelInfo]:
        """The models with what the server declares about tools (Ollama ``/api/show``).
        A server without that endpoint, or too slow, leaves them undeclared."""
        url = self._show_url
        if url is None or not models:
            return models
        declared: dict[str, bool] = {}
        limit = anyio.Semaphore(SHOW_AT_ONCE)

        async def show(model_id: str) -> bool:
            """Whether the server has the endpoint."""
            async with limit:
                try:
                    answer: Any = await self._client.post(
                        url, cast_to=object, body={"model": model_id}, options={"max_retries": 0}
                    )
                except Exception as exc:
                    log.debug("Model capabilities unavailable: %s", type(exc).__name__)
                    return False
            capabilities = answer.get("capabilities") if isinstance(answer, dict) else None
            if isinstance(capabilities, list):
                declared[model_id] = "tools" in capabilities
            return True

        with anyio.move_on_after(SHOW_SECONDS):
            # One first: a server that does not know the endpoint is asked once.
            if await show(models[0].id):
                async with anyio.create_task_group() as tg:
                    for model in models[1:]:
                        tg.start_soon(show, model.id)
        return [dataclasses.replace(m, tools=declared.get(m.id, m.tools)) for m in models]

    async def stream(self, request: ChatRequest) -> AsyncIterator[StreamEvent]:
        messages: list[dict[str, object]] = []
        if request.system:
            messages.append({"role": "system", "content": request.system})
        for message in request.messages:
            messages.extend(to_messages(message))
        params: dict[str, object] = {
            "model": request.model,
            "messages": messages,
            self.max_tokens_param: request.max_tokens,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        if request.temperature is not None:
            params["temperature"] = request.temperature
        # Local servers may ignore ``tool_choice``, so "none" leaves the tools out there.
        if request.tools and not (self.kind == KIND and request.tool_choice == "none"):
            params["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": dict(t.parameters),
                    },
                }
                for t in request.tools
            ]
            params["tool_choice"] = request.tool_choice

        calls = _Calls()
        usage: Usage | None = None
        finish_reason: str | None = None
        # Reasoning text is never passed on: a server asked to reason is always filtered.
        local_reasoning = request.reasoning != "off" and self.kind == KIND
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
                        if request.tools:
                            for fragment in choice.delta.tool_calls or []:
                                calls.add(fragment)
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
            if "tools" in params and isinstance(exc, openai.APIStatusError):
                if exc.status_code in (400, 422):
                    if (refused := refusal_of_tools(exc.body)) is not None:
                        raise refused from None
            raise map_error(exc) from None
        if stripper is not None and (tail := stripper.finish()):
            yield TextDelta(tail)
        made = calls.finish()
        for call in made:
            yield call
        if usage is not None:
            yield usage
        yield Done(
            final_stop_reason(normalize_stop_reason(finish_reason), len(made), bool(request.tools))
        )

    async def _open(self, params: dict[str, object], reasoning: ReasoningLevel = "off") -> Any:
        """Open the stream. Newer hosted reasoning models refuse tools on this API unless
        reasoning is switched off: they are then asked again that way."""
        try:
            return await self._open_as_asked(params, reasoning)
        except openai.BadRequestError as exc:
            if (
                self.kind == KIND
                or "tools" not in params
                or "reasoning_effort" not in str(exc.body)
            ):
                raise
        return await self._client.chat.completions.create(**params, **NO_REASONING)  # type: ignore[call-overload]

    async def _open_as_asked(self, params: dict[str, object], reasoning: ReasoningLevel) -> Any:
        """Open the stream. With ``reasoning`` ask for that effort; else with ``strip_reasoning``
        ask for none. On a rejection (400 or 422) ask again without the option."""
        option: dict[str, str]
        if reasoning != "off":
            option = {"reasoning_effort": reasoning}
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
