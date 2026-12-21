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
class ChatMessage:
    role: Role
    content: str


@dataclass(frozen=True)
class ChatRequest:
    model: str
    system: str | None
    messages: list[ChatMessage]
    max_tokens: int
    temperature: float | None = None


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
    output_tokens: int | None


@dataclass(frozen=True)
class Done:
    stop_reason: str | None


StreamEvent = TextDelta | TextReset | Usage | Done


@dataclass(frozen=True)
class ModelInfo:
    id: str
    display_name: str
    context_window: int | None = None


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
    """A document whose material is part of the context sent to a provider (as a
    reference source, or through a history turn that used it).

    ``allowed_providers`` is the document's *effective* AT Field: its collection's list,
    intersected with the document's own list when it narrows it, read from the database
    immediately before sending. A document that is deleted or no longer visible to the
    session owner carries an empty list, so the check blocks it.
    """

    collection_id: str
    allowed_providers: frozenset[str] = field(default_factory=frozenset)
    document_id: str | None = None
