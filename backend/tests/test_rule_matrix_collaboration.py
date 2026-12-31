"""Collaborative sessions: the rules of section 7 hold for every participant separately.

Part 1 is a route matrix. Every route under ``/sessions`` (enumerated from the app, so a
route added without a row here fails) is aimed at every kind of actor and must give the
expected answer: outsiders and removed members get 404 everywhere, the owner-only
actions refuse every participant with ``not_session_owner``, asking and drafting need
the effective write level, reading is open to every reader.

Part 2 holds the disclosure cases, one test each: personal documents, AT Field, the
saved context of someone else's answer, member candidates, session lists, the audit log
and the logs.
"""

import logging
import uuid
from dataclasses import dataclass
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.models import AuditEvent, User
from magi.main import create_app
from tests.conftest import AuthHeaders, ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.live_helpers import live, wait_closed, wait_for
from tests.test_orchestrator_api import (
    KERBEROS,
    ask,
    collection,
    contexts,
    items_of,
    new_session,
    sent_turn,
)
from tests.test_search import make_doc

pytestmark = pytest.mark.integration

API = "/api/v1"
TOPIC = "kerberoasting detection"


@pytest.fixture(autouse=True)
def _providers(fake_provider: FakeProvider, fake_embedder: Any) -> FakeProvider:
    return fake_provider


def code(r: Any) -> str | None:
    try:
        return str(r.json()["detail"]["code"])
    except (KeyError, TypeError, ValueError):
        return None


async def member(owner: AsyncClient, sid: str, user: User, level: str) -> None:
    r = await owner.put(
        f"{API}/sessions/{sid}/members/{user.id}",
        json={"level": level, "acknowledge_personal_sources": True},
    )
    assert r.status_code == 200, r.text


async def answer_of(db: AsyncSession, sid: str, nth: int = -1) -> str:
    rows = (
        await db.execute(
            text(
                "SELECT id FROM messages WHERE session_id = :s AND role = 'assistant' ORDER BY seq"
            ),
            {"s": sid},
        )
    ).scalars()
    found = [str(r) for r in rows]
    await db.commit()
    return found[nth]


# --- part 1: the route matrix --------------------------------------------------------


@dataclass(frozen=True)
class Spec:
    kind: str  # see ``expected``
    ok: int  # the status of the allowed call
    body: Any = None


