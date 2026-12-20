"""Drive the ASGI app directly to observe a streaming response while it runs.

httpx's ASGI transport buffers the whole body, which hides streaming and client
disconnects. This driver records chunks as they are sent and can disconnect on
demand.
"""

import json
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from functools import partial
from typing import Any

import anyio


def parse_sse(raw: bytes) -> list[tuple[str, Any]]:
    """(event, data) pairs. Comment frames are skipped."""
    events: list[tuple[str, Any]] = []
    for frame in raw.decode("utf-8").split("\n\n"):
        if not frame.strip():
            continue
        name, data = "message", None
        for line in frame.split("\n"):
            if line.startswith(":"):
                continue
            key, _, value = line.partition(": ")
            if key == "event":
                name = value
            elif key == "data":
                data = json.loads(value)
        if data is not None:
            events.append((name, data))
    return events


@dataclass
class StreamCall:
    status: int | None = None
    headers: dict[str, str] = field(default_factory=dict)
    body: bytearray = field(default_factory=bytearray)
    first_delta: anyio.Event = field(default_factory=anyio.Event)
    finished: anyio.Event = field(default_factory=anyio.Event)
    disconnect: anyio.Event = field(default_factory=anyio.Event)

    @property
    def events(self) -> list[tuple[str, Any]]:
        return parse_sse(bytes(self.body))

    @property
    def json(self) -> Any:
        return json.loads(bytes(self.body))


async def run_request(
    app: Any,
    method: str,
    path: str,
    *,
    headers: dict[str, str] | None = None,
    body: Any = None,
    call: StreamCall | None = None,
) -> StreamCall:
    call = call or StreamCall()
    payload = json.dumps(body).encode() if body is not None else b""
    raw_headers = [(b"host", b"test"), (b"content-type", b"application/json")]
    raw_headers += [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": raw_headers,
        "client": ("127.0.0.1", 50000),
        "server": ("test", 80),
    }
    sent_body = False

    async def receive() -> dict[str, Any]:
        nonlocal sent_body
        if not sent_body:
            sent_body = True
            return {"type": "http.request", "body": payload, "more_body": False}
        await call.disconnect.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            call.status = message["status"]
            call.headers = {k.decode().lower(): v.decode() for k, v in message["headers"]}
        elif message["type"] == "http.response.body":
            call.body.extend(message.get("body", b""))
            if b"event: delta" in call.body:
                call.first_delta.set()

    try:
        await app(scope, receive, send)
    finally:
        call.finished.set()
    return call


def post_message_task(
    app: Any, path: str, headers: dict[str, str], call: StreamCall, content: str = "Hi"
) -> Callable[[], Coroutine[Any, Any, StreamCall]]:
    """A zero-argument coroutine function for ``TaskGroup.start_soon``."""
    return partial(
        run_request, app, "POST", path, headers=headers, body={"content": content}, call=call
    )


async def wait_until(predicate: Callable[[], bool], interval: float = 0.01) -> None:
    """Poll ``predicate``; wrap in ``anyio.fail_after`` to bound it."""
    while not predicate():  # noqa: ASYNC110
        await anyio.sleep(interval)
