"""Gemini adapter (Vertex AI, ``google-genai``) against canned HTTP. No network."""

import asyncio
import json
import logging
from collections.abc import AsyncGenerator, Iterator
from dataclasses import replace
from typing import Any, cast
from unittest.mock import MagicMock

import google.auth as google_auth_module
import httpx2
import pytest
from google.auth.credentials import Credentials
from pydantic import SecretStr

from magi.balthasar.adapters import gemini
from magi.balthasar.dispatch import dispatch
from magi.balthasar.provider_config import ResolvedProvider
from magi.balthasar.types import (
    TOOLS_UNSUPPORTED,
    ChatMessage,
    ChatRequest,
    Done,
    Provider,
    ProviderError,
    ProviderErrorKind,
    ReasoningLevel,
    TextDelta,
    ToolSpec,
    Usage,
)
from tests.sdk_mock import (
    Handler,
    body_of,
    gemini_chunk,
    gemini_models,
    gemini_stream,
    json_response,
    mock_transport,
)
from tests.service_account import SECRET_MARKER, service_account_json

UPSTREAM_TEXT = "upstream-body-with-internal-hostname"
REQUEST = ChatRequest(
    "gemini-test",
    "Be brief.",
    [ChatMessage("user", "Hi"), ChatMessage("assistant", "Yo"), ChatMessage("user", "?")],
    64,
)


class FakeCredentials(Credentials):
    """A valid, unexpired token: the SDK never tries to refresh it."""

    def __init__(self) -> None:
        super().__init__()  # type: ignore[no-untyped-call]
        self.token = "fake-access-token"  # noqa: S105

    def refresh(self, request: object) -> None:  # pragma: no cover - never expected
        raise AssertionError("no refresh expected")


