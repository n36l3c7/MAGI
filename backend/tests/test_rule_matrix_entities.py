"""Rule 1 matrix for entity pages, entity search and correlation.

A document the caller cannot read (another user's personal document, for every role
including admin; any soft-deleted document) never contributes to a list, a count, a
first/last seen, a co-occurrence, a related document or a citing session. An entity held
only by such documents answers exactly like one that never existed. AT Field does not
apply to browsing: a shared document in a collection the caller's provider may not use
is listed like any other.
"""

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.matrix_helpers import leaks, shape
from tests.test_orchestrator_api import KERBEROS, ask, collection, new_session
from tests.test_search import make_doc

pytestmark = pytest.mark.integration

API = "/api/v1"
X_IP = "203.0.113.80"  # shared and personal documents
Y_HASH = "2c26b46b68ffc68ff99b453c1d30413413422d706483bfa0f98a5e886266e7ae"  # personal only
D_CVE = "CVE-2099-7777"  # deleted only
P_MAIL = "secret.ops@hidden-example.com"  # personal only (new type)
P_FILE = "hiddenpayload.exe"  # personal only (new type)
# Corrections on the hidden documents: a person's ``add`` and an import's ``add`` each.
P_MANUAL = ("url", "https://manual-personal.example.net/p")
P_IMPORT = ("email", "import.personal@example.net")
D_MANUAL = ("filename", "manualdeleted.dll")
D_IMPORT = ("hash", "6b86b273ff34fce19d6b804eff5a3f5747ada4eaa22f1d49c01e52ddb7875b4b")
UNKNOWN = {
    "hash": "fcde2b2edba56bf408601fb721fe9b5c338d10ee429ea04fae5511b68fbf8fb9",
    "cve": "CVE-2099-8888",
    "email": "nobody@nowhere-example.com",
    "filename": "neverseen.exe",
    "url": "https://never-seen.example.net/x",
}
# (type, value, held by): every value only an unreadable document holds.
HIDDEN = [
    ("hash", Y_HASH, "personal"),
    ("email", P_MAIL, "personal"),
    ("filename", P_FILE, "personal"),
    (*P_MANUAL, "personal"),
    (*P_IMPORT, "personal"),
    ("cve", D_CVE, "deleted"),
    (*D_MANUAL, "deleted"),
    (*D_IMPORT, "deleted"),
]
FORBIDDEN = [v for _, v, _ in HIDDEN] + ["Bob private", "Bob retired"]
OBSERVERS = ("alice", "boss", "rita")


@pytest.fixture
async def people(
    make_user: MakeUser, client_for: ClientFor, fake_embedder: Any
) -> dict[str, AsyncClient]:
    roles = {"alice": "editor", "bob": "editor", "carol": "editor", "boss": "admin"}
    out = {name: await client_for(await make_user(name, role=role)) for name, role in roles.items()}
    out["rita"] = await client_for(await make_user("rita", role="reader"))
    return out


async def observe(c: AsyncClient, own: str) -> dict[str, Any]:
    """Every entity surface, as seen by one caller."""
    out: dict[str, Any] = {}

    async def get(key: str, path: str, **params: Any) -> None:
        r = await c.get(API + path, params=params)
        out[key] = (r.status_code, r.json())

    await get("types", "/entities/types")
    await get("search_all", "/entities/search", limit=200)
    await get("search_x", "/entities/search", q=X_IP)
    await get("search_hidden", "/entities/search", q="hidden")
    await get("detail_x", "/entities/ip/detail", value=X_IP)
    for kind, value, _ in HIDDEN:
        await get(f"detail_{value}", f"/entities/{kind}/detail", value=value)
    await get("related", f"/documents/{own}/related", limit=50)
    await get("own_entities", f"/documents/{own}/entities")
    await get("legacy", "/entities", type="ip", value=X_IP)
    return out


