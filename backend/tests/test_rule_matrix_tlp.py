"""Rule 2 matrix, TLP part: the TLP policy is part of the AT Field.

For every TLP level x provider locality x policy rule, a document is found or not, the
same way, by every search branch (semantic, exact literal, exact full text, entity,
entity added by a correction), as a pinned document, and in the effective AT Field the
history filter and the second barrier read. Then the end-to-end paths: a RED document
never reaches an external provider under the default policy (an admin asking included),
the second barrier aborts when the policy is tightened between retrieval and sending,
history pairs are dropped, and the exclusion is reported with ``reason: "tlp"`` and
counts over documents the asker can read only.
"""

import json
import uuid
from dataclasses import dataclass
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar import tlp_policy
from magi.casper.models import AuditEvent, User
from magi.db import get_sessionmaker
from magi.melchior import access, embedding
from magi.melchior import search as search_module
from magi.melchior.models import Chunk, Collection, Document
from magi.melchior.search import SearchRequest
from magi.orchestrator import pipeline
from magi.orchestrator.pipeline import TurnInput
from tests.conftest import ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.matrix_helpers import API, TOPIC
from tests.test_orchestrator_api import KERBEROS, ask, contexts, new_session, phases
from tests.test_search import make_doc

pytestmark = pytest.mark.integration

LEVELS = ("red", "amber_strict", "amber", "green", "clear")
RULES = ("local", "trusted", "any")
LOCALITIES = ("local", "trusted", "external")
PROVIDER = "claude"


def rotation(k: int) -> dict[str, str]:
    """Policy k: level i gets rule (i + k) mod 3. Three rotations give every level
    every rule."""
    return {level: RULES[(i + k) % len(RULES)] for i, level in enumerate(LEVELS)}


def canary(i: int) -> str:
    return f"TLPCANARY{i}Q"


def ip(i: int) -> str:
    return f"198.51.100.{40 + i}"


def added_ip(i: int) -> str:
    return f"203.0.113.{40 + i}"


async def set_policy(db: AsyncSession, policy: dict[str, str]) -> None:
    await db.execute(
        text(
            "UPDATE tlp_policy SET red = :red, amber_strict = :amber_strict, amber = :amber, "
            "green = :green, clear = :clear"
        ),
        policy,
    )
    await db.commit()


async def set_locality(db: AsyncSession, provider: str, locality: str) -> None:
    await db.execute(
        text("UPDATE providers SET locality = :l WHERE id = :p"), {"l": locality, "p": provider}
    )
    await db.commit()


# --- the matrix, branch by branch ----------------------------------------------------


@dataclass
class Corpus:
    author: User
    client: AsyncClient
    docs: dict[str, str]  # level -> document id


@pytest.fixture
async def corpus(
    make_user: MakeUser, client_for: ClientFor, fake_embedder: Any, general_id: str
) -> Corpus:
    author = await make_user("tlp-author", role="editor")
    c = await client_for(author)
    docs: dict[str, str] = {}
    for i, level in enumerate(LEVELS):
        did = await make_doc(
            c,
            general_id,
            f"{KERBEROS} Marker {canary(i)} seen from {ip(i)}.",
            title=f"Runbook {level}",
            visibility="shared",
            tlp=level,
        )
        r = await c.post(
            f"{API}/documents/{did}/entities/overrides",
            json={"type": "ip", "value": added_ip(i), "action": "add"},
        )
        assert r.status_code == 201, r.text
        docs[level] = did
    return Corpus(author, c, docs)


async def _documents_of_chunks(db: AsyncSession, chunk_ids: Any) -> set[str]:
    ids = list(chunk_ids)
    if not ids:
        return set()
    rows = await db.execute(select(Chunk.document_id).where(Chunk.id.in_(ids)))
    return {str(d) for d in rows.scalars()}


