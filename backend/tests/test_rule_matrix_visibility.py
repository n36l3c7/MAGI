"""Rule 1 matrix: a personal document of the author is absent, and indistinguishable from
one that never existed, for every other actor on every read and write surface.

Actors: another editor, a reader, the admin, a custom role holding every permission, a
deactivated user and an anonymous caller. No permission grants access to someone else's
personal document.
"""

import json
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
    CANARY_P,
    CVE_P,
    HASH_P,
    IP_P,
    LOGGED_IN,
    TITLE_WORD,
    TOPIC,
    Actor,
    World,
    build_world,
    leaks,
    new_id,
    send,
    shape,
)
from tests.test_orchestrator_api import ask
from tests.test_search import make_doc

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
    path: str
    json: Any = None
    params: Any = None


# Every request that names a document id. ``{doc}`` is the target, ``{sid}`` the caller's
# own private session.
DOC_PROBES = [
    Probe("get", "GET", "/documents/{doc}"),
    Probe("versions", "GET", "/documents/{doc}/versions"),
    Probe("version_1", "GET", "/documents/{doc}/versions/1"),
    Probe("original", "GET", "/documents/{doc}/original"),
    Probe("entities", "GET", "/documents/{doc}/entities"),
    Probe("edit_title", "PATCH", "/documents/{doc}", {"title": "hijacked"}),
    Probe("edit_tags", "PATCH", "/documents/{doc}", {"tags": ["seen"]}),
    Probe("share", "PATCH", "/documents/{doc}", {"visibility": "shared"}),
    Probe("widen_providers", "PATCH", "/documents/{doc}", {"allowed_providers": ["local"]}),
    Probe("edit_content", "PUT", "/documents/{doc}/content", {"content": "overwritten"}),
    Probe("delete", "DELETE", "/documents/{doc}"),
    Probe("restore", "POST", "/documents/{doc}/restore"),
    Probe("restore_version", "POST", "/documents/{doc}/versions/1/restore"),
    Probe("reindex", "POST", "/documents/{doc}/reindex"),
    Probe(
        "entity_override_add",
        "POST",
        "/documents/{doc}/entities/overrides",
        {"type": "ip", "value": IP_P, "action": "remove"},
    ),
    Probe(
        "entity_override_clear",
        "DELETE",
        "/documents/{doc}/entities/overrides",
        params={"type": "ip", "value": IP_P},
    ),
    Probe("comments", "GET", "/documents/{doc}/comments"),
    Probe("comment", "POST", "/documents/{doc}/comments", {"body": "hello @author"}),
    Probe("mentionable", "GET", "/documents/{doc}/mentionable"),
    Probe("reviewed", "POST", "/documents/{doc}/reviewed"),
    Probe("review_date", "PATCH", "/documents/{doc}", {"review_by": "2030-01-01"}),
    Probe("share_request", "POST", "/documents/{doc}/share-requests", {}),
    Probe(
        "pin_in_template",
        "POST",
        "/session-templates",
        {"name": "Probe", "pinned_document_ids": ["{doc}"]},
    ),
    Probe(
        "pin_in_shared_template",
        "POST",
        "/session-templates",
        {"name": "Probe", "visibility": "shared", "pinned_document_ids": ["{doc}"]},
    ),
    Probe("pin", "PUT", "/sessions/{sid}/sources/{doc}", {"state": "pinned"}),
    Probe("exclude", "PUT", "/sessions/{sid}/sources/{doc}", {"state": "excluded"}),
    Probe("clear", "PUT", "/sessions/{sid}/sources/{doc}", {"state": "none"}),
    Probe("cited_version", "GET", "/sessions/{sid}/sources/{doc}/versions/1"),
]


async def run(a: Actor, p: Probe, doc: str) -> Any:
    ids = {"doc": doc, "sid": a.session_id or new_id()}
    body = json.loads(json.dumps(p.json).replace("{doc}", doc))
    return await send(a.client, p.method, p.path, ids, json=body, params=p.params)


GROUPS = {
    "reads": ("get", "versions", "version_1", "original", "entities"),
    "writes": (
        "edit_title",
        "edit_tags",
        "share",
        "widen_providers",
        "edit_content",
        "delete",
        "restore",
        "restore_version",
        "reindex",
    ),
    "entity_overrides": ("entity_override_add", "entity_override_clear"),
    "team_work": (
        "comments",
        "comment",
        "mentionable",
        "reviewed",
        "review_date",
        "share_request",
        "pin_in_template",
        "pin_in_shared_template",
    ),
    "session_sources": ("pin", "exclude", "clear", "cited_version"),
}


