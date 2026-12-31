"""Entity pages: types, search, detail (documents, first/last seen, co-occurrences,
citing sessions), related documents, ``seen_elsewhere`` and the new document fields."""

import uuid
from datetime import datetime
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.melchior import indexer
from tests.conftest import ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.test_documents_api import upload
from tests.test_orchestrator_api import KERBEROS, ask, new_session
from tests.test_search import make_doc

pytestmark = pytest.mark.integration

API = "/api/v1"
IP = "203.0.113.50"
HASH = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
URL = "https://evil.example.com/dl/a/b?x=1"
CVE = "CVE-2099-0101"


@pytest.fixture
async def alice(make_user: MakeUser, client_for: ClientFor, fake_embedder: Any) -> AsyncClient:
    return await client_for(await make_user("alice", role="editor"))


async def detail(c: AsyncClient, kind: str, value: str, **params: Any) -> Any:
    return await c.get(f"{API}/entities/{kind}/detail", params={"value": value, **params})


async def set_times(db: AsyncSession, did: str, created: str, updated: str) -> None:
    await db.execute(
        text("UPDATE documents SET created_at = :c, updated_at = :u WHERE id = :d"),
        {"c": datetime.fromisoformat(created), "u": datetime.fromisoformat(updated), "d": did},
    )
    await db.commit()


async def test_types_and_search(alice: AsyncClient, general_id: str) -> None:
    await make_doc(alice, general_id, f"IP {IP} hash {HASH} at {URL} and {CVE}.")
    await make_doc(alice, general_id, f"Again {IP} and 198.51.100.1, mail x@evil.example.com")

    r = await alice.get(f"{API}/entities/types")
    assert r.status_code == 200
    counts = {i["type"]: i["count"] for i in r.json()["items"]}
    assert list(counts) == [
        "ip",
        "domain",
        "hash",
        "cve",
        "asn",
        "mitre",
        "url",
        "email",
        "filename",
    ]
    assert counts["ip"] == 2 and counts["url"] == 1 and counts["email"] == 1
    assert counts["domain"] == 1 and counts["asn"] == 0

    r = await alice.get(f"{API}/entities/search", params={"q": "203.0.113"})
    assert r.json() == {"items": [{"type": "ip", "value": IP, "documents": 2}], "total": 1}
    # Defanged input, type filter, case-insensitive match.
    r = await alice.get(f"{API}/entities/search", params={"q": "EVIL[.]example", "type": "url"})
    assert r.json()["items"] == [{"type": "url", "value": URL, "documents": 1}]
    # No query: everything, most widespread first, paginated.
    r = await alice.get(f"{API}/entities/search", params={"limit": 1})
    body = r.json()
    # Ties (two documents each) by type, then value.
    assert body["items"] == [{"type": "domain", "value": "evil.example.com", "documents": 2}]
    assert body["total"] == 7
    r = await alice.get(f"{API}/entities/search", params={"limit": 2, "offset": 6})
    assert len(r.json()["items"]) == 1
    # LIKE wildcards are literal.
    r = await alice.get(f"{API}/entities/search", params={"q": "%"})
    assert r.json() == {"items": [], "total": 0}

    for params in ({"q": "x" * 201}, {"type": "phone"}, {"limit": 0}, {"limit": 201}):
        r = await alice.get(f"{API}/entities/search", params=params)
        assert r.status_code == 422, params


async def test_detail_documents_seen_and_cooccurring(
    alice: AsyncClient, general_id: str, db_session: AsyncSession
) -> None:
    d1 = await make_doc(alice, general_id, f"{IP} {IP} with {HASH}", title="First")
    d2 = await make_doc(alice, general_id, f"{IP} with {HASH} and {CVE}", title="Second")
    await make_doc(alice, general_id, "unrelated 192.0.2.1", title="Third")
    await set_times(db_session, d1, "2026-01-01T00:00:00Z", "2026-03-01T00:00:00Z")
    await set_times(db_session, d2, "2026-02-01T00:00:00Z", "2026-02-15T00:00:00Z")

    r = await detail(alice, "ip", IP)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["type"] == "ip" and out["value"] == IP
    assert out["documents"] == 2 and out["total"] == 2
    assert out["first_seen"].startswith("2026-01-01") and out["last_seen"].startswith("2026-03-01")
    assert [(i["document_id"], i["occurrences"], i["source"]) for i in out["items"]] == [
        (d1, 2, "regex"),
        (d2, 1, "regex"),
    ]
    first = out["items"][0]
    assert first["title"] == "First" and first["collection_name"] == "General"
    assert first["collection_id"] == general_id and first["visibility"] == "personal"
    assert first["doc_type"] == "other" and first["tlp"] == "amber"
    assert out["cooccurring"] == [
        {"type": "hash", "value": HASH, "documents": 2},
        {"type": "cve", "value": CVE, "documents": 1},
    ]
    assert out["sessions"] == []

    # Pagination of the documents; the totals stay.
    page = (await detail(alice, "ip", IP, limit=1, offset=1)).json()
    assert [i["document_id"] for i in page["items"]] == [d2] and page["total"] == 2

    # The value is normalized like everywhere else (defanged, case).
    assert (await detail(alice, "ip", "203[.]0[.]113[.]50")).json()["value"] == IP
    assert (await detail(alice, "hash", HASH.upper())).status_code == 200