async def found_by_branch(corpus: Corpus) -> dict[str, set[str]]:
    """Documents of the corpus each branch returns for ``PROVIDER``."""
    all_ids = [uuid.UUID(d) for d in corpus.docs.values()]
    request = SearchRequest(query="", provider_id=PROVIDER, limit=50)
    scope = search_module._Scope(corpus.author.id, True, request)
    vector = await embedding.get_runner().embed_query(KERBEROS)
    result: dict[str, set[str]] = {}
    async with get_sessionmaker()() as db:
        result["semantic"] = await _documents_of_chunks(
            db, [c for c, _ in await search_module._semantic(db, scope, vector, 50)]
        )
        literals = [canary(i) for i in range(len(LEVELS))]
        result["exact"] = await _documents_of_chunks(
            db, [c for c, _ in await search_module._literal(db, scope, literals, 50)]
        )
        result["fulltext"] = await _documents_of_chunks(
            db, [c for c, _ in await search_module._fulltext(db, scope, ["kerberoasting"], 50)]
        )
        detected = await search_module._entity_ids(db, [("ip", ip(i)) for i in range(len(LEVELS))])
        result["entity"] = await _documents_of_chunks(
            db, await search_module._entity(db, scope, detected, 50)
        )
        added = await search_module._entity_added(
            db,
            scope,
            await search_module._entity_ids(db, [("ip", added_ip(i)) for i in range(len(LEVELS))]),
            50,
        )
        result["entity_added"] = {str(d) for d in added}
        result["first_chunks"] = {
            str(d) for d in await search_module._first_chunks(db, scope, all_ids)
        }
        hits = await search_module.search(
            db,
            SearchRequest(query=f"{TOPIC} {ip(0)} {canary(0)}", provider_id=PROVIDER, limit=50),
            user_id=corpus.author.id,
            include_shared=True,
        )
        result["search"] = {str(h.document_id) for h in hits}
        # Found only through the corrections that add an entity (first chunks path).
        hits = await search_module.search(
            db,
            SearchRequest(
                query=" ".join(added_ip(i) for i in range(len(LEVELS))),
                provider_id=PROVIDER,
                limit=50,
            ),
            user_id=corpus.author.id,
            include_shared=True,
            semantic=False,
        )
        result["search_added"] = {str(h.document_id) for h in hits}
        inp = TurnInput(
            session_id=uuid.uuid4(),
            owner_id=corpus.author.id,
            asker_id=corpus.author.id,
            include_shared=True,
            provider_id=PROVIDER,
            model="m",
            max_tokens=100,
            question="q",
            question_message_id=uuid.uuid4(),
        )
        result["pinned"] = {str(d) for d in await pipeline._load_pinned(db, inp, all_ids)}
        # History and the second barrier read the effective AT Field from here.
        fresh = await pipeline.fresh_access(db, corpus.author.id, True, all_ids)
        result["effective"] = {str(d) for d, e in fresh.items() if PROVIDER in e.effective}
        # The bare predicate, for the record.
        rows = await db.execute(
            select(Document.id)
            .join(Collection, Collection.id == Document.collection_id)
            .where(Document.id.in_(all_ids), access.allowed_for(PROVIDER))
        )
        result["allowed_for"] = {str(d) for d in rows.scalars()}
    return result


@pytest.mark.parametrize("locality", LOCALITIES)
async def test_every_level_locality_and_rule_in_every_branch(
    corpus: Corpus, db_session: AsyncSession, locality: str
) -> None:
    await set_locality(db_session, PROVIDER, locality)
    for k in range(len(RULES)):
        policy = rotation(k)
        await set_policy(db_session, policy)
        model = tlp_policy.TlpPolicy(**policy)
        expected = {
            did
            for level, did in corpus.docs.items()
            if tlp_policy.admits(policy[level], locality) and model.permits(level, locality)
        }
        found = await found_by_branch(corpus)
        for branch, docs in found.items():
            assert docs == expected, (branch, locality, policy)


