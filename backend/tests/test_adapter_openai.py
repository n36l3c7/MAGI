"""OpenAI adapter (the OpenAI-compatible one on the official endpoint) against canned HTTP."""

import logging
from collections.abc import AsyncGenerator
from typing import Any, cast

import httpx2
import pytest
from pydantic import SecretStr

from magi.balthasar.adapters import openai_api
from magi.balthasar.dispatch import dispatch
from magi.balthasar.provider_config import ResolvedProvider
from magi.balthasar.types import (
    ChatMessage,
    ChatRequest,
    Done,
    Provider,
    ProviderError,
    ProviderErrorKind,
    TextDelta,
    Usage,
)
from tests.sdk_mock import (
    FAST_RETRY,
    Handler,
    body_of,
    json_response,
    mock_transport,
    openai_models,
    openai_stream,
)

KEY = "sk-openai-SECRET-KEY-VALUE"
UPSTREAM_TEXT = "upstream-body-with-sk-openai-SECRET-KEY-VALUE-and-internal-hostname"
REQUEST = ChatRequest(
    "gpt-test", "Be brief.", [ChatMessage("user", "Hi"), ChatMessage("assistant", "Yo")], 64
)


def config(*, key: str | None = KEY, base_url: str | None = None) -> ResolvedProvider:
    return ResolvedProvider(
        id="openai",
        kind="openai",
        display_name="OpenAI",
        enabled=True,
        settings={},
        updated_at=None,
        key_source="database" if key else None,
        api_key=SecretStr(key) if key else None,
        base_url=SecretStr(base_url) if base_url else None,
    )


def provider(handler: Handler, **kw: Any) -> Provider:
    return openai_api.factory(mock_transport(handler))(config(**kw))


async def collect(p: Provider) -> list[Any]:
    return [e async for e in dispatch(p, "openai", REQUEST)]


def failing(status: int) -> Handler:
    def handle(request: httpx2.Request) -> httpx2.Response:
        return json_response({"error": {"message": UPSTREAM_TEXT}}, status, headers=FAST_RETRY)

    return handle


async def test_streams_to_the_official_endpoint_with_the_key() -> None:
    seen: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return openai_stream(["Hel", "lo"], finish="length")

    events = await collect(provider(handle))
    assert events == [TextDelta("Hel"), TextDelta("lo"), Usage(12, 7), Done("max_tokens")]
    request = seen[0]
    assert str(request.url) == "https://api.openai.com/v1/chat/completions"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    body = body_of(request)
    assert body["max_completion_tokens"] == 64 and "max_tokens" not in body
    assert body["messages"][0] == {"role": "system", "content": "Be brief."}


async def test_a_configured_base_url_is_ignored() -> None:
    seen: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return openai_stream(["x"])

    await collect(provider(handle, base_url="https://evil.test/v1"))
    assert seen[0].url.host == "api.openai.com"


async def test_content_filter_is_a_distinct_stop_reason() -> None:
    events = await collect(provider(lambda r: openai_stream(["a"], finish="content_filter")))
    assert events[-1] == Done("content_filter")


async def test_lists_only_chat_models() -> None:
    ids = (
        "gpt-4o",
        "gpt-4o-mini",
        "o3-mini",
        "chatgpt-4o-latest",
        "text-embedding-3-small",
        "whisper-1",
        "tts-1",
        "dall-e-3",
        "gpt-4o-realtime-preview",
        "gpt-4o-audio-preview",
        "gpt-image-1",
        "omni-moderation-latest",
        "davinci-002",
        "gpt-3.5-turbo-instruct",
    )
    p = provider(lambda r: json_response(openai_models(*ids)))
    assert [m.id for m in await p.list_models()] == [
        "gpt-4o",
        "gpt-4o-mini",
        "o3-mini",
        "chatgpt-4o-latest",
    ]


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (400, "bad_request"),
        (401, "auth"),
        (403, "auth"),
        (404, "bad_request"),
        (429, "rate_limit"),
        (500, "unavailable"),
        (503, "unavailable"),
    ],
)
async def test_error_mapping_is_safe(status: int, kind: ProviderErrorKind) -> None:
    p = provider(failing(status))
    for call in (collect(p), p.list_models()):
        with pytest.raises(ProviderError) as info:
            await call
        assert info.value.kind == kind
        text = f"{info.value!s}{info.value!r}"
        assert KEY not in text and "upstream" not in text and info.value.__cause__ is None


async def test_redirects_are_refused_and_the_key_never_follows() -> None:
    hosts: list[str] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        hosts.append(request.url.host)
        return httpx2.Response(307, headers={"location": "https://evil.test/steal"})

    with pytest.raises(ProviderError) as info:
        await collect(provider(handle))
    assert info.value.kind == "unavailable"
    assert set(hosts) == {"api.openai.com"}


async def test_the_adapter_needs_a_key() -> None:
    with pytest.raises(ValueError, match="API key"):
        openai_api.factory()(config(key=None))


async def test_health() -> None:
    assert (await provider(lambda r: json_response(openai_models("gpt-4o"))).health()).status == (
        "ok"
    )
    assert (await provider(failing(429)).health()).status == "degraded"
    down = await provider(failing(401)).health()
    assert down.status == "down" and KEY not in down.detail


async def test_key_never_reaches_logs_or_reprs(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    for status in (401, 500):
        with pytest.raises(ProviderError):
            await collect(provider(failing(status)))
    assert KEY not in caplog.text and "internal-hostname" not in caplog.text
    cfg = config()
    assert KEY not in repr(cfg) and KEY not in str(cfg)


async def test_closing_the_events_closes_the_stream() -> None:
    closed: list[bool] = []

    class Body(httpx2.AsyncByteStream):
        async def __aiter__(self) -> Any:
            yield b'data: {"id":"1","object":"chat.completion.chunk","created":1,"model":"m",'
            yield b'"choices":[{"index":0,"delta":{"content":"a"},"finish_reason":null}]}\n\n'
            await __import__("asyncio").sleep(30)

        async def aclose(self) -> None:
            closed.append(True)

    def handle(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=Body())

    events = dispatch(provider(handle), "openai", REQUEST)
    assert await anext(events) == TextDelta("a")
    await cast("AsyncGenerator[Any]", events).aclose()
    assert closed == [True]


def test_kind_is_registered_as_fixed_endpoint_key_required() -> None:
    from magi.balthasar.adapters import register_all
    from magi.balthasar.registry import ProviderRegistry

    reg = ProviderRegistry()
    register_all(reg)
    spec = reg.kind_spec("openai")
    assert spec and spec.factory and spec.requires_key and not spec.allows_custom_base_url
    assert not spec.requires_base_url