@pytest.mark.parametrize("group", GROUPS)
async def test_personal_document_is_absent_on_every_id_surface(world: World, group: str) -> None:
    a = world.author.client
    before = (await a.get(f"{API}/documents/{world.docs['personal']}")).json()
    assert before["visibility"] == "personal"

    failures: list[str] = []
    checked = 0
    for probe in (p for p in DOC_PROBES if p.name in GROUPS[group]):
        for name in ACTORS:
            actor = world.actors[name]
            for key in ("personal", "deleted_personal"):
                target = world.docs[key]
                hidden = await run(actor, probe, target)
                random = await run(actor, probe, new_id())
                checked += 1
                tag = f"{probe.name}/{name}/{key}"
                if shape(hidden) != shape(random):
                    failures.append(f"{tag}: {shape(hidden)} != {shape(random)}")
                # A write echoing the requested id back is not a leak.
                if found := leaks(hidden.text.replace(target, ""), world.forbidden):
                    failures.append(f"{tag}: response leaks {found}")
                if name in ("anonymous", "deactivated") and hidden.status_code != 401:
                    failures.append(f"{tag}: {hidden.status_code} instead of 401")
    assert checked == len(GROUPS[group]) * len(ACTORS) * 2
    assert not failures, failures

    # Nothing the others tried changed the author's documents.
    after = (await a.get(f"{API}/documents/{world.docs['personal']}")).json()
    assert after == before
    trash = await a.get(f"{API}/documents/{world.docs['deleted_personal']}")
    assert trash.status_code == 200 and trash.json()["deleted_at"] is not None
    assert trash.json()["visibility"] == "personal"


# --- aggregates: lists, counts, search, entities, collections, audit ------------------


SEARCHES = [
    f"{TITLE_WORD} private playbook",
    IP_P,
    HASH_P,
    CVE_P,
    CANARY_P,
    "private playbook for detecting abuse of service tickets",
]
UNKNOWN_IP = "198.51.100.200"


async def hit_ids(c: AsyncClient, query: str, grouped: bool) -> tuple[list[str], str]:
    r = await c.post(f"{API}/search", json={"query": query, "group_by_document": grouped})
    assert r.status_code == 200, r.text
    return [h["document_id"] for h in r.json()["items"]], r.text


async def snapshot(w: World, actor: Actor) -> tuple[dict[str, Any], list[str]]:
    """What the actor can observe through every aggregate surface, and the raw bodies."""
    c = actor.client
    out: dict[str, Any] = {}
    raw: list[str] = []

    async def get(key: str, path: str, **params: Any) -> Any:
        r = await c.get(API + path, params={"limit": 200, **params})
        assert r.status_code == 200, (key, r.text)
        raw.append(r.text)
        out[key] = r.json()
        return r.json()

    await get("docs", "/documents")
    await get("docs_title", "/documents", q=TITLE_WORD)
    await get("docs_mine", "/documents", scope="mine")
    await get("docs_general", "/documents", collection_id=w.general)
    await get("trash", "/documents", deleted="true")
    for kind, value in (("ip", IP_P), ("hash", HASH_P), ("cve", CVE_P), ("ip", UNKNOWN_IP)):
        await get(f"entity_{kind}_{value}", "/entities", type=kind, value=value)
    colls = await get("collections", "/collections")
    out["collections"] = sorted((x["id"], x["document_count"]) for x in colls["items"])
    for query in SEARCHES:
        for grouped in (False, True):
            ids, text = await hit_ids(c, query, grouped)
            out[f"search_{query}_{grouped}"] = ids
            raw.append(text)
    if actor.name in ("admin", "allperm"):
        await get("audit", "/audit")
        await get("audit_p", "/audit", target_id=w.docs["personal"])
        await get("audit_dp", "/audit", target_id=w.docs["deleted_personal"])
    await get("sessions", "/sessions")
    for state in ("none", "due", "overdue"):
        await get(f"review_{state}", "/documents", review=state)
    await get("review_counts", "/documents/review-counts")
    await get("templates", "/session-templates")
    if actor.name != "reader":
        await get("share_requests", "/share-requests")
    await get("notifications", "/notifications", limit=100)
    return out, raw