# The truth, read from the code: reads for every reader; PATCH, DELETE, members,
# candidates, collections, sources, take-floor and save-as-document for the owner only;
# posting, attaching, variants and drafting for the write level; stopping for the asker or
# the owner.
SPECS: dict[tuple[str, str], Spec] = {
    ("GET", "/api/v1/sessions"): Spec("collection", 200),
    ("POST", "/api/v1/sessions"): Spec("collection", 201),
    # Search over the sessions the caller may read: open to every member (the rules are
    # in the results, see test_session_search.py).
    ("GET", "/api/v1/sessions/search"): Spec("collection", 200),
    # For whoever may delete users, whatever else they can read: ids and counts only.
    ("GET", "/api/v1/sessions/ownerless"): Spec("deleter", 200),
    ("PUT", "/api/v1/sessions/{session_id}/pin"): Spec("read", 204),
    ("DELETE", "/api/v1/sessions/{session_id}/pin"): Spec("read", 204),
    ("GET", "/api/v1/sessions/{session_id}/messages/{message_id}/export"): Spec("read", 200),
    ("GET", "/api/v1/sessions/{session_id}"): Spec("read", 200),
    ("PATCH", "/api/v1/sessions/{session_id}"): Spec("owner", 200, {"title": "renamed"}),
    ("DELETE", "/api/v1/sessions/{session_id}"): Spec("owner", 204),
    ("GET", "/api/v1/sessions/{session_id}/collections"): Spec("read", 200),
    ("PUT", "/api/v1/sessions/{session_id}/collections"): Spec(
        "owner", 200, {"collection_ids": []}
    ),
    ("PUT", "/api/v1/sessions/{session_id}/draft"): Spec("write", 204, {"text": "a draft"}),
    ("DELETE", "/api/v1/sessions/{session_id}/draft"): Spec("draft_delete", 204),
    ("GET", "/api/v1/sessions/{session_id}/events"): Spec("events", 200),
    ("POST", "/api/v1/sessions/{session_id}/floor/take"): Spec("owner", 204),
    ("GET", "/api/v1/sessions/{session_id}/member-candidates"): Spec("owner", 200),
    ("GET", "/api/v1/sessions/{session_id}/members"): Spec("owner", 200),
    ("PUT", "/api/v1/sessions/{session_id}/members/{user_id}"): Spec(
        "owner", 200, {"level": "read"}
    ),
    ("DELETE", "/api/v1/sessions/{session_id}/members/{user_id}"): Spec("owner", 204),
    ("GET", "/api/v1/sessions/{session_id}/messages"): Spec("read", 200),
    ("POST", "/api/v1/sessions/{session_id}/messages"): Spec(
        "write", 200, {"content": "one more question"}
    ),
    # Aimed at a turn that is no longer the last: allowed calls are told so, and refused
    # ones are not (what an allowed call does is in test_variants.py).
    ("POST", "/api/v1/sessions/{session_id}/messages/{message_id}/regenerate"): Spec(
        "variant", 409
    ),
    ("POST", "/api/v1/sessions/{session_id}/messages/{message_id}/edit"): Spec(
        "variant", 409, {"content": "a better question"}
    ),
    ("POST", "/api/v1/sessions/{session_id}/messages/{message_id}/compare"): Spec(
        "variant", 409, {"provider": "local", "model": "m"}
    ),
    ("POST", "/api/v1/sessions/{session_id}/messages/{message_id}/activate"): Spec("variant", 409),
    ("GET", "/api/v1/sessions/{session_id}/messages/{message_id}/variants"): Spec("read", 200),
    ("POST", "/api/v1/sessions/{session_id}/attachments"): Spec("write", 201),
    ("GET", "/api/v1/sessions/{session_id}/attachments"): Spec("read", 200),
    # Sent with a question: whoever reads the session reads it, nobody marks it any more, and
    # its owner removes it (as who uploaded it does: test_attachment_removal.py).
    ("PATCH", "/api/v1/sessions/{session_id}/attachments/{attachment_id}"): Spec(
        "sent", 409, {"tlp": "red"}
    ),
    ("DELETE", "/api/v1/sessions/{session_id}/attachments/{attachment_id}"): Spec("remove", 204),
    ("GET", "/api/v1/sessions/{session_id}/attachments/{attachment_id}/content"): Spec("read", 200),
    ("POST", "/api/v1/sessions/{session_id}/attachments/{attachment_id}/save-as-document"): Spec(
        "read", 201
    ),
    ("POST", "/api/v1/sessions/{session_id}/messages/{message_id}/stop"): Spec("stop", 409),
    ("POST", "/api/v1/sessions/{session_id}/messages/{message_id}/continue"): Spec("variant", 409),
    ("GET", "/api/v1/sessions/{session_id}/messages/{message_id}/steps"): Spec("read", 200),
    ("GET", "/api/v1/sessions/{session_id}/messages/{message_id}/context"): Spec("read", 200),
    ("GET", "/api/v1/sessions/{session_id}/messages/{message_id}/entities"): Spec("read", 200),
    ("GET", "/api/v1/sessions/{session_id}/nik-activity"): Spec("read", 200),
    ("GET", "/api/v1/sessions/{session_id}/messages/{message_id}/steps/{step}/context"): Spec(
        "step_context", 200
    ),
    # No call waits: allowed callers are told so (what they do is in test_runs.py).
    ("POST", "/api/v1/sessions/{session_id}/tool-calls/{call_id}/decision"): Spec(
        "decide", 404, {"decision": "deny", "arguments_hash": "0" * 64}
    ),
    ("POST", "/api/v1/sessions/{session_id}/tool-calls/{call_id}/answer"): Spec(
        "write", 404, {"text": "yes"}
    ),
    ("GET", "/api/v1/sessions/{session_id}/tool-approvals"): Spec("read", 200),
    ("DELETE", "/api/v1/sessions/{session_id}/tool-approvals/{tool}"): Spec("write", 404),
    ("GET", "/api/v1/sessions/{session_id}/verdict"): Spec("read", 200),
    ("PUT", "/api/v1/sessions/{session_id}/verdict"): Spec(
        "write", 200, {"verdict": "undetermined", "severity": "low"}
    ),
    ("PUT", "/api/v1/sessions/{session_id}/messages/{message_id}/feedback"): Spec(
        "feedback", 200, {"rating": "up"}
    ),
    ("DELETE", "/api/v1/sessions/{session_id}/messages/{message_id}/feedback"): Spec(
        "feedback", 204
    ),
    ("POST", "/api/v1/sessions/{session_id}/save-as-document"): Spec("owner", 201),
    ("GET", "/api/v1/sessions/{session_id}/sources"): Spec("read", 200),
    ("GET", "/api/v1/sessions/{session_id}/summary"): Spec("read", 200),
    ("GET", "/api/v1/sessions/{session_id}/export"): Spec("read", 200),
    ("GET", "/api/v1/sessions/{session_id}/export/meta"): Spec("read", 200),
    ("PUT", "/api/v1/sessions/{session_id}/sources/{document_id}"): Spec(
        "owner", 200, {"state": "none"}
    ),
    ("GET", "/api/v1/sessions/{session_id}/sources/{document_id}/versions/{number}"): Spec(
        "version", 200
    ),
}
# Never run for the owner: it would end the scene.
SKIP_FOR_OWNER = {
    ("DELETE", "/api/v1/sessions/{session_id}"),
    ("DELETE", "/api/v1/sessions/{session_id}/attachments/{attachment_id}"),
}
_METHOD_ORDER = {"GET": 0, "POST": 1, "PUT": 2, "PATCH": 3, "DELETE": 4}


