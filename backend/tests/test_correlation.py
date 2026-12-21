"""Correlation between documents: weights, rarity, the cut-off for common entities, and
the SQL agreeing with the Python definition (over readable documents only)."""

import math
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.melchior.entity_queries import (
    COMMON_MIN_DOCUMENTS,
    MAX_CORRELATION_ENTITIES,
    TYPE_WEIGHTS,
    contribution,
    pair_score,
    too_common,
)
from tests.conftest import ClientFor, MakeUser
from tests.test_search import make_doc

API = "/api/v1"
HASH = "5d41402abc4b2a76b9719d911017c592"
IP = "203.0.113.60"
DOMAIN = "common.example.com"

# --- unit ----------------------------------------------------------------------------


def test_weights_follow_the_contract() -> None:
    assert TYPE_WEIGHTS == {
        "hash": 5.0,
        "url": 4.0,
        "ip": 4.0,
        "email": 3.0,
        "filename": 2.0,
        "domain": 2.0,
        "cve": 1.5,
        "asn": 1.0,
        "mitre": 0.5,
    }
    assert contribution("hash", 2) == pytest.approx(5 / math.log(3))
    assert contribution("mitre", 9) == pytest.approx(0.5 / math.log(10))


def test_rare_hash_beats_common_domain() -> None:
    total = 1000
    rare_hash = pair_score([("hash", 2)], total)
    common_domain = pair_score([("domain", 200)], total)  # 20%: still counted
    assert common_domain > 0
    assert rare_hash > common_domain
    # Rarity matters within a type too.
    assert pair_score([("ip", 2)], total) > pair_score([("ip", 50)], total)
    # And type weights at equal rarity.
    order = ["hash", "url", "email", "domain", "cve", "asn", "mitre"]
    scores = [pair_score([(t, 5)], total) for t in order]
    assert scores == sorted(scores, reverse=True)


@pytest.mark.parametrize(
    ("documents", "total", "ignored"),
    [
        (20, 79, True),  # more than 25% and at least 20
        (20, 80, False),  # exactly 25%
        (19, 20, False),  # too few documents to call it common
        (COMMON_MIN_DOCUMENTS, COMMON_MIN_DOCUMENTS, True),
        (500, 1000, True),
        (2, 3, False),
    ],
)
def test_cut_off(documents: int, total: int, ignored: bool) -> None:
    assert too_common(documents, total) is ignored
    expected = 0.0 if ignored else contribution("domain", documents)
    assert pair_score([("domain", documents)], total) == pytest.approx(expected)


# --- through the API -----------------------------------------------------------------


@pytest.fixture
async def users(
    make_user: MakeUser, client_for: ClientFor, fake_embedder: Any
) -> tuple[AsyncClient, AsyncClient]:
    a = await client_for(await make_user("corr-a", role="editor"))
    b = await client_for(await make_user("corr-b", role="editor"))
    return a, b


async def related(c: AsyncClient, did: str) -> list[dict[str, Any]]:
    r = await c.get(f"{API}/documents/{did}/related", params={"limit": 50})
    assert r.status_code == 200, r.text
    items: list[dict[str, Any]] = r.json()["items"]
    return items


@pytest.mark.integration
async def test_scores_match_the_definition_over_readable_documents(
    users: tuple[AsyncClient, AsyncClient], general_id: str
) -> None:
    a, b = users
    base = await make_doc(a, general_id, f"{HASH} {IP}")
    other = await make_doc(a, general_id, f"{HASH} {IP}")
    # B's personal documents hold the same hash: they must not change A's numbers.
    for _ in range(3):
        await make_doc(b, general_id, HASH, visibility="personal")

    items = await related(a, base)
    assert [i["document_id"] for i in items] == [other]
    expected = pair_score([("hash", 2), ("ip", 2)], total=2)
    assert items[0]["score"] == pytest.approx(expected, abs=1e-6)
    assert {s["value"]: s["documents"] for s in items[0]["shared"]} == {HASH: 2, IP: 2}

    # B sees its own documents: n = 5 for the hash, and B's documents are related.
    b_doc = await make_doc(b, general_id, f"{HASH}", visibility="personal")
    seen_by_b = await related(b, b_doc)
    assert len(seen_by_b) == 3  # B's three others; A's personal documents are not B's
    assert seen_by_b[0]["score"] == pytest.approx(contribution("hash", 4), abs=1e-6)


