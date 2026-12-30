"""Gemini adapter: Vertex AI through a Google Cloud project, on the ``google-genai`` SDK.

Authentication is a service-account JSON stored encrypted on the provider, or, when the
administrator opts in with the ``use_adc`` setting and no key is stored, Application
Default Credentials. The endpoint is built here from the validated project location and
handed to the SDK explicitly, so neither a custom endpoint nor a base-URL environment
variable can redirect the credentials. Redirects are never followed. The SDK refreshes
tokens in worker threads, so the event loop is not blocked.
"""

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Sequence
from typing import Any

import google.auth as google_auth
import httpx2
from google import genai
from google.auth import compute_engine
from google.auth.credentials import Credentials
from google.genai import errors as genai_errors
from google.genai import types
from google.oauth2 import service_account

from magi.balthasar import model_ids, provider_settings
from magi.balthasar.adapters._effort import thinking_budget
from magi.balthasar.adapters._errors import kind_for_status, normalize_stop_reason, provider_error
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
    ProviderPayload,
    ReasoningLevel,
    StreamEvent,
    TextDelta,
    ToolCall,
    ToolResult,
    ToolSpec,
    Usage,
)

log = logging.getLogger(__name__)
# The SDK logs failed attempts at INFO with the provider's error payload. Payloads are
# never logged here (see ``map_error``), so keep the SDK's chatter out too.
logging.getLogger("google_genai").setLevel(logging.WARNING)
logging.getLogger("google").setLevel(logging.WARNING)

KIND = "gemini"
SCOPES = ["https://www.googleapis.com/auth/cloud-platform"]
TIMEOUT = httpx2.Timeout(connect=5.0, read=60.0, write=30.0, pool=10.0)
# One retry of a failed connection or a 429/5xx before the first byte, like the other
# adapters. Tests shorten the delay.
# Upper bound for one token refresh request to Google's token endpoint.
TOKEN_TIMEOUT_SECONDS = 10.0
RETRY_ATTEMPTS = 2
RETRY_INITIAL_DELAY = 0.5
RETRY_MAX_DELAY = 4.0
MAX_LISTED_MODELS = 500
GENERATE_ACTION = "generateContent"
# The Vertex model listing reports names only (no supported actions). A text chat model
# is recognised by family prefix; models for other jobs are left out.
_CHAT_PREFIX = "gemini"
_NOT_CHAT = ("embedding", "tts", "image", "live", "audio", "imagen", "veo", "robotics")

# Locations with their own regional-endpoint scheme (see the SDK): ``global`` and the
# multi-regions ``us`` / ``eu`` have no ``<location>-aiplatform`` host.
_MULTI_REGIONS = frozenset({"us", "eu"})

# Finish reasons that mean the output was withheld by a safety or policy filter.
_FILTERED = frozenset(
    {
        "SAFETY",
        "RECITATION",
        "BLOCKLIST",
        "PROHIBITED_CONTENT",
        "SPII",
        "IMAGE_SAFETY",
        "IMAGE_PROHIBITED_CONTENT",
        "IMAGE_RECITATION",
        "MODEL_ARMOR",
        "LANGUAGE",
        "PUP_LIMITED_DISABLED",
        "ESCALATION",
    }
)
_FINISH_REASONS = {
    "STOP": "end_turn",
    "MAX_TOKENS": "max_tokens",
    "CONTINUATION": "max_tokens",
    "MALFORMED_FUNCTION_CALL": "tool_use",
    "UNEXPECTED_TOOL_CALL": "tool_use",
    "TOO_MANY_TOOL_CALLS": "tool_use",
}


STREAM_HEADER = "x-magi-stream"
# The documented value for a call that did not come from the API and so has no signature.
SKIP_SIGNATURE = b"skip_thought_signature_validator"


