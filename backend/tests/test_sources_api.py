"""Sources, collections, saved context, cited versions and save-as-research.

Rule 1 (visibility) is the point of most tests: a personal document of the owner never
shows up for anyone else reading the owner's shared session, in any response, for any
role. Writes are the owner's alone; a private session does not exist for others.
"""

import uuid
from dataclasses import dataclass
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.models import User
from magi.config import get_settings
from magi.melchior.models import Document
from tests.conftest import ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.helpers import audit_events
from tests.test_orchestrator_api import (
    KERBEROS,
    ask,
    collection,
    contexts,
    items_of,
    new_session,
    sent_turn,
    shared_doc,
)
from tests.test_search import make_doc

pytestmark = pytest.mark.integration

API = "/api/v1"
PERSONAL_TEXT = KERBEROS + " PERSONALMARKER"
SHARED_TEXT = KERBEROS + " SHAREDMARKER"


@dataclass
class Scene:
    """Alice answers one question with a personal and a shared document, then shares."""

    alice: AsyncClient
    bob: AsyncClient
    boss: AsyncClient
    alice_user: User
    sid: str
    personal: str
    shared: str
    mid: str  # the assistant message


@pytest.fixture
async def alice(make_user: MakeUser, client_for: ClientFor, fake_embedder: Any) -> AsyncClient:
    return await client_for(await make_user("alice", role="editor"))


