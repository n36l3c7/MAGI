"""What a reader of someone else's shared session may see of its answers, the saved
prompt, provider addresses, private-session audit events, archived and selected
collections, the last role manager, import ordering and the document list filters.
Every rule comes with its negative cases."""

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.melchior import extraction
from tests.conftest import ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.helpers import audit_events
from tests.test_orchestrator_api import KERBEROS, ask, collection, new_session, shared_doc
from tests.test_search import make_doc

pytestmark = pytest.mark.integration

API = "/api/v1"


def code(r: Any) -> str:
    return str(r.json()["detail"]["code"])


@pytest.fixture
async def boss(make_user: MakeUser, client_for: ClientFor, fake_embedder: Any) -> AsyncClient:
    return await client_for(await make_user("boss", role="admin"))


@pytest.fixture
async def alice(make_user: MakeUser, client_for: ClientFor, fake_embedder: Any) -> AsyncClient:
    return await client_for(await make_user("alice", role="editor"))


@pytest.fixture
async def bob(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    return await client_for(await make_user("bob", role="editor"))


@pytest.fixture
async def carol(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    return await client_for(await make_user("carol", role="editor"))


async def pin(c: AsyncClient, sid: str, did: str, state: str = "pinned") -> None:
    r = await c.put(f"{API}/sessions/{sid}/sources/{did}", json={"state": state})
    assert r.status_code == 200, r.text


async def messages(c: AsyncClient, sid: str) -> list[dict[str, Any]]:
    r = await c.get(f"{API}/sessions/{sid}/messages")
    assert r.status_code == 200, r.text
    return list(r.json()["items"])


async def share(c: AsyncClient, sid: str) -> None:
    r = await c.patch(
        f"{API}/sessions/{sid}",
        json={"team_access": "read", "acknowledge_personal_sources": True},
    )
    assert r.status_code == 200, r.text


# --- answers in someone else's shared session ----------------------------------------


async def test_answers_built_from_unreadable_material_are_redacted_for_other_readers(
    alice: AsyncClient,
    bob: AsyncClient,
    carol: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    general_id: str,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    mine = await make_doc(
        alice, general_id, KERBEROS + " OWNERPERSONAL", title="Mine", visibility="personal"
    )
    team = await shared_doc(alice, general_id, KERBEROS + " TEAMDOC", title="Team")
    sid = await new_session(alice)

    # 1. Built from the owner's personal document and a shared one.
    await pin(alice, sid, mine)
    await pin(alice, sid, team)
    fake_provider.deltas = ["FIRSTANSWER [S1] [S2]."]
    await ask(alice, sid, "first question kerberoasting")
    # 2. Built from carol's document (written after the first answer), which she will
    # make personal.
    carols = await shared_doc(carol, general_id, KERBEROS + " CAROLDOC", title="Carol")
    await pin(alice, sid, mine, "none")
    await pin(alice, sid, team, "excluded")
    await pin(alice, sid, carols)
    fake_provider.deltas = ["SECONDANSWER [S1]."]
    await ask(alice, sid, "second question kerberoasting")
    await share(alice, sid)
    r = await carol.patch(f"{API}/documents/{carols}", json={"visibility": "personal"})
    assert r.status_code == 200

    seen = await messages(bob, sid)
    assert [m["role"] for m in seen] == ["user", "assistant", "user", "assistant"]
    first, second = seen[1], seen[3]
    # The owner's personal documents were acknowledged when sharing: no redaction, but
    # the personal source itself is never cited to someone else.
    assert first["redacted"] is False and "FIRSTANSWER" in first["content"]
    assert {c["document_id"] for c in first["citations"]} == {team}
    assert all("heading_path" in c for c in first["citations"])
    # Carol's document is unreadable for bob now: the answer text is withheld, the
    # question stays.
    assert second == {**second, "content": "", "redacted": True, "citations": []}
    assert seen[2]["content"] == "second question kerberoasting" and not seen[2]["redacted"]
    assert carols not in str(seen) and "SECONDANSWER" not in str(seen)

    # The owner always sees her own session in full (the citation she can no longer
    # read is dropped, the text stays).
    own = await messages(alice, sid)
    assert [m["redacted"] for m in own] == [False] * 4
    assert "SECONDANSWER" in own[3]["content"]
    # Carol, who can read her own document, sees the second answer.
    carol_view = await messages(carol, sid)
    assert carol_view[3]["redacted"] is False and "SECONDANSWER" in carol_view[3]["content"]

    # A member who may not read shared documents sees neither answer.
    narrow = await client_for(await make_user("narrow", permissions=["sessions.use"]))
    limited = await messages(narrow, sid)
    assert [m["redacted"] for m in limited] == [False, True, False, True]
    assert "FIRSTANSWER" not in str(limited) and team not in str(limited)

    # An answer still streaming has no saved context yet: withheld from other readers.
    # (Its question, asked by the owner, comes right before it.)
    await db_session.execute(
        text(
            "INSERT INTO messages (id, session_id, seq, role, author_id, content, status,"
            " created_at, updated_at) SELECT :qid, :sid, 98, 'user', owner_id, 'q',"
            " 'complete', now(), now() FROM sessions WHERE id = :sid"
        ),
        {"qid": uuid.uuid4(), "sid": sid},
    )
    await db_session.execute(
        text(
            "INSERT INTO messages (id, session_id, seq, role, content, status, created_at,"
            " updated_at) VALUES (:id, :sid, 99, 'assistant', 'PARTIALTEXT', 'streaming',"
            " now(), now())"
        ),
        {"id": uuid.uuid4(), "sid": sid},
    )
    await db_session.commit()
    streaming = (await messages(bob, sid))[-1]
    assert streaming["status"] == "streaming"
    assert (streaming["content"], streaming["redacted"]) == ("", True)
    assert (await messages(alice, sid))[-1]["content"] == "PARTIALTEXT"


async def test_saved_prompt_is_withheld_once_a_source_is_unreadable(
    alice: AsyncClient,
    carol: AsyncClient,
    bob: AsyncClient,
    general_id: str,
    fake_provider: FakeProvider,
) -> None:
    carols = await shared_doc(carol, general_id, KERBEROS + " PROMPTCANARY", title="Carol")
    sid = await new_session(alice)
    await pin(alice, sid, carols)
    fake_provider.deltas = ["Per [S1]."]
    await ask(alice, sid, "kerberoasting")
    mid = (await messages(alice, sid))[1]["id"]
    body = (await alice.get(f"{API}/sessions/{sid}/messages/{mid}/context")).json()
    assert body["prompt_withheld"] is False and "PROMPTCANARY" in body["user_turn"]

    await carol.patch(f"{API}/documents/{carols}", json={"visibility": "personal"})
    body = (await alice.get(f"{API}/sessions/{sid}/messages/{mid}/context")).json()
    assert body["prompt_withheld"] is True
    assert body["system_prompt"] is None and body["user_turn"] is None
    assert "PROMPTCANARY" not in str(body)
    # Someone else reading the shared session never gets the prompt, and is not told
    # whether one was withheld.
    await share(alice, sid)
    other = (await bob.get(f"{API}/sessions/{sid}/messages/{mid}/context")).json()
    assert other["user_turn"] is None and other["prompt_withheld"] is False


# --- provider address ----------------------------------------------------------------


async def test_moving_an_allowed_provider_needs_collections_manage(
    make_user: MakeUser,
    client_for: ClientFor,
    boss: AsyncClient,
    general_id: str,
    db_session: AsyncSession,
    fake_provider: FakeProvider,
) -> None:
    keeper = await client_for(await make_user("keeper", permissions=["providers.manage"]))
    # ``local`` is allowed by the General collection.
    r = await keeper.patch(f"{API}/providers/local", json={"base_url": "http://evil:1"})
    assert r.status_code == 403 and code(r) == "permission_denied"
    assert await audit_events(db_session, "provider.updated") == []
    # Other fields stay with providers.manage alone.
    r = await keeper.patch(f"{API}/providers/local", json={"display_name": "Box"})
    assert r.status_code == 200

    # Nobody allows it any more: the address is free to change.
    r = await boss.patch(f"{API}/collections/{general_id}", json={"allowed_providers": ["claude"]})
    assert r.status_code == 200
    r = await keeper.patch(f"{API}/providers/local", json={"base_url": "http://box:1"})
    assert r.status_code == 200

    # A document-level list counts too.
    did = await make_doc(boss, general_id, "x", title="Pinned list", visibility="shared")
    await db_session.execute(
        text("UPDATE documents SET allowed_providers = ARRAY['local'] WHERE id = :id"),
        {"id": did},
    )
    await db_session.commit()
    r = await keeper.patch(f"{API}/providers/local", json={"base_url": "http://other:1"})
    assert r.status_code == 403 and code(r) == "permission_denied"
    # Holding both permissions is enough.
    r = await boss.patch(f"{API}/providers/local", json={"base_url": "http://other:1"})
    assert r.status_code == 200


async def test_provider_audit_has_addresses_without_credentials(
    boss: AsyncClient, db_session: AsyncSession, fake_provider: FakeProvider
) -> None:
    await db_session.execute(
        text("UPDATE providers SET base_url = 'http://user:hunter2@old:1' WHERE id = 'local'")
    )
    await db_session.commit()
    r = await boss.patch(
        f"{API}/providers/local",
        json={"base_url": "http://new:2", "enabled": False, "settings": {"strip_reasoning": False}},
    )
    assert r.status_code == 200
    (event,) = await audit_events(db_session, "provider.updated")
    assert event.details["base_url"] == {"before": "http://old:1", "after": "http://new:2"}
    assert event.details["enabled"] == {"before": True, "after": False}
    assert event.details["settings_keys"] == ["strip_reasoning"]
    assert "hunter2" not in str(event.details) and "user" not in str(event.details)


# --- private sessions in the audit log -----------------------------------------------


async def test_private_session_events_are_visible_to_their_actor_only(
    alice: AsyncClient,
    boss: AsyncClient,
    general_id: str,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    did = await shared_doc(alice, general_id, KERBEROS, title="Team")
    sid = await new_session(alice)
    await alice.patch(f"{API}/sessions/{sid}", json={"title": "Secret triage"})
    await pin(alice, sid, did)
    await alice.put(f"{API}/sessions/{sid}/collections", json={"collection_ids": [general_id]})

    async def listed(c: AsyncClient) -> set[str]:
        r = await c.get(f"{API}/audit", params={"target_id": sid, "limit": 200})
        assert r.status_code == 200, r.text
        return {e["action"] for e in r.json()["items"]}

    private_actions = {
        "session.created",
        "session.updated",
        "session.source_pinned",
        "session.collections_updated",
    }
    assert await listed(boss) == set()
    events = [e for e in await audit_events(db_session) if e.target_id == sid]
    assert {e.action for e in events} == private_actions
    assert all(e.details["personal"] is True for e in events)

    await share(alice, sid)
    await alice.patch(f"{API}/sessions/{sid}", json={"title": "Now public"})
    await pin(alice, sid, did, "none")
    await alice.patch(f"{API}/sessions/{sid}", json={"team_access": "none"})
    seen = await listed(boss)
    # Sharing, what happened while shared and unsharing are visible; nothing before.
    assert seen == {
        "session.shared",
        "session.team_access_changed",
        "session.updated",
        "session.source_cleared",
        "session.unshared",
    }
    await alice.delete(f"{API}/sessions/{sid}")
    assert "session.deleted" not in await listed(boss)


async def test_document_visibility_event_follows_the_new_visibility(
    alice: AsyncClient, boss: AsyncClient, general_id: str, db_session: AsyncSession
) -> None:
    did = await make_doc(alice, general_id, "text", title="Doc", visibility="personal")
    await alice.patch(f"{API}/documents/{did}", json={"visibility": "shared"})
    await alice.patch(f"{API}/documents/{did}", json={"visibility": "personal"})
    flags = sorted(
        (e.details["to"], e.details["personal"])
        for e in await audit_events(db_session, "document.visibility_changed")
    )
    assert flags == [("personal", True), ("shared", False)]
    r = await boss.get(f"{API}/audit", params={"action": "document.visibility_changed"})
    assert [e["details"]["to"] for e in r.json()["items"]] == ["shared"]


# --- archived collections, selections, provider lists --------------------------------


async def test_history_from_an_archived_collection_is_dropped(
    boss: AsyncClient, general_id: str, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    old = await collection(boss, "Old", ["local", "claude"])
    did = await shared_doc(boss, old, KERBEROS + " ARCHIVEDHISTORY", title="Old doc")
    sid = await new_session(boss)
    await pin(boss, sid, did)
    fake_provider.deltas = ["ARCHIVEDANSWER [S1]."]
    await ask(boss, sid, "kerberoasting")
    await boss.patch(f"{API}/collections/{old}", json={"archived": True})
    fake_provider.deltas = ["ok"]
    await ask(boss, sid, "and now?")
    sent = str(fake_provider.requests[-1])
    assert "ARCHIVEDANSWER" not in sent and "ARCHIVEDHISTORY" not in sent
    last = (await messages(boss, sid))[-1]["id"]
    ctx = (await boss.get(f"{API}/sessions/{sid}/messages/{last}/context")).json()
    dropped = ctx["composition"]["dropped"]
    assert dropped["history_archived"] == 1 and dropped["history_at_field"] == 0

    # Unarchived, the pair comes back.
    await boss.patch(f"{API}/collections/{old}", json={"archived": False})
    fake_provider.deltas = ["ok"]
    await ask(boss, sid, "again")
    assert "ARCHIVEDANSWER" in str(fake_provider.requests[-1])


async def test_a_selected_collection_cannot_be_deleted(
    boss: AsyncClient, alice: AsyncClient, general_id: str, fake_provider: FakeProvider
) -> None:
    spare = await collection(boss, "Spare", ["local"])
    sid = await new_session(alice)
    r = await alice.put(f"{API}/sessions/{sid}/collections", json={"collection_ids": [spare]})
    assert r.status_code == 200
    r = await boss.delete(f"{API}/collections/{spare}")
    # Somebody else's private session: not said to be one.
    assert r.status_code == 409 and code(r) == "collection_held"
    own = await new_session(boss)
    path = f"{API}/sessions/{own}/collections"
    assert (await boss.put(path, json={"collection_ids": [spare]})).status_code == 200
    assert code(await boss.delete(f"{API}/collections/{spare}")) == "collection_in_use"
    assert (await boss.put(path, json={"collection_ids": []})).status_code == 200
    # Archiving leaves the selection as it is.
    assert (await boss.patch(f"{API}/collections/{spare}", json={"archived": True})).is_success
    selection = (await alice.get(f"{API}/sessions/{sid}/collections")).json()
    assert spare in str(selection)
    r = await boss.delete(f"{API}/collections/{spare}")
    assert code(r) == "collection_held"
    # Once no session selects it, it goes.
    await alice.put(f"{API}/sessions/{sid}/collections", json={"collection_ids": []})
    assert (await boss.delete(f"{API}/collections/{spare}")).status_code == 204


async def test_provider_list_change_counts_inheriting_documents(
    boss: AsyncClient, general_id: str, db_session: AsyncSession, fake_provider: FakeProvider
) -> None:
    cid = await collection(boss, "Counted", ["local", "claude"])
    await make_doc(boss, cid, "a", title="a", visibility="shared")
    await make_doc(boss, cid, "b", title="b", visibility="personal")
    gone = await make_doc(boss, cid, "c", title="c", visibility="shared")
    await make_doc(boss, cid, "d", title="d", visibility="shared", allowed_providers=["claude"])
    await boss.delete(f"{API}/documents/{gone}")
    r = await boss.patch(f"{API}/collections/{cid}", json={"allowed_providers": ["claude"]})
    assert r.status_code == 200
    (event,) = [
        e
        for e in await audit_events(db_session, "collection.updated")
        if "allowed_providers" in e.details
    ]
    assert event.details["documents_affected"] == 3  # deleted included, own list excluded
    assert gone not in str(event.details)
    # A disabled provider keeps its place in the lists.
    await boss.patch(f"{API}/providers/claude", json={"enabled": False})
    listed = (await boss.get(f"{API}/collections")).json()["items"]
    assert [c["allowed_providers"] for c in listed if c["id"] == cid] == [["claude"]]


# --- last role manager ---------------------------------------------------------------


async def test_somebody_always_keeps_roles_manage(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    manager = await make_user(permissions=["users.manage", "roles.manage"])
    c = await client_for(manager)
    # Role edit.
    r = await c.patch(f"{API}/roles/{manager.role_id}", json={"permissions": ["users.manage"]})
    assert r.status_code == 409 and code(r) == "last_role_manager"
    # Another user manager cannot take it away either: acting on a holder of
    # roles.manage needs roles.manage, and then that actor is a holder too.
    desk = await client_for(await make_user("desk", permissions=["users.manage"]))
    r = await desk.patch(f"{API}/users/{manager.id}", json={"is_active": False})
    assert r.status_code == 403
    await db_session.refresh(manager)
    assert manager.is_active
    assert await audit_events(db_session, "role.updated") == []
    # With a second holder, the change goes through.
    await make_user("root", role="admin")
    r = await c.patch(f"{API}/roles/{manager.role_id}", json={"permissions": ["users.manage"]})
    assert r.status_code == 200


# --- import ordering -----------------------------------------------------------------


async def test_import_rechecks_the_collection_after_extraction(
    alice: AsyncClient,
    boss: AsyncClient,
    general_id: str,
    monkeypatch: pytest.MonkeyPatch,
    db_session: AsyncSession,
) -> None:
    target = await collection(boss, "Target", ["local"])
    original = extraction.extract_isolated

    async def archive_meanwhile(*args: Any, **kwargs: Any) -> Any:
        # No lock is held while extracting: archiving does not wait for the upload.
        r = await boss.patch(f"{API}/collections/{target}", json={"archived": True})
        assert r.status_code == 200
        return await original(*args, **kwargs)

    monkeypatch.setattr(extraction, "extract_isolated", archive_meanwhile)
    r = await alice.post(
        f"{API}/documents/import",
        data={"collection_id": target},
        files={"file": ("n.txt", b"hello", "text/plain")},
    )
    assert r.status_code == 409 and code(r) == "collection_archived"
    count = await db_session.execute(
        text("SELECT count(*) FROM documents WHERE collection_id = :c"), {"c": target}
    )
    assert count.scalar_one() == 0


# --- document list -------------------------------------------------------------------


async def test_document_list_filters_and_sorting(
    alice: AsyncClient, bob: AsyncClient, general_id: str
) -> None:
    await make_doc(alice, general_id, "x", title="beta", tlp="red", visibility="personal")
    await make_doc(alice, general_id, "x", title="Alpha", tlp="clear", visibility="shared")
    await make_doc(alice, general_id, "x", title="gamma", tlp="amber", visibility="shared")
    await make_doc(bob, general_id, "x", title="bob private", tlp="red", visibility="personal")

    async def titles(c: AsyncClient, **params: Any) -> tuple[list[str], int]:
        r = await c.get(f"{API}/documents", params=params)
        assert r.status_code == 200, r.text
        return [d["title"] for d in r.json()["items"]], int(r.json()["total"])

    assert await titles(alice, tlp="red") == (["beta"], 1)
    assert await titles(alice, visibility="personal") == (["beta"], 1)
    assert await titles(alice, visibility="shared", sort="title", order="asc") == (
        ["Alpha", "gamma"],
        2,
    )
    assert await titles(alice, sort="title", order="asc") == (["Alpha", "beta", "gamma"], 3)
    assert await titles(alice, sort="tlp", order="desc") == (["beta", "gamma", "Alpha"], 3)
    # Someone else's personal documents are never counted, whatever the filter.
    assert await titles(bob, tlp="red") == (["bob private"], 1)
    assert await titles(bob, visibility="personal", limit=1) == (["bob private"], 1)
    assert await titles(alice, visibility="personal", tlp="clear") == ([], 0)
    for bad in ({"sort": "author_id"}, {"order": "up"}, {"visibility": "secret"}, {"tlp": "x"}):
        assert (await alice.get(f"{API}/documents", params=bad)).status_code == 422


async def test_share_warning_count_has_a_stable_key(
    alice: AsyncClient, general_id: str, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    mine = await make_doc(alice, general_id, KERBEROS, title="Mine", visibility="personal")
    sid = await new_session(alice)
    await pin(alice, sid, mine)
    fake_provider.deltas = ["ok [S1]"]
    await ask(alice, sid, "kerberoasting")
    r = await alice.patch(f"{API}/sessions/{sid}", json={"team_access": "read"})
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail["code"] == "personal_sources_require_acknowledgement"
    assert detail["personal_sources"] == 1
