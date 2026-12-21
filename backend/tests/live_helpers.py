"""Helpers for tests of the live channel: open ``/events`` streams on the ASGI app and
wait for their events."""

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import anyio
from anyio.abc import TaskGroup

from tests.sse_driver import StreamCall, run_request, wait_until

API = "/api/v1"


def names(call: StreamCall) -> list[str]:
    return [e for e, _ in call.events]


def of(call: StreamCall, name: str) -> list[Any]:
    return [d for e, d in call.events if e == name]


async def wait_for(
    call: StreamCall,
    name: str,
    where: Callable[[Any], bool] = lambda _d: True,
    *,
    count: int = 1,
    limit: float = 5.0,
) -> Any:
    """The ``count``-th event ``name`` matching ``where`` (waits for it)."""
    with anyio.fail_after(limit):
        await wait_until(lambda: len([d for d in of(call, name) if where(d)]) >= count)
    return [d for d in of(call, name) if where(d)][count - 1]


async def wait_closed(call: StreamCall, limit: float = 5.0) -> None:
    with anyio.fail_after(limit):
        await call.finished.wait()


@dataclass
class Live:
    app: Any
    tg: TaskGroup
    calls: list[StreamCall] = field(default_factory=list)

    async def open(self, sid: str, headers: dict[str, str]) -> StreamCall:
        """Open ``GET /sessions/{sid}/events``; returns once attached (or refused)."""
        call = StreamCall()
        self.calls.append(call)
        self.tg.start_soon(self._run, sid, headers, call)
        with anyio.fail_after(5):
            await wait_until(lambda: b"event: presence" in call.body or call.finished.is_set())
        return call

    async def _run(self, sid: str, headers: dict[str, str], call: StreamCall) -> None:
        await run_request(
            self.app, "GET", f"{API}/sessions/{sid}/events", headers=headers, call=call
        )

    def post(self, sid: str, headers: dict[str, str], content: str) -> StreamCall:
        """Start ``POST /sessions/{sid}/messages`` in the background."""
        call = StreamCall()
        self.calls.append(call)
        self.tg.start_soon(self._post, sid, headers, content, call)
        return call

    async def _post(
        self, sid: str, headers: dict[str, str], content: str, call: StreamCall
    ) -> None:
        await run_request(
            self.app,
            "POST",
            f"{API}/sessions/{sid}/messages",
            headers=headers,
            body={"content": content},
            call=call,
        )


@asynccontextmanager
async def live(app: Any) -> AsyncIterator[Live]:
    """Streams opened through the returned object are disconnected on exit."""
    async with anyio.create_task_group() as tg:
        room = Live(app, tg)
        try:
            yield room
        finally:
            for call in room.calls:
                call.disconnect.set()
