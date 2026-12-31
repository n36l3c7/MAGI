"""Rule 2 matrix (AT Field): material of a collection or a document that does not allow
the session's provider never reaches that provider, whatever path it could take (search,
pins, history), and a change of the lists applies to the very next request.

Every assertion reads the text the recording fake provider received (system prompt and
all messages), looking for a canary string unique to each document.
"""

import json
from dataclasses import dataclass
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.models import AuditEvent
from magi.orchestrator import pipeline
from tests.conftest import ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.matrix_helpers import API, TOPIC, new_id
from tests.test_orchestrator_api import (
    KERBEROS,
    ask,
    collection,
    contexts,
    new_session,
    phases,
)
from tests.test_search import make_doc

pytestmark = pytest.mark.integration

OK = "ALLOWEDCANARYONE"
CLOUD = "CLOUDCANARYTWO"
RESTRICTED = "RESTRICTEDCANARYTHREE"
OPEN = "OPENCANARYFOUR"


@dataclass
class Scene:
    admin: AsyncClient
    author: AsyncClient
    other: AsyncClient
    fake: FakeProvider
    db: AsyncSession
    general: str
    cloud: str  # allows only claude
    both: str  # allows local and claude
    docs: dict[str, str]


@pytest.fixture
async def scene(
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    fake_embedder: Any,
    db_session: AsyncSession,
    general_id: str,
) -> Scene:
    admin = await client_for(await make_user("boss", role="admin"))
    author = await client_for(await make_user("author", role="editor"))
    other = await client_for(await make_user("other", role="editor"))
    cloud = await collection(admin, "Cloud only", ["claude"])
    both = await collection(admin, "Both providers", ["local", "claude"])
    docs = {
        "ok": await make_doc(
            author, general_id, f"{KERBEROS} {OK}", title=f"Open {OK}", visibility="shared"
        ),
        "cloud": await make_doc(
            author, cloud, f"{KERBEROS} {CLOUD}", title=f"Cloud {CLOUD}", visibility="shared"
        ),
        "restricted": await make_doc(
            author,
            both,
            f"{KERBEROS} {RESTRICTED}",
            title=f"Restricted {RESTRICTED}",
            visibility="shared",
            allowed_providers=["claude"],
        ),
        "open": await make_doc(
            author, both, f"{KERBEROS} {OPEN}", title=f"Open {OPEN}", visibility="shared"
        ),
    }
    return Scene(admin, author, other, fake_provider, db_session, general_id, cloud, both, docs)


def sent(fake: FakeProvider, index: int = -1) -> str:
    """Everything the provider received in one request."""
    request = fake.requests[index]
    return "\n".join([str(request.system), *(m.content for m in request.messages)])


async def surfaces(c: AsyncClient, sid: str, events: list[tuple[str, Any]]) -> str:
    """Every response-side place where a source could show up for the session owner."""
    parts = [json.dumps(events)]
    messages = (await c.get(f"{API}/sessions/{sid}/messages")).json()["items"]
    parts.append(json.dumps(messages))
    parts.append((await c.get(f"{API}/sessions/{sid}/sources")).text)
    parts.append((await c.get(f"{API}/sessions/{sid}/summary")).text)
    for m in messages:
        if m["role"] == "assistant":
            parts.append((await c.get(f"{API}/sessions/{sid}/messages/{m['id']}/context")).text)
    return "\n".join(parts)


# --- retrieval ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "canary"), [("collection", CLOUD), ("document", RESTRICTED)], ids=["collection", "doc"]
)
async def test_disallowed_material_is_not_retrieved(scene: Scene, kind: str, canary: str) -> None:
    sid = await new_session(scene.author)  # local
    events = await ask(scene.author, sid, TOPIC)
    request = sent(scene.fake)
    assert OK in request and OPEN in request  # the allowed material is there
    assert canary not in request
    assert canary not in await surfaces(scene.author, sid, events)
    # The search used by the chat applies the same rule when asked for the provider.
    r = await scene.author.post(
        f"{API}/search", json={"query": TOPIC, "provider_id": "local", "limit": 50}
    )
    assert canary not in r.text
    claude = await scene.author.post(
        f"{API}/search", json={"query": TOPIC, "provider_id": "claude", "limit": 50}
    )
    assert canary in claude.text  # allowed for the other provider: the control