@dataclass(frozen=True)
class Kind:
    level: str  # owner | write | read | none | dead
    shared: bool = True  # may read shared documents
    creator: bool = True  # holds documents.write_own (the role's permission, not its name)
    approver: bool = False  # holds sessions.tools.approve


ACTORS: dict[str, Kind] = {
    "owner": Kind("owner", approver=True),
    "write_member": Kind("write", approver=True),
    "write_member_without_collaborate": Kind("read", creator=False),
    "read_member": Kind("read"),
    "team_reader": Kind("read"),
    "team_writer": Kind("write"),
    "outsider": Kind("none", approver=True),
    "member_without_shared_read": Kind("write", shared=False, creator=False),
    "removed_member": Kind("none", approver=True),
    "deactivated_member": Kind("dead"),
}


@dataclass
class Sess:
    sid: str
    mid: str
    did: str
    question: str
    attachment: str


@dataclass
class Scene:
    owner: AsyncClient
    main: Sess
    team_read: Sess
    team_write: Sess
    spare: User
    clients: dict[str, AsyncClient]
    sessions: dict[str, Sess]
    general: str


async def _answered(
    owner: AsyncClient, db: AsyncSession, did: str, team: str | None = None
) -> Sess:
    sid = await new_session(owner)
    if team:
        r = await owner.patch(f"{API}/sessions/{sid}", json={"team_access": team})
        assert r.status_code == 200, r.text
    r = await owner.post(f"{API}/sessions/{sid}/attachments", files={"file": ("a.txt", b"note")})
    assert r.status_code == 201, r.text
    attached = r.json()["id"]
    r = await owner.post(
        f"{API}/sessions/{sid}/messages", json={"content": TOPIC, "attachment_ids": [attached]}
    )
    assert r.status_code == 200 and "event: done" in r.text, r.text
    asked = (await owner.get(f"{API}/sessions/{sid}/messages")).json()["items"][0]
    return Sess(sid, await answer_of(db, sid), did, asked["id"], attached)


@pytest.fixture
async def scene(
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    general_id: str,
    fake_provider: FakeProvider,
) -> Scene:
    owner_user = await make_user("owner", role="editor")
    owner = await client_for(owner_user)
    did = await make_doc(
        owner, general_id, KERBEROS + " TEAMMARK", title="Team runbook", visibility="shared"
    )
    fake_provider.deltas = ["Both agree [S1]."]
    main = await _answered(owner, db_session, did)
    team_read = await _answered(owner, db_session, did, "read")
    team_write = await _answered(owner, db_session, did, "write")

    users = {
        "write_member": await make_user("write-member", role="editor"),
        "write_member_without_collaborate": await make_user(
            "no-collab", permissions=["sessions.use", "documents.read_shared"]
        ),
        "read_member": await make_user("read-member", role="reader"),
        "team_reader": await make_user("team-reader", role="reader"),
        "team_writer": await make_user("team-writer", role="reader"),
        "outsider": await make_user("outsider", role="admin"),
        "member_without_shared_read": await make_user(
            "blind-member", permissions=["sessions.use", "sessions.collaborate"]
        ),
        "removed_member": await make_user("removed", role="editor"),
        "deactivated_member": await make_user("deactivated", role="editor"),
    }
    spare = await make_user("spare", role="reader")
    levels = {
        "write_member": "write",
        "write_member_without_collaborate": "write",
        "read_member": "read",
        "member_without_shared_read": "write",
        "removed_member": "write",
        "deactivated_member": "write",
    }
    for name, level in levels.items():
        await member(owner, main.sid, users[name], level)
    r = await owner.delete(f"{API}/sessions/{main.sid}/members/{users['removed_member'].id}")
    assert r.status_code == 204
    clients = {"owner": owner}
    for name, user in users.items():
        clients[name] = await client_for(user)
    await db_session.execute(
        text("UPDATE users SET is_active = false WHERE username = 'deactivated'")
    )
    await db_session.commit()
    sessions = {name: main for name in ACTORS}
    sessions["team_reader"] = team_read
    sessions["team_writer"] = team_write
    return Scene(owner, main, team_read, team_write, spare, clients, sessions, general_id)