class _TrackingClient(httpx2.AsyncClient):
    """An HTTP client that remembers the streaming responses it opened for a request.

    The SDK closes a response from the finalizer of nested async generators, which runs
    only when the garbage collector gets to it. Remembering the responses lets the
    adapter close them the moment a stream is cancelled or abandoned. A request is tied
    to its responses by a private header, removed before the request leaves.
    """

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.open_streams: dict[str, list[httpx2.Response]] = {}

    async def send(self, request: httpx2.Request, **kwargs: Any) -> httpx2.Response:
        stream_id = request.headers.pop(STREAM_HEADER, None)
        response = await super().send(request, **kwargs)
        if stream_id is not None:
            self.open_streams.setdefault(stream_id, []).append(response)
        return response

    async def close_streams(self, stream_id: str) -> None:
        for response in self.open_streams.pop(stream_id, []):
            await response.aclose()


def endpoint_for(location: str) -> str:
    """The official Vertex AI endpoint for a (validated) location."""
    if location == "global":
        return "https://aiplatform.googleapis.com/"
    if location in _MULTI_REGIONS:
        return f"https://aiplatform.{location}.rep.googleapis.com/"
    return f"https://{location}-aiplatform.googleapis.com/"


def stop_reason_for(finish_reason: object) -> str | None:
    """Normalize a Gemini finish reason (an enum or its name)."""
    if finish_reason is None:
        return None
    name = str(getattr(finish_reason, "value", finish_reason)).upper()
    if name in ("", "FINISH_REASON_UNSPECIFIED"):
        return None
    if name in _FILTERED:
        return "content_filter"
    return normalize_stop_reason(_FINISH_REASONS.get(name, "other"))


def map_error(exc: BaseException) -> ProviderError:
    """Translate an SDK exception; only its type and status code are used."""
    if isinstance(exc, ProviderError):
        return exc
    if isinstance(exc, genai_errors.APIError):
        code = exc.code if isinstance(exc.code, int) else 0
        return provider_error(kind_for_status(code)) if code else provider_error("unknown")
    if isinstance(exc, httpx2.TransportError):  # connection failures and timeouts
        return provider_error("unavailable")
    # Credential problems raised by google-auth (bad key, token refused or unreachable).
    module = type(exc).__module__
    if module.startswith("google.auth") or module.startswith("google.oauth2"):
        name = type(exc).__name__
        return provider_error("unavailable" if name == "TransportError" else "auth")
    return provider_error("unknown")


def thinking_config(
    model: str, level: ReasoningLevel, max_tokens: int
) -> types.ThinkingConfig | None:
    """Gemini 2.x takes a budget, later models a level. None: nothing is asked, because
    ``max_tokens`` cannot hold a budget and an answer."""
    if model.startswith("gemini-2"):
        budget = thinking_budget(level, max_tokens)
        return None if budget is None else types.ThinkingConfig(thinking_budget=budget)
    return types.ThinkingConfig(thinking_level=types.ThinkingLevel(level.upper()))


def thinking_ways(
    asked: types.ThinkingConfig | None,
) -> list[types.ThinkingConfig | None]:
    """What to try, in order: as asked; for a level, then ``high`` and then nothing."""
    if asked is None or asked.thinking_level is None:
        return [asked]
    ways: list[types.ThinkingConfig | None] = [asked]
    if asked.thinking_level != types.ThinkingLevel.HIGH:
        ways.append(types.ThinkingConfig(thinking_level=types.ThinkingLevel.HIGH))
    return [*ways, None]


def to_contents(messages: list[ChatMessage]) -> list[types.Content]:
    """Gemini roles are ``user`` and ``model``; consecutive turns of one role are merged."""
    turns: list[tuple[str, list[ChatMessage]]] = []
    for message in messages:
        role = "model" if message.role == "assistant" else "user"
        if turns and turns[-1][0] == role:
            turns[-1][1].append(message)
        else:
            turns.append((role, [message]))
    return [types.Content(role=role, parts=_parts(merged)) for role, merged in turns]


def _image_parts(messages: list[ChatMessage]) -> list[types.Part]:
    return [
        types.Part(inline_data=types.Blob(mime_type=i.media_type, data=i.data))
        for m in messages
        for i in m.images
    ]