async def corrections(
    db: AsyncSession,
    author: AsyncClient,
    did: str,
    manual: tuple[str, str],
    imported: tuple[str, str],
) -> None:
    """A person's ``add`` through the API and an import's ``add`` (as the import writes it)."""
    r = await author.post(
        f"{API}/documents/{did}/entities/overrides",
        json={"type": manual[0], "value": manual[1], "action": "add"},
    )
    assert r.status_code == 201, r.text
    await db.execute(
        text("INSERT INTO entities (type, value) VALUES (:t, :v) ON CONFLICT DO NOTHING"),
        {"t": imported[0], "v": imported[1]},
    )
    await db.execute(
        text(
            "INSERT INTO document_entity_overrides "
            "(document_id, entity_id, action, origin, imported) "
            "SELECT :d, id, 'add', 'import', true FROM entities WHERE type = :t AND value = :v"
        ),
        {"d": did, "t": imported[0], "v": imported[1]},
    )
    await db.commit()


async def personal_doc(db: AsyncSession, bob: AsyncClient, general_id: str) -> str:
    """Bob's personal document holding everything, dated to move first/last seen."""
    did = await make_doc(
        bob,
        general_id,
        f"Bob private notes {X_IP} {Y_HASH} mail {P_MAIL} drop {P_FILE}",
        title="Bob private",
        visibility="personal",
    )
    await db.execute(
        text(
            "UPDATE documents SET created_at = '2000-01-01T00:00:00Z', "
            "updated_at = '2099-01-01T00:00:00Z' WHERE id = :d"
        ),
        {"d": did},
    )
    await db.commit()
    await corrections(db, bob, did, P_MANUAL, P_IMPORT)
    return did


async def deleted_doc(db: AsyncSession, bob: AsyncClient, general_id: str) -> str:
    did = await make_doc(
        bob, general_id, f"Bob retired {X_IP} {D_CVE}", title="Bob retired", visibility="shared"
    )
    await corrections(db, bob, did, D_MANUAL, D_IMPORT)
    assert (await bob.delete(f"{API}/documents/{did}")).status_code == 204
    return did


async def test_hidden_documents_move_no_number(
    people: dict[str, AsyncClient], general_id: str, db_session: AsyncSession
) -> None:
    bob = people["bob"]
    shared = await make_doc(
        bob, general_id, f"Team note {X_IP} and evil.example.com", visibility="shared"
    )
    own = {
        name: await make_doc(people[name], general_id, f"My note {X_IP}", visibility="personal")
        for name in OBSERVERS
    }
    before = {name: await observe(people[name], own[name]) for name in OBSERVERS}
    assert before["alice"]["detail_x"][1]["documents"] == 2  # the shared one and her own
    assert {i["document_id"] for i in before["alice"]["detail_x"][1]["items"]} == {
        shared,
        own["alice"],
    }

    hidden = await personal_doc(db_session, bob, general_id)
    gone = await deleted_doc(db_session, bob, general_id)
    after = {name: await observe(people[name], own[name]) for name in OBSERVERS}

    for name in OBSERVERS:
        for key, value in before[name].items():
            assert after[name][key] == value, (name, key)
        raw = str(list(after[name].values()))  # the keys name the hidden values
        assert hidden not in raw and gone not in raw, name
        assert not leaks(raw, FORBIDDEN), name

    # Positive control: Bob sees his personal document everywhere, never the deleted one.
    mine = await observe(bob, hidden)
    assert mine["detail_x"][1]["documents"] == 2  # shared + personal, not the deleted one
    assert mine["detail_x"][1]["first_seen"].startswith("2000-01-01")
    for _kind, value, holder in HIDDEN:
        # Personal: Bob's own; deleted: gone even for its author.
        assert mine[f"detail_{value}"][0] == (200 if holder == "personal" else 404), value
    sources = {
        (i["document_id"], i["source"])
        for value in (P_MANUAL[1], P_IMPORT[1])
        for i in mine[f"detail_{value}"][1]["items"]
    }
    assert sources == {(hidden, "manual"), (hidden, "import")}
    cooc = {(c["type"], c["value"]) for c in mine["detail_x"][1]["cooccurring"]}
    assert ("hash", Y_HASH) in cooc
    assert {(c["type"], c["value"]) for c in after["alice"]["detail_x"][1]["cooccurring"]} == {
        ("domain", "evil.example.com")
    }
    assert [i["document_id"] for i in mine["related"][1]["items"]] == [shared]