def expected(spec: Spec, name: str, template: str = "") -> tuple[int, str | None]:
    actor = ACTORS[name]
    if actor.level == "dead":
        return 401, None
    # Saving needs ``documents.write_own`` before anything else is looked at.
    if template.endswith("/save-as-document") and not actor.creator:
        return 403, "permission_denied"
    if spec.kind == "decide" and not actor.approver:
        return 403, "permission_denied"
    if spec.kind == "collection":
        return spec.ok, None
    if spec.kind == "deleter":
        # The outsider is the only administrator of the scene.
        return (spec.ok, None) if name == "outsider" else (403, "permission_denied")
    if actor.level == "none":
        return 404, "session_not_found"
    owner = actor.level == "owner"
    writes = actor.level in ("owner", "write")
    if spec.kind in ("read", "events", "draft_delete"):
        return spec.ok, None
    if spec.kind == "owner":
        return (spec.ok, None) if owner else (403, "not_session_owner")
    if spec.kind == "write":
        return (spec.ok, None) if writes else (403, "session_read_only")
    if spec.kind == "variant":
        return (spec.ok, "not_last_turn") if writes else (403, "session_read_only")
    if spec.kind == "decide":
        return (spec.ok, "tool_call_not_found") if writes else (403, "session_read_only")
    if spec.kind == "step_context":
        return (spec.ok, None) if actor.shared else (403, "answer_withheld")
    if spec.kind == "sent":
        return spec.ok, "attachment_sent"
    if spec.kind == "remove":
        return (spec.ok, None) if owner else (403, "attachment_removal_not_allowed")
    if spec.kind == "stop":
        return (spec.ok, "not_streaming") if owner else (403, "stop_not_allowed")
    if spec.kind == "feedback":
        # Anyone who can read the answer; the answer cites a shared document, so a member
        # who may not read shared documents has it withheld (the 404 of an unknown message).
        return (spec.ok, None) if actor.shared else (404, "message_not_found")
    if spec.kind == "version":
        return (spec.ok, None) if actor.shared else (404, "version_not_found")
    raise AssertionError(spec.kind)


def url_for(template: str, scene: Scene, name: str) -> str:
    s = scene.sessions[name]
    if template.endswith("/sessions/search"):
        return f"{template}?q=kerberoasting"
    return (
        template.replace("{session_id}", s.sid)
        .replace("{message_id}", s.question if template.endswith("/edit") else s.mid)
        .replace("{attachment_id}", s.attachment)
        .replace("{document_id}", s.did)
        .replace("{user_id}", str(scene.spare.id))
        .replace("{number}", "1")
        .replace("{step}", "1")
        .replace("{call_id}", str(uuid.UUID(int=1)))
        .replace("{tool}", "isolate_host")
    )


def session_routes() -> list[tuple[str, str]]:
    schema = create_app().openapi()
    found = [
        (method.upper(), path)
        for path, operations in schema["paths"].items()
        if path.startswith(f"{API}/sessions")
        for method in operations
    ]
    return sorted(found, key=lambda r: (r[1], _METHOD_ORDER[r[0]]))


def test_every_session_route_has_a_row_in_the_matrix() -> None:
    routes = session_routes()
    assert len(routes) >= 20, routes
    assert set(routes) == set(SPECS), {
        "missing a row": sorted(set(routes) - set(SPECS)),
        "row without a route": sorted(set(SPECS) - set(routes)),
    }


def test_the_matrix_covers_every_kind_of_participant() -> None:
    assert {k.level for k in ACTORS.values()} == {"owner", "write", "read", "none", "dead"}
    assert any(not k.shared for k in ACTORS.values())


async def _request(
    app: Any,
    auth: AuthHeaders,
    scene: Scene,
    name: str,
    method: str,
    template: str,
    spec: Spec,
) -> tuple[int, str | None]:
    client = scene.clients[name]
    url = url_for(template, scene, name)
    if spec.kind == "events":
        async with live(app) as room:
            headers = {"Authorization": client.headers["Authorization"]}
            call = await room.open(url.removeprefix(API).split("/")[2], headers)
            if call.finished.is_set() or call.status != 200:
                await wait_closed(call)
                return int(call.status or 0), (call.json.get("detail", {}) or {}).get("code") if (
                    call.body and isinstance(call.json, dict)
                ) else None
            return 200, None
    body = spec.body
    if template.endswith("/save-as-document"):
        body = {"title": "Copy", "collection_id": scene.general}
    if method == "POST" and template == f"{API}/sessions":
        body = {"title": "mine", "provider": "local", "model": "m"}
    if method == "POST" and template.endswith("/attachments"):
        r = await client.post(url, files={"file": ("b.txt", b"another note")})
    else:
        r = await client.request(method, url, json=body)
    got = code(r)
    return r.status_code, got


