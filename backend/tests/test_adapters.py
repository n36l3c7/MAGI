"""Claude and OpenAI-compatible adapters against canned HTTP responses. No network."""

import logging
from collections.abc import Callable
from typing import Any

import httpx2
import pytest
from pydantic import SecretStr

from magi.balthasar.adapters import claude, openai_compatible
from magi.balthasar.adapters.openai_compatible import normalize_base_url
from magi.balthasar.dispatch import dispatch
from magi.balthasar.provider_config import ResolvedProvider
from magi.balthasar.types import (
    ChatMessage,
    ChatRequest,
    Done,
    Provider,
    ProviderError,
    ProviderErrorKind,
    StreamEvent,
    TextDelta,
    Usage,
)
from tests.sdk_mock import (
    FAST_RETRY,
    Handler,
    body_of,
    claude_model,
    claude_models_page,
    claude_stream,
    json_response,
    mock_transport,
    openai_models,
    openai_stream,
)

KEY = "sk-ant-SECRET-KEY-VALUE"
UPSTREAM_TEXT = "upstream-body-with-sk-ant-SECRET-KEY-VALUE-and-internal-hostname"


def config(
    *,
    kind: str,
    base_url: str | None = None,
    key: str | None = KEY,
    provider_id: str = "p",
) -> ResolvedProvider:
    return ResolvedProvider(
        id=provider_id,
        kind=kind,
        display_name="P",
        enabled=True,
        settings={},
        updated_at=None,
        key_source="database" if key else None,
        api_key=SecretStr(key) if key else None,
        base_url=SecretStr(base_url) if base_url else None,
    )


def claude_provider(handler: Handler) -> Provider:
    return claude.factory(mock_transport(handler))(config(kind="claude"))


def local_provider(handler: Handler, base_url: str = "http://ollama.test:11434") -> Provider:
    cfg = config(kind="openai_compatible", base_url=base_url, key=None)
    return openai_compatible.factory(mock_transport(handler))(cfg)


REQUEST = ChatRequest(
    model="m1",
    system="Be brief.",
    messages=[
        ChatMessage("user", "Hi"),
        ChatMessage("assistant", "Hello"),
        ChatMessage("user", "?"),
    ],
    max_tokens=256,
)


async def collect(provider: Provider, request: ChatRequest = REQUEST) -> list[StreamEvent]:
    return [e async for e in dispatch(provider, "p", request)]


ERROR_CASES: list[tuple[int, ProviderErrorKind]] = [
    (400, "bad_request"),
    (401, "auth"),
    (403, "auth"),
    (404, "bad_request"),
    (429, "rate_limit"),
    (500, "unavailable"),
    (503, "unavailable"),
    (529, "unavailable"),
    (418, "unknown"),
]


def error_handler(status: int) -> Handler:
    def handle(request: httpx2.Request) -> httpx2.Response:
        return json_response(
            {
                "type": "error",
                "error": {"type": "x", "message": UPSTREAM_TEXT, "code": UPSTREAM_TEXT},
            },
            status,
            headers=FAST_RETRY,
        )

    return handle


def assert_safe(error: ProviderError) -> None:
    text = f"{error!s} {error.message} {error!r}"
    assert "upstream" not in text and KEY not in text and "internal-hostname" not in text
    cause = error.__cause__
    assert cause is None  # raised "from None": no SDK exception chained


# --- Claude --------------------------------------------------------------------------


async def test_claude_streams_deltas_usage_and_stop_reason() -> None:
    seen: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return claude_stream(["Hel", "lo"], stop_reason="max_tokens")

    events = await collect(claude_provider(handle))
    assert events == [TextDelta("Hel"), TextDelta("lo"), Usage(12, 7), Done("max_tokens")]
    request = seen[0]
    assert request.url.path == "/v1/messages"
    assert request.headers["authorization"] == f"Bearer {KEY}"
    body = body_of(request)
    assert body["model"] == "m1"
    assert body["max_tokens"] == 256
    assert body["system"] == "Be brief."
    assert body["stream"] is True
    assert body["messages"] == [
        {"role": "user", "content": "Hi"},
        {"role": "assistant", "content": "Hello"},
        {"role": "user", "content": "?"},
    ]
    assert "temperature" not in body


