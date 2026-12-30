"""The internal provider interface: requests, stream events, errors, the protocol.

Every adapter (Claude, OpenAI-compatible, ...) implements ``Provider``. Nothing
outside ``magi.balthasar.dispatch`` may call ``Provider.stream``.
"""

import re
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

Role = Literal["user", "assistant"]
HealthStatus = Literal["ok", "degraded", "down"]
ProviderErrorKind = Literal["auth", "rate_limit", "unavailable", "bad_request", "unknown"]
ToolChoice = Literal["auto", "none"]
# How much a model is asked to reason before it answers.
ReasoningLevel = Literal["off", "low", "medium", "high"]

# What every provider accepts as the name of a tool.
TOOL_NAME = re.compile(r"[a-zA-Z0-9_-]{1,64}")
# ``ProviderError.code`` when the model or the server cannot use tools.
TOOLS_UNSUPPORTED = "tools_unsupported"


@dataclass(frozen=True)
class ImagePart:
    """An image sent with a message. Its type was checked against the content."""

    media_type: str
    data: bytes = field(repr=False)


@dataclass(frozen=True)
class ToolSpec:
    """A tool the model may call. ``parameters`` is the JSON Schema of its arguments (an
    object schema)."""

    name: str
    description: str
    parameters: Mapping[str, Any]

    def __post_init__(self) -> None:
        if TOOL_NAME.fullmatch(self.name) is None:
            raise ValueError("A tool name is 1-64 letters, digits, '_' or '-'")


@dataclass(frozen=True)
class ToolCall:
    """The model asks for a tool: a stream event, and part of the assistant turn sent
    back later. When the model wrote arguments that are not a JSON object, ``arguments``
    is empty and ``invalid_arguments`` holds what it wrote."""

    id: str
    name: str
    arguments: dict[str, Any]
    invalid_arguments: str | None = None


@dataclass(frozen=True)
class ToolResult:
    call_id: str
    name: str
    content: str
    is_error: bool = False


@dataclass(frozen=True)
class ProviderPayload:
    """An assistant turn as its provider wrote it, reasoning signatures included, to be
    sent back unchanged with the tool results. Opaque: only the adapter of the same
    ``kind`` reads ``data``, which is JSON-serializable and is never shown or treated as
    text."""

    kind: str
    data: Any = field(repr=False)


@dataclass(frozen=True)
class ChatMessage:
    role: Role
    content: str
    # Sent before the text, in order.
    images: tuple[ImagePart, ...] = ()
    # Assistant turns: the calls the model made, and the turn as the provider wrote it.
    tool_calls: tuple[ToolCall, ...] = ()
    payload: ProviderPayload | None = None
    # User turns: one result for every call of the assistant turn just before.
    tool_results: tuple[ToolResult, ...] = ()


@dataclass(frozen=True)
class ChatRequest:
    model: str
    system: str | None
    messages: list[ChatMessage]
    max_tokens: int
    temperature: float | None = None
    # How much to reason before the answer. Above "off" only for models said to be able to.
    # Reasoning text is never passed on or returned, and is stored only inside
    # ``ProviderPayload``, while the answer runs.
    reasoning: ReasoningLevel = "off"
    tools: Sequence[ToolSpec] = ()
    # "none": the tools stay declared but the model is not to call them.
    tool_choice: ToolChoice = "auto"


@dataclass(frozen=True)
class TextDelta:
    text: str


@dataclass(frozen=True)
class TextReset:
    """Discard all text emitted so far for this answer: it turned out to be reasoning
    the model wrote without an opening tag. Only the OpenAI-compatible adapter emits it."""


@dataclass(frozen=True)
class Usage:
    input_tokens: int | None
    # Everything the model wrote, reasoning included.
    output_tokens: int | None
    # The part of ``output_tokens`` spent reasoning; None when the provider does not say.
    reasoning_tokens: int | None = None


@dataclass(frozen=True)
class Done:
    """``stop_reason`` is "tool_use" when, and only when, the model waits for the results
    of the calls it made. ``payload`` is set only when the request carried tools."""

    stop_reason: str | None
    payload: ProviderPayload | None = None


StreamEvent = TextDelta | TextReset | ToolCall | Usage | Done


@dataclass(frozen=True)
class ModelInfo:
    id: str
    display_name: str
    context_window: int | None = None
    # Whether the model reads images and whether it can reason before it answers, as the
    # provider's listing says; None: it does not say.
    vision: bool | None = None
    reasoning: bool | None = None
    # Whether the model can call tools; None: not known.
    tools: bool | None = None


@dataclass(frozen=True)
class ProviderHealth:
    status: HealthStatus
    detail: str = ""


class ProviderError(Exception):
    """A provider call failed. ``message`` is safe to show: adapters must never put
    raw provider payloads, headers or keys in it."""

    def __init__(self, kind: ProviderErrorKind, message: str, code: str | None = None) -> None:
        super().__init__(message)
        self.kind: ProviderErrorKind = kind
        self.message = message
        self.code = code


@runtime_checkable
class Provider(Protocol):
    kind: str

    async def list_models(self) -> list[ModelInfo]: ...

    def stream(self, request: ChatRequest) -> AsyncIterator[StreamEvent]: ...

    async def health(self) -> ProviderHealth: ...

    async def aclose(self) -> None: ...


@dataclass(frozen=True)
class ContextItem:
    """A document or an attachment whose material is part of the context sent to a provider
    (directly, or through a history turn that used it).

    ``allowed_providers`` is the document's *effective* AT Field: its collection's list,
    intersected with the document's own list when it narrows it, read from the database
    immediately before sending. A document that is deleted or no longer visible to the
    session owner carries an empty list, so the check blocks it.
    """

    collection_id: str
    allowed_providers: frozenset[str] = field(default_factory=frozenset)
    document_id: str | None = None
    # An attachment belongs to no collection: ``allowed_providers`` is what its TLP allows.
    attachment_id: str | None = None