async def test_hidden_entity_answers_like_a_missing_one(
    people: dict[str, AsyncClient],
    general_id: str,
    db_session: AsyncSession,
    api_client: AsyncClient,
) -> None:
    bob = people["bob"]
    hidden = await personal_doc(db_session, bob, general_id)
    gone = await deleted_doc(db_session, bob, general_id)
    failures: list[str] = []
    for name in OBSERVERS:
        c = people[name]
        for kind, value, _ in HIDDEN:
            path = f"{API}/entities/{kind}/detail"
            seen = await c.get(path, params={"value": value})
            never = await c.get(path, params={"value": UNKNOWN[kind]})
            if seen.status_code != 404 or shape(seen) != shape(never):
                failures.append(f"{name}/{value}: {shape(seen)} != {shape(never)}")
            found = await c.get(f"{API}/entities/search", params={"q": value})
            if found.json() != {"items": [], "total": 0}:
                failures.append(f"{name}/{value}: search finds it")
        for target in (hidden, gone):
            seen = await c.get(f"{API}/documents/{target}/related")
            never = await c.get(f"{API}/documents/{uuid.uuid4()}/related")
            if shape(seen) != shape(never) or seen.status_code != 404:
                failures.append(f"{name}/related: {shape(seen)} != {shape(never)}")
    assert not failures, failures
    # Anonymous callers: 401 before anything else.
    for path in (
        "/entities/types",
        "/entities/search",
        f"/entities/ip/detail?value={X_IP}",
        f"/documents/{hidden}/related",
    ):
        assert (await api_client.get(API + path)).status_code == 401