async def test_detail_errors(alice: AsyncClient, general_id: str) -> None:
    await make_doc(alice, general_id, f"see {URL}")
    # A value with slashes travels in the query string.
    assert (await detail(alice, "url", URL)).json()["value"] == URL
    r = await detail(alice, "ip", "198.51.100.77")
    assert r.status_code == 404 and r.json()["detail"]["code"] == "entity_not_found"
    assert (await detail(alice, "ip", "not an ip")).status_code == 422
    assert (await detail(alice, "phone", "1")).status_code == 422
    assert (await detail(alice, "url", "http://x.example.com/" + "a" * 3000)).status_code == 422
    r = await alice.get(f"{API}/entities/ip/detail")
    assert r.status_code == 422


async def test_overrides_show_in_pages_and_counts(
    alice: AsyncClient, general_id: str, db_session: AsyncSession
) -> None:
    d1 = await make_doc(alice, general_id, f"{IP} and {HASH}")
    d2 = await make_doc(alice, general_id, f"{IP} only")
    base = f"{API}/documents/{d1}/entities/overrides"

    # Remove: the document leaves the entity's page and every count.
    r = await alice.post(base, json={"type": "ip", "value": IP, "action": "remove"})
    assert r.status_code == 201
    out = (await detail(alice, "ip", IP)).json()
    assert [i["document_id"] for i in out["items"]] == [d2] and out["documents"] == 1
    found = (await alice.get(f"{API}/entities/search", params={"q": IP})).json()
    assert found["items"][0]["documents"] == 1
    assert (await detail(alice, "hash", HASH)).json()["cooccurring"] == []

    # Add: a manual entity with no occurrences.
    await alice.post(base, json={"type": "cve", "value": CVE, "action": "add"})
    out = (await detail(alice, "cve", CVE)).json()
    assert [(i["document_id"], i["occurrences"], i["source"]) for i in out["items"]] == [
        (d1, None, "manual")
    ]
    # An indicator from a structured import: a correction without an author.
    await db_session.execute(
        text(
            "INSERT INTO entities (type, value) VALUES ('email', 'ops@evil.example.com') "
            "ON CONFLICT DO NOTHING"
        )
    )
    await db_session.execute(
        text(
            "INSERT INTO document_entity_overrides "
            "(document_id, entity_id, action, origin, imported) "
            "SELECT :d, id, 'add', 'import', true FROM entities "
            "WHERE value = 'ops@evil.example.com'"
        ),
        {"d": d2},
    )
    await db_session.commit()
    out = (await detail(alice, "email", "ops@evil.example.com")).json()
    assert [(i["document_id"], i["source"]) for i in out["items"]] == [(d2, "import")]
    types = {
        i["type"]: i["count"] for i in (await alice.get(f"{API}/entities/types")).json()["items"]
    }
    assert types["email"] == 1 and types["cve"] == 1

    # An entity both detected and added stays "regex", with its occurrences.
    await alice.post(
        f"{API}/documents/{d2}/entities/overrides",
        json={"type": "ip", "value": IP, "action": "add"},
    )
    out = (await detail(alice, "ip", IP)).json()
    assert [(i["occurrences"], i["source"]) for i in out["items"]] == [(1, "regex")]


async def test_seen_elsewhere_on_document_entities(alice: AsyncClient, general_id: str) -> None:
    d1 = await make_doc(alice, general_id, f"{IP} and {HASH}")
    await make_doc(alice, general_id, f"{IP} again")
    await make_doc(alice, general_id, f"{IP} once more")
    items = (await alice.get(f"{API}/documents/{d1}/entities")).json()["items"]
    assert {(i["type"], i["seen_elsewhere"]) for i in items} == {("ip", 2), ("hash", 0)}
    # Not indexed yet: computed from the text, and still counted.
    d4 = await make_doc(alice, general_id, f"{HASH} pending", index=False)
    items = (await alice.get(f"{API}/documents/{d4}/entities")).json()["items"]
    assert [(i["type"], i["seen_elsewhere"]) for i in items] == [("hash", 1)]