@pytest.mark.parametrize("name", list(ACTORS))
async def test_every_session_route_gives_each_actor_the_expected_answer(
    name: str, scene: Scene, app: Any, auth_headers: AuthHeaders
) -> None:
    failures: list[str] = []
    checked = 0
    for method, template in session_routes():
        if name == "owner" and (method, template) in SKIP_FOR_OWNER:
            continue
        spec = SPECS[(method, template)]
        status, got_code = await _request(app, auth_headers, scene, name, method, template, spec)
        want_status, want_code = expected(spec, name, template)
        checked += 1
        ok = status == want_status and (want_code is None or got_code == want_code)
        if not ok:
            failures.append(
                f"{method} {template}: {status} {got_code} instead of {want_status} {want_code}"
            )
        # Hand the floor back so the next route starts with it free.
        if ACTORS[name].level in ("owner", "write"):
            await scene.clients[name].delete(f"{API}/sessions/{scene.sessions[name].sid}/draft")
    assert checked >= 20
    assert not failures, failures


@pytest.mark.parametrize("name", ["outsider", "removed_member"])
async def test_a_hidden_session_is_indistinguishable_from_a_missing_one(
    name: str, scene: Scene
) -> None:
    client = scene.clients[name]
    missing = str(uuid.uuid4())
    for method, template in session_routes():
        spec = SPECS[(method, template)]
        if spec.kind in ("collection", "events") or "{session_id}" not in template:
            continue
        body = spec.body
        if template.endswith("/save-as-document"):
            body = {"title": "Copy", "collection_id": scene.general}
        real = await client.request(method, url_for(template, scene, name), json=body)
        absent = await client.request(
            method,
            url_for(template, scene, name).replace(scene.main.sid, missing),
            json=body,
        )
        assert (real.status_code, code(real)) == (absent.status_code, code(absent)), template
        assert real.status_code == 404, (method, template)
    r = await client.get(f"{API}/sessions/{scene.main.sid}/messages/{scene.main.mid}/context")
    assert r.status_code == 404 and code(r) == "session_not_found"


@pytest.mark.parametrize("name", list(ACTORS))
async def test_the_saved_context_of_an_answer_follows_the_same_levels(
    name: str, scene: Scene
) -> None:
    r = await scene.clients[name].get(
        f"{API}/sessions/{scene.sessions[name].sid}/messages/{scene.sessions[name].mid}/context"
    )
    level = ACTORS[name].level
    if level == "dead":
        assert r.status_code == 401
    elif level == "none":
        assert r.status_code == 404 and code(r) == "session_not_found"
    else:
        assert r.status_code == 200, r.text
        # The question was asked by the owner: nobody else gets the verbatim prompt.
        if level != "owner":
            assert r.json()["system_prompt"] is None and r.json()["user_turn"] is None


async def test_refused_calls_change_nothing(scene: Scene) -> None:
    sid = scene.main.sid
    owner = scene.owner

    async def snapshot() -> Any:
        return (
            (await owner.get(f"{API}/sessions/{sid}")).json(),
            (await owner.get(f"{API}/sessions/{sid}/members")).json()["items"],
            (await owner.get(f"{API}/sessions/{sid}/messages")).json(),
            (await owner.get(f"{API}/sessions/{sid}/sources")).json()["items"],
        )

    before = await snapshot()
    for name in ("read_member", "write_member_without_collaborate", "outsider", "removed_member"):
        client = scene.clients[name]
        for method, template in session_routes():
            spec = SPECS[(method, template)]
            if spec.kind in (
                "collection",
                "events",
                "read",
                "draft_delete",
                "version",
                "stop",
                "sent",
                "feedback",
                "step_context",
                # About no particular session; reads only.
                "deleter",
            ):
                continue
            body = spec.body
            if template.endswith("/save-as-document"):
                body = {"title": "Copy", "collection_id": scene.general}
            r = await client.request(method, url_for(template, scene, name), json=body)
            assert r.status_code in (403, 404), (name, method, template, r.status_code)
    assert await snapshot() == before


# --- part 2: disclosure --------------------------------------------------------------


@dataclass
class Room:
    owner_user: User
    owner: AsyncClient
    a_user: User
    a: AsyncClient
    b_user: User
    b: AsyncClient
    sid: str
    general: str
    personal: str  # the owner's personal document, pinned before sharing
    a_personal: str
    b_personal: str
    team: str
    cloud: str  # a document of a collection that refuses ``local``
    cloud_collection: str


OWNER_MARK = "OWNERPERSONALMARK"
A_MARK = "APERSONALMARK"
B_MARK = "BPERSONALMARK"
CLOUD_MARK = "CLOUDONLYMARK"
OWNER_TITLE = "Zephyr owner secret notes"