async def test_sessions_follow_session_and_answer_rules(
    people: dict[str, AsyncClient],
    general_id: str,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    alice, bob, carol, boss = people["alice"], people["bob"], people["carol"], people["boss"]
    holder = await make_doc(
        bob, general_id, f"{KERBEROS} Pivot from {X_IP}.", title="Holder", visibility="shared"
    )
    fake_provider.deltas = ["See [S1]."]

    # Bob's private session cited it: nobody else hears of it.
    private = await new_session(bob)
    await ask(bob, private, "kerberoasting detection")
    # Bob's session open to the team: everyone who may read it.
    open_sid = await new_session(bob)
    await ask(bob, open_sid, "kerberoasting detection")
    r = await bob.patch(f"{API}/sessions/{open_sid}", json={"team_access": "read"})
    assert r.status_code == 200, r.text

    async def sessions(c: AsyncClient) -> set[str]:
        r = await c.get(f"{API}/entities/ip/detail", params={"value": X_IP})
        assert r.status_code == 200, r.text
        return {s["session_id"] for s in r.json()["sessions"]}

    assert await sessions(bob) == {private, open_sid}
    assert await sessions(alice) == {open_sid}
    assert await sessions(boss) == {open_sid}  # admin: same rules

    # Carol's team session: an answer citing the holder and built on another shared
    # document of Bob's, which Bob later makes personal. The message list now withholds
    # the answer from the other readers (not from Bob, whose document it is, nor from
    # Carol, who asked it in her own session); so does the entity page.
    helper = await make_doc(
        bob,
        general_id,
        f"{KERBEROS} Service ticket requests in bulk.",
        title="Helper",
        visibility="shared",
    )
    withheld = await new_session(carol)
    fake_provider.deltas = ["See [S1] and [S2]."]
    await ask(carol, withheld, "kerberoasting detection")
    r = await carol.patch(f"{API}/sessions/{withheld}", json={"team_access": "read"})
    assert r.status_code == 200, r.text
    used = (
        await db_session.execute(
            text(
                "SELECT count(DISTINCT i.document_id) FROM message_context_items i "
                "JOIN messages m ON m.id = i.message_id WHERE m.session_id = :s AND i.cited"
            ),
            {"s": withheld},
        )
    ).scalar_one()
    assert used == 2
    assert withheld in await sessions(alice)
    r = await bob.patch(f"{API}/documents/{helper}", json={"visibility": "personal"})
    assert r.status_code == 200, r.text
    assert withheld not in await sessions(alice)
    assert withheld in await sessions(carol)
    assert withheld not in await sessions(boss)
    assert withheld in await sessions(bob)

    # A deleted holder cites nothing any more.
    assert (await bob.delete(f"{API}/documents/{holder}")).status_code == 204
    assert (await alice.get(f"{API}/entities/ip/detail", params={"value": X_IP})).status_code == 404


async def test_at_field_does_not_apply_to_browsing(
    people: dict[str, AsyncClient], general_id: str
) -> None:
    alice, bob, boss = people["alice"], people["bob"], people["boss"]
    cloud = await collection(boss, "Cloud only", ["claude"])
    cloud_doc = await make_doc(bob, cloud, f"Cloud {X_IP}", visibility="shared")
    mine = await make_doc(alice, general_id, f"Mine {X_IP}", visibility="personal")
    # The collection refuses ``local`` (the provider of every session here): browsing is
    # about visibility only.
    out = (await alice.get(f"{API}/entities/ip/detail", params={"value": X_IP})).json()
    assert {i["document_id"] for i in out["items"]} == {cloud_doc, mine}
    related = (await alice.get(f"{API}/documents/{mine}/related")).json()["items"]
    assert [i["document_id"] for i in related] == [cloud_doc]


async def test_deleting_and_restoring_moves_the_numbers(
    people: dict[str, AsyncClient], general_id: str
) -> None:
    alice, bob = people["alice"], people["bob"]
    a = await make_doc(alice, general_id, f"A {X_IP}", visibility="shared")
    b = await make_doc(bob, general_id, f"B {X_IP}", visibility="shared")

    async def numbers() -> tuple[int, int, int]:
        d = (await alice.get(f"{API}/entities/ip/detail", params={"value": X_IP})).json()
        s = (await alice.get(f"{API}/entities/search", params={"q": X_IP})).json()
        rel = (await alice.get(f"{API}/documents/{a}/related")).json()["items"]
        return d["documents"], s["items"][0]["documents"], len(rel)

    assert await numbers() == (2, 2, 1)
    assert (await bob.delete(f"{API}/documents/{b}")).status_code == 204
    assert await numbers() == (1, 1, 0)
    ent = (await alice.get(f"{API}/documents/{a}/entities")).json()["items"]
    assert [i["seen_elsewhere"] for i in ent] == [0]
    assert (await bob.post(f"{API}/documents/{b}/restore")).status_code == 200
    assert await numbers() == (2, 2, 1)


async def test_without_read_shared_only_own_documents_count(
    people: dict[str, AsyncClient], make_user: MakeUser, client_for: ClientFor, general_id: str
) -> None:
    bob = people["bob"]
    await make_doc(bob, general_id, f"Shared {X_IP}", visibility="shared")
    solo = await client_for(
        await make_user("solo", permissions=["documents.write_own", "sessions.use"])
    )
    r = await solo.get(f"{API}/entities/ip/detail", params={"value": X_IP})
    assert r.status_code == 404
    own = await make_doc(solo, general_id, f"Own {X_IP}", visibility="personal")
    out = (await solo.get(f"{API}/entities/ip/detail", params={"value": X_IP})).json()
    assert [i["document_id"] for i in out["items"]] == [own]
    assert (await solo.get(f"{API}/documents/{own}/related")).json()["items"] == []
    types = {
        i["type"]: i["count"] for i in (await solo.get(f"{API}/entities/types")).json()["items"]
    }
    assert types["ip"] == 1
    items = (await solo.get(f"{API}/documents/{own}/entities")).json()["items"]
    assert [i["seen_elsewhere"] for i in items] == [0]


# --- citing sessions follow the message list exactly ---------------------------------


async def entity_sessions(c: AsyncClient) -> set[str]:
    r = await c.get(f"{API}/entities/ip/detail", params={"value": X_IP})
    assert r.status_code == 200, r.text
    return {s["session_id"] for s in r.json()["sessions"]}


async def answer_shown(c: AsyncClient, sid: str) -> bool:
    """Whether the message list shows this reader at least one answer of the session."""
    r = await c.get(f"{API}/sessions/{sid}/messages")
    assert r.status_code == 200, r.text
    return any(m["role"] == "assistant" and not m["redacted"] for m in r.json()["items"])


async def test_history_provenance_alone_withholds_the_link(
    people: dict[str, AsyncClient],
    general_id: str,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    """The only unreadable document of the answer reaches it through the history
    (``message_provenance``), not through its own context items."""
    alice, bob, carol = people["alice"], people["bob"], people["carol"]
    await make_doc(bob, general_id, f"{KERBEROS} Pivot from {X_IP}.", visibility="shared")
    secret = await make_doc(bob, general_id, "Bob personal history", visibility="personal")
    sid = await new_session(carol)
    fake_provider.deltas = ["See [S1]."]
    await ask(carol, sid, "kerberoasting detection")
    r = await carol.patch(f"{API}/sessions/{sid}", json={"team_access": "read"})
    assert r.status_code == 200, r.text
    assert sid in await entity_sessions(alice)
    await db_session.execute(
        text(
            "INSERT INTO message_provenance (message_id, document_id) "
            "SELECT id, :d FROM messages WHERE session_id = :s AND role = 'assistant'"
        ),
        {"d": secret, "s": sid},
    )
    await db_session.commit()
    for name, expected in (("alice", False), ("carol", True), ("bob", True)):
        c = people[name]
        assert (sid in await entity_sessions(c)) is expected, name
        assert await answer_shown(c, sid) is expected, name


async def test_owner_exception_matches_the_message_list(
    people: dict[str, AsyncClient],
    general_id: str,
    fake_provider: FakeProvider,
) -> None:
    """A session shared by its owner whose answer used the owner's personal document:
    team readers see the answer (the owner acknowledged it) and the link."""
    alice, bob, boss, rita = people["alice"], people["bob"], people["boss"], people["rita"]
    await make_doc(bob, general_id, f"{KERBEROS} Pivot from {X_IP}.", visibility="shared")
    pinned = await make_doc(bob, general_id, f"{KERBEROS} Bob's own notes.", visibility="personal")
    sid = await new_session(bob)
    r = await bob.put(f"{API}/sessions/{sid}/sources/{pinned}", json={"state": "pinned"})
    assert r.status_code == 200, r.text
    fake_provider.deltas = ["See [S1] and [S2]."]
    await ask(bob, sid, "kerberoasting detection")
    r = await bob.patch(
        f"{API}/sessions/{sid}",
        json={"team_access": "read", "acknowledge_personal_sources": True},
    )
    assert r.status_code == 200, r.text
    for name, c in (("alice", alice), ("boss", boss), ("rita", rita), ("bob", bob)):
        shown = await answer_shown(c, sid)
        assert shown, name
        assert (sid in await entity_sessions(c)) is shown, name


async def test_owner_keeps_own_answers_but_not_a_participants(
    make_user: MakeUser,
    client_for: ClientFor,
    people: dict[str, AsyncClient],
    general_id: str,
    fake_provider: FakeProvider,
) -> None:
    """In their own session the owner reads their own answers even when a source became
    unreadable to them; an answer a participant asked is withheld from the owner then,
    as in the message list."""
    bob, carol = people["bob"], people["carol"]
    dave_user = await make_user("dave", role="editor")
    dave = await client_for(dave_user)
    await make_doc(bob, general_id, f"{KERBEROS} Pivot from {X_IP}.", visibility="shared")
    helper = await make_doc(bob, general_id, f"{KERBEROS} Bulk tickets.", visibility="shared")
    fake_provider.deltas = ["See [S1] and [S2]."]

    own = await new_session(carol)
    await ask(carol, own, "kerberoasting detection")
    joint = await new_session(carol)
    r = await carol.put(
        f"{API}/sessions/{joint}/members/{dave_user.id}",
        json={"level": "write", "acknowledge_personal_sources": True},
    )
    assert r.status_code == 200, r.text
    await ask(dave, joint, "kerberoasting detection")
    assert await entity_sessions(carol) == {own, joint}

    r = await bob.patch(f"{API}/documents/{helper}", json={"visibility": "personal"})
    assert r.status_code == 200, r.text
    assert await answer_shown(carol, own) and not await answer_shown(carol, joint)
    assert await entity_sessions(carol) == {own}
    assert await entity_sessions(bob) == set()  # Bob reads neither session
    assert not await answer_shown(dave, joint)
    assert await entity_sessions(dave) == set()
