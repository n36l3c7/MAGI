"""Whether a model calls tools: declared, overridden by an admin, or seen to refuse them."""

from typing import Any

import httpx2
import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar.registry import registry
from magi.balthasar.types import ModelInfo, ProviderError
from tests.conftest import ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.nik_helpers import NIK
from tests.sdk_mock import body_of, json_response
from tests.test_adapters import local_provider
from tests.test_api_keys import with_key  # noqa: F401  (a fixture)
from tests.test_nik_playbooks import Scene, scene  # noqa: F401  (a fixture)
from tests.test_orchestrator_api import new_session
from tests.test_participant_asking import ask_ok, listed
from tests.test_runs import ann, audited, code  # noqa: F401  (a fixture)

pytestmark = pytest.mark.integration

API = "/api/v1"
URL = f"{API}/providers/local/models"
REFUSAL = ProviderError("bad_request", "no tools", code="tools_unsupported")


@pytest.fixture
async def boss(
    make_user: MakeUser, client_for: ClientFor, fake_provider: FakeProvider
) -> AsyncClient:
    fake_provider.models = [ModelInfo("llama3", "Llama")]
    return await client_for(await make_user("chief", role="admin"))


async def shown(c: AsyncClient) -> tuple[Any, Any]:
    (model,) = [m for m in (await c.get(URL)).json()["items"] if m["id"] == "llama3"]
    return model["tools"], model["tools_override"]


async def test_an_override_decides_and_is_audited(
    boss: AsyncClient, db_session: AsyncSession
) -> None:
    assert await shown(boss) == (None, None)
    r = await boss.patch(f"{URL}/llama3", json={"tools": False})
    assert (r.status_code, r.json()["tools"], r.json()["tools_override"]) == (200, False, False)
    r = await boss.patch(f"{URL}/llama3", json={"tools": None})
    assert (r.json()["tools"], r.json()["tools_override"]) == (None, None)
    events = await audited(db_session, "provider.model_updated")
    assert sorted((e.details["tools"] for e in events), key=str) == [False, None]


async def test_a_refusal_is_stored_audited_and_told_once(
    ann: AsyncClient,  # noqa: F811
    boss: AsyncClient,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    sid = await new_session(ann)
    fake_provider.script = lambda r: REFUSAL if r.tools else "plain"
    await ask_ok(ann, sid, "q")
    assert await shown(boss) == (False, None)
    # From now on no tools are sent.
    await ask_ok(ann, sid, "q")
    assert fake_provider.requests[-1].tools == ()
    assert (await listed(ann, sid))[-1]["tools"] == "unsupported"
    # An admin who insists is refused again, and told again only once.
    assert (await boss.patch(f"{URL}/llama3", json={"tools": True})).status_code == 200
    await ask_ok(ann, sid, "q")
    await ask_ok(ann, sid, "q")

    events = await audited(db_session, "provider.model_updated")
    detected = [e for e in events if e.details.get("detected")]
    assert len(detected) == 2
    assert detected[0].details == {"model": "llama3", "tools": False, "detected": True}
    items = (await boss.get(f"{API}/notifications")).json()["items"]
    told = [i for i in items if i["kind"] == "provider.model_without_tools"]
    assert told and told[0]["params"]["model"] == "llama3"
    others = await db_session.execute(
        text(
            "SELECT count(*) FROM notifications n JOIN users u ON u.id = n.user_id "
            "WHERE n.kind = 'provider.model_without_tools' AND u.username <> 'chief'"
        )
    )
    assert others.scalar_one() == 0
    # "As the provider says" forgets the refusal.
    r = await boss.patch(f"{URL}/llama3", json={"tools": None})
    assert (r.json()["tools"], r.json()["tools_override"]) == (None, None)


async def test_a_playbook_cannot_use_a_model_without_tools(
    scene: Scene,  # noqa: F811
) -> None:
    scene.fake.models = [ModelInfo("llama3", "Llama")]
    await registry.invalidate()
    scene.fake.script = lambda _: "ok"
    first = await scene.start()
    await scene.until(first["run_id"], "done")
    r = await scene.boss.patch(f"{URL}/llama3", json={"tools": False})
    assert r.status_code == 200, r.text
    r = await scene.key.post(f"{NIK}/sessions", json=scene.body(playbook_step_id="step-2"))
    assert (r.status_code, code(r)) == (422, "model_without_tools")
    url = f"{NIK}/sessions/{first['session_id']}/questions"
    ask = {"question": "And now?", "playbook_run_id": "run-1", "playbook_step_id": "step-3"}
    r = await scene.key.post(url, json=ask)
    assert (r.status_code, code(r)) == (422, "model_without_tools")
    # A request already made is answered as before.
    assert await scene.start() == first | {"created": False}


@pytest.mark.parametrize(
    ("capabilities", "expected"),
    [(["completion", "tools"], True), (["completion"], False), (None, None)],
)
async def test_a_local_server_declares_what_its_models_can(
    capabilities: list[str] | None, expected: bool | None
) -> None:
    asked: list[str] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/v1/models":
            data = [{"id": name, "object": "model"} for name in ("a", "b")]
            return json_response({"object": "list", "data": data})
        assert request.url.path == "/api/show"
        asked.append(body_of(request)["model"])
        if capabilities is None:
            return json_response({"error": "not found"}, 404)
        return json_response({"capabilities": capabilities})

    models = await local_provider(handle).list_models()
    assert [m.tools for m in models] == [expected, expected]
    # A server without the endpoint is asked once.
    assert sorted(asked) == (["a"] if capabilities is None else ["a", "b"])