def check_snapshot(w: World, actor: Actor, snap: dict[str, Any], raw: list[str]) -> list[str]:
    failures: list[str] = []
    personal = {w.docs["personal"], w.docs["deleted_personal"]}
    for body in raw:
        if found := leaks(body, w.forbidden):
            failures.append(f"{actor.name}: leak {found}")
    docs = snap["docs"]
    shared_live = {w.docs["shared"], w.docs["cloud_only"], w.docs["doc_restricted"]}
    if {x["id"] for x in docs["items"]} != shared_live or docs["total"] != len(shared_live):
        failures.append(f"{actor.name}: document list/total {docs['total']}")
    if snap["docs_title"]["total"] != 0 or snap["docs_mine"]["total"] != 0:
        failures.append(f"{actor.name}: title/mine filters reveal documents")
    if {x["id"] for x in snap["docs_general"]["items"]} != {w.docs["shared"]}:
        failures.append(f"{actor.name}: collection filter")
    if {x["id"] for x in snap["trash"]["items"]} - {w.docs["deleted_shared"]}:
        failures.append(f"{actor.name}: trash lists someone else's deleted document")
    if snap["review_counts"] != {"due": 0, "overdue": 0, "none": len(shared_live)}:
        failures.append(f"{actor.name}: review counts {snap['review_counts']}")
    unknown = snap[f"entity_ip_{UNKNOWN_IP}"]
    for kind, value in (("ip", IP_P), ("hash", HASH_P), ("cve", CVE_P)):
        if snap[f"entity_{kind}_{value}"] != unknown:
            failures.append(f"{actor.name}: entity lookup {kind} differs from an unknown value")
    counts = dict(snap["collections"])
    if (counts[w.general], counts[w.cloud], counts[w.both]) != (1, 1, 1):
        failures.append(f"{actor.name}: collection counts {counts}")
    for key, ids in snap.items():
        if key.startswith("search_") and personal & set(ids):
            failures.append(f"{actor.name}: search hit {key}")
    if actor.name in ("admin", "allperm"):
        for key in ("audit_p", "audit_dp"):
            if snap[key]["total"] != 0:
                failures.append(f"{actor.name}: {key} reveals events")
        for event in snap["audit"]["items"]:
            if event["target_id"] in personal:
                failures.append(f"{actor.name}: audit event {event['action']}")
    return failures


async def test_personal_document_never_shows_in_lists_counts_search_or_audit(world: World) -> None:
    w = world
    author = w.author.client
    # The scene is real: the author finds the personal document by every query.
    for query in SEARCHES:
        ids, _ = await hit_ids(author, query, False)
        assert w.docs["personal"] in ids, query

    # It has comments and a review date long past: neither may surface anywhere.
    url = f"{API}/documents/{w.docs['personal']}"
    r = await author.post(f"{url}/comments", json={"body": f"note {CANARY_P}"})
    assert r.status_code == 201, r.text
    assert (await author.patch(url, json={"review_by": "2020-01-01"})).status_code == 200

    first: dict[str, tuple[dict[str, Any], list[str]]] = {}
    failures: list[str] = []
    for name in LOGGED_IN:
        first[name] = await snapshot(w, w.actors[name])
        failures += check_snapshot(w, w.actors[name], *first[name])
        if name in ("admin", "allperm"):
            # A target id that never existed answers like a personal document's.
            c = w.actors[name].client
            same = shape(await c.get(f"{API}/audit", params={"target_id": new_id()}))
            other = shape(await c.get(f"{API}/audit", params={"target_id": w.docs["personal"]}))
            if same[1] != other[1]:
                failures.append(f"{name}: audit by target id distinguishes personal documents")
    assert not failures, failures

    # More personal material of the author (same words, same identifiers, in other
    # collections, one of it deleted) changes nothing any actor can observe.
    for i, where in enumerate((w.general, w.cloud, w.both, w.general)):
        did = await make_doc(
            author,
            where,
            f"{TOPIC} {CANARY_P}{i} address {IP_P} digest {HASH_P} flaw {CVE_P}",
            title=f"{TITLE_WORD} extra {i}",
            visibility="personal",
        )
        if i == 3:
            assert (await author.delete(f"{API}/documents/{did}")).status_code == 204
    for name in LOGGED_IN:
        second, raw = await snapshot(w, w.actors[name])
        assert second == first[name][0], name
        assert not [f for body in raw for f in leaks(body, [*w.forbidden, f"{CANARY_P}0"])]