def _parts(merged: list[ChatMessage]) -> list[types.Part]:
    if not any(m.tool_calls or m.tool_results or m.payload for m in merged):
        return [*_image_parts(merged), types.Part(text="\n\n".join(m.content for m in merged))]
    parts: list[types.Part] = []
    for message in merged:
        if message.payload is not None and message.payload.kind == KIND:
            # As the API returned them: thought signatures stay on their own parts.
            parts.extend(
                types.Part.model_validate_json(json.dumps(p)) for p in message.payload.data
            )
            continue
        parts.extend(_result_part(r) for r in message.tool_results)
        parts.extend(_image_parts([message]))
        if message.content:
            parts.append(types.Part(text=message.content))
        for index, call in enumerate(message.tool_calls):
            parts.append(
                types.Part(
                    function_call=types.FunctionCall(
                        id=_own_id(call.id), name=call.name, args=call.arguments
                    ),
                    thought_signature=SKIP_SIGNATURE if index == 0 else None,
                )
            )
    return parts


def _own_id(call_id: str) -> str | None:
    """The id to send back: none when MAGI made it up."""
    return None if call_id.startswith(SYNTHETIC_ID) else call_id


def _result_part(result: ToolResult) -> types.Part:
    return types.Part(
        function_response=types.FunctionResponse(
            id=_own_id(result.call_id),
            name=result.name,
            response={"error" if result.is_error else "output": result.content},
        )
    )


# Keywords that only identify a schema document; a declaration does not take them.
_SCHEMA_IDENTITY = ("$schema", "$id")


def to_tools(tools: Sequence[ToolSpec]) -> list[types.Tool]:
    return [
        types.Tool(
            function_declarations=[
                types.FunctionDeclaration(
                    name=t.name,
                    description=t.description,
                    parameters_json_schema={
                        k: v for k, v in t.parameters.items() if k not in _SCHEMA_IDENTITY
                    },
                )
                for t in tools
            ]
        )
    ]


def _function_call(call: types.FunctionCall) -> ToolCall:
    raw = json.dumps(call.args or {})
    return tool_call(call.id or f"{SYNTHETIC_ID}{uuid.uuid4().hex}", call.name or "", raw)


class _BoundedRequest:
    """google-auth transport request with a ceiling on how long a call may take."""

    def __init__(self, request: Any) -> None:
        self._request = request

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        kwargs["timeout"] = min(
            kwargs.get("timeout") or TOKEN_TIMEOUT_SECONDS, TOKEN_TIMEOUT_SECONDS
        )
        return self._request(*args, **kwargs)


class _ServiceAccountCredentials(service_account.Credentials):
    """Service-account credentials whose token refresh is time-bounded."""

    def refresh(self, request: Any) -> None:
        super().refresh(_BoundedRequest(request))  # type: ignore[no-untyped-call]


# Application Default Credentials may be anything the operator's environment names
# (``GOOGLE_APPLICATION_CREDENTIALS`` is operator-controlled). Only a service account or
# the Compute Engine metadata server is accepted: external-account, impersonated and
# authorized-user credentials can reach other identities and endpoints.
_ADC_ALLOWED = (service_account.Credentials, compute_engine.Credentials)


def load_adc() -> Credentials:
    """Load and vet Application Default Credentials (blocking: call from a thread)."""
    try:
        credentials, _project = google_auth.default(scopes=SCOPES)
    except Exception:
        raise provider_error("auth") from None
    if not isinstance(credentials, _ADC_ALLOWED):
        log.warning("Application Default Credentials of an unsupported type were refused")
        raise provider_error("auth")
    return credentials


def _credentials_from(config: ResolvedProvider) -> Credentials | None:
    if config.api_key is None:
        return None  # Application Default Credentials (opt-in, checked by the registry)
    info = json.loads(config.api_key.get_secret_value())
    return _ServiceAccountCredentials.from_service_account_info(  # type: ignore[no-untyped-call, no-any-return]
        info, scopes=SCOPES
    )


