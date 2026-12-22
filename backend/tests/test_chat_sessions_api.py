"""Chat session endpoints: ownership, visibility and sharing."""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.clock import FakeClock
from tests.conftest import ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.helpers import audit_events

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _providers(fake_provider: FakeProvider) -> FakeProvider:
    return fake_provider


ZERO = "00000000-0000-0000-0000-000000000000"
BODY = {"title": "Phishing triage", "provider": "local", "model": "llama3"}


async def create(c: AsyncClient, **over: object) -> dict[str, Any]:
    r = await c.post("/api/v1/sessions", json={**BODY, **over})
    assert r.status_code == 201, r.text
    body: dict[str, Any] = r.json()
    return body


async def test_requires_authentication(api_client: AsyncClient) -> None:
    for method, url in [
        ("GET", "/api/v1/sessions"),
        ("POST", "/api/v1/sessions"),
        ("GET", f"/api/v1/sessions/{ZERO}"),
        ("PATCH", f"/api/v1/sessions/{ZERO}"),
        ("DELETE", f"/api/v1/sessions/{ZERO}"),
    ]:
        assert (await api_client.request(method, url)).status_code == 401


async def test_requires_sessions_use_permission(make_user: MakeUser, client_for: ClientFor) -> None:
    c = await client_for(await make_user(permissions=["documents.read_shared"]))
    for method, url in [
        ("GET", "/api/v1/sessions"),
        ("POST", "/api/v1/sessions"),
        ("GET", f"/api/v1/sessions/{ZERO}"),
    ]:
        r = await c.request(method, url)
        assert r.status_code == 403
        assert r.json()["detail"]["code"] == "permission_denied"
    ok = await client_for(await make_user(permissions=["sessions.use"]))
    assert (await ok.get("/api/v1/sessions")).status_code == 200


async def test_create_get_list_update_delete(make_user: MakeUser, client_for: ClientFor) -> None:
    user = await make_user("owner")
    c = await client_for(user)
    s = await create(c)
    assert s["owner_id"] == str(user.id)
    assert s["owned"] is True
    assert s["visibility"] == "private"
    assert s["archived_at"] is None
    assert s.pop("template") is None  # only told at creation
    sid = s["id"]
    assert (await c.get(f"/api/v1/sessions/{sid}")).json() == s
    listing = (await c.get("/api/v1/sessions")).json()
    assert set(listing) == {"items", "total", "limit", "offset"}
    assert [i["id"] for i in listing["items"]] == [sid]
    r = await c.patch(
        f"/api/v1/sessions/{sid}", json={"title": "Renamed", "model": "m2", "provider": "claude"}
    )
    assert r.status_code == 200
    assert (r.json()["title"], r.json()["model"], r.json()["provider"]) == (
        "Renamed",
        "m2",
        "claude",
    )
    assert (await c.delete(f"/api/v1/sessions/{sid}")).status_code == 204
    assert (await c.get(f"/api/v1/sessions/{sid}")).status_code == 404
    assert (await c.delete(f"/api/v1/sessions/{sid}")).status_code == 404


async def test_create_validation(make_user: MakeUser, client_for: ClientFor) -> None:
    c = await client_for(await make_user("owner"))
    for bad in (
        {"title": ""},
        {"provider": ""},
        {"model": ""},
        {"title": "x" * 301},
        {"visibility": "shared"},
        {"owner_id": ZERO},
    ):
        assert (await c.post("/api/v1/sessions", json={**BODY, **bad})).status_code == 422, bad
    assert (await c.post("/api/v1/sessions", json={})).status_code == 422


async def test_update_validation(make_user: MakeUser, client_for: ClientFor) -> None:
    c = await client_for(await make_user("owner"))
    sid = (await create(c))["id"]
    for bad in (
        {"visibility": "public"},
        {"title": None},
        {"archived": None},
        {"owner_id": ZERO},
        {"title": ""},
    ):
        assert (await c.patch(f"/api/v1/sessions/{sid}", json=bad)).status_code == 422, bad


async def test_private_session_invisible_to_others_including_admins(
    make_user: MakeUser, client_for: ClientFor
) -> None:
    owner = await client_for(await make_user("owner"))
    sid = (await create(owner, title="secret plans"))["id"]
    others = [
        await client_for(await make_user("peer")),
        await client_for(await make_user("boss", role="admin")),
        await client_for(await make_user(permissions=["sessions.use", "users.manage"])),
    ]
    for c in others:
        r = await c.get(f"/api/v1/sessions/{sid}")
        assert r.status_code == 404
        assert r.json()["detail"]["code"] == "session_not_found"
        assert (await c.patch(f"/api/v1/sessions/{sid}", json={"title": "x"})).status_code == 404
        assert (await c.delete(f"/api/v1/sessions/{sid}")).status_code == 404
        for scope in ("all", "mine", "shared"):
            body = (await c.get("/api/v1/sessions", params={"scope": scope})).json()
            assert body["total"] == 0
            assert body["items"] == []
        assert "secret plans" not in (await c.get("/api/v1/sessions")).text
    assert (await owner.get(f"/api/v1/sessions/{sid}")).status_code == 200