@pytest.fixture
async def room(
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    general_id: str,
    fake_provider: FakeProvider,
) -> Room:
    owner_user = await make_user("owner", role="editor")
    a_user = await make_user("alice", role="editor")
    b_user = await make_user("bob", role="editor")
    for user, name in ((owner_user, "Olivia"), (a_user, "Alice"), (b_user, "Bob")):
        user.display_name = name
    await db_session.commit()
    owner, a, b = await client_for(owner_user), await client_for(a_user), await client_for(b_user)
    admin = await client_for(await make_user("boss", role="admin"))
    cloud_collection = await collection(admin, "Cloud only", ["claude"])
    personal = await make_doc(
        owner, general_id, f"{KERBEROS} {OWNER_MARK}", title=OWNER_TITLE, visibility="personal"
    )
    a_personal = await make_doc(
        a, general_id, f"{KERBEROS} {A_MARK}", title="Alice notes", visibility="personal"
    )
    b_personal = await make_doc(
        b, general_id, f"{KERBEROS} {B_MARK}", title="Bob notes", visibility="personal"
    )
    team = await make_doc(
        owner, general_id, f"{KERBEROS} TEAMMARK", title="Team runbook", visibility="shared"
    )
    cloud = await make_doc(
        owner,
        cloud_collection,
        f"{KERBEROS} {CLOUD_MARK}",
        title="Cloud runbook",
        visibility="shared",
    )
    sid = await new_session(owner)
    r = await owner.put(f"{API}/sessions/{sid}/sources/{personal}", json={"state": "pinned"})
    assert r.status_code == 200, r.text
    fake_provider.deltas = ["Answer [S1] [S2] [S3]."]
    await ask(owner, sid, TOPIC)  # the owner's own turn comes first
    await member(owner, sid, a_user, "write")
    await member(owner, sid, b_user, "read")
    return Room(
        owner_user,
        owner,
        a_user,
        a,
        b_user,
        b,
        sid,
        general_id,
        personal,
        a_personal,
        b_personal,
        team,
        cloud,
        cloud_collection,
    )


