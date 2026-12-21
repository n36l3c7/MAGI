"""Document entities, manual corrections and entity lookup."""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import ClientFor, MakeUser
from tests.helpers import audit_events

pytestmark = pytest.mark.integration

API = "/api/v1"
CONTENT = "C2 at 203.0.113.7 and evil[.]example.com, CVE-2024-0001, T1059.001. Again 203.0.113.7."


async def make_doc(c: AsyncClient, general_id: str, content: str = CONTENT, **extra: Any) -> str:
    r = await c.post(
        f"{API}/documents",
        json={"title": "d", "collection_id": general_id, "content": content, **extra},
    )
    assert r.status_code == 201
    return str(r.json()["id"])


def pairs(payload: dict[str, Any]) -> list[tuple[str, str, str]]:
    return [(i["type"], i["value"], i["origin"]) for i in payload["items"]]


async def test_entities_computed_from_current_version(
    make_user: MakeUser, client_for: ClientFor, general_id: str
) -> None:
    c = await client_for(await make_user(role="editor"))
    did = await make_doc(c, general_id)
    out = (await c.get(f"{API}/documents/{did}/entities")).json()
    assert pairs(out) == [
        ("cve", "CVE-2024-0001", "detected"),
        ("domain", "evil.example.com", "detected"),
        ("ip", "203.0.113.7", "detected"),
        ("mitre", "T1059.001", "detected"),
    ]
    ip = next(i for i in out["items"] if i["type"] == "ip")
    assert ip["occurrences"] == 2 and out["removed"] == []

    await c.put(f"{API}/documents/{did}/content", json={"content": "only 10.0.0.1"})
    out = (await c.get(f"{API}/documents/{did}/entities")).json()
    assert pairs(out) == [("ip", "10.0.0.1", "detected")]


async def test_overrides_add_remove_and_clear(
    make_user: MakeUser, client_for: ClientFor, general_id: str, db_session: AsyncSession
) -> None:
    c = await client_for(await make_user(role="editor"))
    did = await make_doc(c, general_id)
    base = f"{API}/documents/{did}/entities"

    r = await c.post(
        f"{base}/overrides", json={"type": "ip", "value": "203.0.113.7", "action": "remove"}
    )
    assert r.status_code == 201 and r.json() == {
        "type": "ip",
        "value": "203.0.113.7",
        "action": "remove",
    }
    r = await c.post(
        f"{base}/overrides",
        json={"type": "hash", "value": "D41D8CD98F00B204E9800998ECF8427E", "action": "add"},
    )
    assert r.json()["value"] == "d41d8cd98f00b204e9800998ecf8427e"
    out = (await c.get(base)).json()
    assert ("ip", "203.0.113.7", "detected") not in pairs(out)
    assert ("hash", "d41d8cd98f00b204e9800998ecf8427e", "manual") in pairs(out)
    assert out["removed"] == [{"type": "ip", "value": "203.0.113.7"}]

    # Changing one's mind replaces the override instead of duplicating it.
    await c.post(f"{base}/overrides", json={"type": "ip", "value": "203.0.113.7", "action": "add"})
    out = (await c.get(base)).json()
    assert ("ip", "203.0.113.7", "detected") in pairs(out) and out["removed"] == []

    # Corrections survive content changes.
    await c.post(
        f"{base}/overrides", json={"type": "cve", "value": "CVE-2024-0001", "action": "remove"}
    )
    await c.put(f"{API}/documents/{did}/content", json={"content": "CVE-2024-0001 again"})
    out = (await c.get(base)).json()
    assert all(i["type"] != "cve" for i in out["items"])

    params = {"type": "hash", "value": "d41d8cd98f00b204e9800998ecf8427e"}
    assert (await c.delete(f"{base}/overrides", params=params)).status_code == 204
    assert (await c.delete(f"{base}/overrides", params=params)).status_code == 404
    assert ("hash", "d41d8cd98f00b204e9800998ecf8427e", "manual") not in pairs(
        (await c.get(base)).json()
    )

    events = await audit_events(db_session)
    added = [e for e in events if e.action == "entity.override_added"]
    removed = [e for e in events if e.action == "entity.override_removed"]
    assert len(added) == 4 and len(removed) == 1
    assert "203.0.113.7" not in str([e.details for e in events])