async def test_selecting_the_disallowed_collection_changes_nothing(scene: Scene) -> None:
    sid = await new_session(scene.author)
    r = await scene.author.put(
        f"{API}/sessions/{sid}/collections", json={"collection_ids": [scene.cloud, scene.both]}
    )
    assert r.status_code == 200
    events = await ask(scene.author, sid, TOPIC)
    assert CLOUD not in sent(scene.fake) and RESTRICTED not in sent(scene.fake)
    assert OPEN in sent(scene.fake)
    assert CLOUD not in await surfaces(scene.author, sid, events)
    assert phases(events)[1]["excluded"] == [
        {"id": scene.cloud, "name": "Cloud only", "reason": "collection"}
    ]


@pytest.mark.parametrize("key", ["cloud", "restricted"])
async def test_pinned_material_is_checked_too(scene: Scene, key: str) -> None:
    canary = {"cloud": CLOUD, "restricted": RESTRICTED}[key]
    did = scene.docs[key]
    sid = await new_session(scene.author)
    r = await scene.author.put(f"{API}/sessions/{sid}/sources/{did}", json={"state": "pinned"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "provider_not_allowed"
    # Forged straight into the table (a row the API refused to write): still not sent.
    await scene.db.execute(
        text(
            "INSERT INTO session_sources (session_id, document_id, state) VALUES (:s, :d, 'pinned')"
        ),
        {"s": sid, "d": did},
    )
    await scene.db.commit()
    events = await ask(scene.author, sid, TOPIC)
    assert canary not in sent(scene.fake)
    assert canary not in json.dumps(events)  # not among the citations either
    (ctx,) = await contexts(scene.db, sid)
    assert ctx.composition["pinned"] == 0


# --- history --------------------------------------------------------------------------


async def cited_answer(c: AsyncClient, sid: str, canary: str, fake: FakeProvider) -> None:
    fake.deltas = [f"Per the runbook {canary} [S1]."]
    await ask(c, sid, TOPIC)


async def narrow_collection(s: Scene) -> None:
    r = await s.admin.patch(f"{API}/collections/{s.both}", json={"allowed_providers": ["claude"]})
    assert r.status_code == 200, r.text


async def narrow_document(s: Scene) -> None:
    r = await s.author.patch(
        f"{API}/documents/{s.docs['open']}", json={"allowed_providers": ["claude"]}
    )
    assert r.status_code == 200, r.text


async def switch_provider(s: Scene, sid: str) -> None:
    r = await s.author.patch(f"{API}/sessions/{sid}", json={"provider": "claude", "model": "m1"})
    assert r.status_code == 200, r.text


@pytest.mark.parametrize("change", [narrow_collection, narrow_document], ids=["collection", "doc"])
async def test_narrowing_after_an_answer_drops_that_pair(scene: Scene, change: Any) -> None:
    sid = await new_session(scene.author)
    await cited_answer(scene.author, sid, OPEN, scene.fake)
    assert OPEN in sent(scene.fake, 0)
    scene.fake.deltas = ["ok"]
    await ask(scene.author, sid, TOPIC + " again")
    assert OPEN in sent(scene.fake)  # precondition: the pair is replayed as history
    await change(scene)
    await ask(scene.author, sid, TOPIC + " once more")
    assert OPEN not in sent(scene.fake)
    ctx = (await contexts(scene.db, sid))[-1]
    assert ctx.composition["dropped"]["history_at_field"] >= 1


async def test_switching_to_a_disallowed_provider_drops_earlier_pairs(scene: Scene) -> None:
    sid = await new_session(scene.author)
    await switch_provider(scene, sid)  # claude may read every collection
    await cited_answer(scene.author, sid, CLOUD, scene.fake)
    assert CLOUD in sent(scene.fake, 0)
    r = await scene.author.patch(
        f"{API}/sessions/{sid}", json={"provider": "local", "model": "llama3"}
    )
    assert r.status_code == 200, r.text
    scene.fake.deltas = ["ok"]
    events = await ask(scene.author, sid, TOPIC + " again")
    assert CLOUD not in sent(scene.fake)
    assert CLOUD not in json.dumps(events)
    ctx = (await contexts(scene.db, sid))[-1]
    assert ctx.composition["dropped"]["history_at_field"] >= 1


# --- the phase event and other people's collections ----------------------------------


async def test_excluded_collections_are_listed_only_to_who_may_list_them(scene: Scene) -> None:
    hidden = await collection(scene.admin, "Hidden cloud", ["claude"])
    await make_doc(scene.author, hidden, f"{KERBEROS} HIDDENCANARY", title="Mine", index=True)
    own = await new_session(scene.author)
    events = await ask(scene.author, own, TOPIC)
    names = {e["name"] for e in phases(events)[1]["excluded"]}
    assert names == {"Cloud only", "Hidden cloud"}  # the author may list their own material

    theirs = await new_session(scene.other)
    events = await ask(scene.other, theirs, TOPIC)
    names = {e["name"] for e in phases(events)[1]["excluded"]}
    assert names == {"Cloud only"}  # nothing of the hidden one: it holds only personal material
    assert "Hidden cloud" not in json.dumps(events)

    # A shared session read by someone else lists the same subset.
    share = await scene.author.patch(f"{API}/sessions/{own}", json={"team_access": "read"})
    assert share.status_code == 200, share.text
    messages = (await scene.other.get(f"{API}/sessions/{own}/messages")).json()["items"]
    mid = next(m["id"] for m in messages if m["role"] == "assistant")
    seen = (await scene.other.get(f"{API}/sessions/{own}/messages/{mid}/context")).json()
    assert {e["name"] for e in seen["at_field_excluded"]} == {"Cloud only"}
    assert "HIDDENCANARY" not in json.dumps(seen) and "Hidden cloud" not in json.dumps(seen)


# --- the second barrier ---------------------------------------------------------------


async def remove_provider(s: Scene, did: str) -> None:
    await s.db.execute(
        text("UPDATE collections SET allowed_providers = '{claude}' WHERE id = :c"),
        {"c": s.both},
    )


async def narrow_doc(s: Scene, did: str) -> None:
    await s.db.execute(
        text("UPDATE documents SET allowed_providers = '{claude}' WHERE id = :d"), {"d": did}
    )


async def emptied_collection_list(s: Scene, did: str) -> None:
    await s.db.execute(
        text("UPDATE collections SET allowed_providers = '{}' WHERE id = :c"), {"c": s.both}
    )


@pytest.mark.parametrize("mutate", [remove_provider, narrow_doc, emptied_collection_list])
async def test_blocked_dispatch_sends_nothing_and_is_recorded(
    scene: Scene, monkeypatch: pytest.MonkeyPatch, mutate: Any
) -> None:
    sid = await new_session(scene.author)
    original = pipeline.second_barrier

    async def changed_in_between(inp: Any, assembly: Any, *behind: Any) -> Any:
        assert scene.docs["open"] in {str(i.passage.document_id) for i in assembly.items}
        await mutate(scene, scene.docs["open"])
        await scene.db.commit()
        return await original(inp, assembly, *behind)

    monkeypatch.setattr(pipeline, "second_barrier", changed_in_between)
    events = await ask(scene.author, sid, TOPIC)
    assert events[-1][0] == "error" and events[-1][1]["code"] == "at_field"
    assert scene.fake.requests == [] and scene.fake.streams_opened == 0
    assert await contexts(scene.db, sid) == []
    rows = (
        (await scene.db.execute(select(AuditEvent).where(AuditEvent.action == "at_field.blocked")))
        .scalars()
        .all()
    )
    assert len(rows) == 1 and rows[0].target_id == sid and rows[0].actor_id is not None
    assert rows[0].at is not None
    blob = json.dumps(rows[0].details) + json.dumps(events)
    assert not [c for c in (OK, CLOUD, RESTRICTED, OPEN, KERBEROS) if c in blob]
    assert new_id() not in blob


# --- widening ------------------------------------------------------------------------


async def test_a_document_can_never_be_opened_wider_than_its_collection(scene: Scene) -> None:
    # Beyond the collection's list: refused for the author and for a manager alike.
    for c in (scene.author, scene.admin):
        r = await c.patch(
            f"{API}/documents/{scene.docs['cloud']}",
            json={"allowed_providers": ["claude", "local"]},
        )
        assert r.status_code == 422, r.text
    # Back out of a narrowing: only the author or a collection manager may.
    r = await scene.other.patch(
        f"{API}/documents/{scene.docs['restricted']}",
        json={"allowed_providers": ["claude", "local"]},
    )
    assert r.status_code == 403 and r.json()["detail"]["code"] == "provider_widening_not_allowed"
    r = await scene.other.patch(
        f"{API}/documents/{scene.docs['restricted']}", json={"allowed_providers": None}
    )
    assert r.status_code == 403
    # Moving a restricted document into a more open collection does not open it either.
    r = await scene.other.patch(
        f"{API}/documents/{scene.docs['cloud']}", json={"collection_id": scene.both}
    )
    assert r.status_code == 403 and r.json()["detail"]["code"] == "provider_widening_not_allowed"
    sid = await new_session(scene.author)
    await ask(scene.author, sid, TOPIC)
    assert CLOUD not in sent(scene.fake) and RESTRICTED not in sent(scene.fake)
