"""The internal provider interface: requests, stream events, errors, the protocol.

Every adapter (Claude, OpenAI-compatible, ...) implements ``Provider``. Nothing
outside ``magi.balthasar.dispatch`` may call ``Provider.stream``.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Literal, Protocol, runtime_checkable

Role = Literal["user", "assistant"]
HealthStatus = Literal["ok", "degraded", "down"]
ProviderErrorKind = Literal["auth", "rate_limit", "unavailable", "bad_request", "unknown"]


@dataclass(frozen=True)
class ImagePart:
    """An image sent with a message. Its type was checked against the content."""

    media_type: str
    data: bytes = field(repr=False)


@dataclass(frozen=True)
class ChatMessage:
    role: Role
    content: str
    # Sent before the text, in order.
    images: tuple[ImagePart, ...] = ()


@dataclass(frozen=True)
class ChatRequest:
    model: str
    system: str | None
    messages: list[ChatMessage]
    max_tokens: int
    temperature: float | None = None
    # Ask the model to reason before it answers. Only for models said to be able to.
    # Reasoning text is never passed on, stored or returned.
    reasoning: bool = False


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
    stop_reason: str | None


StreamEvent = TextDelta | TextReset | Usage | Done


@dataclass(frozen=True)
class ModelInfo:
    id: str
    display_name: str
    context_window: int | None = None
    # Whether the model reads images and whether it can reason before it answers, as the
    # provider's listing says; None: it does not say.
    vision: bool | None = None
    reasoning: bool | None = None


@dataclass(frozen=True)
class ProviderHealth:
    status: HealthStatus
    detail: str = ""


class ProviderError(Exception):
    """A provider call failed. ``message`` is safe to show: adapters must never put
    raw provider payloads, headers or keys in it."""

    def __init__(self, kind: ProviderErrorKind, message: str) -> None:
        super().__init__(message)
        self.kind: ProviderErrorKind = kind
        self.message = message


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