async def test_override_validation_and_permission(
    make_user: MakeUser, client_for: ClientFor, general_id: str
) -> None:
    editor = await client_for(await make_user(role="editor"))
    did = await make_doc(editor, general_id, visibility="shared")
    base = f"{API}/documents/{did}/entities/overrides"
    for bad in (
        {"type": "ip", "value": "999.1.1.1", "action": "add"},
        {"type": "ip", "value": "1.1.1.1 2.2.2.2", "action": "add"},
        {"type": "domain", "value": "report.pdf", "action": "add"},
        {"type": "cve", "value": "T1059", "action": "add"},
        {"type": "nope", "value": "1.1.1.1", "action": "add"},
        {"type": "ip", "value": "1.1.1.1", "action": "toggle"},
    ):
        assert (await editor.post(base, json=bad)).status_code == 422, bad

    good = {"type": "ip", "value": "1.1.1.1", "action": "add"}
    reader = await client_for(await make_user(role="reader"))
    r = await reader.post(base, json=good)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "permission_denied"
    assert (await reader.get(f"{API}/documents/{did}/entities")).status_code == 200
    assert (await reader.delete(base, params={"type": "ip", "value": "1.1.1.1"})).status_code == 403
    only_entities = await client_for(await make_user(permissions=["entities.edit"]))
    assert (await only_entities.post(base, json=good)).status_code == 404  # cannot see the document


async def test_entity_lookup(make_user: MakeUser, client_for: ClientFor, general_id: str) -> None:
    c = await client_for(await make_user(role="editor"))
    a = await make_doc(c, general_id)
    b = await make_doc(c, general_id)
    for did in (a, b):
        await c.post(
            f"{API}/documents/{did}/entities/overrides",
            json={"type": "ip", "value": "203.0.113.7", "action": "add"},
        )
    await c.post(
        f"{API}/documents/{b}/entities/overrides",
        json={"type": "ip", "value": "203.0.113.7", "action": "remove"},
    )
    out = (
        await c.get(f"{API}/entities", params={"type": "ip", "value": "203[.]0[.]113[.]7"})
    ).json()
    assert out["total"] == 1 and out["items"][0]["id"] == a
    assert (await c.get(f"{API}/entities", params={"type": "ip", "value": "9.9.9.9"})).json()[
        "total"
    ] == 0
    assert (
        await c.get(f"{API}/entities", params={"type": "ip", "value": "junk"})
    ).status_code == 422
    assert (await c.get(f"{API}/entities", params={"type": "ip"})).status_code == 422

    # A soft-deleted document leaves the lookup.
    await c.delete(f"{API}/documents/{a}")
    assert (await c.get(f"{API}/entities", params={"type": "ip", "value": "203.0.113.7"})).json()[
        "total"
    ] == 0


async def test_lookup_reads_the_current_version_chunks(
    make_user: MakeUser, client_for: ClientFor, general_id: str, db_session: AsyncSession
) -> None:
    """Chunk entities of the current version count; those of an older version do not."""
    c = await client_for(await make_user(role="editor"))
    did = await make_doc(c, general_id, "v1")
    await c.put(f"{API}/documents/{did}/content", json={"content": "v2"})
    versions = {
        row[0]: row[1]
        for row in (
            await db_session.execute(
                text("SELECT number, id FROM document_versions WHERE document_id = :d"), {"d": did}
            )
        ).all()
    }
    for number, value in ((1, "198.51.100.1"), (2, "198.51.100.2")):
        chunk = (
            await db_session.execute(
                text(
                    "INSERT INTO chunks (document_id, content, content_hash) "
                    "VALUES (:d, :c, :h) RETURNING id"
                ),
                {"d": did, "c": value, "h": f"hash{number}"},
            )
        ).scalar_one()
        entity = (
            await db_session.execute(
                text("INSERT INTO entities (type, value) VALUES ('ip', :v) RETURNING id"),
                {"v": value},
            )
        ).scalar_one()
        await db_session.execute(
            text("INSERT INTO version_chunks (version_id, chunk_id, ordinal) VALUES (:v, :c, 0)"),
            {"v": versions[number], "c": chunk},
        )
        await db_session.execute(
            text("INSERT INTO chunk_entities (chunk_id, entity_id) VALUES (:c, :e)"),
            {"c": chunk, "e": entity},
        )
    await db_session.commit()
    old = (await c.get(f"{API}/entities", params={"type": "ip", "value": "198.51.100.1"})).json()
    new = (await c.get(f"{API}/entities", params={"type": "ip", "value": "198.51.100.2"})).json()
    assert old["total"] == 0 and new["total"] == 1