class GeminiProvider:
    kind = KIND

    def __init__(
        self,
        config: ResolvedProvider,
        *,
        transport: httpx2.AsyncBaseTransport | None = None,
        credentials: Credentials | None = None,
    ) -> None:
        project, location = config.project, config.location
        if not provider_settings.is_valid_project(project):
            raise ValueError("The Gemini adapter needs a valid Google Cloud project")
        if not provider_settings.is_valid_location(location) or location is None:
            raise ValueError("The Gemini adapter needs a valid Google Cloud location")
        if config.api_key is None and not config.use_adc:
            raise ValueError("The Gemini adapter needs credentials")
        self._project, self._location = str(project), location
        # Redirects are not followed (a token must not be forwarded to another host) and
        # proxy or CA settings from the environment are not applied.
        self._http = _TrackingClient(
            follow_redirects=False, timeout=TIMEOUT, trust_env=False, transport=transport
        )
        self._client: genai.Client | None = None
        self._client_lock = asyncio.Lock()
        built = credentials or _credentials_from(config)
        if built is not None:
            self._client = self._build(built)

    def _build(self, credentials: Credentials) -> genai.Client:
        return genai.Client(
            enterprise=True,
            project=self._project,
            location=self._location,
            credentials=credentials,
            http_options=types.HttpOptions(
                base_url=endpoint_for(self._location),
                httpx_async_client=self._http,
                retry_options=types.HttpRetryOptions(
                    attempts=RETRY_ATTEMPTS,
                    initial_delay=RETRY_INITIAL_DELAY,
                    max_delay=RETRY_MAX_DELAY,
                ),
            ),
        )

    async def _api(self) -> genai.Client:
        """The SDK client. With Application Default Credentials the credentials are loaded
        (in a thread) and vetted on first use."""
        if self._client is None:
            async with self._client_lock:
                if self._client is None:
                    self._client = self._build(await asyncio.to_thread(load_adc))
        return self._client

    async def list_models(self) -> list[ModelInfo]:
        models: list[ModelInfo] = []
        try:
            client = await self._api()
            async for m in await client.aio.models.list():
                info = _model_info(m)
                if info is not None:
                    models.append(info)
                if len(models) >= MAX_LISTED_MODELS:
                    break
        except Exception as exc:
            log.info("Gemini model listing failed: %s", type(exc).__name__)
            raise map_error(exc) from None
        return models

    async def stream(self, request: ChatRequest) -> AsyncIterator[StreamEvent]:
        if not model_ids.is_valid(KIND, request.model):
            raise provider_error("bad_request")
        stream_id = uuid.uuid4().hex
        config_args: dict[str, Any] = {
            "max_output_tokens": request.max_tokens,
            "http_options": types.HttpOptions(headers={STREAM_HEADER: stream_id}),
        }
        if request.system:
            config_args["system_instruction"] = request.system
        if request.temperature is not None:
            config_args["temperature"] = request.temperature
        if request.reasoning != "off":
            # Thought parts are not asked for, and those that come anyway are dropped.
            thinking = thinking_config(request.model, request.reasoning, request.max_tokens)
            if thinking is not None:
                config_args["thinking_config"] = thinking
        if request.tools:
            config_args["tools"] = to_tools(request.tools)
            config_args["tool_config"] = types.ToolConfig(
                function_calling_config=types.FunctionCallingConfig(
                    mode=types.FunctionCallingConfigMode(request.tool_choice.upper())
                )
            )

        input_tokens: int | None = None
        output_tokens: int | None = None
        reasoning_tokens: int | None = None
        stop_reason: str | None = None
        calls = 0
        replay: list[dict[str, Any]] = []
        try:
            client = await self._api()
            chunks = self._chunks(client, request, config_args)
            try:
                async for chunk in chunks:
                    meta = chunk.usage_metadata
                    if meta is not None:
                        if meta.prompt_token_count is not None:
                            input_tokens = meta.prompt_token_count
                        if meta.candidates_token_count is not None:
                            # Reasoning ("thought") tokens are billed as output.
                            output_tokens = meta.candidates_token_count + (
                                meta.thoughts_token_count or 0
                            )
                            reasoning_tokens = meta.thoughts_token_count
                    feedback = chunk.prompt_feedback
                    if feedback is not None and feedback.block_reason is not None:
                        stop_reason = "content_filter"
                    for candidate in chunk.candidates or []:
                        content = candidate.content
                        for part in (content.parts if content else None) or []:
                            # Thought summaries are reasoning, never part of the answer.
                            if request.tools and (
                                part.thought_signature
                                or part.function_call
                                or (part.text and not part.thought)
                            ):
                                replay.append(part.model_dump(mode="json", exclude_none=True))
                            if part.text and not part.thought:
                                yield TextDelta(part.text)
                            if part.function_call is not None and request.tools:
                                calls += 1
                                yield _function_call(part.function_call)
                        if candidate.finish_reason is not None:
                            reason = stop_reason_for(candidate.finish_reason)
                            if reason is not None:
                                stop_reason = reason
            finally:
                await chunks.aclose()
        except Exception as exc:
            log.info("Gemini stream failed: %s", type(exc).__name__)
            if request.tools and isinstance(exc, genai_errors.ClientError) and exc.code == 400:
                if (refused := refusal_of_tools(exc.message)) is not None:
                    raise refused from None
            raise map_error(exc) from None
        finally:
            await self._http.close_streams(stream_id)
        if input_tokens is not None or output_tokens is not None:
            yield Usage(input_tokens, output_tokens, reasoning_tokens)
        yield Done(
            final_stop_reason(stop_reason, calls, bool(request.tools)),
            ProviderPayload(KIND, replay) if replay else None,
        )

    async def _chunks(
        self, client: genai.Client, request: ChatRequest, config_args: dict[str, Any]
    ) -> AsyncGenerator[types.GenerateContentResponse]:
        """The chunks of the answer. A model may refuse a thinking level: while nothing
        has arrived, a 400 asks again at ``high``, then with no thinking configuration.
        The SDK sends the request at the first iteration, not when it is awaited."""
        ways = thinking_ways(config_args.get("thinking_config"))
        for thinking in ways:
            chunks = await client.aio.models.generate_content_stream(
                model=request.model,
                contents=to_contents(request.messages),
                config=types.GenerateContentConfig(**{**config_args, "thinking_config": thinking}),
            )
            received = False
            try:
                async for chunk in chunks:
                    received = True
                    yield chunk
                return
            except genai_errors.ClientError as exc:
                if received or thinking is ways[-1] or exc.code != 400:
                    raise
                if request.tools and refusal_of_tools(exc.message) is not None:
                    raise
            finally:
                close = getattr(chunks, "aclose", None)
                if close is not None:
                    await close()

    async def health(self) -> ProviderHealth:
        try:
            client = await self._api()
            await client.aio.models.list(config=types.ListModelsConfig(page_size=1))
        except Exception as exc:
            error = map_error(exc)
            level: HealthStatus = "degraded" if error.kind == "rate_limit" else "down"
            return ProviderHealth(level, error.message)
        return ProviderHealth("ok", "")

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aio.aclose()
        else:
            await self._http.aclose()


def _model_info(model: types.Model) -> ModelInfo | None:
    """A chat-capable model, or None. Ids come from the provider, none is hard-coded."""
    if not model.name:
        return None
    model_id = model.name.rsplit("/", 1)[-1]
    actions = model.supported_actions
    if actions:
        if GENERATE_ACTION not in actions:
            return None
    elif not model_id.startswith(_CHAT_PREFIX) or any(w in model_id for w in _NOT_CHAT):
        return None
    return ModelInfo(
        id=model_id,
        display_name=model.display_name or model_id,
        context_window=model.input_token_limit,
        reasoning=model.thinking if isinstance(model.thinking, bool) else None,
        # The listing says nothing about tools; Gemini chat models take them.
        tools=True if model_id.startswith(_CHAT_PREFIX) else None,
    )


def factory(
    transport: httpx2.AsyncBaseTransport | None = None,
    credentials: Credentials | None = None,
) -> Callable[[ResolvedProvider], Provider]:
    """A registry factory; ``transport`` and ``credentials`` let tests run offline."""

    def build(config: ResolvedProvider) -> Provider:
        return GeminiProvider(config, transport=transport, credentials=credentials)

    return build
