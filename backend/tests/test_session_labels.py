"""Labels and pins are one user's own: nobody sees or touches another user's, and they go
with the user. The sessions a deleted user leaves ownerless are listed without content."""

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.models import User
from magi.config import get_settings
from tests.conftest import DEFAULT_PASSWORD, ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.test_orchestrator_api import ask, new_session

pytestmark = pytest.mark.integration

API = "/api/v1"


@pytest.fixture(autouse=True)
def _providers(fake_provider: FakeProvider, fake_embedder: Any) -> FakeProvider:
    return fake_provider


@pytest.fixture
async def alice(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    return await client_for(await make_user("alice", role="editor"))


@pytest.fixture
async def bob_user(make_user: MakeUser) -> User:
    return await make_user("bob", role="editor")


@pytest.fixture
async def bob(bob_user: User, client_for: ClientFor) -> AsyncClient:
    return await client_for(bob_user)


@pytest.fixture
async def boss(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    return await client_for(await make_user("boss", role="admin"))


def code(r: Any) -> str:
    return str(r.json()["detail"]["code"])


async def label(c: AsyncClient, name: str) -> str:
    r = await c.post(f"{API}/session-labels", json={"name": name})
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


async def listed(c: AsyncClient, **params: Any) -> list[dict[str, Any]]:
    r = await c.get(f"{API}/sessions", params=params)
    assert r.status_code == 200, r.text
    assert r.json()["total"] == len(r.json()["items"])
    return list(r.json()["items"])


async def share(c: AsyncClient, sid: str) -> None:
    r = await c.patch(f"{API}/sessions/{sid}", json={"team_access": "read"})
    assert r.status_code == 200, r.text


async def test_labels_and_pins_filter_and_order_the_callers_list(alice: AsyncClient) -> None:
    first, second = await new_session(alice), await new_session(alice)
    hunting = await label(alice, "Hunting")
    r = await alice.post(f"{API}/session-labels", json={"name": "hunting"})
    assert (r.status_code, code(r)) == (409, "label_exists")
    url = f"{API}/session-labels/{hunting}/sessions/{first}"
    assert (await alice.put(url)).status_code == 204
    assert (await alice.put(url)).status_code == 204
    assert (await alice.put(f"{API}/sessions/{first}/pin")).status_code == 204

    items = await listed(alice)
    assert [s["id"] for s in items] == [first, second]
    assert items[0]["pinned"] is True
    assert items[0]["labels"] == [{"id": hunting, "name": "Hunting"}]
    assert (items[1]["pinned"], items[1]["labels"]) == (False, [])
    assert [s["id"] for s in await listed(alice, label=hunting)] == [first]
    assert [s["id"] for s in await listed(alice, pinned="true")] == [first]
    assert [s["id"] for s in await listed(alice, pinned="false")] == [second]
    assert (await alice.get(f"{API}/sessions/{first}")).json()["pinned"] is True

    renamed = await alice.patch(f"{API}/session-labels/{hunting}", json={"name": "Threats"})
    assert renamed.json() == {"id": hunting, "name": "Threats"}
    assert (await alice.delete(url)).status_code == 204
    assert await listed(alice, label=hunting) == []
    await alice.put(url)
    assert (await alice.delete(f"{API}/session-labels/{hunting}")).status_code == 204
    assert (await alice.get(f"{API}/session-labels")).json()["items"] == []
    assert (await alice.delete(f"{API}/sessions/{first}/pin")).status_code == 204
    assert (await listed(alice, pinned="true")) == []


async def test_nobody_sees_or_touches_another_users_labels_and_pins(
    alice: AsyncClient, bob: AsyncClient
) -> None:
    sid = await new_session(alice)
    private = await label(alice, "ALICESECRET")
    await alice.put(f"{API}/session-labels/{private}/sessions/{sid}")
    await alice.put(f"{API}/sessions/{sid}/pin")
    await share(alice, sid)

    seen = await bob.get(f"{API}/sessions/{sid}")
    assert (seen.json()["labels"], seen.json()["pinned"]) == ([], False)
    assert "ALICESECRET" not in (await bob.get(f"{API}/sessions")).text
    assert (await bob.get(f"{API}/session-labels")).json()["items"] == []
    assert await listed(bob, label=private) == []
    assert await listed(bob, pinned="true") == []
    own = await label(bob, "mine")
    for response in (
        await bob.patch(f"{API}/session-labels/{private}", json={"name": "x"}),
        await bob.delete(f"{API}/session-labels/{private}"),
        await bob.put(f"{API}/session-labels/{private}/sessions/{sid}"),
        await bob.delete(f"{API}/session-labels/{private}/sessions/{sid}"),
    ):
        assert (response.status_code, code(response)) == (404, "label_not_found")
    # Bob's own pin and label on the same session do not touch Alice's.
    await bob.put(f"{API}/session-labels/{own}/sessions/{sid}")
    await bob.delete(f"{API}/sessions/{sid}/pin")
    mine = (await alice.get(f"{API}/sessions/{sid}")).json()
    assert mine["pinned"] is True and [x["name"] for x in mine["labels"]] == ["ALICESECRET"]


async def test_only_readable_sessions_can_be_labelled_or_pinned(
    alice: AsyncClient, bob: AsyncClient
) -> None:
    sid = await new_session(alice)
    own = await label(bob, "mine")
    for response in (
        await bob.put(f"{API}/session-labels/{own}/sessions/{sid}"),
        await bob.put(f"{API}/sessions/{sid}/pin"),
        await bob.put(f"{API}/sessions/{uuid.uuid4()}/pin"),
    ):
        assert (response.status_code, code(response)) == (404, "session_not_found")


async def test_deleted_with_the_user_and_ownerless_sessions_carry_no_content(
    alice: AsyncClient,
    bob: AsyncClient,
    boss: AsyncClient,
    bob_user: User,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "deleted_user_days", 0)
    sid = await new_session(bob)
    await ask(bob, sid, "BOBQUESTION")
    await share(bob, sid)
    mine = await label(bob, "mine")
    await bob.put(f"{API}/session-labels/{mine}/sessions/{sid}")
    await bob.put(f"{API}/sessions/{sid}/pin")
    assert (await boss.get(f"{API}/sessions/ownerless")).json()["total"] == 0

    r = await boss.post(
        f"{API}/users/{bob_user.id}/delete", json={"current_password": DEFAULT_PASSWORD}
    )
    assert r.status_code < 300, r.text
    for table in ("session_labels", "session_label_links", "session_pins"):
        count = await db_session.execute(text(f"SELECT count(*) FROM {table}"))  # noqa: S608
        assert count.scalar_one() == 0, table

    page = await boss.get(f"{API}/sessions/ownerless")
    assert page.status_code == 200, page.text
    (item,) = page.json()["items"]
    assert set(item) == {"id", "archived_at", "members", "messages"}
    assert (item["id"], item["members"], item["messages"]) == (sid, 0, 2)
    assert "BOBQUESTION" not in page.text and "Triage" not in page.text
    refused = await alice.get(f"{API}/sessions/ownerless")
    assert refused.status_code == 403
    assert (await boss.delete(f"{API}/sessions/{sid}")).status_code == 204
    assert (await boss.get(f"{API}/sessions/ownerless")).json()["total"] == 0