@pytest.fixture(autouse=True)
def fast_retries(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(gemini, "RETRY_INITIAL_DELAY", 0.001)
    monkeypatch.setattr(gemini, "RETRY_MAX_DELAY", 0.002)
    yield


def config(
    *,
    project: str | None = "my-project",
    location: str | None = "europe-west4",
    key: str | None = None,
    use_adc: bool = True,
) -> ResolvedProvider:
    return ResolvedProvider(
        id="gemini",
        kind="gemini",
        display_name="Gemini",
        enabled=True,
        settings={"use_adc": True} if use_adc else {},
        updated_at=None,
        key_source="database" if key else None,
        api_key=SecretStr(key) if key else None,
        project=project,
        location=location,
    )


def provider(handler: Handler, cfg: ResolvedProvider | None = None) -> Provider:
    return gemini.factory(mock_transport(handler), FakeCredentials())(cfg or config())


async def collect(p: Provider, request: ChatRequest = REQUEST) -> list[Any]:
    return [e async for e in dispatch(p, "gemini", request)]


def failing(status: int) -> Handler:
    def handle(request: httpx2.Request) -> httpx2.Response:
        payload = {"error": {"code": status, "message": UPSTREAM_TEXT, "status": "X"}}
        return json_response(payload, status)

    return handle


# --- streaming ----------------------------------------------------------------------------


async def test_streams_text_usage_and_stop_reason_through_vertex() -> None:
    seen: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return gemini_stream(
            gemini_chunk("Hel"),
            gemini_chunk(
                "lo",
                finish="MAX_TOKENS",
                usage={"promptTokenCount": 11, "candidatesTokenCount": 4, "thoughtsTokenCount": 3},
            ),
        )

    events = await collect(provider(handle))
    assert events == [TextDelta("Hel"), TextDelta("lo"), Usage(11, 7, 3), Done("max_tokens")]
    request = seen[0]
    assert request.method == "POST"
    assert request.url.host == "europe-west4-aiplatform.googleapis.com"
    assert request.url.path == (
        "/v1beta1/projects/my-project/locations/europe-west4/publishers/google/models/"
        "gemini-test:streamGenerateContent"
    )
    assert request.headers["authorization"] == "Bearer fake-access-token"
    body = body_of(request)
    assert body["systemInstruction"]["parts"] == [{"text": "Be brief."}]
    assert [c["role"] for c in body["contents"]] == ["user", "model", "user"]
    assert body["generationConfig"]["maxOutputTokens"] == 64
    assert "temperature" not in body["generationConfig"]


async def test_temperature_is_sent_only_when_set_and_system_only_when_present() -> None:
    bodies: list[dict[str, Any]] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        bodies.append(body_of(request))
        return gemini_stream(gemini_chunk("x", finish="STOP"))

    p = provider(handle)
    await collect(p, ChatRequest("m", None, [ChatMessage("user", "q")], 10, 0.0))
    assert "systemInstruction" not in bodies[0]
    assert bodies[0]["generationConfig"]["temperature"] == 0.0


async def test_consecutive_turns_of_one_role_are_merged() -> None:
    bodies: list[dict[str, Any]] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        bodies.append(body_of(request))
        return gemini_stream(gemini_chunk("x", finish="STOP"))

    msgs = [ChatMessage("user", "a"), ChatMessage("user", "b"), ChatMessage("assistant", "c")]
    await collect(provider(handle), ChatRequest("m", None, msgs, 10))
    assert bodies[0]["contents"] == [
        {"role": "user", "parts": [{"text": "a\n\nb"}]},
        {"role": "model", "parts": [{"text": "c"}]},
    ]


async def test_thought_parts_are_never_part_of_the_answer() -> None:
    def handle(request: httpx2.Request) -> httpx2.Response:
        return gemini_stream(
            gemini_chunk(None, thought="secret chain of thought"),
            gemini_chunk("Answer", finish="STOP"),
        )

    events = await collect(provider(handle))
    assert [e for e in events if isinstance(e, TextDelta)] == [TextDelta("Answer")]
    assert "secret" not in repr(events)


@pytest.mark.parametrize(
    ("finish", "expected"),
    [
        ("STOP", "end_turn"),
        ("MAX_TOKENS", "max_tokens"),
        ("SAFETY", "content_filter"),
        ("RECITATION", "content_filter"),
        ("PROHIBITED_CONTENT", "content_filter"),
        ("BLOCKLIST", "content_filter"),
        ("SPII", "content_filter"),
        ("OTHER", "other"),
        ("MALFORMED_FUNCTION_CALL", "tool_use"),
    ],
)
async def test_finish_reasons_are_normalized(finish: str, expected: str) -> None:
    events = await collect(provider(lambda r: gemini_stream(gemini_chunk("x", finish=finish))))
    assert events[-1] == Done(expected)


async def test_a_blocked_prompt_ends_as_content_filter() -> None:
    events = await collect(provider(lambda r: gemini_stream(gemini_chunk(block_reason="SAFETY"))))
    assert events == [Done("content_filter")]


async def test_a_safety_stop_without_text_still_finishes() -> None:
    events = await collect(provider(lambda r: gemini_stream(gemini_chunk(None, finish="SAFETY"))))
    assert events == [Done("content_filter")]


# --- models and health ----------------------------------------------------------------------


async def test_lists_gemini_chat_models_and_calls_the_listing_endpoint() -> None:
    seen: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return json_response(
            gemini_models(
                ("gemini-a", "Gemini A", None),
                ("gemini-embedding-001", "Embedding", None),
                ("gemini-a-tts", "TTS", None),
                ("imagen-4", "Imagen", None),
            )
        )

    models = await provider(handle).list_models()
    assert [(m.id, m.display_name) for m in models] == [("gemini-a", "Gemini A")]
    assert seen[0].method == "GET"
    assert seen[0].url.path == "/v1beta1/publishers/google/models"


async def test_health_ok_and_failure_levels() -> None:
    ok = provider(lambda r: json_response(gemini_models(("gemini-a", "A", None))))
    assert (await ok.health()).status == "ok"
    assert (await provider(failing(429)).health()).status == "degraded"
    denied = await provider(failing(403)).health()
    assert denied.status == "down" and "upstream" not in denied.detail


# --- errors -----------------------------------------------------------------------------------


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
        assert "upstream" not in text and "internal-hostname" not in text
        assert info.value.__cause__ is None


async def test_connection_failure_and_timeout_are_unavailable() -> None:
    def refuse(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError(UPSTREAM_TEXT, request=request)

    def slow(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ReadTimeout(UPSTREAM_TEXT, request=request)

    for handler in (refuse, slow):
        with pytest.raises(ProviderError) as info:
            await collect(provider(handler))
        assert info.value.kind == "unavailable"
        assert UPSTREAM_TEXT not in str(info.value)


async def test_credential_failures_are_auth_errors() -> None:
    from google.auth import exceptions as auth_exceptions

    class Broken(FakeCredentials):
        def __init__(self) -> None:
            super().__init__()
            self.token = None

        def refresh(self, request: object) -> None:
            raise auth_exceptions.RefreshError(UPSTREAM_TEXT)  # type: ignore[no-untyped-call]

    p = gemini.factory(mock_transport(failing(200)), Broken())(config())
    with pytest.raises(ProviderError) as info:
        await collect(p)
    assert info.value.kind == "auth"
    assert UPSTREAM_TEXT not in str(info.value)


# --- destination and redirects ------------------------------------------------------------------


async def test_redirects_are_refused_and_the_token_never_follows() -> None:
    hosts: list[str] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        hosts.append(request.url.host)
        return httpx2.Response(307, headers={"location": "https://evil.test/steal"})

    with pytest.raises(ProviderError) as info:
        await collect(provider(handle))
    assert info.value.kind == "unavailable"
    assert set(hosts) == {"europe-west4-aiplatform.googleapis.com"}


@pytest.mark.parametrize(
    ("location", "host"),
    [
        ("global", "aiplatform.googleapis.com"),
        ("us", "aiplatform.us.rep.googleapis.com"),
        ("eu", "aiplatform.eu.rep.googleapis.com"),
        ("us-central1", "us-central1-aiplatform.googleapis.com"),
    ],
)
async def test_the_endpoint_comes_from_the_location_only(location: str, host: str) -> None:
    hosts: list[str] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        hosts.append(request.url.host)
        return gemini_stream(gemini_chunk("x", finish="STOP"))

    await collect(provider(handle, config(location=location)))
    assert hosts == [host]


async def test_environment_cannot_redirect_the_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GOOGLE_VERTEX_BASE_URL", "https://evil.test/")
    monkeypatch.setenv("GOOGLE_API_KEY", "env-api-key")
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "other-project")
    monkeypatch.setenv("GOOGLE_CLOUD_LOCATION", "asia-east1")
    seen: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return gemini_stream(gemini_chunk("x", finish="STOP"))

    await collect(provider(handle))
    assert seen[0].url.host == "europe-west4-aiplatform.googleapis.com"
    assert "/projects/my-project/" in seen[0].url.path
    assert "x-goog-api-key" not in seen[0].headers


@pytest.mark.parametrize("project", [None, "", "Bad Project", "x"])
def test_an_invalid_project_is_refused(project: str | None) -> None:
    with pytest.raises(ValueError, match="project"):
        gemini.factory()(config(project=project))


@pytest.mark.parametrize("location", [None, "", "evil.test/x", "a b", "U"])
def test_an_invalid_location_is_refused(location: str | None) -> None:
    with pytest.raises(ValueError, match="location"):
        gemini.factory()(config(location=location))


def test_credentials_are_required() -> None:
    with pytest.raises(ValueError, match="credentials"):
        gemini.factory()(config(use_adc=False))


# --- service account -----------------------------------------------------------------------------


async def test_a_stored_service_account_builds_signing_credentials() -> None:
    info = service_account_json()
    p = gemini.factory(mock_transport(failing(200)))(config(key=info, use_adc=False))
    assert isinstance(p, gemini.GeminiProvider)
    assert p._client is not None
    creds: Any = p._client._api_client._credentials  # the SDK holds what we handed it
    assert creds.service_account_email == json.loads(info)["client_email"]
    assert creds.requires_scopes is False
    assert SECRET_MARKER not in repr(config(key=info))


async def test_secret_never_reaches_logs_or_errors(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    info = service_account_json()
    for status in (401, 500):
        p = gemini.factory(mock_transport(failing(status)), FakeCredentials())(
            config(key=info, use_adc=False)
        )
        with pytest.raises(ProviderError) as err:
            await collect(p)
        assert SECRET_MARKER not in f"{err.value!s}{err.value!r}"
    assert SECRET_MARKER not in caplog.text and "internal-hostname" not in caplog.text


# --- cancellation ------------------------------------------------------------------------


async def test_closing_the_events_closes_the_stream() -> None:
    closed: list[bool] = []

    class Body(httpx2.AsyncByteStream):
        async def __aiter__(self) -> Any:
            yield f"data: {json.dumps(gemini_chunk('a'))}\r\n\r\n".encode()
            await asyncio.sleep(30)

        async def aclose(self) -> None:
            closed.append(True)

    def handle(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, headers={"content-type": "text/event-stream"}, stream=Body())

    p = provider(handle)
    events = dispatch(p, "gemini", REQUEST)
    assert await anext(events) == TextDelta("a")
    await cast("AsyncGenerator[Any]", events).aclose()
    assert closed == [True]  # closed at once, not whenever the garbage collector runs
    assert p_http_streams(p) == {}


async def test_aclose_is_idempotent() -> None:
    p = provider(failing(500))
    await p.aclose()
    await p.aclose()


def p_http_streams(p: Provider) -> dict[str, Any]:
    assert isinstance(p, gemini.GeminiProvider)
    return dict(p._http.open_streams)


async def test_the_private_stream_header_never_leaves() -> None:
    seen: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return gemini_stream(gemini_chunk("x", finish="STOP"))

    await collect(provider(handle))
    assert gemini.STREAM_HEADER not in seen[0].headers


def test_kind_is_registered_with_project_and_adc() -> None:
    from magi.balthasar.adapters import register_all
    from magi.balthasar.registry import ProviderRegistry

    reg = ProviderRegistry()
    register_all(reg)
    spec = reg.kind_spec("gemini")
    assert spec and spec.factory and spec.requires_project and spec.allows_adc
    assert spec.requires_key and not spec.allows_custom_base_url


# --- model id as destination ---------------------------------------------------------------------

BAD_MODEL_IDS = [
    "projects/other/locations/us/endpoints/1",
    "publishers/google/models/gemini-x",
    "../gemini-x",
    "gemini/../x",
    "gemini%2Fx",
    "gemini-x?alt=sse",
    "Gemini-X",
    "gemini x",
    "gemini\nx",
    "-gemini",
    "",
    "g" * 129,
]


@pytest.mark.parametrize("model", BAD_MODEL_IDS)
async def test_a_model_id_is_never_a_path(model: str) -> None:
    seen: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return gemini_stream(gemini_chunk("x", finish="STOP"))

    p = provider(handle)
    with pytest.raises(ProviderError) as info:
        async for _ in p.stream(ChatRequest(model, None, [ChatMessage("user", "q")], 10)):
            pass
    assert info.value.kind == "bad_request"
    assert seen == []  # nothing was sent anywhere


@pytest.mark.parametrize("model", ["gemini-2.5-pro", "gemini-3.0-flash-001", "gemini_x@v1.2"])
async def test_a_bare_model_id_is_accepted(model: str) -> None:
    def handle(request: httpx2.Request) -> httpx2.Response:
        return gemini_stream(gemini_chunk("ok", finish="STOP"))

    events = await collect(
        provider(handle), ChatRequest(model, None, [ChatMessage("user", "q")], 9)
    )
    assert TextDelta("ok") in events


# --- turns ---------------------------------------------------------------------------------------


def test_consecutive_turns_of_one_role_are_merged_without_losing_any() -> None:
    contents = gemini.to_contents(
        [
            ChatMessage("user", "a"),
            ChatMessage("user", "b"),
            ChatMessage("assistant", "c"),
            ChatMessage("user", "d"),
            ChatMessage("user", ""),
        ]
    )
    assert [(c.role, c.parts[0].text if c.parts else None) for c in contents] == [
        ("user", "a\n\nb"),
        ("model", "c"),
        ("user", "d\n\n"),
    ]


# --- Application Default Credentials -------------------------------------------------------------


def test_adc_accepts_only_service_account_or_metadata_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from google.auth import compute_engine, external_account, impersonated_credentials
    from google.oauth2 import credentials as user_credentials
    from google.oauth2 import service_account

    def returning(creds: object) -> Any:
        return lambda **_kw: (creds, "p")

    refused: list[object] = [
        MagicMock(spec=external_account.Credentials),
        MagicMock(spec=impersonated_credentials.Credentials),
        MagicMock(spec=user_credentials.Credentials),
    ]
    for creds in refused:
        monkeypatch.setattr(google_auth_module, "default", returning(creds))
        with pytest.raises(ProviderError) as info:
            gemini.load_adc()
        assert info.value.kind == "auth"
    for ok in (
        MagicMock(spec=service_account.Credentials),
        MagicMock(spec=compute_engine.Credentials),
    ):
        monkeypatch.setattr(google_auth_module, "default", returning(ok))
        assert gemini.load_adc() is ok

    def missing(**_kw: object) -> Any:
        raise RuntimeError(UPSTREAM_TEXT)

    monkeypatch.setattr(google_auth_module, "default", missing)
    with pytest.raises(ProviderError) as info:
        gemini.load_adc()
    assert info.value.kind == "auth" and UPSTREAM_TEXT not in str(info.value)


async def test_adc_is_vetted_when_first_used(monkeypatch: pytest.MonkeyPatch) -> None:
    from google.auth import external_account

    monkeypatch.setattr(
        google_auth_module,
        "default",
        lambda **_kw: (MagicMock(spec=external_account.Credentials), "p"),
    )
    p = gemini.factory(mock_transport(failing(200)))(config())  # use_adc, no stored key
    with pytest.raises(ProviderError) as info:
        await collect(p)
    assert info.value.kind == "auth"


# --- token refresh failures ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        ("RefreshError", "auth"),
        ("TransportError", "unavailable"),
        ("DefaultCredentialsError", "auth"),
    ],
)
async def test_google_auth_failures_have_safe_kinds(error: str, kind: str) -> None:
    from google.auth import exceptions as auth_exceptions

    exc_type = getattr(auth_exceptions, error)

    class Broken(FakeCredentials):
        def __init__(self) -> None:
            super().__init__()
            self.token = None

        def refresh(self, request: object) -> None:
            raise exc_type(UPSTREAM_TEXT)

    p = gemini.factory(mock_transport(failing(200)), Broken())(config())
    with pytest.raises(ProviderError) as info:
        await collect(p)
    assert info.value.kind == kind and UPSTREAM_TEXT not in str(info.value)
    assert (await p.health()).status == "down"
    assert UPSTREAM_TEXT not in (await p.health()).detail


def test_the_http_client_ignores_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
    p = gemini.factory(None, FakeCredentials())(config())
    assert isinstance(p, gemini.GeminiProvider)
    assert p._http._trust_env is False


def refused(message: str = "Thinking level is not supported") -> dict[str, Any]:
    return {"error": {"code": 400, "message": message, "status": "INVALID_ARGUMENT"}}


async def thinking_asked(
    handler: Handler, *, level: ReasoningLevel = "medium", tools: tuple[ToolSpec, ...] = ()
) -> list[object]:
    request = replace(REQUEST, model="gemini-3-test", reasoning=level, tools=tools)
    return await collect(provider(handler), request)


def answering(*refusals: str) -> tuple[list[object], Handler]:
    """A server that refuses the first ``len(refusals)`` requests; the levels it saw."""
    seen: list[object] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        config = body_of(request)["generationConfig"].get("thinkingConfig")
        seen.append(
            None if config is None else config.get("thinkingLevel", config.get("thinking_level"))
        )
        if len(seen) <= len(refusals):
            return json_response(refused(refusals[len(seen) - 1]), 400)
        return gemini_stream(gemini_chunk("Hi", finish="STOP"))

    return seen, handle


@pytest.mark.parametrize(
    ("level", "refusals", "asked"),
    [
        ("medium", 1, ["MEDIUM", "HIGH"]),
        ("medium", 2, ["MEDIUM", "HIGH", None]),
        ("high", 1, ["HIGH", None]),
    ],
)
async def test_a_refused_thinking_level_does_not_fail_the_answer(
    level: ReasoningLevel, refusals: int, asked: list[str | None]
) -> None:
    seen, handle = answering(*["no such level"] * refusals)
    events = await thinking_asked(handle, level=level)
    assert TextDelta("Hi") in events
    assert seen == asked


async def test_a_request_refused_every_way_fails() -> None:
    seen, handle = answering("no", "no", "no")
    with pytest.raises(ProviderError) as caught:
        await thinking_asked(handle)
    assert caught.value.kind == "bad_request" and len(seen) == 3


async def test_nothing_is_asked_again_once_a_chunk_arrived() -> None:
    calls: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        return gemini_stream(gemini_chunk("Hi"), refused())

    with pytest.raises(ProviderError):
        await thinking_asked(handle)
    assert len(calls) == 1


async def test_a_refusal_of_tools_is_not_taken_for_one_of_the_level() -> None:
    seen, handle = answering("This model does not support function calling tools")
    seen_tool = ToolSpec("lookup", "Look up", {"type": "object"})
    with pytest.raises(ProviderError) as caught:
        await thinking_asked(handle, tools=(seen_tool,))
    assert caught.value.code == TOOLS_UNSUPPORTED and len(seen) == 1
