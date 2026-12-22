"""Hybrid search: reasons, ranking, identifiers, grouping and every filter (with the
negative cases: nobody reaches what they must not see, through any branch)."""

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import permissions
from magi.melchior import indexer
from magi.melchior.embedding import FakeEmbedder
from magi.melchior.search import analyze, make_snippet
from tests.conftest import ClientFor, MakeUser
from tests.helpers import set_locality

pytestmark = pytest.mark.integration

API = "/api/v1"
SHA = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
CVE = "CVE-2024-3094"
HOST = "srv-dc01.corp.local"


async def make_doc(
    c: AsyncClient, collection_id: str, content: str, *, index: bool = True, **extra: Any
) -> str:
    r = await c.post(
        f"{API}/documents",
        json={
            "title": extra.pop("title", "doc"),
            "collection_id": collection_id,
            "content": content,
            **extra,
        },
    )
    assert r.status_code == 201, r.text
    did = str(r.json()["id"])
    if index:
        result = await indexer.index_document(uuid.UUID(did))
        assert result.outcome == "ready"
    return did


async def search(c: AsyncClient, query: str, **extra: Any) -> list[dict[str, Any]]:
    r = await c.post(f"{API}/search", json={"query": query, **extra})
    assert r.status_code == 200, r.text
    items: list[dict[str, Any]] = r.json()["items"]
    return items


def doc_ids(items: list[dict[str, Any]]) -> list[str]:
    return [i["document_id"] for i in items]