async def test_related_documents(alice: AsyncClient, general_id: str) -> None:
    base = await make_doc(alice, general_id, f"{IP} {HASH} evil.example.com")
    by_hash = await make_doc(alice, general_id, f"{HASH}", title="By hash")
    by_domain = await make_doc(alice, general_id, "evil.example.com", title="By domain")
    both = await make_doc(alice, general_id, f"{IP} {HASH}", title="Both")
    await make_doc(alice, general_id, "nothing shared 192.0.2.9")

    r = await alice.get(f"{API}/documents/{base}/related")
    assert r.status_code == 200, r.text
    items = r.json()["items"]
    assert [i["document_id"] for i in items] == [both, by_hash, by_domain]
    top = items[0]
    assert top["title"] == "Both" and top["collection_name"] == "General"
    assert {"doc_type", "tlp", "updated_at", "score"} <= set(top)
    # Shared entities, strongest first: the hash (3 documents) over the ip (2).
    assert top["shared"] == [
        {"type": "ip", "value": IP, "documents": 2},
        {"type": "hash", "value": HASH, "documents": 3},
    ]
    assert items[1]["score"] > items[2]["score"]

    assert (
        len(
            (await alice.get(f"{API}/documents/{base}/related", params={"limit": 1})).json()[
                "items"
            ]
        )
        == 1
    )
    for limit in (0, 51):
        r = await alice.get(f"{API}/documents/{base}/related", params={"limit": limit})
        assert r.status_code == 422
    r = await alice.get(f"{API}/documents/{by_hash}/related")
    assert by_domain not in [i["document_id"] for i in r.json()["items"]]


async def test_citing_sessions(
    alice: AsyncClient, general_id: str, fake_provider: FakeProvider
) -> None:
    cited = await make_doc(alice, general_id, f"{KERBEROS} Seen from {IP}.", title="Cited")
    sid = await new_session(alice)
    fake_provider.deltas = ["Look at [S1]."]
    await ask(alice, sid, "kerberoasting detection")
    # A session that retrieved the document without citing it does not count.
    uncited = await new_session(alice)
    fake_provider.deltas = ["No citation here."]
    await ask(alice, uncited, "kerberoasting detection")

    out = (await detail(alice, "ip", IP)).json()
    assert [s["session_id"] for s in out["sessions"]] == [sid]
    assert out["sessions"][0]["title"] == "Triage" and out["sessions"][0]["last_cited_at"]
    assert [i["document_id"] for i in out["items"]] == [cited]


async def test_document_fields_text_source_ocr_and_format(
    alice: AsyncClient, general_id: str, db_session: AsyncSession
) -> None:
    native = await make_doc(alice, general_id, "text", index=False)
    doc = (await alice.get(f"{API}/documents/{native}")).json()
    assert (doc["text_source"], doc["ocr"], doc["import_format"]) == ("native", None, None)

    r = await upload(alice, general_id, "notes.md", b"# Notes\n")
    assert r.status_code == 201, r.text
    imported = r.json()
    assert (imported["text_source"], imported["ocr"], imported["import_format"]) == (
        "extracted",
        None,
        None,
    )

    await db_session.execute(
        text("UPDATE document_versions SET ocr = CAST(:o AS jsonb) WHERE document_id = :d"),
        {
            "o": '{"pages": 3, "ocr_pages": 2, "mean_confidence": 87.5, '
            '"page_confidence": {"2": 80, "3": 95}}',
            "d": imported["id"],
        },
    )
    await db_session.execute(
        text("UPDATE documents SET text_source = 'mixed' WHERE id = :d"), {"d": imported["id"]}
    )
    await db_session.commit()
    listed = (await alice.get(f"{API}/documents", params={"kind": "imported"})).json()["items"]
    assert listed[0]["text_source"] == "mixed"
    assert listed[0]["ocr"] == {"pages": 3, "ocr_pages": 2, "mean_confidence": 87.5}
    one = (await alice.get(f"{API}/documents/{imported['id']}")).json()
    assert one["ocr"] == listed[0]["ocr"]


async def test_reindex_keeps_pages_consistent(alice: AsyncClient, general_id: str) -> None:
    """After a content change the pages follow the current version only."""
    did = await make_doc(alice, general_id, f"{IP} here")
    r = await alice.put(f"{API}/documents/{did}/content", json={"content": "198.51.100.3 now"})
    assert r.status_code == 200
    await indexer.index_document(uuid.UUID(did))
    assert (await detail(alice, "ip", IP)).status_code == 404
    assert (await detail(alice, "ip", "198.51.100.3")).json()["documents"] == 1
