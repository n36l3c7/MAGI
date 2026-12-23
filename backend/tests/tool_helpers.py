"""Tools for tests: a provider of tools registered as a later integration would be, with a
write tool that records what it is given."""

import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from typing import Any

import anyio
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar.types import ToolCall
from magi.db import get_sessionmaker
from magi.orchestrator.models import ToolKind, ToolSetting
from magi.orchestrator.tools import Tool, ToolContext, ToolOutput, ToolScope, registry
from tests.fake_provider import FakeProvider
from tests.sse_driver import wait_until

API = "/api/v1"
ALL = frozenset({"claude", "gemini", "openai", "local"})
TARGET = {
    "type": "object",
    "properties": {"host": {"type": "string"}},
    "required": ["host"],
    "additionalProperties": False,
}


@dataclass
class FakeTools:
    """Offers ``fake__isolate_host`` (write) and ``fake__get_alert`` (read), or what
    ``offered`` holds."""

    id: str = "fake"
    ran: list[dict[str, Any]] = field(default_factory=list)
    contexts: list[ToolContext] = field(default_factory=list)
    output: ToolOutput = field(default_factory=lambda: ToolOutput("Isolated.", summary="Isolated"))
    error: Exception | None = None
    offered: list[Tool] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.offered:
            self.offered = [
                Tool(
                    name="fake__isolate_host",
                    title="Isolate a host",
                    description="Cut a host off the network.",
                    parameters=TARGET,
                    kind=ToolKind.WRITE,
                    permission="sessions.use",
                    handler=self.run,
                    result_tlp="clear",
                    allowed_providers=ALL,
                    implementation="POST /hosts/{host}/isolate v1",
                ),
                Tool(
                    name="fake__get_alert",
                    title="Read an alert",
                    description="Read an alert.",
                    parameters=TARGET,
                    kind=ToolKind.READ,
                    permission="sessions.use",
                    handler=self.run,
                    result_tlp="clear",
                    allowed_providers=ALL,
                    implementation="GET /alerts v1",
                ),
            ]

    async def run(self, ctx: ToolContext, arguments: dict[str, Any]) -> ToolOutput:
        self.contexts.append(ctx)
        self.ran.append(arguments)
        if self.error is not None:
            raise self.error
        return self.output

    async def tools(self, db: AsyncSession, scope: ToolScope | None) -> Sequence[Tool]:
        return self.offered

    def change(self, name: str, **values: Any) -> None:
        self.offered = [replace(t, **values) if t.name == name else t for t in self.offered]


async def enable(*names: str) -> None:
    async with get_sessionmaker()() as db:
        for name in names:
            await db.merge(ToolSetting(name=name, enabled=True))
        await db.commit()


@asynccontextmanager
async def registered(provider: FakeTools, *, enabled: bool = True) -> AsyncIterator[FakeTools]:
    """``provider`` offers its tools, switched on as an administrator would."""
    registry.register(provider)
    try:
        if enabled:
            await enable(*(t.name for t in provider.offered))
        yield provider
    finally:
        registry.unregister(provider.id)


def call(name: str, call_id: str = "c1", /, **arguments: Any) -> ToolCall:
    return ToolCall(call_id, name, arguments)


def results(fake: FakeProvider, request: int = -1) -> list[str]:
    """What the tools returned, as the model got it in the last message of a request."""
    return [r.content for r in fake.requests[request].messages[-1].tool_results]


def everything(fake: FakeProvider) -> str:
    """All the text of the last request."""
    request = fake.requests[-1]
    return "\n".join(
        [
            request.system or "",
            *(m.content for m in request.messages),
            *(r.content for m in request.messages for r in m.tool_results),
        ]
    )


async def steps_of(c: AsyncClient, sid: str, mid: str) -> dict[str, Any]:
    r = await c.get(f"{API}/sessions/{sid}/messages/{mid}/steps")
    assert r.status_code == 200, r.text
    return dict(r.json())


async def calls_of(c: AsyncClient, sid: str, mid: str) -> list[dict[str, Any]]:
    return [c for step in (await steps_of(c, sid, mid))["steps"] for c in step["calls"]]


async def pending(c: AsyncClient) -> list[dict[str, Any]]:
    r = await c.get(f"{API}/tool-calls/pending")
    assert r.status_code == 200, r.text
    return list(r.json()["items"])


async def wait_pending(
    c: AsyncClient, wanted: Callable[[dict[str, Any]], bool] = lambda _: True
) -> dict[str, Any]:
    """The first ``wanted`` call that waits for the caller."""
    with anyio.fail_after(10):
        while not (found := [p for p in await pending(c) if wanted(p["call"])]):  # noqa: ASYNC110
            await anyio.sleep(0.02)
    return found[0]


async def decide(c: AsyncClient, item: dict[str, Any], decision: str, **body: Any) -> Any:
    return await c.post(
        f"{API}/sessions/{item['session_id']}/tool-calls/{item['call']['id']}/decision",
        json={"decision": decision, "arguments_hash": item["call"]["arguments_hash"], **body},
    )


async def until(predicate: Any) -> None:
    with anyio.fail_after(10):
        await wait_until(predicate)


def new_id() -> str:
    return str(uuid.uuid4())
