"""Rule 6 matrix: sessions are private by default, shared one by one, and sharing and
unsharing take effect at once.

A private session of the author does not exist for anybody else (404 identical to an
unknown id, admin included). A shared session is readable but not writable by others.
"""

from dataclasses import dataclass
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.matrix_helpers import (
    ACTORS,
    API,
    LOGGED_IN,
    World,
    build_world,
    new_id,
    send,
    shape,
)

pytestmark = pytest.mark.integration


@pytest.fixture
async def world(
    make_user: MakeUser,
    client_for: ClientFor,
    api_client: AsyncClient,
    db_session: AsyncSession,
    general_id: str,
    fake_provider: FakeProvider,
    fake_embedder: Any,
) -> World:
    return await build_world(
        make_user, client_for, api_client, db_session, general_id, fake_provider
    )


@dataclass(frozen=True)
class Probe:
    name: str
    method: str
    path: str  # placeholders: {sid} {doc} {mid}
    json: Any = None
    reads: bool = False


PROBES = [
    Probe("get", "GET", "/sessions/{sid}", reads=True),
    Probe("rename", "PATCH", "/sessions/{sid}", {"title": "renamed by someone else"}),
    Probe("share", "PATCH", "/sessions/{sid}", {"team_access": "read"}),
    Probe("unshare", "PATCH", "/sessions/{sid}", {"team_access": "none"}),
    Probe("archive", "PATCH", "/sessions/{sid}", {"archived": True}),
    Probe("change_model", "PATCH", "/sessions/{sid}", {"provider": "claude", "model": "m1"}),
    Probe("delete", "DELETE", "/sessions/{sid}"),
    Probe("messages", "GET", "/sessions/{sid}/messages", reads=True),
    Probe("post_message", "POST", "/sessions/{sid}/messages", {"content": "hello"}),
    Probe("sources", "GET", "/sessions/{sid}/sources", reads=True),
    Probe("summary", "GET", "/sessions/{sid}/summary", reads=True),
    Probe("pin", "PUT", "/sessions/{sid}/sources/{doc}", {"state": "pinned"}),
    Probe("exclude", "PUT", "/sessions/{sid}/sources/{doc}", {"state": "excluded"}),
    Probe("clear", "PUT", "/sessions/{sid}/sources/{doc}", {"state": "none"}),
    Probe("get_collections", "GET", "/sessions/{sid}/collections", reads=True),
    Probe("set_collections", "PUT", "/sessions/{sid}/collections", {"collection_ids": []}),
    Probe("context", "GET", "/sessions/{sid}/messages/{mid}/context", reads=True),
    Probe("cited_version", "GET", "/sessions/{sid}/sources/{doc}/versions/1", reads=True),
    Probe(
        "save_as_research",
        "POST",
        "/sessions/{sid}/save-as-document",
        {"title": "Copy", "collection_id": "{general}"},
    ),
]


def body_of(probe: Probe, w: World) -> Any:
    if probe.json is None:
        return None
    return {k: (w.general if v == "{general}" else v) for k, v in probe.json.items()}


async def aim(w: World, actor: Any, probe: Probe, *, sid: str, mid: str) -> Any:
    ids = {"sid": sid, "doc": w.docs["shared"], "mid": mid}
    return await send(actor.client, probe.method, probe.path, ids, json=body_of(probe, w))


async def state_of(w: World, sid: str) -> dict[str, Any]:
    a = w.author.client
    session = (await a.get(f"{API}/sessions/{sid}")).json()
    messages = (await a.get(f"{API}/sessions/{sid}/messages")).json()
    sources = (await a.get(f"{API}/sessions/{sid}/sources")).json()["items"]
    collections = (await a.get(f"{API}/sessions/{sid}/collections")).json()
    return {
        "session": session,
        "messages": [(m["id"], m["role"], m["content"]) for m in messages["items"]],
        "sources": sources,
        "collections": collections,
    }


async def test_a_private_session_does_not_exist_for_anyone_else(world: World) -> None:
    w = world
    before = await state_of(w, w.sid_private)
    assert before["session"]["visibility"] == "private"
    failures: list[str] = []
    checked = 0
    for probe in PROBES:
        for name in ACTORS:
            actor = w.actors[name]
            hidden = await aim(w, actor, probe, sid=w.sid_private, mid=w.mid_private)
            absent = await aim(w, actor, probe, sid=new_id(), mid=new_id())
            checked += 1
            if shape(hidden) != shape(absent):
                failures.append(f"{probe.name}/{name}: {shape(hidden)[0]} != {shape(absent)[0]}")
            expected = 401 if name in ("anonymous", "deactivated") else 404
            if hidden.status_code != expected:
                failures.append(f"{probe.name}/{name}: {hidden.status_code} instead of {expected}")
    assert checked == len(PROBES) * len(ACTORS)
    # Neither listed nor counted for anyone else.
    for name in LOGGED_IN:
        c = w.actors[name].client
        for scope in ("all", "shared", "mine"):
            r = await c.get(f"{API}/sessions", params={"scope": scope, "limit": 200})
            listed = {s["id"] for s in r.json()["items"]}
            if w.sid_private in listed:
                failures.append(f"{name}: private session listed in scope {scope}")
            if r.json()["total"] != len(listed):
                failures.append(f"{name}: total counts hidden sessions ({scope})")
    assert not failures, failures
    # Nothing the others tried changed it.
    assert await state_of(w, w.sid_private) == before