def test_the_rule_as_a_table() -> None:
    """``local`` admits local; ``trusted`` local and trusted; ``any`` all; nothing else."""
    table = {(rule, loc): tlp_policy.admits(rule, loc) for rule in RULES for loc in LOCALITIES}
    assert {k for k, v in table.items() if v} == {
        ("local", "local"),
        ("trusted", "local"),
        ("trusted", "trusted"),
        ("any", "local"),
        ("any", "trusted"),
        ("any", "external"),
    }
    assert not tlp_policy.admits(None, "local")
    assert not tlp_policy.admits("bogus", "local")
    assert not tlp_policy.admits("any", "bogus")
    assert set(tlp_policy.LEVEL_COLUMNS) == set(LEVELS)
    assert tlp_policy.DEFAULT_POLICY.as_dict() == {
        "red": "local",
        "amber_strict": "trusted",
        "amber": "trusted",
        "green": "any",
        "clear": "any",
    }


async def test_unknown_provider_and_missing_policy_admit_nothing(
    corpus: Corpus, db_session: AsyncSession
) -> None:
    async with get_sessionmaker()() as db:
        rows = await db.execute(select(Document.id).where(access.tlp_allows("nonexistent")))
        assert list(rows.scalars()) == []
    await set_locality(db_session, PROVIDER, "local")
    await db_session.execute(text("DELETE FROM tlp_policy"))
    await db_session.commit()
    found = await found_by_branch(corpus)
    assert all(docs == set() for docs in found.values()), found


# --- end to end ----------------------------------------------------------------------

RED = "REDCANARYSIERRA"
GREEN = "GREENCANARYTANGO"


@dataclass
class Scene:
    admin: AsyncClient
    alice: AsyncClient
    bob: AsyncClient
    fake: FakeProvider
    db: AsyncSession
    general: str
    red: str
    green: str


@pytest.fixture
async def scene(
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    fake_embedder: Any,
    db_session: AsyncSession,
    general_id: str,
) -> Scene:
    admin = await client_for(await make_user("tlp-boss", role="admin"))
    alice = await client_for(await make_user("tlp-alice", role="editor"))
    bob = await client_for(await make_user("tlp-bob", role="editor"))
    red = await make_doc(
        admin,
        general_id,
        f"{KERBEROS} {RED}",
        title=f"Red {RED}",
        visibility="shared",
        tlp="red",
    )
    green = await make_doc(
        admin,
        general_id,
        f"{KERBEROS} {GREEN}",
        title=f"Green {GREEN}",
        visibility="shared",
        tlp="green",
    )
    await set_locality(db_session, PROVIDER, "external")
    return Scene(admin, alice, bob, fake_provider, db_session, general_id, red, green)


def sent(fake: FakeProvider, index: int = -1) -> str:
    request = fake.requests[index]
    return "\n".join([str(request.system), *(m.content for m in request.messages)])


def tlp_entries(events: list[tuple[str, Any]]) -> list[dict[str, Any]]:
    return [e for e in phases(events)[1]["excluded"] if e.get("reason") == "tlp"]


async def test_red_never_reaches_an_external_provider_not_even_for_an_admin(
    scene: Scene,
) -> None:
    sid = await new_session(scene.admin, provider=PROVIDER)
    events = await ask(scene.admin, sid, TOPIC)
    request = sent(scene.fake)
    assert GREEN in request and RED not in request
    # Reported as an exclusion of the TLP policy, a count, no title.
    assert tlp_entries(events) == [
        {"id": "tlp:red", "name": "TLP:RED", "reason": "tlp", "tlp": "red", "count": 1}
    ]
    assert RED not in json.dumps(events)
    # The search the chat uses says the same; a local provider gets it (control).
    r = await scene.admin.post(
        f"{API}/search", json={"query": TOPIC, "provider_id": PROVIDER, "limit": 50}
    )
    assert RED not in r.text and GREEN in r.text
    r = await scene.admin.post(
        f"{API}/search", json={"query": TOPIC, "provider_id": "local", "limit": 50}
    )
    assert RED in r.text
    local = await new_session(scene.admin)
    await ask(scene.admin, local, TOPIC)
    assert RED in sent(scene.fake)


