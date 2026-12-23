"""Reasoning: asked only of a model that can, never stored or returned, counted and priced
as part of the output tokens."""

import dataclasses
from datetime import date
from decimal import Decimal
from typing import Any

import httpx2
import pytest
from google.genai import types as genai_types
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar.adapters import claude, gemini
from magi.balthasar.costs import answer_cost
from magi.balthasar.models import ModelPrice, UsageEvent
from magi.balthasar.types import ModelInfo, TextDelta, Usage
from tests.conftest import ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.sdk_mock import body_of, claude_stream, json_response, openai_stream, sse
from tests.sse_driver import parse_sse
from tests.test_adapters import REQUEST, claude_provider, collect, local_provider

pytestmark = pytest.mark.integration

API = "/api/v1"
THINKING = dataclasses.replace(REQUEST, max_tokens=4000, temperature=0.5, reasoning=True)
MODELS = [
    ModelInfo(id="llama3", display_name="L", reasoning=False),
    ModelInfo(id="thinker", display_name="T", reasoning=True),
    ModelInfo(id="unsaid", display_name="U"),
]


@pytest.fixture(autouse=True)
def _providers(fake_provider: FakeProvider, fake_embedder: Any) -> FakeProvider:
    fake_provider.models = MODELS
    fake_provider.usage = Usage(10, 50, 40)
    return fake_provider