@pytest.fixture
async def editor(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    return await client_for(await make_user(role="editor"))


# --- query analysis and snippets (pure) ----------------------------------------------


def test_analyze_splits_literals_terms_and_entities() -> None:
    a = analyze(f'Was 10[.]0[.]0[.]1 seen with {CVE} on {HOST}? "lateral movement" via mimikatz')
    assert a.literals == ["lateral movement", "10.0.0.1", CVE, HOST]
    assert ("ip", "10.0.0.1") in a.entities and ("cve", CVE) in a.entities
    assert "mimikatz" in a.terms and "was" not in a.terms and "with" not in a.terms
    assert analyze("the and of").terms == []


def test_snippet_is_plain_centred_and_capped() -> None:
    content = "# Title\n\n" + "filler words here " * 40 + "**the 10.0.0.1 host** " + "x " * 200
    snippet = make_snippet(content, ["10.0.0.1"])
    assert "10.0.0.1" in snippet and "**" not in snippet and "#" not in snippet
    assert snippet.startswith("…") and snippet.endswith("…") and len(snippet) <= 242
    assert make_snippet("short `code`", ["zzz"]) == "short code"


# --- reasons and ranking -------------------------------------------------------------


async def test_identifiers_are_found_exactly_and_ranked_first(
    editor: AsyncClient, general_id: str, fake_embedder: FakeEmbedder
) -> None:
    target = await make_doc(
        editor,
        general_id,
        f"# Findings\n\nBeacon to 10.0.0.1 from {HOST}. Payload sha256 {SHA}. Exploits {CVE}.",
    )
    # Near misses that must not count as exact hits for 10.0.0.1.
    near = await make_doc(editor, general_id, "Traffic to 10.0.0.11 and 110.0.0.1 was benign.")
    noise = [
        await make_doc(editor, general_id, f"Beacon payload findings exploits number {i}.")
        for i in range(5)
    ]
    for query, entity in (("10.0.0.1", True), (SHA, True), (CVE, True), (HOST, True)):
        items = await search(editor, f"which hosts talked to {query}")
        assert items[0]["document_id"] == target, query
        assert "exact" in items[0]["reasons"]
        assert ("entity" in items[0]["reasons"]) is entity
        assert items[0]["scores"]["exact"] == 1.0
        assert query.lower() in items[0]["snippet"].lower()
        # The noise matched on meaning/words only and ranks below.
        for other in items[1:]:
            assert other["score"] < items[0]["score"]
    near_hit = [i for i in await search(editor, "10.0.0.1") if i["document_id"] == near]
    assert near_hit and "exact" not in near_hit[0]["reasons"]
    assert "entity" not in near_hit[0]["reasons"]
    assert set(noise) <= set(doc_ids(await search(editor, "beacon payload findings", limit=50)))


async def test_semantic_only_hit_and_merged_reasons(
    editor: AsyncClient,
    general_id: str,
    fake_embedder: FakeEmbedder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ioc = await make_doc(
        editor, general_id, "Ransomware note found near 192.0.2.44 on file server."
    )
    # Shares only short words and stopwords with the query: invisible to full-text,
    # weakly close for the fake embedder.
    near = await make_doc(editor, general_id, "It is at it on an of to by.")
    other = await make_doc(editor, general_id, "Kerberos golden tickets forged by the adversary.")
    query = "ransomware at 192.0.2.44 is on it"
    items = await search(editor, query, limit=10)
    first = items[0]
    assert first["document_id"] == ioc
    assert first["reasons"] == ["exact", "semantic", "entity"]
    assert set(first["scores"]) == {"exact", "semantic", "entity"}
    weak = next(i for i in items if i["document_id"] == near)
    assert weak["reasons"] == ["semantic"] and set(weak["scores"]) == {"semantic"}
    assert weak["scores"]["semantic"] >= 0.15
    # Unrelated text falls under the similarity floor and is dropped.
    assert other not in doc_ids(items)
    scores = [i["score"] for i in items]
    assert scores == sorted(scores, reverse=True)
    for item in items:
        assert item["version_id"] and item["collection_name"] == "General"
        assert item["tlp"] == "amber" and item["visibility"] == "personal"

    # With no floor, the unrelated document comes back as a pure semantic neighbour.
    from magi.config import get_settings

    monkeypatch.setattr(get_settings(), "search_semantic_min_similarity", -1.0)
    loose = await search(editor, query, limit=10)
    assert next(i for i in loose if i["document_id"] == other)["reasons"] == ["semantic"]
    # A higher floor drops the weak neighbour too; hits found by other branches stay.
    monkeypatch.setattr(get_settings(), "search_semantic_min_similarity", 0.99)
    strict = await search(editor, query, limit=10)
    assert doc_ids(strict) == [ioc]


async def test_defanged_queries_and_documents(
    editor: AsyncClient, general_id: str, fake_embedder: FakeEmbedder
) -> None:
    plain = await make_doc(editor, general_id, "Callback to 198.51.100.23 observed.")
    defanged = await make_doc(editor, general_id, "Phishing link hxxps://evil[.]example[.]com/x")
    items = await search(editor, "198[.]51[.]100[.]23")
    assert items[0]["document_id"] == plain and "exact" in items[0]["reasons"]
    # The document is defanged, the query is not: matched through entities.
    items = await search(editor, "evil.example.com")
    assert items[0]["document_id"] == defanged and "entity" in items[0]["reasons"]


async def test_entity_corrections_apply_to_search(
    editor: AsyncClient, general_id: str, fake_embedder: FakeEmbedder
) -> None:
    detected = await make_doc(editor, general_id, "Host 203.0.113.9 beaconed hourly.")
    added = await make_doc(editor, general_id, "# Notes\n\nNothing about addresses here.")
    base = f"{API}/documents"
    await editor.post(
        f"{base}/{detected}/entities/overrides",
        json={"type": "ip", "value": "203.0.113.9", "action": "remove"},
    )
    await editor.post(
        f"{base}/{added}/entities/overrides",
        json={"type": "ip", "value": "203.0.113.9", "action": "add"},
    )
    items = {i["document_id"]: i for i in await search(editor, "203.0.113.9")}
    assert "entity" not in items[detected]["reasons"]  # removed by a person
    assert "exact" in items[detected]["reasons"]  # the literal text is still there
    assert "entity" in items[added]["reasons"]  # added by a person, document level


async def test_limit_and_grouping(
    editor: AsyncClient, general_id: str, fake_embedder: FakeEmbedder
) -> None:
    sections = "\n\n".join(
        f"## Step {i}\n\nRotate the krbtgt password twice, step {i}." for i in range(6)
    )
    many = await make_doc(editor, general_id, f"# Runbook\n\n{sections}")
    one = await make_doc(editor, general_id, "Rotate krbtgt after a golden ticket incident.")
    items = await search(editor, "krbtgt", limit=3)
    assert len(items) == 3
    grouped = await search(editor, "krbtgt", group_by_document=True)
    assert sorted(doc_ids(grouped)) == sorted([many, one])
    assert next(i for i in grouped if i["document_id"] == many)["matched_chunks"] == 6
    assert next(i for i in grouped if i["document_id"] == one)["matched_chunks"] == 1
    assert len(await search(editor, "krbtgt", limit=50)) == 7


async def test_validation(
    editor: AsyncClient, general_id: str, fake_embedder: FakeEmbedder
) -> None:
    for body in (
        {"query": ""},
        {"query": "   "},
        {"query": "x", "limit": 0},
        {"query": "x", "limit": 51},
        {"query": "x", "collection_ids": [str(uuid.uuid4())]},
        {"query": "x", "provider_id": "nope"},
        {"query": "x", "unknown": 1},
    ):
        r = await editor.post(f"{API}/search", json=body)
        assert r.status_code == 422, body
    assert (await editor.post(f"{API}/search", json={"query": "x"})).json() == {"items": []}


async def test_search_needs_a_document_permission(
    make_user: MakeUser, client_for: ClientFor, api_client: AsyncClient
) -> None:
    assert (await api_client.post(f"{API}/search", json={"query": "x"})).status_code == 401
    nobody = await client_for(await make_user(permissions=["sessions.use"]))
    assert (await nobody.post(f"{API}/search", json={"query": "x"})).status_code == 403


# --- filters: visibility -------------------------------------------------------------

PRIVATE_IP = "198.51.100.77"
PRIVATE_HASH = "d41d8cd98f00b204e9800998ecf8427e"
PRIVATE_TEXT = f"Quokka zebra operation notes. Contact {PRIVATE_IP}, sample {PRIVATE_HASH}."


async def test_personal_documents_never_leak_through_any_branch(
    make_user: MakeUser, client_for: ClientFor, general_id: str, fake_embedder: FakeEmbedder
) -> None:
    alice = await client_for(await make_user(role="editor"))
    secret = await make_doc(alice, general_id, PRIVATE_TEXT, title="Quokka")
    # A manual entity on the personal document too (document-level entity match).
    await alice.post(
        f"{API}/documents/{secret}/entities/overrides",
        json={"type": "cve", "value": "CVE-2031-0001", "action": "add"},
    )
    shared = await make_doc(alice, general_id, "Shared quokka handbook.", visibility="shared")

    queries = [
        PRIVATE_TEXT,  # semantic: identical text
        "quokka zebra",  # full-text
        PRIVATE_IP,  # literal + entity
        PRIVATE_HASH,  # literal + entity
        "CVE-2031-0001",  # entity via a manual correction
        '"operation notes"',  # quoted phrase
    ]
    assert secret in doc_ids(await search(alice, PRIVATE_IP))  # the owner finds it
    others = [
        await make_user(role="editor"),
        await make_user(role="admin"),
        await make_user(permissions=sorted(permissions.ALL_PERMISSIONS)),
    ]
    for user in others:
        c = await client_for(user)
        for query in queries:
            for grouped in (False, True):
                items = await search(c, query, limit=50, group_by_document=grouped)
                assert secret not in doc_ids(items), (user.username, query)
                assert all("Quokka zebra" not in i["snippet"] for i in items)
        assert shared in doc_ids(await search(c, "quokka", limit=50))


async def test_without_read_shared_only_own_documents(
    make_user: MakeUser, client_for: ClientFor, general_id: str, fake_embedder: FakeEmbedder
) -> None:
    alice = await client_for(await make_user(role="editor"))
    shared = await make_doc(alice, general_id, "Shared walrus guide 10.9.8.7", visibility="shared")
    writer = await client_for(await make_user(permissions=["documents.write_own"]))
    own = await make_doc(writer, general_id, "My walrus notes 10.9.8.7")
    items = await search(writer, "walrus 10.9.8.7", limit=50)
    assert doc_ids(items) == [own]
    reader = await client_for(await make_user(permissions=["documents.read_shared"]))
    assert doc_ids(await search(reader, "walrus 10.9.8.7", limit=50)) == [shared]


async def test_deleted_and_old_versions_are_never_returned(
    editor: AsyncClient, general_id: str, db_session: AsyncSession, fake_embedder: FakeEmbedder
) -> None:
    gone = await make_doc(editor, general_id, "Platypus incident at 192.0.2.200")
    await editor.delete(f"{API}/documents/{gone}")
    assert gone not in doc_ids(await search(editor, "platypus 192.0.2.200", limit=50))

    did = await make_doc(editor, general_id, "Version one mentions oldtoken12345 only.")
    await editor.put(
        f"{API}/documents/{did}/content", json={"content": "Version two mentions newtoken67890."}
    )
    # Not indexed yet: the current version has no chunks, the old ones are not served.
    assert did not in doc_ids(await search(editor, "oldtoken12345 version", limit=50))
    await indexer.index_document(uuid.UUID(did))
    # Only the version-2 chunk can come back (as a semantic neighbour), never version 1.
    for hit in await search(editor, "oldtoken12345", limit=50):
        assert "oldtoken12345" not in hit["snippet"] and hit["reasons"] == ["semantic"]
    hits = await search(editor, "newtoken67890")
    assert hits[0]["document_id"] == did and "exact" in hits[0]["reasons"]
    current = (
        await db_session.execute(
            text("SELECT current_version_id FROM documents WHERE id = :d"), {"d": did}
        )
    ).scalar_one()
    assert hits[0]["version_id"] == str(current)


# --- filters: collections, providers, exclusions -------------------------------------


async def make_collection(
    make_user: MakeUser, client_for: ClientFor, name: str, providers: list[str]
) -> str:
    admin = await client_for(await make_user(role="admin"))
    r = await admin.post(f"{API}/collections", json={"name": name, "allowed_providers": providers})
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


async def test_collection_provider_and_exclusion_filters(
    make_user: MakeUser,
    client_for: ClientFor,
    editor: AsyncClient,
    general_id: str,
    fake_embedder: FakeEmbedder,
    db_session: AsyncSession,
) -> None:
    await set_locality(db_session, "claude", "trusted")  # the lists alone decide here
    local_only = await make_collection(make_user, client_for, "Local only", ["local"])
    in_general = await make_doc(editor, general_id, "Narwhal playbook 10.20.30.40")
    in_local = await make_doc(editor, local_only, "Narwhal playbook 10.20.30.40")
    narrowed = await make_doc(
        editor, general_id, "Narwhal playbook 10.20.30.40", allowed_providers=["local"]
    )
    queries = ["Narwhal playbook 10.20.30.40", "10.20.30.40", "narwhal"]
    for query in queries:
        every = set(doc_ids(await search(editor, query, limit=50)))
        assert every == {in_general, in_local, narrowed}

        only_general = set(doc_ids(await search(editor, query, collection_ids=[general_id])))
        assert only_general == {in_general, narrowed}
        assert await search(editor, query, collection_ids=[]) == []

        # AT Field: collection list, then document-level narrowing.
        claude = set(doc_ids(await search(editor, query, provider_id="claude", limit=50)))
        assert claude == {in_general}
        local = set(doc_ids(await search(editor, query, provider_id="local", limit=50)))
        assert local == {in_general, in_local, narrowed}

        excluded = set(
            doc_ids(
                await search(editor, query, exclude_document_ids=[in_general, narrowed], limit=50)
            )
        )
        assert excluded == {in_local}


async def test_provider_removed_from_collection_hides_its_documents(
    make_user: MakeUser,
    client_for: ClientFor,
    editor: AsyncClient,
    general_id: str,
    db_session: AsyncSession,
    fake_embedder: FakeEmbedder,
) -> None:
    await set_locality(db_session, "claude", "trusted")  # the lists alone decide here
    did = await make_doc(editor, general_id, "Axolotl report 172.16.5.4")
    assert did in doc_ids(await search(editor, "172.16.5.4", provider_id="claude"))
    await db_session.execute(
        text("UPDATE collections SET allowed_providers = '{local}' WHERE id = :c"),
        {"c": general_id},
    )
    await db_session.commit()
    assert await search(editor, "172.16.5.4", provider_id="claude") == []
    assert await search(editor, "axolotl report", provider_id="claude") == []


async def test_matched_chunks_counts_only_kept_hits(
    editor: AsyncClient,
    general_id: str,
    fake_embedder: FakeEmbedder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from magi.config import get_settings

    body = "lorem " * 300
    content = f"# Alpha\n\nBittern seen at 198.51.100.5\n\n# Beta\n\n{body}\n\n# Gamma\n\n{body}"
    did = await make_doc(editor, general_id, content)
    query = "198.51.100.5"
    monkeypatch.setattr(get_settings(), "search_semantic_min_similarity", -1.0)
    loose = await search(editor, query, group_by_document=True)
    assert loose[0]["document_id"] == did and loose[0]["matched_chunks"] > 1
    monkeypatch.setattr(get_settings(), "search_semantic_min_similarity", 0.999)
    strict = await search(editor, query, group_by_document=True)
    hit = next(i for i in strict if i["document_id"] == did)
    # Only chunks found by another branch survive the floor and are counted.
    assert hit["matched_chunks"] == 1 < loose[0]["matched_chunks"]
    assert "exact" in hit["reasons"]