@pytest.fixture
async def bob(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    return await client_for(await make_user("bob", role="reader"))


@pytest.fixture
async def boss(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    return await client_for(await make_user("boss", role="admin"))


async def assistant_id(c: AsyncClient, sid: str) -> str:
    r = await c.get(f"{API}/sessions/{sid}/messages")
    assert r.status_code == 200, r.text
    return str(next(m["id"] for m in r.json()["items"] if m["role"] == "assistant"))


@pytest.fixture
async def scene(
    alice: AsyncClient,
    bob: AsyncClient,
    boss: AsyncClient,
    general_id: str,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> Scene:
    personal = await make_doc(alice, general_id, PERSONAL_TEXT, title="Private notes")
    shared = await shared_doc(alice, general_id, SHARED_TEXT, title="Team runbook")
    sid = await new_session(alice)
    fake_provider.deltas = ["Both agree [S1] [S2]."]
    await ask(alice, sid, "kerberoasting detection")
    user = (await db_session.execute(select(User).where(User.username == "alice"))).scalar_one()
    return Scene(alice, bob, boss, user, sid, personal, shared, await assistant_id(alice, sid))


async def share(c: AsyncClient, sid: str, *, ack: bool = True) -> Any:
    return await c.patch(
        f"{API}/sessions/{sid}",
        json={"team_access": "read", "acknowledge_personal_sources": ack},
    )


def session_calls(sid: str, did: str, mid: str) -> list[tuple[str, str, dict[str, Any] | None]]:
    return [
        ("GET", f"/sessions/{sid}/sources", None),
        ("PUT", f"/sessions/{sid}/sources/{did}", {"state": "pinned"}),
        ("GET", f"/sessions/{sid}/collections", None),
        ("PUT", f"/sessions/{sid}/collections", {"collection_ids": []}),
        ("GET", f"/sessions/{sid}/messages/{mid}/context", None),
        ("GET", f"/sessions/{sid}/sources/{did}/versions/1", None),
        ("POST", f"/sessions/{sid}/save-as-document", {"title": "T", "collection_id": str(did)}),
    ]


async def call(c: AsyncClient, method: str, path: str, body: dict[str, Any] | None) -> Any:
    return await c.request(method, API + path, json=body)


# --- authentication and permission gates ---------------------------------------------


async def test_every_endpoint_requires_a_login(api_client: AsyncClient) -> None:
    some = str(uuid.uuid4())
    for method, path, body in session_calls(some, some, some):
        r = await call(api_client, method, path, body)
        assert r.status_code == 401, (method, path)


async def test_permission_gates_with_single_permission_roles(
    scene: Scene, make_user: MakeUser, client_for: ClientFor, general_id: str
) -> None:
    sid, did, mid = scene.sid, scene.shared, scene.mid
    await share(scene.alice, sid)
    calls = session_calls(sid, did, mid)
    # Without sessions.use nothing about sessions is reachable, whatever else is granted.
    for perms in (["documents.read_shared"], ["documents.write_own"], ["audit.read"]):
        c = await client_for(await make_user(permissions=perms))
        for method, path, body in calls:
            r = await call(c, method, path, body)
            assert r.status_code == 403, (perms, method, path)
            assert r.json()["detail"]["code"] == "permission_denied"
    # With only sessions.use the reads work on a shared session; saving needs write_own.
    c = await client_for(await make_user(permissions=["sessions.use"]))
    for _, path, _ in calls[:1] + calls[2:3]:
        assert (await c.get(API + path)).status_code == 200
    r = await c.post(
        f"{API}/sessions/{sid}/save-as-document", json={"title": "T", "collection_id": general_id}
    )
    assert r.status_code == 403 and r.json()["detail"]["code"] == "permission_denied"
    # The owner without write_own cannot save either.
    owner_role = await client_for(await make_user(permissions=["sessions.use"]))
    mine = await new_session(owner_role)
    r = await owner_role.post(
        f"{API}/sessions/{mine}/save-as-document", json={"title": "T", "collection_id": general_id}
    )
    assert r.status_code == 403


async def test_private_session_does_not_exist_for_others(scene: Scene) -> None:
    sid, did, mid = scene.sid, scene.shared, scene.mid
    for other in (scene.bob, scene.boss):  # an admin included
        for method, path, body in session_calls(sid, did, mid):
            r = await call(other, method, path, body)
            assert r.status_code == 404, (method, path, r.text)
        assert (await other.get(f"{API}/sessions/{sid}/messages")).status_code == 404
    unknown = str(uuid.uuid4())
    # The same answer for a message that does not exist.
    gone = await scene.bob.get(f"{API}/sessions/{sid}/messages/{unknown}/context")
    hidden = await scene.bob.get(f"{API}/sessions/{sid}/messages/{mid}/context")
    assert gone.status_code == hidden.status_code == 404
    assert gone.json() == hidden.json()


async def test_shared_session_is_read_only_for_others(scene: Scene, general_id: str) -> None:
    await share(scene.alice, scene.sid)
    sid, did = scene.sid, scene.shared
    writes: list[tuple[str, str, dict[str, Any] | None]] = [
        ("PUT", f"/sessions/{sid}/sources/{did}", {"state": "pinned"}),
        ("PUT", f"/sessions/{sid}/collections", {"collection_ids": []}),
        ("POST", f"/sessions/{sid}/save-as-document", {"title": "T", "collection_id": general_id}),
    ]
    for other in (scene.bob, scene.boss):
        for method, path, body in writes:
            r = await call(other, method, path, body)
            assert r.status_code == 403, (method, path)
            assert r.json()["detail"]["code"] == "not_session_owner"
        assert (await other.get(f"{API}/sessions/{sid}/sources")).status_code == 200


# --- visibility in a shared session --------------------------------------------------


def assert_hidden(scene: Scene, *responses: Any) -> None:
    for r in responses:
        assert scene.personal not in r.text, r.request.url
        assert "PERSONALMARKER" not in r.text and "Private notes" not in r.text, r.request.url


async def test_owner_sees_everything_in_their_own_session(scene: Scene) -> None:
    sources = (await scene.alice.get(f"{API}/sessions/{scene.sid}/sources")).json()["items"]
    by_id = {s["document_id"]: s for s in sources}
    assert set(by_id) == {scene.personal, scene.shared}
    for s in sources:
        assert (s["times_retrieved"], s["times_cited"], s["state"], s["deleted"]) == (
            1,
            1,
            None,
            False,
        )
        assert s["last_used_at"] is not None
    ctx = (await scene.alice.get(f"{API}/sessions/{scene.sid}/messages/{scene.mid}/context")).json()
    assert {i["document_id"] for i in ctx["items"]} == {scene.personal, scene.shared}
    item = ctx["items"][0]
    assert set(item) == {
        "ordinal",
        "label",
        "origin",
        "document_id",
        "version",
        "title",
        "heading_path",
        "content",
        "token_count",
        "reasons",
        "scores",
        "cited",
        "step",
        "review_overdue",
        "last_reviewed_at",
    }
    assert item["version"] == 1 and item["reasons"] and item["scores"] and item["cited"]
    assert ctx["composition"]["dropped"]["pinned_unavailable"] == 0
    assert ctx["search_query"] == "kerberoasting detection"
    assert ctx["provider"] == "local" and ctx["at_field_excluded"] == []
    messages = (await scene.alice.get(f"{API}/sessions/{scene.sid}/messages")).json()["items"]
    answer = next(m for m in messages if m["role"] == "assistant")
    assert {c["document_id"] for c in answer["citations"]} == {scene.personal, scene.shared}
    assert [c["label"] for c in answer["citations"]] == ["S1", "S2"]
    assert all(c["version"] == 1 for c in answer["citations"])
    assert next(m for m in messages if m["role"] == "user")["citations"] == []


@pytest.mark.parametrize("viewer", ["bob", "boss"])
async def test_shared_session_hides_the_owners_personal_sources(scene: Scene, viewer: str) -> None:
    r = await share(scene.alice, scene.sid)
    assert r.status_code == 200, r.text
    c = scene.bob if viewer == "bob" else scene.boss
    sid, mid = scene.sid, scene.mid

    sources = await c.get(f"{API}/sessions/{sid}/sources")
    context = await c.get(f"{API}/sessions/{sid}/messages/{mid}/context")
    messages = await c.get(f"{API}/sessions/{sid}/messages")
    hidden_version = await c.get(f"{API}/sessions/{sid}/sources/{scene.personal}/versions/1")
    shown_version = await c.get(f"{API}/sessions/{sid}/sources/{scene.shared}/versions/1")
    collections = await c.get(f"{API}/sessions/{sid}/collections")
    assert [x.status_code for x in (sources, context, messages, shown_version, collections)] == [
        200
    ] * 5
    assert_hidden(scene, sources, context, messages, shown_version, collections)

    # Sources: only the shared document, with its own counts.
    assert [s["document_id"] for s in sources.json()["items"]] == [scene.shared]
    assert sources.json()["items"][0]["times_retrieved"] == 1
    # Context items: only the shared one.
    items = context.json()["items"]
    assert [i["document_id"] for i in items] == [scene.shared]
    # Citations on the message list.
    answer = next(m for m in messages.json()["items"] if m["role"] == "assistant")
    assert [c["document_id"] for c in answer["citations"]] == [scene.shared]
    # Cited versions: 404 for the personal document (the same as for one that never
    # existed), 200 for the shared one.
    never = await c.get(f"{API}/sessions/{sid}/sources/{uuid.uuid4()}/versions/1")
    assert hidden_version.status_code == never.status_code == 404
    assert hidden_version.json() == never.json()
    assert shown_version.json()["content"] == SHARED_TEXT and shown_version.json()["number"] == 1

    # The composition does not account for the hidden item and carries no drop counts.
    owner_view = (await scene.alice.get(f"{API}/sessions/{sid}/messages/{mid}/context")).json()
    seen = context.json()["composition"]
    assert "dropped" not in seen
    assert seen["pinned"] == 0 and seen["retrieved"] == sum(i["token_count"] for i in items)
    assert seen["retrieved"] < owner_view["composition"]["retrieved"]
    assert seen["total"] == sum(
        seen[k] for k in ("instructions", "pinned", "retrieved", "history", "question")
    )
    assert seen["total"] < owner_view["composition"]["total"]


async def test_viewer_context_without_any_visible_source_looks_like_no_material(
    scene: Scene, db_session: AsyncSession
) -> None:
    # Make the shared document personal to alice too, so bob can read nothing.
    r = await scene.alice.patch(f"{API}/documents/{scene.shared}", json={"visibility": "personal"})
    assert r.status_code == 200, r.text
    await share(scene.alice, scene.sid)
    context = await scene.bob.get(f"{API}/sessions/{scene.sid}/messages/{scene.mid}/context")
    assert context.json()["items"] == []
    composition = context.json()["composition"]
    assert composition["pinned"] == composition["retrieved"] == 0
    assert (await scene.bob.get(f"{API}/sessions/{scene.sid}/sources")).json()["items"] == []
    assert_hidden(scene, context)


async def test_at_field_exclusions_are_limited_to_what_the_viewer_can_see(
    alice: AsyncClient,
    bob: AsyncClient,
    boss: AsyncClient,
    general_id: str,
    fake_provider: FakeProvider,
) -> None:
    cloud_private = await collection(boss, "Cloud private", ["claude"])
    cloud_shared = await collection(boss, "Cloud shared", ["claude"])
    await make_doc(alice, cloud_private, KERBEROS + " secret", title="mine")
    await shared_doc(alice, cloud_shared, KERBEROS + " open", title="ours")
    await shared_doc(alice, general_id, SHARED_TEXT, title="general")
    sid = await new_session(alice)
    await ask(alice, sid, "kerberoasting detection")
    mid = await assistant_id(alice, sid)
    mine = (await alice.get(f"{API}/sessions/{sid}/messages/{mid}/context")).json()[
        "at_field_excluded"
    ]
    assert {e["name"] for e in mine} == {"Cloud private", "Cloud shared"}
    await share(alice, sid)
    theirs = await bob.get(f"{API}/sessions/{sid}/messages/{mid}/context")
    assert [e["name"] for e in theirs.json()["at_field_excluded"]] == ["Cloud shared"]
    assert "Cloud private" not in theirs.text and "secret" not in theirs.text


async def test_unsharing_removes_access_at_once(scene: Scene) -> None:
    await share(scene.alice, scene.sid)
    sid, mid = scene.sid, scene.mid
    assert (await scene.bob.get(f"{API}/sessions/{sid}/sources")).status_code == 200
    r = await scene.alice.patch(f"{API}/sessions/{sid}", json={"team_access": "none"})
    assert r.status_code == 200
    for path in (
        f"/sessions/{sid}/sources",
        f"/sessions/{sid}/messages/{mid}/context",
        f"/sessions/{sid}/messages",
        f"/sessions/{sid}/sources/{scene.shared}/versions/1",
        f"/sessions/{sid}/collections",
    ):
        assert (await scene.bob.get(API + path)).status_code == 404, path


# --- sharing needs an acknowledgement ------------------------------------------------


async def test_sharing_after_personal_material_needs_acknowledgement(
    scene: Scene, db_session: AsyncSession
) -> None:
    sid = scene.sid
    r = await scene.alice.patch(f"{API}/sessions/{sid}", json={"team_access": "read"})
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail["code"] == "personal_sources_require_acknowledgement"
    assert detail["personal_sources"] == 1
    r = await share(scene.alice, sid, ack=False)
    assert r.status_code == 409
    assert (await scene.bob.get(f"{API}/sessions/{sid}")).status_code == 404
    assert await audit_events(db_session, "session.shared") == []

    # The refused request changed nothing else, even in the same PATCH.
    r = await scene.alice.patch(
        f"{API}/sessions/{sid}", json={"title": "Renamed", "team_access": "read"}
    )
    assert r.status_code == 409
    assert (await scene.alice.get(f"{API}/sessions/{sid}")).json()["title"] == "Triage"

    r = await share(scene.alice, sid)
    assert r.status_code == 200 and r.json()["visibility"] == "shared"
    (event,) = await audit_events(db_session, "session.shared")
    assert event.details["acknowledged"] is True and event.actor_id == scene.alice_user.id
    assert event.target_id == sid


async def test_sharing_a_session_with_only_shared_material_needs_nothing(
    alice: AsyncClient,
    general_id: str,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    await shared_doc(alice, general_id, SHARED_TEXT, title="Team runbook")
    sid = await new_session(alice)
    await ask(alice, sid, "kerberoasting detection")
    r = await alice.patch(f"{API}/sessions/{sid}", json={"team_access": "read"})
    assert r.status_code == 200, r.text
    (event,) = await audit_events(db_session, "session.shared")
    assert event.details["acknowledged"] is False
    # Once a shared document turns personal, a later share must be acknowledged again.
    await alice.patch(f"{API}/sessions/{sid}", json={"team_access": "none"})
    doc = (await alice.get(f"{API}/documents", params={"scope": "shared"})).json()["items"][0]["id"]
    await alice.patch(f"{API}/documents/{doc}", json={"visibility": "personal"})
    assert (
        await alice.patch(f"{API}/sessions/{sid}", json={"team_access": "read"})
    ).status_code == 409


# --- pin and exclude -----------------------------------------------------------------


async def put_state(c: AsyncClient, sid: str, did: str, state: str) -> Any:
    return await c.put(f"{API}/sessions/{sid}/sources/{did}", json={"state": state})


async def test_pinned_and_excluded_documents_shape_the_next_answer(
    alice: AsyncClient,
    general_id: str,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    pinned = await shared_doc(
        alice, general_id, "Escalation contacts: call PINNEDMARKER.", title="P"
    )
    excluded = await shared_doc(alice, general_id, KERBEROS + " EXCLUDEDMARKER", title="E")
    kept = await shared_doc(alice, general_id, KERBEROS + " KEPTMARKER", title="K")
    sid = await new_session(alice)

    # Not retrieved yet, but listed with their state.
    assert (await put_state(alice, sid, pinned, "pinned")).json() == {
        "document_id": pinned,
        "state": "pinned",
    }
    assert (await put_state(alice, sid, excluded, "excluded")).status_code == 200
    listed = {
        s["document_id"]: s
        for s in (await alice.get(f"{API}/sessions/{sid}/sources")).json()["items"]
    }
    assert listed[pinned]["state"] == "pinned" and listed[pinned]["times_retrieved"] == 0
    assert listed[excluded]["state"] == "excluded" and listed[excluded]["last_used_at"] is None

    await ask(alice, sid, "kerberoasting detection")
    turn = sent_turn(fake_provider)
    assert "PINNEDMARKER" in turn and "KEPTMARKER" in turn and "EXCLUDEDMARKER" not in turn
    mid = await assistant_id(alice, sid)
    items = (await alice.get(f"{API}/sessions/{sid}/messages/{mid}/context")).json()["items"]
    first = items[0]
    assert (first["document_id"], first["label"], first["origin"]) == (pinned, "S1", "pinned")
    assert kept in {i["document_id"] for i in items} and excluded not in {
        i["document_id"] for i in items
    }

    # Clearing the exclusion lets the document come back.
    assert (await put_state(alice, sid, excluded, "none")).json()["state"] is None
    await ask(alice, sid, "kerberoasting detection again")
    assert "EXCLUDEDMARKER" in sent_turn(fake_provider)
    final = {
        s["document_id"]: s
        for s in (await alice.get(f"{API}/sessions/{sid}/sources")).json()["items"]
    }
    assert final[excluded]["state"] is None and final[excluded]["times_retrieved"] == 1
    assert final[pinned]["times_retrieved"] == 2

    # Audit: one event per real change, ids only, authored.
    pinned_events = await audit_events(db_session, "session.source_pinned")
    excluded_events = await audit_events(db_session, "session.source_excluded")
    cleared_events = await audit_events(db_session, "session.source_cleared")
    assert [(e.target_type, e.target_id) for e in pinned_events] == [("session", sid)]
    # The session is private: its events are visible to its owner only.
    assert pinned_events[0].details == {"document_id": pinned, "personal": True}
    assert excluded_events[0].details == {"document_id": excluded, "personal": True}
    assert cleared_events[0].details == {"document_id": excluded, "personal": True}
    assert pinned_events[0].actor_username == "alice" and pinned_events[0].at is not None
    # Repeating a state, or clearing nothing, is not an event.
    await put_state(alice, sid, pinned, "pinned")
    await put_state(alice, sid, kept, "none")
    assert len(await audit_events(db_session, "session.source_pinned")) == 1
    assert len(await audit_events(db_session, "session.source_cleared")) == 1


async def test_pinning_a_personal_document_is_audited_as_personal(
    alice: AsyncClient, general_id: str, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    mine = await make_doc(alice, general_id, "my own notes", title="Mine")
    sid = await new_session(alice)
    assert (await put_state(alice, sid, mine, "pinned")).status_code == 200
    (event,) = await audit_events(db_session, "session.source_pinned")
    assert event.details["personal"] is True


async def test_a_document_the_owner_cannot_see_is_not_found_whatever_the_state(
    alice: AsyncClient, bob: AsyncClient, general_id: str, fake_provider: FakeProvider
) -> None:
    theirs = await make_doc(bob, general_id, "bob private", title="Bob private")
    sid = await new_session(alice)
    unknown = str(uuid.uuid4())
    for state in ("pinned", "excluded"):
        a = await put_state(alice, sid, theirs, state)
        b = await put_state(alice, sid, unknown, state)
        assert a.status_code == b.status_code == 404, state
        assert a.json() == b.json()
    # Clearing answers the same way for anything: no existence oracle.
    a = await put_state(alice, sid, theirs, "none")
    b = await put_state(alice, sid, unknown, "none")
    assert a.status_code == b.status_code == 200
    assert a.json()["state"] is b.json()["state"] is None
    # A soft-deleted document cannot be pinned or excluded, but can be cleared.
    mine = await shared_doc(alice, general_id, "to be deleted", title="Gone")
    await put_state(alice, sid, mine, "excluded")
    await alice.delete(f"{API}/documents/{mine}")
    assert (await put_state(alice, sid, mine, "pinned")).status_code == 404
    assert (await put_state(alice, sid, mine, "none")).status_code == 200


async def test_pinning_needs_a_provider_the_document_allows(
    alice: AsyncClient, bob: AsyncClient, boss: AsyncClient, fake_provider: FakeProvider
) -> None:
    cloud = await collection(boss, "Cloud only", ["claude"])
    doc = await shared_doc(alice, cloud, "cloud only text", title="Cloud")
    other = await make_doc(bob, cloud, "bob in the cloud", title="Bob cloud")
    sid = await new_session(alice)  # provider: local
    r = await put_state(alice, sid, doc, "pinned")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "provider_not_allowed"
    assert (await put_state(alice, sid, doc, "excluded")).status_code == 200
    # No hint about a document the owner cannot see: still a plain 404.
    assert (await put_state(alice, sid, other, "pinned")).status_code == 404
    # A document that narrows its own list.
    both = await collection(boss, "Both", ["local", "claude"])
    narrow = await shared_doc(alice, both, "narrow", title="Narrow", allowed_providers=["claude"])
    assert (await put_state(alice, sid, narrow, "pinned")).status_code == 409


async def test_pinned_documents_are_limited_per_session(
    alice: AsyncClient,
    general_id: str,
    fake_provider: FakeProvider,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "magi.casper.instance_settings.effective",
        lambda: get_settings().model_copy(update={"session_max_pinned": 2}),
    )
    ids = [await shared_doc(alice, general_id, f"doc {i}", title=f"D{i}") for i in range(3)]
    sid = await new_session(alice)
    assert (await put_state(alice, sid, ids[0], "pinned")).status_code == 200
    assert (await put_state(alice, sid, ids[1], "pinned")).status_code == 200
    r = await put_state(alice, sid, ids[2], "pinned")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "pinned_limit_reached"
    assert (await put_state(alice, sid, ids[0], "pinned")).status_code == 200  # no change
    assert (await put_state(alice, sid, ids[2], "excluded")).status_code == 200  # not pinned
    assert (await put_state(alice, sid, ids[0], "excluded")).status_code == 200  # frees a slot
    assert (await put_state(alice, sid, ids[2], "pinned")).status_code == 200


async def test_state_body_is_validated(
    alice: AsyncClient, general_id: str, fake_provider: FakeProvider
) -> None:
    doc = await make_doc(alice, general_id, "x", title="x")
    sid = await new_session(alice)
    for body in ({"state": "starred"}, {}, {"state": "pinned", "extra": 1}):
        r = await alice.put(f"{API}/sessions/{sid}/sources/{doc}", json=body)
        assert r.status_code == 422


# --- collections ---------------------------------------------------------------------


async def test_session_collections_restrict_retrieval(
    alice: AsyncClient,
    boss: AsyncClient,
    general_id: str,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    intel = await collection(boss, "Intel", ["local", "claude"])
    await shared_doc(alice, general_id, KERBEROS + " GENERALMARKER", title="G")
    await shared_doc(alice, intel, KERBEROS + " INTELMARKER", title="I")
    sid = await new_session(alice)
    assert (await alice.get(f"{API}/sessions/{sid}/collections")).json() == {"collection_ids": []}

    r = await alice.put(
        f"{API}/sessions/{sid}/collections", json={"collection_ids": [intel, intel]}
    )
    assert r.status_code == 200 and r.json() == {"collection_ids": [intel]}
    assert (await alice.get(f"{API}/sessions/{sid}/collections")).json() == {
        "collection_ids": [intel]
    }
    await ask(alice, sid, "kerberoasting detection")
    turn = sent_turn(fake_provider)
    assert "INTELMARKER" in turn and "GENERALMARKER" not in turn

    r = await alice.put(f"{API}/sessions/{sid}/collections", json={"collection_ids": []})
    assert r.json() == {"collection_ids": []}
    await ask(alice, sid, "kerberoasting detection again")
    turn = sent_turn(fake_provider)
    assert "INTELMARKER" in turn and "GENERALMARKER" in turn

    events = await audit_events(db_session, "session.collections_updated")
    # The fake clock stands still, so events have no order between them.
    assert sorted(e.details["collection_ids"] for e in events) == [[], [intel]]
    assert all(e.target_id == sid and e.actor_id is not None for e in events)
    # Same selection again: nothing to record.
    await alice.put(f"{API}/sessions/{sid}/collections", json={"collection_ids": []})
    assert len(await audit_events(db_session, "session.collections_updated")) == 2


async def test_unknown_collection_is_refused(
    alice: AsyncClient, fake_provider: FakeProvider
) -> None:
    sid = await new_session(alice)
    r = await alice.put(
        f"{API}/sessions/{sid}/collections", json={"collection_ids": [str(uuid.uuid4())]}
    )
    assert r.status_code == 422 and r.json()["detail"]["code"] == "collection_not_found"
    for body in ({"collection_ids": ["nope"]}, {"collection_ids": None}, {}):
        assert (await alice.put(f"{API}/sessions/{sid}/collections", json=body)).status_code == 422
    assert (await alice.get(f"{API}/sessions/{sid}/collections")).json() == {"collection_ids": []}


# --- the version a citation points to ------------------------------------------------


async def test_cited_versions_only_for_what_the_session_used(scene: Scene, general_id: str) -> None:
    sid, did = scene.sid, scene.shared
    base = f"{API}/sessions/{sid}/sources/{did}/versions"
    r = await scene.alice.put(
        f"{API}/documents/{did}/content", json={"content": "A second version of the runbook."}
    )
    assert r.json()["version_number"] == 2
    used = await scene.alice.get(f"{base}/1")
    assert used.status_code == 200
    assert used.json()["content"] == SHARED_TEXT
    assert (used.json()["title"], used.json()["deleted"], used.json()["number"]) == (
        "Team runbook",
        False,
        1,
    )
    # Version 2 exists but this session never had it in a context.
    assert (await scene.alice.get(f"{base}/2")).status_code == 404
    assert (await scene.alice.get(f"{base}/99")).status_code == 404
    # A document the session never used.
    other = await shared_doc(scene.alice, general_id, "unrelated", title="Other")
    assert (
        await scene.alice.get(f"{API}/sessions/{sid}/sources/{other}/versions/1")
    ).status_code == 404


async def test_cited_version_of_a_deleted_document_stays_readable(scene: Scene) -> None:
    await share(scene.alice, scene.sid)
    did = scene.shared
    assert (await scene.alice.delete(f"{API}/documents/{did}")).status_code == 204
    url = f"{API}/sessions/{scene.sid}/sources/{did}/versions/1"
    for c in (scene.alice, scene.bob):
        r = await c.get(url)
        assert r.status_code == 200 and r.json()["deleted"] is True
        assert r.json()["content"] == SHARED_TEXT
    sources = {
        s["document_id"]: s
        for s in (await scene.bob.get(f"{API}/sessions/{scene.sid}/sources")).json()["items"]
    }
    assert sources[did]["deleted"] is True
    # A deleted personal document stays hidden from others.
    assert (await scene.alice.delete(f"{API}/documents/{scene.personal}")).status_code == 204
    r = await scene.bob.get(f"{API}/sessions/{scene.sid}/sources/{scene.personal}/versions/1")
    assert r.status_code == 404
    assert_hidden(scene, await scene.bob.get(f"{API}/sessions/{scene.sid}/sources"))


# --- save as research ----------------------------------------------------------------


async def test_save_as_document_creates_a_personal_research_document(
    scene: Scene, db_session: AsyncSession, general_id: str
) -> None:
    sid = scene.sid
    await ask(scene.alice, sid, "and what about 4769?")
    before = (await db_session.execute(select(func.count()).select_from(Document))).scalar_one()
    r = await scene.alice.post(
        f"{API}/sessions/{sid}/save-as-document",
        json={"title": "Kerberoasting research", "collection_id": general_id},
    )
    assert r.status_code == 201, r.text
    doc = r.json()
    assert (doc["kind"], doc["doc_type"], doc["visibility"], doc["collection_id"]) == (
        "native",
        "research",
        "personal",
        general_id,
    )
    assert doc["owned"] is True and doc["author_id"] == str(scene.alice_user.id)
    assert doc["current_version"] == 1 and doc["index_status"] == "pending"
    assert doc["title"] == "Kerberoasting research"
    assert (
        await db_session.execute(select(func.count()).select_from(Document))
    ).scalar_one() == before + 1

    content = (await scene.alice.get(f"{API}/documents/{doc['id']}")).json()["content"]
    lines = content.split("\n")
    assert lines[0] == "# Kerberoasting research"
    assert (
        content.index("## Question 1")
        < content.index("### Answer 1")
        < content.index("## Question 2")
    )
    assert "kerberoasting detection" in content and "and what about 4769?" in content
    assert "Both agree [S1] [S2]." in content
    sources = content.split("## Sources\n", 1)[1]
    assert "- Private notes, version 1 (" in sources and "- Team runbook, version 1 (" in sources
    assert "S1 in answer 1" in sources or "S2 in answer 1" in sources

    (created,) = [
        e for e in await audit_events(db_session, "document.created") if e.target_id == doc["id"]
    ]
    assert created.details["personal"] is True and created.details["source_session_id"] == sid
    assert created.actor_id == scene.alice_user.id
    (saved,) = await audit_events(db_session, "session.saved_as_document")
    assert saved.target_id == sid and saved.details == {"document_id": doc["id"], "personal": True}

    # Personal: nobody else reaches it, an admin included.
    for other in (scene.bob, scene.boss):
        assert (await other.get(f"{API}/documents/{doc['id']}")).status_code == 404


async def test_save_as_document_is_explicit_only(scene: Scene, db_session: AsyncSession) -> None:
    # Having answered, shared and read the session created no document of its own.
    await share(scene.alice, scene.sid)
    await scene.bob.get(f"{API}/sessions/{scene.sid}/sources")
    docs = (await db_session.execute(select(Document.doc_type))).scalars().all()
    assert "research" not in docs
    assert await audit_events(db_session, "session.saved_as_document") == []


async def test_save_as_document_only_keeps_complete_messages(
    alice: AsyncClient, general_id: str, fake_provider: FakeProvider
) -> None:
    sid = await new_session(alice)
    await ask(alice, sid, "first question")
    fake_provider.deltas = ["PARTIALANSWER", " more"]
    fake_provider.error_after = 1
    await ask(alice, sid, "second question")
    r = await alice.post(
        f"{API}/sessions/{sid}/save-as-document", json={"title": "T", "collection_id": general_id}
    )
    assert r.status_code == 201
    content = (await alice.get(f"{API}/documents/{r.json()['id']}")).json()["content"]
    assert "first question" in content and "PARTIALANSWER" not in content
    assert "## Sources" not in content  # nothing was cited


async def test_save_as_document_refusals(
    alice: AsyncClient, general_id: str, fake_provider: FakeProvider
) -> None:
    sid = await new_session(alice)
    url = f"{API}/sessions/{sid}/save-as-document"
    empty = await alice.post(url, json={"title": "T", "collection_id": general_id})
    assert empty.status_code == 409 and empty.json()["detail"]["code"] == "session_empty"
    await ask(alice, sid, "something")
    unknown = await alice.post(url, json={"title": "T", "collection_id": str(uuid.uuid4())})
    assert unknown.status_code == 422 and unknown.json()["detail"]["code"] == "collection_not_found"
    for body in (
        {"title": "", "collection_id": general_id},
        {"collection_id": general_id},
        {"title": "T", "collection_id": general_id, "visibility": "shared"},
    ):
        assert (await alice.post(url, json=body)).status_code == 422


async def test_a_reader_of_a_shared_session_cannot_save_it(scene: Scene, general_id: str) -> None:
    # Saving by a non-owner is refused before anything is read.
    await share(scene.alice, scene.sid)
    r = await scene.bob.post(
        f"{API}/sessions/{scene.sid}/save-as-document",
        json={"title": "T", "collection_id": general_id},
    )
    assert r.status_code == 403


async def test_contexts_are_only_what_was_saved(scene: Scene, db_session: AsyncSession) -> None:
    # The helper reads and the endpoint agree on the stored items.
    (ctx,) = await contexts(db_session, scene.sid)
    stored = await items_of(db_session, ctx.message_id)
    served = (
        await scene.alice.get(f"{API}/sessions/{scene.sid}/messages/{scene.mid}/context")
    ).json()["items"]
    assert [i.content for i in stored] == [i["content"] for i in served]
    assert [str(i.document_id) for i in stored] == [i["document_id"] for i in served]
    # A user message has no context.
    messages = (await scene.alice.get(f"{API}/sessions/{scene.sid}/messages")).json()["items"]
    question = next(m["id"] for m in messages if m["role"] == "user")
    r = await scene.alice.get(f"{API}/sessions/{scene.sid}/messages/{question}/context")
    assert r.status_code == 404 and r.json()["detail"]["code"] == "context_not_found"