@pytest.fixture
async def c(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    return await client_for(await make_user("boss", role="admin"))


async def create(c: AsyncClient, model: str, **extra: Any) -> Any:
    body = {"title": "Triage", "provider": "local", "model": model, **extra}
    return await c.post(f"{API}/sessions", json=body)


async def turn(c: AsyncClient, sid: str) -> dict[str, Any]:
    r = await c.post(f"{API}/sessions/{sid}/messages", json={"content": "q"})
    assert r.status_code == 200, r.text
    events = parse_sse(r.content)
    assert events[-1][0] == "done", events[-1]
    return dict(events[-1][1])


async def test_only_a_model_that_reasons_can_be_asked_to(c: AsyncClient) -> None:
    for model in ("llama3", "unsaid"):
        r = await create(c, model, reasoning="on")
        assert (r.status_code, r.json()["detail"]["code"]) == (422, "model_without_reasoning")
        sid = (await create(c, model)).json()["id"]
        r = await c.patch(f"{API}/sessions/{sid}", json={"reasoning": "on"})
        assert (r.status_code, r.json()["detail"]["code"]) == (422, "model_without_reasoning")

    session = (await create(c, "thinker", reasoning="on")).json()
    assert session["reasoning"] == "on"
    url = f"{API}/sessions/{session['id']}"
    r = await c.patch(url, json={"model": "llama3", "reasoning": "on"})
    assert r.status_code == 422
    # A change to a model without it switches it off.
    r = await c.patch(url, json={"model": "llama3"})
    assert (r.status_code, r.json()["reasoning"]) == (200, "off")


async def test_an_admin_override_decides(c: AsyncClient, fake_provider: FakeProvider) -> None:
    url = f"{API}/providers/local/models/unsaid"
    assert (await c.patch(url, json={"reasoning": True})).status_code == 200
    sid = (await create(c, "unsaid", reasoning="on")).json()["id"]
    await turn(c, sid)
    assert fake_provider.requests[-1].reasoning is True
    # Taken back after the session was set: the model is no longer asked.
    assert (await c.patch(url, json={"reasoning": False})).status_code == 200
    await turn(c, sid)
    assert fake_provider.requests[-1].reasoning is False


async def test_reasoning_tokens_are_counted_and_priced_as_output(
    c: AsyncClient, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    sid = (await create(c, "thinker", reasoning="on")).json()["id"]
    done = await turn(c, sid)
    assert fake_provider.requests[-1].reasoning is True
    usage = done["usage"]
    counted = {k: usage[k] for k in ("input_tokens", "output_tokens", "reasoning_tokens")}
    assert counted == {"input_tokens": 10, "output_tokens": 50, "reasoning_tokens": 40}
    answer = (await c.get(f"{API}/sessions/{sid}/messages")).json()["items"][-1]
    assert (answer["output_tokens"], answer["reasoning_tokens"]) == (50, 40)
    rows = await db_session.execute(
        text("SELECT output_tokens, reasoning_tokens FROM usage_events WHERE purpose = 'answer'")
    )
    assert rows.all() == [(50, 40)]
    # Priced once, as output: 50 tokens at one per token.
    db_session.add(
        ModelPrice(
            provider_id="local",
            model="thinker",
            input_per_million=Decimal(0),
            output_per_million=Decimal(1_000_000),
            valid_from=date(2000, 1, 1),
        )
    )
    await db_session.commit()
    cost = await db_session.execute(select(answer_cost()).select_from(UsageEvent))
    assert cost.scalars().all() == [Decimal(50)]

    off = (await create(c, "thinker")).json()["id"]
    await turn(c, off)
    assert fake_provider.requests[-1].reasoning is False


async def test_claude_asks_for_adaptive_thinking_and_reports_its_tokens() -> None:
    seen: list[dict[str, Any]] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(body_of(request))
        thought = {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "thinking_delta", "thinking": "SECRETTHOUGHT"},
        }
        usage = {"output_tokens": 30, "output_tokens_details": {"thinking_tokens": 20}}
        end = {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": usage}
        stream = claude_stream(["Hi"]).content.decode()
        head, _, _ = stream.partition("event: message_delta")
        extra = sse(("content_block_delta", thought), ("message_delta", end)).content.decode()
        tail = sse(("message_stop", {"type": "message_stop"})).content.decode()
        return httpx2.Response(
            200, headers={"content-type": "text/event-stream"}, content=head + extra + tail
        )

    events = await collect(claude_provider(handle), THINKING)
    assert seen[0]["thinking"] == {"type": "adaptive"}
    assert "temperature" not in seen[0]
    assert [e.text for e in events if isinstance(e, TextDelta)] == ["Hi"]
    assert Usage(12, 30, 20) in events
    assert "SECRETTHOUGHT" not in repr(events)


async def test_claude_falls_back_to_a_budget_then_to_none() -> None:
    seen: list[dict[str, Any]] = []
    accepted = "enabled"

    def handle(request: httpx2.Request) -> httpx2.Response:
        body = body_of(request)
        seen.append(body)
        kind = body.get("thinking", {}).get("type")
        if kind is not None and kind != accepted:
            error = {"type": "error", "error": {"type": "invalid_request_error", "message": "no"}}
            return json_response(error, 400)
        return claude_stream(["ok"])

    await collect(claude_provider(handle), THINKING)
    assert seen[-1]["thinking"] == {"type": "enabled", "budget_tokens": 2000}
    accepted = "none"
    seen.clear()
    await collect(claude_provider(handle), THINKING)
    assert "thinking" not in seen[-1] and len(seen) == 3


async def test_claude_switches_thinking_off_when_reasoning_is_off() -> None:
    """Recent models think by default: off must be said, and a model that rejects the
    value is asked plainly."""
    seen: list[dict[str, Any]] = []
    rejects = False

    def handle(request: httpx2.Request) -> httpx2.Response:
        body = body_of(request)
        seen.append(body)
        if rejects and "thinking" in body:
            error = {"type": "error", "error": {"type": "invalid_request_error", "message": "no"}}
            return json_response(error, 400)
        return claude_stream(["ok"])

    claude._CANNOT_SWITCH_OFF.clear()  # noqa: SLF001
    await collect(claude_provider(handle), REQUEST)
    assert seen[-1]["thinking"] == {"type": "disabled"} and len(seen) == 1
    rejects = True
    seen.clear()
    await collect(claude_provider(handle), REQUEST)
    assert "thinking" not in seen[-1] and len(seen) == 2
    # The refusal is remembered: the next answer costs one request.
    seen.clear()
    await collect(claude_provider(handle), REQUEST)
    assert "thinking" not in seen[-1] and len(seen) == 1
    claude._CANNOT_SWITCH_OFF.clear()  # noqa: SLF001


async def test_local_server_is_asked_and_its_reasoning_is_never_passed_on() -> None:
    seen: list[dict[str, Any]] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(body_of(request))
        return openai_stream(["<think>SECRETTHOUGHT</think>", "Answer"])

    events = await collect(local_provider(handle), THINKING)
    assert seen[0]["reasoning_effort"] == "high"
    assert "".join(e.text for e in events if isinstance(e, TextDelta)) == "Answer"


def test_gemini_thinking_and_listing() -> None:
    assert gemini.thinking_config("gemini-2.5-pro").thinking_budget == -1
    later = gemini.thinking_config("gemini-3-pro")
    assert later.thinking_level == genai_types.ThinkingLevel.HIGH
    assert later.include_thoughts is None and later.thinking_budget is None
    model = genai_types.Model(name="models/gemini-3-pro", thinking=True)
    info = gemini._model_info(model)  # noqa: SLF001
    assert info is not None and info.reasoning is True
