"""Server-Sent Events response with prompt cancellation on client disconnect.

The producer receives an ``emit`` callable. When the client goes away (an
``http.disconnect`` message, or a failed write) the producer is cancelled at its
next await. Producers are listeners of the live hub (``magi.casper.live``): being
cancelled only detaches them; the answers they follow run on regardless.
"""

import json
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import anyio
import anyio.lowlevel
from starlette.responses import StreamingResponse
from starlette.types import Message, Receive, Scope, Send

Emit = Callable[[bytes], Awaitable[None]]
Producer = Callable[[Emit], Awaitable[None]]

SSE_HEADERS = {
    "Cache-Control": "no-store",
    "X-Accel-Buffering": "no",
    "Connection": "keep-alive",
}


def sse_event(event: str, data: Any) -> bytes:
    """One SSE frame. JSON never contains raw newlines, so one ``data`` line suffices."""
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    return f"event: {event}\ndata: {payload}\n\n".encode()


def sse_comment(text: str = "keep-alive") -> bytes:
    return f": {text}\n\n".encode()


async def _no_body() -> AsyncIterator[bytes]:
    return
    yield b""  # pragma: no cover - makes this an async generator


class EventStreamResponse(StreamingResponse):
    """``on_abort`` runs (shielded) if the producer never got to run, for example
    because the response could not even be started; it must release what the
    producer would have released."""

    def __init__(
        self,
        producer: Producer,
        status_code: int = 200,
        on_abort: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        super().__init__(
            _no_body(),
            status_code=status_code,
            headers=SSE_HEADERS,
            media_type="text/event-stream",
        )
        self._producer = producer
        self._on_abort = on_abort

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        started = False
        try:
            await send(
                {
                    "type": "http.response.start",
                    "status": self.status_code,
                    "headers": self.raw_headers,
                }
            )
            started = True
            await self._stream(receive, send)
        finally:
            if not started and self._on_abort is not None:
                with anyio.CancelScope(shield=True):
                    await self._on_abort()

    async def _stream(self, receive: Receive, send: Send) -> None:
        lock = anyio.Lock()
        disconnected = False

        async with anyio.create_task_group() as tg:

            async def emit(chunk: bytes) -> None:
                nonlocal disconnected
                async with lock:
                    try:
                        await send({"type": "http.response.body", "body": chunk, "more_body": True})
                    except OSError:
                        disconnected = True
                        tg.cancel_scope.cancel()
                        await anyio.lowlevel.checkpoint()

            async def watch_disconnect() -> None:
                nonlocal disconnected
                while True:
                    message: Message = await receive()
                    if message["type"] == "http.disconnect":
                        disconnected = True
                        tg.cancel_scope.cancel()
                        return

            tg.start_soon(watch_disconnect)
            try:
                await self._producer(emit)
            finally:
                tg.cancel_scope.cancel()

        if not disconnected:
            try:
                await send({"type": "http.response.body", "body": b"", "more_body": False})
            except OSError:
                pass