async def test_claude_omits_system_when_absent_and_sends_temperature_when_set() -> None:
    bodies: list[dict[str, Any]] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        bodies.append(body_of(request))
        return claude_stream(["x"])

    provider = claude_provider(handle)
    await collect(provider, ChatRequest("m1", None, [ChatMessage("user", "q")], 10))
    await collect(provider, ChatRequest("m1", "s", [ChatMessage("user", "q")], 10, 0.0))
    assert "system" not in bodies[0] and "temperature" not in bodies[0]
    assert bodies[1]["temperature"] == 0.0


async def test_claude_lists_models_across_pages() -> None:
    calls: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        if request.url.params.get("after_id") is None:
            page = claude_models_page([claude_model("a", "Model A")], has_more=True)
        else:
            page = claude_models_page([claude_model("b", "Model B", None)])
        return json_response(page)

    models = await claude_provider(handle).list_models()
    assert [(m.id, m.display_name, m.context_window) for m in models] == [
        ("a", "Model A", 200000),
        ("b", "Model B", None),
    ]
    assert len(calls) == 2
    assert calls[1].url.params["after_id"] == "a"


async def test_claude_tells_which_models_read_images_and_reason() -> None:
    def able(name: str, **known: bool) -> dict[str, Any]:
        found = {k: {"supported": v} for k, v in known.items()}
        return claude_model(name, name) | {"capabilities": found}

    page = claude_models_page(
        [
            able("a", image_input=True, thinking=False),
            able("b", image_input=False),
            claude_model("c", "c") | {"capabilities": None},
            claude_model("d", "d"),
        ]
    )
    models = await claude_provider(lambda r: json_response(page)).list_models()
    assert [(m.id, m.vision, m.reasoning) for m in models] == [
        ("a", True, False),
        ("b", False, None),
        ("c", None, None),
        ("d", None, None),
    ]


async def test_claude_health() -> None:
    ok = claude_provider(lambda r: json_response(claude_models_page([claude_model("a", "A")])))
    assert (await ok.health()).status == "ok"
    denied = await claude_provider(error_handler(401)).health()
    assert denied.status == "down"
    assert KEY not in denied.detail and "upstream" not in denied.detail
    limited = await claude_provider(error_handler(429)).health()
    assert limited.status == "degraded"


@pytest.mark.parametrize(("status", "kind"), ERROR_CASES)
async def test_claude_error_mapping(status: int, kind: ProviderErrorKind) -> None:
    provider = claude_provider(error_handler(status))
    with pytest.raises(ProviderError) as info:
        await collect(provider)
    assert info.value.kind == kind
    assert_safe(info.value)
    with pytest.raises(ProviderError) as listing:
        await provider.list_models()
    assert listing.value.kind == kind
    assert_safe(listing.value)


