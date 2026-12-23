"""Collaborative sessions, access model: team access, named members and levels, the
derived visibility and its transitions, member candidates, audit. Negative cases: an
outsider gets 404 everywhere, a participant manages nothing, a removed member loses
access at once."""

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.clock import FakeClock
from magi.casper.models import ChatSession, Message, SessionMember, User
from magi.main import create_app
from tests.conftest import ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.helpers import audit_events
from tests.test_orchestrator_api import ask
from tests.test_search import make_doc

pytestmark = pytest.mark.integration

API = "/api/v1"
TITLE = "Confidential triage TITLECANARY"


@pytest.fixture(autouse=True)
def _providers(fake_provider: FakeProvider, fake_embedder: Any) -> FakeProvider:
    return fake_provider


def code(r: Any) -> str:
    return str(r.json()["detail"]["code"])


async def create(c: AsyncClient, title: str = TITLE) -> str:
    r = await c.post(f"{API}/sessions", json={"title": title, "provider": "local", "model": "m"})
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


async def put_member(
    c: AsyncClient, sid: str, user: User | uuid.UUID, level: str = "read", **extra: Any
) -> Any:
    uid = user if isinstance(user, uuid.UUID) else user.id
    return await c.put(f"{API}/sessions/{sid}/members/{uid}", json={"level": level, **extra})


async def get(c: AsyncClient, sid: str) -> dict[str, Any]:
    r = await c.get(f"{API}/sessions/{sid}")
    assert r.status_code == 200, r.text
    body: dict[str, Any] = r.json()
    return body


async def visibility(db: AsyncSession, sid: str) -> tuple[str, str, int]:
    chat = await db.get(ChatSession, uuid.UUID(sid), populate_existing=True)
    assert chat is not None
    members = len(
        (
            await db.execute(
                select(SessionMember).where(SessionMember.session_id == uuid.UUID(sid))
            )
        ).all()
    )
    await db.commit()
    return chat.visibility, chat.team_access, members


# --- levels --------------------------------------------------------------------------


async def test_levels_follow_membership_team_access_and_the_permission(
    make_user: MakeUser, client_for: ClientFor
) -> None:
    owner_user = await make_user("owner", role="editor")
    owner = await client_for(owner_user)
    member_user = await make_user("member")
    member = await client_for(member_user)
    # Write access without ``sessions.collaborate``: reads only.
    plain_user = await make_user("plain", permissions=["sessions.use", "documents.read_shared"])
    plain = await client_for(plain_user)
    outsider = await client_for(await make_user("outsider"))
    sid = await create(owner)

    mine = await get(owner, sid)
    assert (mine["my_level"], mine["team_access"], mine["visibility"]) == (
        "owner",
        "none",
        "private",
    )
    assert (await outsider.get(f"{API}/sessions/{sid}")).status_code == 404

    assert (await put_member(owner, sid, member_user)).status_code == 200
    seen = await get(member, sid)
    assert (seen["my_level"], seen["owned"], seen["visibility"]) == ("read", False, "shared")
    assert seen["team_access"] == "none"
    assert (await outsider.get(f"{API}/sessions/{sid}")).status_code == 404
    assert (await put_member(owner, sid, member_user, "write")).status_code == 200
    assert (await get(member, sid))["my_level"] == "write"

    assert (await put_member(owner, sid, plain_user, "write")).status_code == 200
    assert (await get(plain, sid))["my_level"] == "read"

    # Team access: everybody reads; write for collaborators only.
    r = await owner.patch(f"{API}/sessions/{sid}", json={"team_access": "write"})
    assert r.status_code == 200 and r.json()["team_access"] == "write"
    assert r.json()["my_level"] == "owner"
    assert (await get(outsider, sid))["my_level"] == "write"
    assert (await get(plain, sid))["my_level"] == "read"
    # The higher of member and team level counts.
    assert (await put_member(owner, sid, member_user, "read")).status_code == 200
    assert (await get(member, sid))["my_level"] == "write"
    await owner.patch(f"{API}/sessions/{sid}", json={"team_access": "read"})
    assert (await get(member, sid))["my_level"] == "read"
    assert (await get(outsider, sid))["my_level"] == "read"


