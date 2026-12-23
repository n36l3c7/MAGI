"""A scripted provider for tests. No network."""

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field

import anyio

from magi.balthasar.provider_config import ResolvedProvider
from magi.balthasar.types import (
    ChatRequest,
    Done,
    ModelInfo,
    ProviderError,
    ProviderHealth,
    ProviderPayload,
    StreamEvent,
    TextDelta,
    TextReset,
    ToolCall,
    Usage,
)

# One scripted answer: its text, an exception to raise, or text and tool calls in order.
Turn = str | Exception | list[str | ToolCall]


@dataclass
class FakeProvider:
    """Streams ``deltas``, then ``usage`` and ``Done(stop_reason)``.

    A ``TextReset`` item in ``deltas`` is passed on as that event.

    - ``error_after=n``: raise ``error`` after ``n`` deltas.
    - ``delay``: seconds to wait before each delta.
    - ``hang_after=n``: after ``n`` deltas, wait until ``release`` is set.
    - ``script``: given the request, that one answer as a ``Turn`` (``deltas`` is then
      not used).
    - ``turns``: one ``Turn`` per call of ``stream``, in order (``script`` and ``deltas``
      are used once they run out). For a tool loop::

          FakeProvider(turns=[[ToolCall("c1", "search_knowledge", {"query": "x"})], "Done"])

      A turn with calls ends with ``Done("tool_use")`` whatever ``stop_reason`` says, and,
      when the request carries tools, a ``Done.payload`` whose ``data`` is the turn's
      index (0, 1, ...), so a test can check it was sent back. ``requests[n]`` is what
      the n-th call got, tool results included.
    - ``models``: what ``list_models`` returns; ``None`` makes it raise ``unavailable``.
    """

    kind: str = "openai_compatible"
    deltas: list[str | TextReset] = field(default_factory=lambda: ["Hello", ", ", "world"])
    usage: Usage | None = field(default_factory=lambda: Usage(12, 3))
    stop_reason: str | None = "end_turn"
    error_after: int | None = None
    error: Exception = field(
        default_factory=lambda: ProviderError("unavailable", "fake provider down")
    )
    delay: float = 0.0
    hang_after: int | None = None
    models: list[ModelInfo] | None = None
    script: Callable[[ChatRequest], Turn] | None = None
    turns: list[Turn] = field(default_factory=list)

    requests: list[ChatRequest] = field(default_factory=list)
    built_for: list[str] = field(default_factory=list)
    streams_opened: int = 0
    streams_closed: int = 0
    aclose_calls: int = 0
    sent: list[str] = field(default_factory=list)
    started: anyio.Event = field(default_factory=anyio.Event)
    release: anyio.Event = field(default_factory=anyio.Event)

    def factory(self, config: ResolvedProvider) -> "FakeProvider":
        self.built_for.append(config.id)
        return self

    async def list_models(self) -> list[ModelInfo]:
        if self.models is None:
            raise ProviderError("unavailable", "fake provider has no model list")
        return list(self.models)

    async def stream(self, request: ChatRequest) -> AsyncIterator[StreamEvent]:
        self.requests.append(request)
        self.streams_opened += 1
        index = len(self.requests) - 1
        deltas: list[str | TextReset] | list[str | ToolCall] = self.deltas
        scripted = None
        if index < len(self.turns):
            scripted = self.turns[index]
        elif self.script is not None:
            scripted = self.script(request)
        if isinstance(scripted, Exception):
            self.streams_closed += 1
            raise scripted
        if scripted is not None:
            deltas = list[str | ToolCall]([scripted] if isinstance(scripted, str) else scripted)
        called = False
        try:
            for i, text in enumerate(deltas):
                if self.error_after is not None and i == self.error_after:
                    raise self.error
                if self.hang_after is not None and i == self.hang_after:
                    self.started.set()
                    await self.release.wait()
                if self.delay:
                    await anyio.sleep(self.delay)
                if isinstance(text, TextReset):
                    self.sent.clear()
                    yield text
                    continue
                if isinstance(text, ToolCall):
                    called = True
                    yield text
                    continue
                self.sent.append(text)
                yield TextDelta(text)
            if self.error_after is not None and self.error_after >= len(deltas):
                raise self.error
            if self.hang_after is not None and self.hang_after >= len(deltas):
                self.started.set()
                await self.release.wait()
            if self.usage is not None:
                yield self.usage
            yield Done(
                "tool_use" if called else self.stop_reason,
                ProviderPayload(self.kind, index) if request.tools else None,
            )
        finally:
            self.streams_closed += 1

    async def health(self) -> ProviderHealth:
        return ProviderHealth("ok", "fake")

    async def aclose(self) -> None:
        self.aclose_calls += 1