def expected_refusal(probe: Probe) -> str:
    # Sharing with ``visibility`` opens a session to the team for reading: asking needs
    # the write level; everything else stays with the owner.
    return "session_read_only" if probe.name == "post_message" else "not_session_owner"


async def test_a_shared_session_is_readable_but_not_writable_by_others(world: World) -> None:
    w = world
    sid, mid = w.sid_shared, w.mid_shared
    before = await state_of(w, sid)
    assert before["session"]["visibility"] == "shared"
    failures: list[str] = []
    for probe in PROBES:
        for name in LOGGED_IN:
            r = await aim(w, w.actors[name], probe, sid=sid, mid=mid)
            tag = f"{probe.name}/{name}"
            if probe.reads:
                if r.status_code != 200:
                    failures.append(f"{tag}: read refused ({r.status_code})")
            elif r.status_code != 403 or r.json()["detail"]["code"] != expected_refusal(probe):
                failures.append(f"{tag}: write not refused ({r.status_code})")
    assert not failures, failures
    assert await state_of(w, sid) == before


async def test_unsharing_closes_the_session_at_once_and_sharing_reopens_it(world: World) -> None:
    w = world
    sid, mid = w.sid_shared, w.mid_shared
    a = w.author.client
    reads = [p for p in PROBES if p.reads]
    for name in LOGGED_IN:
        assert (await aim(w, w.actors[name], reads[0], sid=sid, mid=mid)).status_code == 200

    r = await a.patch(f"{API}/sessions/{sid}", json={"team_access": "none"})
    assert r.status_code == 200
    failures: list[str] = []
    for probe in PROBES:
        for name in LOGGED_IN:
            hidden = await aim(w, w.actors[name], probe, sid=sid, mid=mid)
            absent = await aim(w, w.actors[name], probe, sid=new_id(), mid=new_id())
            if shape(hidden) != shape(absent) or hidden.status_code != 404:
                failures.append(f"{probe.name}/{name}: {hidden.status_code} after unsharing")
    assert not failures, failures
    # The owner still has everything.
    assert (await a.get(f"{API}/sessions/{sid}/messages")).json()["total"] == 2

    # Sharing again needs the acknowledgement about personal sources, then reopens it.
    refused = await a.patch(f"{API}/sessions/{sid}", json={"team_access": "read"})
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "personal_sources_require_acknowledgement"
    r = await a.patch(
        f"{API}/sessions/{sid}",
        json={"team_access": "read", "acknowledge_personal_sources": True},
    )
    assert r.status_code == 200
    for probe in reads:
        for name in LOGGED_IN:
            assert (await aim(w, w.actors[name], probe, sid=sid, mid=mid)).status_code == 200


async def test_deleting_a_session_removes_it_for_everyone(world: World) -> None:
    w = world
    r = await w.author.client.delete(f"{API}/sessions/{w.sid_shared}")
    assert r.status_code == 204
    for name in LOGGED_IN:
        for probe in (p for p in PROBES if p.reads):
            hidden = await aim(w, w.actors[name], probe, sid=w.sid_shared, mid=w.mid_shared)
            absent = await aim(w, w.actors[name], probe, sid=new_id(), mid=new_id())
            assert shape(hidden) == shape(absent) and hidden.status_code == 404


async def test_new_sessions_start_private_and_sharing_needs_the_owner(
    make_user: MakeUser, client_for: ClientFor, fake_provider: FakeProvider
) -> None:
    owner = await client_for(await make_user("owner", role="editor"))
    r = await owner.post(f"{API}/sessions", json={"title": "t", "provider": "local", "model": "m"})
    assert r.status_code == 201 and r.json()["visibility"] == "private"
    sid = r.json()["id"]
    others = [
        await client_for(await make_user(permissions=["sessions.use"])),
        await client_for(await make_user(role="admin")),
    ]
    for c in others:
        assert (await c.get(f"{API}/sessions/{sid}")).status_code == 404
    assert (
        await owner.patch(f"{API}/sessions/{sid}", json={"team_access": "read"})
    ).status_code == 200
    for c in others:
        assert (await c.get(f"{API}/sessions/{sid}")).status_code == 200
        r = await c.patch(f"{API}/sessions/{sid}", json={"team_access": "none"})
        assert r.status_code == 403