async def test_scope_shared_lists_readable_sessions_of_others(
    make_user: MakeUser, client_for: ClientFor
) -> None:
    owner = await client_for(await make_user("owner"))
    member_user = await make_user("member")
    member = await client_for(member_user)
    outsider = await client_for(await make_user("outsider"))
    invited = await create(owner, "invited")
    team = await create(owner, "team")
    hidden = await create(owner, "hidden")
    await put_member(owner, invited, member_user, "write")
    await owner.patch(f"{API}/sessions/{team}", json={"team_access": "read"})
    own = await create(member, "own")

    async def ids(c: AsyncClient, scope: str) -> dict[str, str]:
        body = (await c.get(f"{API}/sessions", params={"scope": scope})).json()
        return {i["id"]: i["my_level"] for i in body["items"]}

    assert await ids(member, "shared") == {invited: "write", team: "read"}
    assert await ids(member, "all") == {invited: "write", team: "read", own: "owner"}
    assert await ids(member, "mine") == {own: "owner"}
    assert await ids(outsider, "all") == {team: "read"}
    assert await ids(owner, "shared") == {}
    assert hidden in await ids(owner, "mine")


# --- outsiders and participants ------------------------------------------------------

_BODIES: dict[tuple[str, str], Any] = {
    ("POST", "/api/v1/sessions/{session_id}/tool-calls/{call_id}/decision"): {
        "decision": "once",
        "arguments_hash": "0" * 64,
    },
    ("POST", "/api/v1/sessions/{session_id}/tool-calls/{call_id}/answer"): {"text": "x"},
    ("PUT", "/api/v1/sessions/{session_id}/verdict"): {
        "verdict": "undetermined",
        "severity": "low",
    },
    ("POST", f"{API}/sessions/{{session_id}}/messages/{{message_id}}/edit"): {"content": "x"},
    ("POST", f"{API}/sessions/{{session_id}}/messages/{{message_id}}/compare"): {
        "provider": "local",
        "model": "m",
    },
    ("PATCH", "/api/v1/sessions/{session_id}"): {"title": "hijack"},
    ("PATCH", f"{API}/sessions/{{session_id}}/attachments/{{attachment_id}}"): {"tlp": "green"},
    ("PUT", "/api/v1/sessions/{session_id}/members/{user_id}"): {"level": "write"},
    ("PUT", "/api/v1/sessions/{session_id}/sources/{document_id}"): {"state": "none"},
    ("PUT", "/api/v1/sessions/{session_id}/collections"): {"collection_ids": []},
    ("POST", "/api/v1/sessions/{session_id}/messages"): {"content": "hijack"},
    ("PUT", "/api/v1/sessions/{session_id}/draft"): {"text": "hijack"},
    ("PUT", "/api/v1/sessions/{session_id}/messages/{message_id}/feedback"): {"rating": "up"},
}


def session_routes() -> list[tuple[str, str]]:
    schema = create_app().openapi()
    return sorted(
        (method.upper(), path)
        for path, operations in schema["paths"].items()
        if path.startswith(f"{API}/sessions/{{session_id}}")
        for method in operations
    )


async def test_an_outsider_gets_404_on_every_session_route(
    make_user: MakeUser, client_for: ClientFor, general_id: str, db_session: AsyncSession
) -> None:
    owner = await client_for(await make_user("owner", role="editor"))
    sid = await create(owner)
    await ask(owner, sid, "secret question")
    peer = await make_user("peer")
    await put_member(owner, sid, peer, "write")
    did = await make_doc(owner, general_id, "text", title="Doc", visibility="shared")
    answer = (
        await db_session.execute(
            text("SELECT id FROM messages WHERE session_id = :s AND role = 'assistant'"),
            {"s": sid},
        )
    ).scalar_one()
    await db_session.commit()
    files = {"file": ("TITLECANARY.txt", b"secret question")}
    r = await owner.post(f"{API}/sessions/{sid}/attachments", files=files)
    assert r.status_code == 201, r.text
    attached = r.json()["id"]
    # An administrator holds every permission and still is an outsider here.
    outsider = await client_for(await make_user("boss", role="admin"))
    routes = session_routes()
    assert len(routes) >= 15, routes
    for method, path in routes:
        url = (
            path.replace("{session_id}", sid)
            .replace("{user_id}", str(peer.id))
            .replace("{document_id}", did)
            .replace("{number}", "1")
            .replace("{step}", "1")
            .replace("{call_id}", str(answer))
            .replace("{message_id}", str(answer))
            .replace("{attachment_id}", attached)
        )
        body = _BODIES.get((method, path))
        if path.endswith("/save-as-document"):
            body = {"title": "x", "collection_id": general_id}
        r = await outsider.request(method, url, json=body)
        assert r.status_code == 404, (method, path, r.status_code, r.text)
        assert "secret question" not in r.text and "TITLECANARY" not in r.text
    r = await outsider.get(f"{API}/messages/{answer}/context")
    assert r.status_code == 404 and code(r) == "message_not_found"
    # Nothing changed.
    assert (await visibility(db_session, sid))[2] == 1