@pytest.mark.integration
async def test_common_entities_are_ignored(
    users: tuple[AsyncClient, AsyncClient], general_id: str
) -> None:
    a, _ = users
    base = await make_doc(a, general_id, f"{DOMAIN} {HASH}")
    rare = await make_doc(a, general_id, f"{HASH} filler", title="rare")
    common = [
        await make_doc(a, general_id, f"{DOMAIN} note {n}", title=f"common {n}")
        for n in range(COMMON_MIN_DOCUMENTS)
    ]
    # 21 of 22 documents hold the domain: ignored, so only the hash relates anything.
    items = await related(a, base)
    assert [i["document_id"] for i in items] == [rare]
    assert [s["type"] for s in items[0]["shared"]] == ["hash"]
    # From one of the common documents, nothing is related at all.
    assert await related(a, common[0]) == []

    # With enough unrelated documents the domain counts again (21 of 85 < 25%).
    for n in range(63):
        await make_doc(a, general_id, f"unrelated {n}", index=False)
    # Unindexed documents are readable documents too: they count in the total.
    items = await related(a, base)
    assert items[0]["document_id"] == rare  # 5/ln(3) beats 2/ln(22)
    assert len(items) == 1 + COMMON_MIN_DOCUMENTS
    assert items[1]["score"] == pytest.approx(contribution("domain", 21), abs=1e-6)


@pytest.mark.integration
async def test_order_is_deterministic(
    users: tuple[AsyncClient, AsyncClient], general_id: str
) -> None:
    a, _ = users
    base = await make_doc(a, general_id, IP)
    twins = [await make_doc(a, general_id, IP, title=f"twin {n}") for n in range(4)]
    first = [i["document_id"] for i in await related(a, base)]
    assert sorted(first) == sorted(twins)
    # Equal scores: most recently updated first.
    assert first == list(reversed(twins))
    assert [i["document_id"] for i in await related(a, base)] == first


@pytest.mark.integration
async def test_unreadable_documents_do_not_move_the_cut_off(
    users: tuple[AsyncClient, AsyncClient], general_id: str
) -> None:
    """Alice's corpus: the domain is held by 21 of 85 documents (under 25%), so it counts.
    Bob adds 60 personal documents holding it and a few deleted shared ones: nothing
    changes for Alice; for Bob (who reads Alice's shared documents and his own) the
    domain is now too common and stops counting."""
    a, b = users
    shared: dict[str, Any] = {"visibility": "shared"}
    base = await make_doc(a, general_id, f"{DOMAIN} {HASH}", **shared)
    rare = await make_doc(a, general_id, f"{HASH} filler", **shared)
    for n in range(COMMON_MIN_DOCUMENTS):
        await make_doc(a, general_id, f"{DOMAIN} note {n}", **shared)
    for n in range(63):
        await make_doc(a, general_id, f"unrelated {n}", index=False, **shared)
    before = await related(a, base)
    assert before[0]["document_id"] == rare and len(before) == 1 + COMMON_MIN_DOCUMENTS
    assert before[1]["score"] == pytest.approx(contribution("domain", 21), abs=1e-6)
    assert await related(b, base) == before  # same readable corpus for now

    for n in range(60):
        await make_doc(b, general_id, f"{DOMAIN} bob {n}", visibility="personal")
    for n in range(3):
        gone = await make_doc(b, general_id, f"{DOMAIN} retired {n}", **shared)
        assert (await b.delete(f"{API}/documents/{gone}")).status_code == 204

    assert await related(a, base) == before
    # Bob: 81 of 145 readable documents hold the domain: ignored, only the hash relates.
    assert [i["document_id"] for i in await related(b, base)] == [rare]


@pytest.mark.integration
async def test_more_entities_than_the_cap(
    users: tuple[AsyncClient, AsyncClient], general_id: str, db_session: AsyncSession
) -> None:
    """A document with more correlatable entities than ``MAX_CORRELATION_ENTITIES``
    (an import with many indicators) still answers; the heaviest and rarest count."""
    a, _ = users
    base = await make_doc(a, general_id, f"{IP} base")
    twin = await make_doc(a, general_id, "twin")
    by_ip = await make_doc(a, general_id, f"{IP} other")
    count = MAX_CORRELATION_ENTITIES + 100
    hashes = [f"{n:064x}" for n in range(1, count + 1)]
    await db_session.execute(
        text("INSERT INTO entities (type, value) SELECT 'hash', unnest(CAST(:v AS text[]))"),
        {"v": hashes},
    )
    for did in (base, twin):
        await db_session.execute(
            text(
                "INSERT INTO document_entity_overrides "
                "(document_id, entity_id, action, origin, imported) "
                "SELECT :d, id, 'add', 'import', true FROM entities "
                "WHERE type = 'hash' AND value = ANY(CAST(:v AS text[]))"
            ),
            {"d": did, "v": hashes},
        )
    await db_session.commit()

    items = await related(a, base)
    # The twin shares 600 hashes, of which 500 count; the IP (lighter) does not make
    # the cut, so the other document is not related through it.
    assert [i["document_id"] for i in items] == [twin]
    assert items[0]["score"] == pytest.approx(
        MAX_CORRELATION_ENTITIES * contribution("hash", 2), rel=1e-6
    )
    assert len(items[0]["shared"]) == 5
    assert by_ip not in [i["document_id"] for i in items]