async def test_a_participant_never_sees_the_owners_personal_documents(
    room: Room, app: Any, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    forbidden = [OWNER_MARK, OWNER_TITLE, room.personal]
    async with live(app) as stream:
        b_call = await stream.open(room.sid, {"Authorization": room.b.headers["Authorization"]})
        events = await ask(room.a, room.sid, TOPIC)
        assert events[-1][0] == "done"
        await wait_for(b_call, "answer.done")
        raw = bytes(b_call.body).decode()
    # The live channel: new message, phases, deltas and the final event.
    assert "event: message" in raw and "event: answer.delta" in raw
    for item in forbidden:
        assert item not in raw, f"live: {item}"

    for name, client in (("alice", room.a), ("bob", room.b)):
        for path in (
            f"/sessions/{room.sid}/sources",
            f"/sessions/{room.sid}/messages",
            f"/sessions/{room.sid}",
            f"/sessions/{room.sid}/collections",
            "/documents?limit=200",
            "/search",
        ):
            r = (
                await client.post(f"{API}{path}", json={"query": TOPIC})
                if path == "/search"
                else await client.get(f"{API}{path}")
            )
            assert r.status_code == 200, (name, path, r.text)
            for item in forbidden:
                assert item not in r.text, (name, path, item)
    sources = (await room.b.get(f"{API}/sessions/{room.sid}/sources")).json()["items"]
    assert {s["document_id"] for s in sources} <= {room.team}
    # Counts: two turns (the owner's and Alice's) retrieved the team document, and the
    # pinned personal document of the owner is not among the counted ones.
    assert [(s["document_id"], s["times_retrieved"]) for s in sources] == [(room.team, 2)]
    mine = (await room.b.get(f"{API}/sessions/{room.sid}/messages")).json()
    assert {c["title"] for m in mine["items"] for c in m["citations"]} <= {"Team runbook"}
    answer = await answer_of(db_session, room.sid)
    ctx = (await room.b.get(f"{API}/sessions/{room.sid}/messages/{answer}/context")).json()
    # The reduced composition carries no count of what was dropped (the pinned one).
    assert "pinned_personal" not in str(ctx["composition"])
    for item in forbidden:
        assert item not in str(ctx)
    # Even the owner's own later turn sees no personal document in a shared session.
    await ask(room.owner, room.sid, TOPIC)
    assert OWNER_MARK not in sent_turn(fake_provider)


async def test_a_participants_question_retrieves_neither_personal_nor_excluded_documents(
    room: Room, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    await ask(room.a, room.sid, TOPIC)
    turn = sent_turn(fake_provider)
    assert "TEAMMARK" in turn
    for mark in (OWNER_MARK, A_MARK, B_MARK, CLOUD_MARK):
        assert mark not in turn, mark
    ctx = (await contexts(db_session, room.sid))[-1]
    items = await items_of(db_session, ctx.message_id)
    used = {str(i.document_id) for i in items}
    assert room.team in used
    for did in (room.personal, room.a_personal, room.b_personal, room.cloud):
        assert did not in used, did
    # AT Field: the collection that refuses the session's provider was left out, and said so.
    assert str(room.cloud_collection) in {str(e["id"]) for e in ctx.at_field_excluded}


async def test_the_context_of_an_answer_is_reduced_for_everybody_but_the_asker(
    room: Room, db_session: AsyncSession
) -> None:
    await ask(room.a, room.sid, TOPIC)
    mid = await answer_of(db_session, room.sid)
    full = (await room.a.get(f"{API}/sessions/{room.sid}/messages/{mid}/context")).json()
    assert full["system_prompt"] and full["user_turn"]
    for viewer in (room.b, room.owner):
        r = await viewer.get(f"{API}/sessions/{room.sid}/messages/{mid}/context")
        assert r.status_code == 200, r.text
        view = r.json()
        assert view["system_prompt"] is None and view["user_turn"] is None
        assert view["prompt_withheld"] is False
        assert full["system_prompt"] not in r.text
        for mark in (OWNER_MARK, A_MARK, B_MARK, CLOUD_MARK):
            assert mark not in r.text, mark


async def test_member_candidates_are_id_and_name_only_for_the_owner(
    room: Room, make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    gone = await make_user("gone", is_active=False)
    gone.display_name = "Gone Person"
    await db_session.commit()
    r = await room.owner.get(f"{API}/sessions/{room.sid}/member-candidates")
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert items
    for item in items:
        assert set(item) == {"id", "display_name"}
    assert "Gone Person" not in r.text and str(gone.id) not in r.text
    assert str(room.owner_user.id) not in {i["id"] for i in items}
    for forbidden_key in ("username", "email", "role"):
        assert forbidden_key not in r.text
    q = await room.owner.get(f"{API}/sessions/{room.sid}/member-candidates", params={"q": "gone"})
    assert q.status_code == 200 and q.json()["items"] == []

    team = await new_session(room.owner)
    await room.owner.patch(f"{API}/sessions/{team}", json={"team_access": "write"})
    outsider = await client_for(await make_user("out", role="admin"))
    for client, sid in ((room.a, room.sid), (room.b, room.sid), (room.a, team)):
        r = await client.get(f"{API}/sessions/{sid}/member-candidates")
        assert r.status_code == 403 and code(r) == "not_session_owner"
        assert "Alice" not in r.text and "display_name" not in r.text
    r = await outsider.get(f"{API}/sessions/{room.sid}/member-candidates")
    assert r.status_code == 404 and code(r) == "session_not_found"


async def test_session_lists_never_include_what_the_caller_cannot_read(
    room: Room, make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    owner = room.owner
    outsider_user = await make_user("outsider", role="reader")
    outsider = await client_for(outsider_user)
    private = await new_session(owner)
    team_read = await new_session(owner)
    await owner.patch(f"{API}/sessions/{team_read}", json={"team_access": "read"})
    with_a = await new_session(owner)
    await member(owner, with_a, room.a_user, "read")
    removed = await new_session(owner)
    await member(owner, removed, room.a_user, "write")
    await owner.delete(f"{API}/sessions/{removed}/members/{room.a_user.id}")
    own_of_a = await new_session(room.a)

    async def listing(c: AsyncClient, scope: str, **extra: Any) -> tuple[set[str], int]:
        r = await c.get(f"{API}/sessions", params={"scope": scope, "limit": 100, **extra})
        assert r.status_code == 200, r.text
        body = r.json()
        return {i["id"] for i in body["items"]}, int(body["total"])

    expect_shared_a = {room.sid, team_read, with_a}
    for scope, want in (
        ("shared", expect_shared_a),
        ("all", expect_shared_a | {own_of_a}),
        ("mine", {own_of_a}),
    ):
        ids, total = await listing(room.a, scope)
        assert ids == want and total == len(want), scope
        assert not ({private, removed} & ids)
    # The outsider reads only what is open to the team.
    for scope, want in (("shared", {team_read}), ("all", {team_read}), ("mine", set())):
        ids, total = await listing(outsider, scope)
        assert ids == want and total == len(want), scope
    # Pages: the total is the filtered one, the page holds at most ``limit``.
    ids, total = await listing(room.a, "shared", limit=1)
    assert len(ids) == 1 and total == len(expect_shared_a)
    ids, total = await listing(room.a, "shared", limit=1, offset=len(expect_shared_a))
    assert ids == set() and total == len(expect_shared_a)
    # The owner's own list holds everything of theirs, nothing of A's private ones.
    ids, _ = await listing(owner, "all")
    assert own_of_a not in ids and {private, team_read, with_a, removed, room.sid} <= ids


async def test_the_member_and_team_events_reach_every_auditor_and_private_ones_do_not(
    room: Room, make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    owner = room.owner
    auditor = await client_for(await make_user("auditor", permissions=["audit.read"]))
    private = await new_session(owner)
    await owner.patch(f"{API}/sessions/{private}", json={"title": "Private AUDITTITLE"})
    sid = await new_session(owner)
    await member(owner, sid, room.a_user, "read")
    await member(owner, sid, room.a_user, "write")
    await owner.patch(f"{API}/sessions/{sid}", json={"team_access": "read"})
    await owner.delete(f"{API}/sessions/{sid}/members/{room.a_user.id}")

    seen = (await auditor.get(f"{API}/audit", params={"limit": 200})).json()["items"]
    mine = [e for e in seen if e["target_id"] == sid]
    actions = {e["action"] for e in mine}
    assert {
        "session.member_added",
        "session.member_level_changed",
        "session.member_removed",
        "session.team_access_changed",
    } <= actions
    for e in mine:
        assert "AUDITTITLE" not in str(e["details"])
    by = {e["action"]: e["details"] for e in mine}
    assert by["session.member_level_changed"]["before"] == "read"
    assert by["session.member_level_changed"]["after"] == "write"
    assert by["session.team_access_changed"]["after"] == "read"
    # A private session leaves no trace for an auditor: not by id, not in the list.
    assert [e for e in seen if e["target_id"] == private] == []
    r = await auditor.get(f"{API}/audit", params={"target_id": private})
    assert r.json()["items"] == [] and r.json()["total"] == 0
    assert "AUDITTITLE" not in str(seen)
    # And the filters give the same count as the unfiltered list.
    r = await auditor.get(f"{API}/audit", params={"action": "session.member_added"})
    assert r.json()["total"] >= 1
    assert all(e["action"] == "session.member_added" for e in r.json()["items"])


async def test_no_audit_event_holds_a_draft_or_a_message(
    room: Room, db_session: AsyncSession
) -> None:
    draft = "DRAFTSENTINEL-" + uuid.uuid4().hex
    question = "QUESTIONSENTINEL-" + uuid.uuid4().hex
    r = await room.a.put(f"{API}/sessions/{room.sid}/draft", json={"text": draft})
    assert r.status_code == 204, r.text
    r = await room.a.post(f"{API}/sessions/{room.sid}/messages", json={"content": question})
    assert r.status_code == 200, r.text
    await room.a.put(f"{API}/sessions/{room.sid}/draft", json={"text": draft + " again"})
    await room.a.delete(f"{API}/sessions/{room.sid}/draft")
    events = (await db_session.execute(select(AuditEvent))).scalars().all()
    await db_session.commit()
    assert events
    for e in events:
        blob = " ".join(
            str(v) for v in (e.action, e.actor_username, e.target_type, e.target_id, e.details)
        )
        assert draft not in blob and question not in blob, e.action
        assert "draft" not in e.action and "floor" not in e.action
        assert "SENTINEL" not in blob
    stored = (await db_session.execute(text("SELECT content FROM messages"))).scalars().all()
    await db_session.commit()
    assert not any(draft in str(c) for c in stored)


async def test_logs_never_hold_a_draft(
    room: Room,
    app: Any,
    auth_headers: AuthHeaders,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    draft = "LOGDRAFTSENTINEL-" + uuid.uuid4().hex
    async with live(app) as stream:
        o = await stream.open(room.sid, {"Authorization": room.owner.headers["Authorization"]})
        b = await stream.open(room.sid, {"Authorization": room.b.headers["Authorization"]})
        for step in range(3):
            r = await room.a.put(
                f"{API}/sessions/{room.sid}/draft", json={"text": draft + str(step)}
            )
            assert r.status_code in (204, 429), r.text
        r = await room.a.post(f"{API}/sessions/{room.sid}/messages", json={"content": "go on"})
        assert r.status_code == 200, r.text
        await wait_for(o, "answer.done")
        await wait_for(b, "answer.done")
        await room.a.put(f"{API}/sessions/{room.sid}/draft", json={"text": draft + "x"})
        await room.a.delete(f"{API}/sessions/{room.sid}/draft")
    assert "LOGDRAFTSENTINEL" not in caplog.text
    assert not [rec for rec in caplog.records if draft in rec.getMessage()]