async def test_participants_manage_nothing(make_user: MakeUser, client_for: ClientFor) -> None:
    owner = await client_for(await make_user("owner"))
    member_user = await make_user("member")
    member = await client_for(member_user)
    other = await make_user("other")
    sid = await create(owner)
    await put_member(owner, sid, member_user, "write")
    await owner.patch(f"{API}/sessions/{sid}", json={"team_access": "write"})
    attempts = [
        member.get(f"{API}/sessions/{sid}/members"),
        member.get(f"{API}/sessions/{sid}/member-candidates"),
        put_member(member, sid, other, "write"),
        put_member(member, sid, member_user, "write"),
        member.delete(f"{API}/sessions/{sid}/members/{member_user.id}"),
        member.patch(f"{API}/sessions/{sid}", json={"team_access": "none"}),
        member.patch(f"{API}/sessions/{sid}", json={"visibility": "private"}),
        member.patch(f"{API}/sessions/{sid}", json={"title": "mine now"}),
        member.put(f"{API}/sessions/{sid}/collections", json={"collection_ids": []}),
        member.delete(f"{API}/sessions/{sid}"),
    ]
    for attempt in attempts:
        r = await attempt
        assert r.status_code == 403 and code(r) == "not_session_owner", r.text
    members = (await owner.get(f"{API}/sessions/{sid}/members")).json()
    assert [(m["user_id"], m["level"]) for m in members] == [(str(member_user.id), "write")]