# --- sessions of the author seen by others -------------------------------------------


async def test_shared_session_exposes_nothing_personal(world: World) -> None:
    w = world
    sid, mid, personal = w.sid_shared, w.mid_shared, w.docs["personal"]
    forbidden = w.forbidden
    failures: list[str] = []

    # The owner sees the personal source in the very same session.
    mine = (await w.author.client.get(f"{API}/sessions/{sid}/sources")).json()["items"]
    assert personal in {s["document_id"] for s in mine}

    for name in LOGGED_IN:
        c = w.actors[name].client
        sources = await c.get(f"{API}/sessions/{sid}/sources")
        assert sources.status_code == 200
        if leaks(sources.text, forbidden) or personal in {
            s["document_id"] for s in sources.json()["items"]
        }:
            failures.append(f"{name}: sources")

        context = await c.get(f"{API}/sessions/{sid}/messages/{mid}/context")
        assert context.status_code == 200
        body = context.json()
        if leaks(context.text, forbidden):
            failures.append(f"{name}: context leaks")
        if body["system_prompt"] is not None or body["user_turn"] is not None:
            failures.append(f"{name}: context shows the exact prompt to a non-owner")
        for origin in ("pinned", "retrieved"):
            shown = sum(i["token_count"] for i in body["items"] if i["origin"] == origin)
            if body["composition"][origin] != shown:
                failures.append(f"{name}: composition.{origin} counts hidden items")
        if body["composition"]["pinned"] != 0:
            failures.append(f"{name}: only the personal source was pinned")

        found = await c.get(f"{API}/sessions/{sid}/messages/{mid}/entities")
        assert found.status_code == 200
        if leaks(found.text, forbidden):
            failures.append(f"{name}: entities of the answer leak")
        private = await c.get(f"{API}/sessions/{w.sid_private}/messages/{w.mid_private}/entities")
        if private.status_code != 404 or shape(private) != shape(
            await c.get(f"{API}/sessions/{w.sid_private}/messages/{new_id()}/entities")
        ):
            failures.append(f"{name}: entities of a private answer: {private.status_code}")

        messages = await c.get(f"{API}/sessions/{sid}/messages")
        assert messages.status_code == 200
        if leaks(messages.text, forbidden):
            failures.append(f"{name}: messages/citations leak")

        cited = await c.get(f"{API}/sessions/{sid}/sources/{personal}/versions/1")
        random = await c.get(f"{API}/sessions/{sid}/sources/{new_id()}/versions/1")
        if shape(cited) != shape(random):
            failures.append(f"{name}: cited version distinguishes the personal document")
        save = await c.post(
            f"{API}/sessions/{sid}/save-as-document",
            json={"title": "Copy", "collection_id": w.general},
        )
        if save.status_code != 403 or leaks(save.text, forbidden):
            failures.append(f"{name}: save-as-research by a non-owner: {save.status_code}")

        listing = await c.get(f"{API}/sessions", params={"limit": 200})
        ids = {s["id"] for s in listing.json()["items"]}
        if sid not in ids or w.sid_private in ids:
            failures.append(f"{name}: session list")
    assert not failures, failures


FLIP_CANARY = "FLIPCANARYETA"


async def flip(w: World, fake_provider: FakeProvider) -> tuple[str, dict[str, str]]:
    """Every actor pins a shared document in its own session and gets an answer citing
    it; then the author makes the document personal. Returns the id and each actor's
    answer message id."""
    did = await make_doc(
        w.author.client,
        w.general,
        f"{TOPIC} runbook {FLIP_CANARY}",
        title="Flippable runbook",
        visibility="shared",
    )
    mids: dict[str, str] = {}
    for name in LOGGED_IN:
        c, sid = w.actors[name].client, str(w.actors[name].session_id)
        assert (
            await c.put(f"{API}/sessions/{sid}/sources/{did}", json={"state": "pinned"})
        ).is_success
        fake_provider.deltas = ["Per the runbook [S1]."]
        await ask(c, sid, TOPIC)
        messages = (await c.get(f"{API}/sessions/{sid}/messages")).json()["items"]
        mids[name] = next(m["id"] for m in messages if m["role"] == "assistant")
        assert did in {x["document_id"] for m in messages for x in m["citations"]}
        sources = (await c.get(f"{API}/sessions/{sid}/sources")).json()["items"]
        assert did in {s["document_id"] for s in sources}
    r = await w.author.client.patch(f"{API}/documents/{did}", json={"visibility": "personal"})
    assert r.status_code == 200
    return did, mids