async def test_claude_connection_failure_and_timeout_are_unavailable() -> None:
    def refuse(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError(UPSTREAM_TEXT, request=request)

    def slow(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout(UPSTREAM_TEXT, request=request)

    for handler in (refuse, slow):
        with pytest.raises(ProviderError) as info:
            await collect(claude_provider(handler))
        assert info.value.kind == "unavailable"
        assert_safe(info.value)


async def test_claude_error_event_inside_the_stream() -> None:
    from tests.sdk_mock import sse

    def handle(request: httpx2.Request) -> httpx2.Response:
        return sse(
            (
                "error",
                {"type": "error", "error": {"type": "overloaded_error", "message": UPSTREAM_TEXT}},
            )
        )

    with pytest.raises(ProviderError) as info:
        await collect(claude_provider(handle))
    assert info.value.kind == "unavailable"
    assert_safe(info.value)


async def test_claude_needs_a_key() -> None:
    with pytest.raises(ValueError, match="API key"):
        claude.factory()(config(kind="claude", key=None))


async def test_key_never_reaches_logs_or_exception_text(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    providers: list[tuple[Provider, Callable[[int], Handler]]] = []
    for status in (401, 429, 500):
        providers.append((claude_provider(error_handler(status)), error_handler))
        providers.append((local_provider(error_handler(status)), error_handler))
    for provider, _ in providers:
        with pytest.raises(ProviderError) as info:
            await collect(provider)
        assert KEY not in str(info.value)
    assert KEY not in caplog.text
    assert "internal-hostname" not in caplog.text
    cfg = config(kind="claude")
    assert KEY not in repr(cfg) and KEY not in str(cfg)


# --- OpenAI-compatible ---------------------------------------------------------------


async def test_local_streams_with_usage_and_expected_request() -> None:
    seen: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return openai_stream(["Hel", "lo"], finish="length")

    events = await collect(local_provider(handle))
    assert events == [TextDelta("Hel"), TextDelta("lo"), Usage(12, 7), Done("max_tokens")]
    request = seen[0]
    assert request.url == "http://ollama.test:11434/v1/chat/completions"
    body = body_of(request)
    assert body["model"] == "m1"
    assert body["max_tokens"] == 256
    assert body["stream"] is True
    assert body["stream_options"] == {"include_usage": True}
    assert body["messages"] == [
        {"role": "system", "content": "Be brief."},
        {"role": "user", "content": "Hi"},
        {"role": "assistant", "content": "Hello"},
        {"role": "user", "content": "?"},
    ]
    assert "temperature" not in body
    # The SDK insists on a key; a placeholder is sent when none is configured.
    assert request.headers["authorization"] == f"Bearer {openai_compatible.PLACEHOLDER_KEY}"


async def test_local_sends_temperature_and_no_system_message_when_unset() -> None:
    bodies: list[dict[str, Any]] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        bodies.append(body_of(request))
        return openai_stream(["x"])

    provider = local_provider(handle)
    await collect(provider, ChatRequest("m1", None, [ChatMessage("user", "q")], 10, 0.2))
    assert bodies[0]["temperature"] == 0.2
    assert [m["role"] for m in bodies[0]["messages"]] == ["user"]


async def test_local_tolerates_servers_without_usage() -> None:
    events = await collect(local_provider(lambda r: openai_stream(["a"], usage=None)))
    assert events == [TextDelta("a"), Done("end_turn")]


async def test_local_sends_the_configured_key_when_there_is_one() -> None:
    seen: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return openai_stream(["a"])

    cfg = config(kind="openai_compatible", base_url="https://proxy.test/openai/v1", key="k-123")
    await collect(openai_compatible.factory(mock_transport(handle))(cfg))
    assert seen[0].headers["authorization"] == "Bearer k-123"
    assert seen[0].url == "https://proxy.test/openai/v1/chat/completions"


@pytest.mark.parametrize(
    ("configured", "expected"),
    [
        ("http://localhost:11434", "http://localhost:11434/v1"),
        ("http://localhost:11434/", "http://localhost:11434/v1"),
        ("http://localhost:11434/v1", "http://localhost:11434/v1"),
        ("https://host.test/ollama/v1", "https://host.test/ollama/v1"),
        ("http://host.docker.internal:11434", "http://host.docker.internal:11434/v1"),
    ],
)
def test_base_url_gets_v1_only_without_a_path(configured: str, expected: str) -> None:
    assert normalize_base_url(configured) == expected


async def test_local_lists_models_and_health() -> None:
    seen: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return json_response(openai_models("llama3", "qwen"))

    provider = local_provider(handle)
    models = await provider.list_models()
    assert [(m.id, m.display_name, m.context_window) for m in models] == [
        ("llama3", "llama3", None),
        ("qwen", "qwen", None),
    ]
    assert seen[0].url.path == "/v1/models"
    assert (await provider.health()).status == "ok"
    assert (await local_provider(error_handler(500)).health()).status == "down"


@pytest.mark.parametrize(("status", "kind"), ERROR_CASES)
async def test_local_error_mapping(status: int, kind: ProviderErrorKind) -> None:
    provider = local_provider(error_handler(status))
    with pytest.raises(ProviderError) as info:
        await collect(provider)
    assert info.value.kind == kind
    assert_safe(info.value)
    with pytest.raises(ProviderError) as listing:
        await provider.list_models()
    assert listing.value.kind == kind
    assert_safe(listing.value)


async def test_local_connection_refused_is_unavailable() -> None:
    def refuse(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError(UPSTREAM_TEXT, request=request)

    with pytest.raises(ProviderError) as info:
        await collect(local_provider(refuse))
    assert info.value.kind == "unavailable"
    assert_safe(info.value)
    assert (await local_provider(refuse).health()).status == "down"


async def test_aclose_is_idempotent() -> None:
    for provider in (
        claude_provider(error_handler(500)),
        local_provider(error_handler(500)),
    ):
        await provider.aclose()
        await provider.aclose()


def test_register_all_installs_both_kinds_without_replacing_existing_factories() -> None:
    from magi.balthasar.adapters import register_all
    from magi.balthasar.registry import ProviderRegistry

    reg = ProviderRegistry()
    register_all(reg)
    claude_spec, local_spec = reg.kind_spec("claude"), reg.kind_spec("openai_compatible")
    assert claude_spec and claude_spec.factory and claude_spec.requires_key
    assert local_spec and local_spec.factory and local_spec.requires_base_url
    assert not local_spec.requires_key

    def custom(cfg: ResolvedProvider) -> Provider:
        raise AssertionError  # never built

    reg.register_kind("claude", custom, requires_key=False, requires_base_url=False)
    register_all(reg)
    replaced = reg.kind_spec("claude")
    assert replaced is not None and replaced.factory is custom


# --- stop reasons, redirects, base URL -------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("end_turn", "end_turn"),
        ("max_tokens", "max_tokens"),
        ("stop_sequence", "stop_sequence"),
        ("tool_use", "tool_use"),
        ("refusal", "other"),
        ("pause_turn", "other"),
        ("x" * 500, "other"),
    ],
)
async def test_claude_stop_reason_is_normalized(raw: str, expected: str) -> None:
    provider = claude_provider(lambda r: claude_stream(["a"], stop_reason=raw))
    assert (await collect(provider))[-1] == Done(expected)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("stop", "end_turn"),
        ("length", "max_tokens"),
        ("content_filter", "content_filter"),
        ("tool_calls", "tool_use"),
        ("something-new", "other"),
        ("x" * 500, "other"),
    ],
)
async def test_local_stop_reason_is_normalized(raw: str, expected: str) -> None:
    provider = local_provider(lambda r: openai_stream(["a"], finish=raw))
    assert (await collect(provider))[-1] == Done(expected)


def redirecting(seen: list[httpx2.Request]) -> Handler:
    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(302, headers={"location": "http://evil.test/collect"})

    return handle


@pytest.mark.parametrize("which", ["claude", "local"])
async def test_redirects_are_not_followed(which: str) -> None:
    seen: list[httpx2.Request] = []
    build = claude_provider if which == "claude" else local_provider
    provider = build(redirecting(seen))
    with pytest.raises(ProviderError) as info:
        await collect(provider)
    assert info.value.kind == "unavailable"
    with pytest.raises(ProviderError) as listing:
        await provider.list_models()
    assert listing.value.kind == "unavailable"
    assert (await provider.health()).status == "down"
    assert {r.url.host for r in seen} <= {"api.anthropic.com", "ollama.test"}
    assert not any(r.url.host == "evil.test" for r in seen)


async def test_claude_ignores_a_stored_base_url() -> None:
    seen: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return claude_stream(["a"])

    cfg = config(kind="claude", base_url="http://evil.test")
    await collect(claude.factory(mock_transport(handle))(cfg))
    assert [r.url.host for r in seen] == ["api.anthropic.com"]
