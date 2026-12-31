"""Models added by hand and capability overrides: ``providers.manage``, audited, verified
with one call that carries nothing of anybody."""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar.types import ModelInfo, ProviderError
from tests.conftest import ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.helpers import audit_events

pytestmark = pytest.mark.integration

API = "/api/v1"
MODELS = f"{API}/providers/local/models"


@pytest.fixture(autouse=True)
def _providers(fake_provider: FakeProvider) -> FakeProvider:
    fake_provider.models = [ModelInfo(id="llama3", display_name="Llama", vision=False)]
    return fake_provider


@pytest.fixture
async def c(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    return await client_for(await make_user("boss", role="admin"))


def code(r: Any) -> str:
    return str(r.json()["detail"]["code"])


async def session(c: AsyncClient, model: str) -> Any:
    body = {"title": "T", "provider": "local", "model": model}
    return await c.post(f"{API}/sessions", json=body)


async def listing(c: AsyncClient) -> dict[str, dict[str, Any]]:
    r = await c.get(MODELS)
    assert r.status_code == 200, r.text
    return {m["id"]: m for m in r.json()["items"]}


async def test_add_use_and_remove(
    c: AsyncClient, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    assert code(await session(c, "org/new:7b")) == "unknown_model"
    r = await c.post(MODELS, json={"model_id": "org/new:7b", "vision": True})
    assert r.status_code == 201, r.text
    assert r.json() == {
        "id": "org/new:7b",
        "display_name": "org/new:7b",
        "context_window": None,
        "vision": True,
        "reasoning": None,
        "tools": None,
        "manual": True,
        "vision_override": True,
        "reasoning_override": None,
        "tools_override": None,
    }
    sent = fake_provider.requests[-1]
    assert (sent.model, sent.system, len(sent.messages)) == ("org/new:7b", None, 1)
    listed = await listing(c)
    assert listed["org/new:7b"]["manual"] is True and listed["llama3"]["manual"] is False
    assert (await session(c, "org/new:7b")).status_code == 201

    for again in ("org/new:7b", "llama3"):
        r = await c.post(MODELS, json={"model_id": again})
        assert (r.status_code, code(r)) == (409, "model_exists")

    assert (await c.delete(f"{MODELS}/org/new:7b")).status_code == 204
    assert "org/new:7b" not in await listing(c)
    assert code(await session(c, "org/new:7b")) == "unknown_model"
    for missing in ("org/new:7b", "llama3"):
        r = await c.delete(f"{MODELS}/{missing}")
        assert (r.status_code, code(r)) == (404, "model_not_found")
    actions = [e.action for e in await audit_events(db_session) if "provider.model" in e.action]
    assert sorted(actions) == ["provider.model_added", "provider.model_removed"]


async def test_a_model_that_does_not_answer_is_not_stored(
    c: AsyncClient, fake_provider: FakeProvider
) -> None:
    fake_provider.script = lambda _: ProviderError("bad_request", "no such model")
    r = await c.post(MODELS, json={"model_id": "ghost"})
    assert (r.status_code, code(r)) == (422, "model_check_failed")
    assert "ghost" not in await listing(c)
    r = await c.post(MODELS, json={"model_id": "a//b"})
    assert (r.status_code, code(r)) == (422, "invalid_model")


async def test_the_check_is_paid_like_any_other_call(
    c: AsyncClient, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    async def ledger() -> list[tuple[Any, ...]]:
        rows = await db_session.execute(
            text(
                "SELECT purpose, provider_id, model, input_tokens, output_tokens, u.username "
                "FROM usage_events e JOIN users u ON u.id = e.user_id ORDER BY e.created_at"
            )
        )
        await db_session.commit()
        return [tuple(r) for r in rows.all()]

    assert (await c.post(MODELS, json={"model_id": "one"})).status_code == 201
    expected = ("model_check", "local", "one", 12, 3, "boss")
    assert await ledger() == [expected]
    usage = (await c.get(f"{API}/usage", params={"purpose": "model_check"})).json()
    assert usage["totals"]["calls"] == 1 and usage["totals"]["answers"] == 0

    # Over the budget with the hard stop on, nothing is sent nor stored.
    await db_session.execute(
        text(
            "INSERT INTO model_prices (provider_id, model, input_per_million, output_per_million, "
            "valid_from) VALUES ('local', 'one', 1000000, 0, now() - interval '1 day')"
        )
    )
    await db_session.commit()
    budget = {"provider_id": "local", "monthly_limit": 5, "hard_stop": True}
    r = await c.put(f"{API}/usage/budgets", json=[budget])
    assert r.status_code < 300, r.text
    sent = len(fake_provider.requests)
    r = await c.post(MODELS, json={"model_id": "two"})
    assert (r.status_code, code(r)) == (409, "budget_exceeded")
    assert len(fake_provider.requests) == sent and "two" not in await listing(c)
    assert await ledger() == [expected]
    r = await c.put(f"{API}/usage/budgets", json=[budget | {"hard_stop": False}])
    assert (await c.post(MODELS, json={"model_id": "two"})).status_code == 201
    in_flight = await db_session.execute(text("SELECT count(*) FROM model_calls_in_flight"))
    assert in_flight.scalar_one() == 0


async def test_manual_models_are_there_when_the_provider_lists_nothing(
    c: AsyncClient, fake_provider: FakeProvider
) -> None:
    fake_provider.models = None
    assert (await c.post(MODELS, json={"model_id": "solo"})).status_code == 201
    assert set(await listing(c)) == {"solo"}


async def test_overrides(c: AsyncClient) -> None:
    url = f"{MODELS}/llama3"
    r = await c.patch(url, json={"vision": True, "reasoning": True})
    assert r.status_code == 200, r.text
    assert (r.json()["vision"], r.json()["reasoning"], r.json()["manual"]) == (True, True, False)
    # Null goes back to what the provider says.
    r = await c.patch(url, json={"vision": None, "reasoning": None})
    assert (r.json()["vision"], r.json()["reasoning"]) == (False, None)
    assert r.json()["vision_override"] is None
    r = await c.patch(f"{MODELS}/absent", json={"vision": True})
    assert (r.status_code, code(r)) == (404, "model_not_found")


async def test_needs_providers_manage(make_user: MakeUser, client_for: ClientFor) -> None:
    editor = await client_for(await make_user("ed", role="editor"))
    for response in (
        await editor.post(MODELS, json={"model_id": "x"}),
        await editor.patch(f"{MODELS}/llama3", json={"vision": True}),
        await editor.delete(f"{MODELS}/llama3"),
    ):
        assert response.status_code == 403
    assert (await editor.get(MODELS)).status_code == 200