async def test_a_trusted_provider_is_still_refused_red(scene: Scene) -> None:
    await set_locality(scene.db, PROVIDER, "trusted")
    sid = await new_session(scene.admin, provider=PROVIDER)
    await ask(scene.admin, sid, TOPIC)
    assert RED not in sent(scene.fake) and GREEN in sent(scene.fake)


async def test_a_red_pin_behaves_like_a_pin_the_collection_refuses(scene: Scene) -> None:
    sid = await new_session(scene.admin, provider=PROVIDER)
    r = await scene.admin.put(f"{API}/sessions/{sid}/sources/{scene.red}", json={"state": "pinned"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "provider_not_allowed"
    await scene.db.execute(
        text(
            "INSERT INTO session_sources (session_id, document_id, state) VALUES (:s, :d, 'pinned')"
        ),
        {"s": sid, "d": scene.red},
    )
    await scene.db.commit()
    events = await ask(scene.admin, sid, TOPIC)
    assert RED not in sent(scene.fake) and RED not in json.dumps(events)
    (ctx,) = await contexts(scene.db, sid)
    assert ctx.composition["pinned"] == 0


async def test_second_barrier_aborts_when_the_policy_tightens_before_sending(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    sid = await new_session(scene.alice, provider=PROVIDER)
    original = pipeline.second_barrier

    async def tightened_in_between(inp: Any, assembly: Any, *behind: Any) -> Any:
        assert scene.green in {str(i.passage.document_id) for i in assembly.items}
        await set_policy(scene.db, tlp_policy.DEFAULT_POLICY.as_dict() | {"green": "trusted"})
        return await original(inp, assembly, *behind)

    monkeypatch.setattr(pipeline, "second_barrier", tightened_in_between)
    events = await ask(scene.alice, sid, TOPIC)
    assert events[-1][0] == "error" and events[-1][1]["code"] == "at_field"
    assert scene.fake.requests == [] and scene.fake.streams_opened == 0
    assert await contexts(scene.db, sid) == []
    rows = (
        (await scene.db.execute(select(AuditEvent).where(AuditEvent.action == "at_field.blocked")))
        .scalars()
        .all()
    )
    assert len(rows) == 1 and rows[0].target_id == sid
    assert GREEN not in json.dumps(rows[0].details) + json.dumps(events)


async def test_tightening_the_policy_drops_history_pairs(scene: Scene) -> None:
    await set_locality(scene.db, PROVIDER, "trusted")
    sid = await new_session(scene.alice, provider=PROVIDER)
    scene.fake.deltas = [f"Per the runbook {GREEN} [S1]."]
    await ask(scene.alice, sid, TOPIC)
    scene.fake.deltas = ["ok"]
    await ask(scene.alice, sid, TOPIC + " again")
    assert GREEN in sent(scene.fake)  # precondition: replayed as history
    r = await scene.admin.put(
        f"{API}/tlp-policy", json=tlp_policy.DEFAULT_POLICY.as_dict() | {"green": "local"}
    )
    assert r.status_code == 200, r.text
    await ask(scene.alice, sid, TOPIC + " once more")
    assert GREEN not in sent(scene.fake)
    ctx = (await contexts(scene.db, sid))[-1]
    assert ctx.composition["dropped"]["history_at_field"] >= 1


async def test_counts_ignore_documents_the_asker_cannot_read(scene: Scene) -> None:
    # Bob's personal RED document: nothing changes for Alice.
    await make_doc(
        scene.bob,
        scene.general,
        f"{KERBEROS} BOBREDCANARY",
        title="Bob private red",
        visibility="personal",
        tlp="red",
    )
    sid = await new_session(scene.alice, provider=PROVIDER)
    events = await ask(scene.alice, sid, TOPIC)
    assert [(e["tlp"], e["count"]) for e in tlp_entries(events)] == [("red", 1)]
    assert "BOBREDCANARY" not in json.dumps(events) + sent(scene.fake)
    # Her own personal RED document counts for her (a private session may use it).
    await make_doc(
        scene.alice,
        scene.general,
        f"{KERBEROS} ALICEREDCANARY",
        title="Alice private red",
        visibility="personal",
        tlp="red",
    )
    events = await ask(scene.alice, sid, TOPIC + " again")
    assert [(e["tlp"], e["count"]) for e in tlp_entries(events)] == [("red", 2)]
    assert "ALICEREDCANARY" not in sent(scene.fake)


async def test_tlp_entries_are_the_askers_alone(scene: Scene) -> None:
    sid = await new_session(scene.alice, provider=PROVIDER)
    await ask(scene.alice, sid, TOPIC)
    messages = (await scene.alice.get(f"{API}/sessions/{sid}/messages")).json()["items"]
    mid = next(m["id"] for m in messages if m["role"] == "assistant")
    own = (await scene.alice.get(f"{API}/sessions/{sid}/messages/{mid}/context")).json()
    assert [e["reason"] for e in own["at_field_excluded"]] == ["tlp"]
    assert own["at_field_excluded"][0]["count"] == 1
    share = await scene.alice.patch(f"{API}/sessions/{sid}", json={"team_access": "read"})
    assert share.status_code == 200, share.text
    seen = (await scene.bob.get(f"{API}/sessions/{sid}/messages/{mid}/context")).json()
    assert seen["at_field_excluded"] == []


async def test_collection_entries_carry_their_reason(scene: Scene) -> None:
    r = await scene.admin.post(
        f"{API}/collections", json={"name": "Local only", "allowed_providers": ["local"]}
    )
    assert r.status_code == 201, r.text
    cid = r.json()["id"]
    await make_doc(scene.admin, cid, f"{KERBEROS} LOCALONLY", visibility="shared", tlp="red")
    sid = await new_session(scene.admin, provider=PROVIDER)
    events = await ask(scene.admin, sid, TOPIC)
    excluded = phases(events)[1]["excluded"]
    assert {"id": cid, "name": "Local only", "reason": "collection"} in excluded
    # The RED document of the refused collection counts there, not as a TLP exclusion.
    assert [(e["tlp"], e["count"]) for e in tlp_entries(events)] == [("red", 1)]


def test_allowed_for_carries_the_tlp_rule() -> None:
    """Every caller of ``access.allowed_for`` (search branches, pins, sources, evaluation
    runs) gets the TLP rule: it is inside the one predicate."""
    from sqlalchemy.dialects import postgresql

    sql = str(
        select(Document.id)
        .join(Collection, Collection.id == Document.collection_id)
        .where(access.allowed_for(PROVIDER))
        .compile(dialect=postgresql.dialect())  # type: ignore[no-untyped-call]
    )
    assert "tlp_policy" in sql and "locality" in sql and "documents.tlp" in sql
    assert "allowed_providers" in sql


# --- second barrier: the provider changes between retrieval and sending ----------------


async def _barrier_after(scene: Scene, monkeypatch: pytest.MonkeyPatch, change: Any) -> Any:
    """Ask as Alice, running ``change`` once retrieval is done and before the second
    barrier; return the events."""
    sid = await new_session(scene.alice, provider=PROVIDER)
    original = pipeline.second_barrier

    async def changed_in_between(inp: Any, assembly: Any, *behind: Any) -> Any:
        assert scene.green in {str(i.passage.document_id) for i in assembly.items}
        await change()
        return await original(inp, assembly, *behind)

    monkeypatch.setattr(pipeline, "second_barrier", changed_in_between)
    events = await ask(scene.alice, sid, TOPIC)
    assert await contexts(scene.db, sid) == []
    return events


async def test_second_barrier_aborts_when_the_locality_changes_before_sending(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    # GREEN goes to ``any``; tighten the rule for GREEN to trusted, provider trusted, then
    # move the provider to external in between.
    await set_policy(scene.db, tlp_policy.DEFAULT_POLICY.as_dict() | {"green": "trusted"})
    await set_locality(scene.db, PROVIDER, "trusted")

    async def to_external() -> None:
        await set_locality(scene.db, PROVIDER, "external")

    events = await _barrier_after(scene, monkeypatch, to_external)
    assert events[-1][0] == "error" and events[-1][1]["code"] == "at_field"
    assert scene.fake.requests == [] and scene.fake.streams_opened == 0
    assert GREEN not in json.dumps(events)


async def test_second_barrier_aborts_when_the_provider_row_disappears(
    scene: Scene, monkeypatch: pytest.MonkeyPatch
) -> None:
    await set_locality(scene.db, PROVIDER, "trusted")

    async def deleted() -> None:
        # The session's foreign key would refuse it: switch the triggers off for this
        # transaction only (the next test restores the seeded rows).
        await scene.db.execute(text("SET LOCAL session_replication_role = replica"))
        await scene.db.execute(text("DELETE FROM providers WHERE id = :p"), {"p": PROVIDER})
        await scene.db.commit()

    events = await _barrier_after(scene, monkeypatch, deleted)
    assert events[-1][0] == "error" and events[-1][1]["code"] == "at_field"
    assert scene.fake.requests == [] and scene.fake.streams_opened == 0
    assert GREEN not in json.dumps(events)


async def test_a_participants_tlp_entries_reach_nobody_else(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: Any,
    fake_provider: FakeProvider,
    fake_embedder: Any,
    db_session: AsyncSession,
    general_id: str,
) -> None:
    from tests.live_helpers import live, of, wait_for

    owner_user = await make_user("tlp-owner", role="editor")
    asker_user = await make_user("tlp-asker", role="editor")
    member_user = await make_user("tlp-member", role="editor")
    auditor_user = await make_user(
        "tlp-auditor", permissions=["sessions.use", "documents.read_shared", "usage.read"]
    )
    owner = await client_for(owner_user)
    asker = await client_for(asker_user)
    await make_doc(owner, general_id, f"{KERBEROS} {RED}", visibility="shared", tlp="red")
    await make_doc(owner, general_id, f"{KERBEROS} {GREEN}", visibility="shared", tlp="green")
    await set_locality(db_session, PROVIDER, "external")
    sid = await new_session(owner, provider=PROVIDER)
    for user, level in ((asker_user, "write"), (member_user, "read"), (auditor_user, "read")):
        r = await owner.put(
            f"{API}/sessions/{sid}/members/{user.id}",
            json={"level": level, "acknowledge_personal_sources": True},
        )
        assert r.status_code == 200, r.text

    readers = (owner_user, member_user, auditor_user)
    async with live(app) as room:
        streams = [await room.open(sid, await auth_headers(u)) for u in readers]
        events = await ask(asker, sid, TOPIC)
        for stream in streams:
            await wait_for(stream, "answer.done")
    # The asker sees the TLP exclusion; the live event of everybody else has none.
    assert [e["tlp"] for e in tlp_entries(events)] == ["red"]
    for stream in streams:
        (phase,) = [d for d in of(stream, "answer.phase") if d["phase"] == "at_field"]
        assert [e for e in phase["excluded"] if e.get("reason") == "tlp"] == []
        assert "tlp:" not in bytes(stream.body).decode()
    messages = (await owner.get(f"{API}/sessions/{sid}/messages")).json()["items"]
    mid = next(m["id"] for m in messages if m["role"] == "assistant")
    mine = (await asker.get(f"{API}/sessions/{sid}/messages/{mid}/context")).json()
    assert [e["reason"] for e in mine["at_field_excluded"]] == ["tlp"]
    for user in readers:
        r = await (await client_for(user)).get(f"{API}/sessions/{sid}/messages/{mid}/context")
        assert r.status_code == 200, r.text
        assert [e for e in r.json()["at_field_excluded"] if e.get("reason") == "tlp"] == []
        assert "tlp:" not in r.text