async def test_flipping_shared_to_personal_closes_earlier_pins_and_citations(
    world: World, fake_provider: FakeProvider
) -> None:
    w = world
    did, mids = await flip(w, fake_provider)
    forbidden = [did, FLIP_CANARY, "Flippable"]
    failures: list[str] = []
    for name in LOGGED_IN:
        c, sid, mid = w.actors[name].client, str(w.actors[name].session_id), mids[name]
        for path in (f"/sessions/{sid}/sources", f"/sessions/{sid}/messages", "/collections"):
            r = await c.get(API + path)
            if leaks(r.text, forbidden):
                failures.append(f"{name}: {path} leaks")
        listed = await c.get(f"{API}/documents", params={"limit": 200})
        if leaks(listed.text, forbidden):
            failures.append(f"{name}: document list leaks")
        r = await c.get(f"{API}/documents/{did}")
        if shape(r) != shape(await c.get(f"{API}/documents/{new_id()}")):
            failures.append(f"{name}: document get distinguishes")
        context = await c.get(f"{API}/sessions/{sid}/messages/{mid}/context")
        if did in {i["document_id"] for i in context.json()["items"]}:
            failures.append(f"{name}: context still lists the flipped source")
        if leaks(json.dumps(context.json()["items"]), forbidden):
            failures.append(f"{name}: context items leak")
        cited = await c.get(f"{API}/sessions/{sid}/sources/{did}/versions/1")
        random = await c.get(f"{API}/sessions/{sid}/sources/{new_id()}/versions/1")
        if shape(cited) != shape(random):
            failures.append(f"{name}: cited version distinguishes")
        put = {"state": "pinned"}
        pin = await c.put(f"{API}/sessions/{sid}/sources/{did}", json=put)
        if shape(pin) != shape(await c.put(f"{API}/sessions/{sid}/sources/{new_id()}", json=put)):
            failures.append(f"{name}: pin distinguishes")
        hits, text = await hit_ids(c, FLIP_CANARY, False)
        if did in hits or leaks(text, forbidden):
            failures.append(f"{name}: search")
        save = await c.post(
            f"{API}/sessions/{sid}/save-as-document",
            json={"title": "Copy", "collection_id": w.general},
        )
        if leaks(save.text, forbidden) or save.status_code == 201:
            failures.append(f"{name}: save-as-research kept the flipped source")
        # The next answer is built without it.
        await ask(c, sid, TOPIC)
        sent = "\n".join(m.content for m in fake_provider.requests[-1].messages)
        if leaks(sent + str(fake_provider.requests[-1].system), forbidden[1:]):
            failures.append(f"{name}: next request still carries the flipped document")
    assert not failures, failures


async def test_flipped_document_text_is_not_kept_in_the_saved_prompt(
    world: World, fake_provider: FakeProvider
) -> None:
    """The verbatim prompt of an answer is withheld from its owner once one of its
    sources is no longer readable by them; it comes back if the source is shared again."""
    did, mids = await flip(world, fake_provider)
    for name in LOGGED_IN:
        c = world.actors[name].client
        body = (
            await c.get(
                f"{API}/sessions/{world.actors[name].session_id}/messages/{mids[name]}/context"
            )
        ).json()
        assert body["system_prompt"] is None and body["user_turn"] is None, name
        assert body["prompt_withheld"] is True, name
        assert FLIP_CANARY not in json.dumps(body) and did not in json.dumps(body), name
    r = await world.author.client.patch(f"{API}/documents/{did}", json={"visibility": "shared"})
    assert r.status_code == 200
    for name in LOGGED_IN:
        c = world.actors[name].client
        body = (
            await c.get(
                f"{API}/sessions/{world.actors[name].session_id}/messages/{mids[name]}/context"
            )
        ).json()
        assert body["prompt_withheld"] is False, name
        assert FLIP_CANARY in str(body["user_turn"]), name