async def test_removed_member_loses_access_immediately(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    owner = await client_for(await make_user("owner"))
    member_user = await make_user("member")
    member = await client_for(member_user)
    sid = await create(owner)
    await ask(owner, sid, "first question")
    await put_member(owner, sid, member_user, "write")
    assert (await member.get(f"{API}/sessions/{sid}/messages")).status_code == 200
    r = await owner.delete(f"{API}/sessions/{sid}/members/{member_user.id}")
    assert r.status_code == 204
    for url in (f"{API}/sessions/{sid}", f"{API}/sessions/{sid}/messages"):
        r = await member.get(url)
        assert r.status_code == 404 and code(r) == "session_not_found"
    r = await member.post(f"{API}/sessions/{sid}/messages", json={"content": "still here?"})
    assert r.status_code == 404
    assert (await member.get(f"{API}/sessions", params={"scope": "shared"})).json()["total"] == 0
    assert await visibility(db_session, sid) == ("private", "none", 0)
    r = await owner.delete(f"{API}/sessions/{sid}/members/{member_user.id}")
    assert r.status_code == 404 and code(r) == "member_not_found"


async def test_member_validation(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    owner_user = await make_user("owner")
    owner = await client_for(owner_user)
    gone = await make_user("gone", is_active=False)
    sid = await create(owner)
    r = await put_member(owner, sid, owner_user, "write")
    assert r.status_code == 422 and code(r) == "member_is_owner"
    for missing in (uuid.uuid4(), gone.id):
        r = await put_member(owner, sid, missing, "read")
        assert r.status_code == 404 and code(r) == "user_not_found"
    for bad in ({"level": "owner"}, {"level": "none"}, {}, {"level": "read", "extra": 1}):
        r = await owner.put(f"{API}/sessions/{sid}/members/{uuid.uuid4()}", json=bad)
        assert r.status_code == 422, bad
    r = await owner.patch(
        f"{API}/sessions/{sid}", json={"team_access": "read", "visibility": "shared"}
    )
    assert r.status_code == 422
    assert (
        await owner.patch(f"{API}/sessions/{sid}", json={"team_access": "all"})
    ).status_code == 422
    assert await visibility(db_session, sid) == ("private", "none", 0)
    assert await audit_events(db_session, "session.member_added") == []


# --- visibility, transitions, audit --------------------------------------------------


async def test_visibility_is_derived_and_every_transition_is_audited(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, clock: FakeClock
) -> None:
    owner_user = await make_user("owner")
    owner = await client_for(owner_user)
    a, b = await make_user("a"), await make_user("b")
    sid = await create(owner)

    async def actions() -> list[str]:
        return [
            e.action
            for e in await audit_events(db_session)
            if e.target_id == sid and e.action != "session.created"
        ]

    assert (await put_member(owner, sid, a, "read")).status_code == 200
    assert await visibility(db_session, sid) == ("shared", "none", 1)
    assert (await put_member(owner, sid, a, "read")).status_code == 200  # no-op
    assert (await put_member(owner, sid, a, "write")).json()["level"] == "write"
    assert (await put_member(owner, sid, b, "read")).status_code == 200
    await owner.patch(f"{API}/sessions/{sid}", json={"team_access": "write"})
    await owner.delete(f"{API}/sessions/{sid}/members/{a.id}")
    assert await visibility(db_session, sid) == ("shared", "write", 1)
    await owner.patch(f"{API}/sessions/{sid}", json={"team_access": "none"})
    assert await visibility(db_session, sid) == ("shared", "none", 1)  # b is still in
    await owner.delete(f"{API}/sessions/{sid}/members/{b.id}")
    assert await visibility(db_session, sid) == ("private", "none", 0)
    # Same timestamp for every event (the test clock): compare as a multiset.
    assert sorted(await actions()) == sorted(
        [
            "session.member_added",
            "session.shared",
            "session.member_level_changed",
            "session.member_added",
            "session.team_access_changed",
            "session.member_removed",
            "session.team_access_changed",
            "session.member_removed",
            "session.unshared",
        ]
    )

    events = [
        e
        for e in await audit_events(db_session)
        if e.target_id == sid and e.action != "session.created"
    ]
    by_action: dict[str, list[dict[str, Any]]] = {}
    for e in events:
        assert e.actor_id == owner_user.id and e.at == clock.now()
        assert e.details["personal"] is False  # shown to every auditor
        assert "TITLECANARY" not in str(e.details)
        by_action.setdefault(e.action, []).append(e.details)
    added = {"user_id": str(a.id), "level": "read", "personal": False}
    assert added in by_action["session.member_added"]
    assert by_action["session.member_level_changed"] == [
        {"user_id": str(a.id), "before": "read", "after": "write", "personal": False}
    ]
    removed = {"user_id": str(a.id), "level": "write", "personal": False}
    assert removed in by_action["session.member_removed"]
    changes = sorted(
        d["before"] + ">" + d["after"] for d in by_action["session.team_access_changed"]
    )
    assert changes == ["none>write", "write>none"]


async def test_legacy_visibility_switch(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    owner = await client_for(await make_user("owner"))
    a = await make_user("a")
    sid = await create(owner)
    r = await owner.patch(f"{API}/sessions/{sid}", json={"visibility": "shared"})
    assert (r.json()["visibility"], r.json()["team_access"]) == ("shared", "read")
    # ``shared`` never lowers a wider team access.
    await owner.patch(f"{API}/sessions/{sid}", json={"team_access": "write"})
    r = await owner.patch(f"{API}/sessions/{sid}", json={"visibility": "shared"})
    assert r.json()["team_access"] == "write"
    await put_member(owner, sid, a, "write")
    # ``private`` removes everything.
    r = await owner.patch(f"{API}/sessions/{sid}", json={"visibility": "private"})
    assert (r.json()["visibility"], r.json()["team_access"]) == ("private", "none")
    assert await visibility(db_session, sid) == ("private", "none", 0)
    removed = await audit_events(db_session, "session.member_removed")
    assert [e.details["user_id"] for e in removed] == [str(a.id)]
    # Members only, then ``shared``: the team gets read access too.
    await put_member(owner, sid, a, "read")
    r = await owner.patch(f"{API}/sessions/{sid}", json={"visibility": "shared"})
    assert r.json()["team_access"] == "read"
    # Shared at the start and when the member came back; already shared at the end.
    assert len(await audit_events(db_session, "session.shared")) == 2


async def test_first_share_through_a_member_needs_the_acknowledgement(
    make_user: MakeUser,
    client_for: ClientFor,
    general_id: str,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    owner = await client_for(await make_user("owner", role="editor"))
    member = await make_user("member")
    await make_doc(owner, general_id, "Zebra protocol PERSONALMARKER notes.", title="Mine")
    sid = await create(owner)
    fake_provider.deltas = ["See [S1]."]
    await ask(owner, sid, "zebra protocol notes")
    for attempt in (
        put_member(owner, sid, member, "read"),
        owner.patch(f"{API}/sessions/{sid}", json={"team_access": "read"}),
    ):
        r = await attempt
        assert r.status_code == 409 and code(r) == "personal_sources_require_acknowledgement"
        assert r.json()["detail"]["personal_sources"] == 1
    assert await visibility(db_session, sid) == ("private", "none", 0)
    r = await put_member(owner, sid, member, "read", acknowledge_personal_sources=True)
    assert r.status_code == 200
    (shared,) = await audit_events(db_session, "session.shared")
    assert shared.details["acknowledged"] is True
    # Already shared: further members need nothing.
    assert (await put_member(owner, sid, await make_user("x"), "read")).status_code == 200


async def test_first_share_waits_for_a_streaming_answer(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, clock: FakeClock
) -> None:
    owner = await client_for(await make_user("owner"))
    member = await make_user("member")
    sid = await create(owner)
    db_session.add(
        Message(
            session_id=uuid.UUID(sid),
            seq=1,
            role="assistant",
            content="",
            status="streaming",
            created_at=clock.now(),
            updated_at=clock.now(),
        )
    )
    await db_session.commit()
    r = await put_member(owner, sid, member, "read")
    assert r.status_code == 409 and code(r) == "stream_in_progress"
    assert await visibility(db_session, sid) == ("private", "none", 0)


# --- candidates ----------------------------------------------------------------------


async def test_member_candidates(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    owner_user = await make_user("owner")
    owner = await client_for(owner_user)
    for name in ("Alice Rossi", "Bob 100% Real", "Carla"):
        user = await make_user(f"u-{uuid.uuid4().hex[:6]}")
        user.display_name = name
        user.email = f"{uuid.uuid4().hex[:6]}@example.org"
    gone = await make_user("gone", is_active=False)
    gone.display_name = "Alice Gone"
    await db_session.commit()
    sid = await create(owner)

    r = await owner.get(f"{API}/sessions/{sid}/member-candidates", params={"q": "ali"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert [i["display_name"] for i in body["items"]] == ["Alice Rossi"]
    assert set(body["items"][0]) == {"id", "display_name"}  # never email, username or role
    assert "example.org" not in r.text and "u-" not in r.text
    r = await owner.get(f"{API}/sessions/{sid}/member-candidates", params={"q": "%"})
    assert [i["display_name"] for i in r.json()["items"]] == ["Bob 100% Real"]
    everyone = (await owner.get(f"{API}/sessions/{sid}/member-candidates")).json()
    names = [i["display_name"] for i in everyone["items"]]
    assert str(owner_user.id) not in {i["id"] for i in everyone["items"]}
    assert "Alice Gone" not in names and "Alice Rossi" in names
    page = await owner.get(f"{API}/sessions/{sid}/member-candidates", params={"limit": 1})
    assert page.json()["total"] == everyone["total"] and len(page.json()["items"]) == 1
    r = await owner.get(f"{API}/sessions/{sid}/member-candidates", params={"q": "x" * 101})
    assert r.status_code == 422

    reader = await client_for(await make_user("reader"))
    await owner.patch(f"{API}/sessions/{sid}", json={"team_access": "write"})
    r = await reader.get(f"{API}/sessions/{sid}/member-candidates")
    assert r.status_code == 403 and code(r) == "not_session_owner"
    # Any owner may search, for their own session.
    own = await create(reader)
    assert (await reader.get(f"{API}/sessions/{own}/member-candidates")).status_code == 200


async def test_members_list(make_user: MakeUser, client_for: ClientFor) -> None:
    owner = await client_for(await make_user("owner"))
    a = await make_user("a")
    sid = await create(owner)
    assert (await owner.get(f"{API}/sessions/{sid}/members")).json() == []
    await put_member(owner, sid, a, "write")
    (member,) = (await owner.get(f"{API}/sessions/{sid}/members")).json()
    assert set(member) == {"user_id", "display_name", "deleted", "level", "added_at"}
    assert (member["user_id"], member["level"]) == (str(a.id), "write")


async def test_new_session_role_permission_is_seeded(db_session: AsyncSession) -> None:
    from magi.casper.models import Role

    roles = {r.name: r for r in (await db_session.execute(select(Role))).scalars()}
    for name in ("reader", "editor", "admin"):
        assert "sessions.collaborate" in roles[name].permissions