async def test_shared_session_readable_not_writable_by_others(
    make_user: MakeUser, client_for: ClientFor
) -> None:
    owner = await client_for(await make_user("owner"))
    peer = await client_for(await make_user("peer"))
    sid = (await create(owner))["id"]
    assert (
        await owner.patch(f"/api/v1/sessions/{sid}", json={"visibility": "shared"})
    ).status_code == 200
    r = await peer.get(f"/api/v1/sessions/{sid}")
    assert r.status_code == 200
    assert r.json()["owned"] is False
    attempts: list[tuple[str, dict[str, Any] | None]] = [
        ("PATCH", {"title": "hijack"}),
        ("PATCH", {"visibility": "private"}),
        ("PATCH", {"archived": True}),
        ("DELETE", None),
    ]
    for method, payload in attempts:
        w = await peer.request(method, f"/api/v1/sessions/{sid}", json=payload)
        assert w.status_code == 403, (method, payload)
        assert w.json()["detail"]["code"] == "not_session_owner"
    again = (await owner.get(f"/api/v1/sessions/{sid}")).json()
    assert again["title"] == BODY["title"]
    assert again["visibility"] == "shared"


async def test_list_scopes(make_user: MakeUser, client_for: ClientFor) -> None:
    owner = await client_for(await make_user("owner"))
    peer = await client_for(await make_user("peer"))
    mine_private = (await create(owner, title="a"))["id"]
    mine_shared = (await create(owner, title="b"))["id"]
    await owner.patch(f"/api/v1/sessions/{mine_shared}", json={"visibility": "shared"})
    peer_own = (await create(peer, title="c"))["id"]

    async def ids(c: AsyncClient, scope: str) -> set[str]:
        body = (await c.get("/api/v1/sessions", params={"scope": scope})).json()
        return {i["id"] for i in body["items"]}

    assert await ids(owner, "all") == {mine_private, mine_shared}
    assert await ids(owner, "mine") == {mine_private, mine_shared}
    # Shared: sessions of others the caller may read (not the caller's own).
    assert await ids(owner, "shared") == set()
    assert await ids(peer, "all") == {peer_own, mine_shared}
    assert await ids(peer, "mine") == {peer_own}
    assert await ids(peer, "shared") == {mine_shared}
    listing = (await peer.get("/api/v1/sessions")).json()
    flags = {i["id"]: i["owned"] for i in listing["items"]}
    assert flags == {peer_own: True, mine_shared: False}
    assert (await owner.get("/api/v1/sessions", params={"scope": "bogus"})).status_code == 422


async def test_list_pagination_and_archive_filter(
    make_user: MakeUser, client_for: ClientFor
) -> None:
    c = await client_for(await make_user("owner"))
    created = [(await create(c, title=f"s{i}"))["id"] for i in range(3)]
    page = (await c.get("/api/v1/sessions", params={"limit": 2})).json()
    assert page["total"] == 3
    assert len(page["items"]) == 2
    assert (await c.get("/api/v1/sessions", params={"limit": 0})).status_code == 422
    r = await c.patch(f"/api/v1/sessions/{created[0]}", json={"archived": True})
    assert r.json()["archived_at"] is not None
    assert (await c.get("/api/v1/sessions")).json()["total"] == 2
    everything = await c.get("/api/v1/sessions", params={"include_archived": "true"})
    assert everything.json()["total"] == 3
    r = await c.patch(f"/api/v1/sessions/{created[0]}", json={"archived": False})
    assert r.json()["archived_at"] is None


async def test_share_and_unshare_are_audited(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, clock: FakeClock
) -> None:
    owner_user = await make_user("owner")
    c = await client_for(owner_user)
    sid = (await create(c))["id"]
    await c.patch(f"/api/v1/sessions/{sid}", json={"title": "no visibility change"})
    assert await audit_events(db_session, "session.shared") == []
    await c.patch(f"/api/v1/sessions/{sid}", json={"visibility": "shared"})
    await c.patch(f"/api/v1/sessions/{sid}", json={"visibility": "shared"})  # no-op
    await c.patch(f"/api/v1/sessions/{sid}", json={"visibility": "private"})
    shared = await audit_events(db_session, "session.shared")
    unshared = await audit_events(db_session, "session.unshared")
    assert len(shared) == len(unshared) == 1
    assert shared[0].actor_id == owner_user.id
    assert shared[0].target_type == "session"
    assert shared[0].target_id == sid
    assert shared[0].at == clock.now()


async def test_unsharing_hides_session_again(make_user: MakeUser, client_for: ClientFor) -> None:
    owner = await client_for(await make_user("owner"))
    peer = await client_for(await make_user("peer"))
    sid = (await create(owner))["id"]
    await owner.patch(f"/api/v1/sessions/{sid}", json={"visibility": "shared"})
    assert (await peer.get(f"/api/v1/sessions/{sid}")).status_code == 200
    await owner.patch(f"/api/v1/sessions/{sid}", json={"visibility": "private"})
    assert (await peer.get(f"/api/v1/sessions/{sid}")).status_code == 404


async def test_deactivated_user_token_stops_working(
    make_user: MakeUser, client_for: ClientFor
) -> None:
    owner_user = await make_user("owner")
    owner = await client_for(owner_user)
    admin = await client_for(await make_user(role="admin"))
    await admin.patch(f"/api/v1/users/{owner_user.id}", json={"is_active": False})
    assert (await owner.get("/api/v1/sessions")).status_code == 401
