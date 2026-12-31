"""A personal document is invisible to everybody but its author, whatever the role."""

from typing import Any

import pytest
from httpx import AsyncClient

from magi.casper.models import User
from tests.conftest import ClientFor, MakeUser
from tests.pdf_factory import make_pdf

pytestmark = pytest.mark.integration

API = "/api/v1"
EVIL_IP = "198.51.100.77"


async def probe(c: AsyncClient, doc_id: str) -> dict[str, int]:
    """Status of every endpoint that takes a document id."""
    url = f"{API}/documents/{doc_id}"
    return {
        "get": (await c.get(url)).status_code,
        "original": (await c.get(f"{url}/original")).status_code,
        "versions": (await c.get(f"{url}/versions")).status_code,
        "version1": (await c.get(f"{url}/versions/1")).status_code,
        "entities": (await c.get(f"{url}/entities")).status_code,
        "put": (await c.put(f"{url}/content", json={"content": "x"})).status_code,
        "patch": (await c.patch(url, json={"title": "x"})).status_code,
        "share": (await c.patch(url, json={"visibility": "shared"})).status_code,
        "delete": (await c.delete(url)).status_code,
        "reindex": (await c.post(f"{url}/reindex")).status_code,
        "override_add": (
            await c.post(
                f"{url}/entities/overrides", json={"type": "ip", "value": EVIL_IP, "action": "add"}
            )
        ).status_code,
        "override_del": (
            await c.delete(f"{url}/entities/overrides", params={"type": "ip", "value": EVIL_IP})
        ).status_code,
    }


async def visible_counts(c: AsyncClient, general_id: str) -> dict[str, Any]:
    docs = (await c.get(f"{API}/documents")).json()
    shared = (await c.get(f"{API}/documents", params={"scope": "shared"})).json()
    lookup = (await c.get(f"{API}/entities", params={"type": "ip", "value": EVIL_IP})).json()
    collections = (await c.get(f"{API}/collections")).json()["items"]
    return {
        "total": docs["total"],
        "ids": [d["id"] for d in docs["items"]],
        "shared_total": shared["total"],
        "lookup_total": lookup["total"],
        "lookup_ids": [d["id"] for d in lookup["items"]],
        "collection_count": next(c["document_count"] for c in collections if c["id"] == general_id),
    }


async def test_personal_document_of_another_user_is_invisible(
    make_user: MakeUser, client_for: ClientFor, general_id: str
) -> None:
    author_user = await make_user("author", role="editor")
    author = await client_for(author_user)
    imported = await author.post(
        f"{API}/documents/import",
        files={"file": ("secret.pdf", make_pdf(f"beacon {EVIL_IP}"), "application/pdf")},
        data={"collection_id": general_id},
    )
    doc = imported.json()
    assert doc["visibility"] == "personal"
    did = doc["id"]
    r = await author.post(
        f"{API}/documents/{did}/entities/overrides",
        json={"type": "ip", "value": EVIL_IP, "action": "add"},
    )
    assert r.status_code == 201

    # The author sees it everywhere.
    mine = await visible_counts(author, general_id)
    assert mine["ids"] == [did] and mine["lookup_ids"] == [did] and mine["collection_count"] == 1
    assert (await author.get(f"{API}/documents/{did}/entities")).json()["items"][0][
        "value"
    ] == EVIL_IP

    others: dict[str, User] = {
        "editor": await make_user(role="editor"),
        "reader": await make_user(role="reader"),
        "admin": await make_user(role="admin"),
        "all_permissions": await make_user(
            permissions=[
                "sessions.use",
                "documents.read_shared",
                "documents.write_own",
                "documents.edit_shared",
                "documents.share_own",
                "entities.edit",
                "collections.manage",
                "audit.read",
            ]
        ),
    }
    for name, user in others.items():
        c = await client_for(user)
        statuses = await probe(c, did)
        # Permission gates answer first for routes the role lacks; everything else is 404.
        assert set(statuses.values()) <= {403, 404}, (name, statuses)
        for key in (
            "get",
            "original",
            "versions",
            "version1",
            "entities",
            "put",
            "patch",
            "delete",
        ):
            assert statuses[key] == 404, (name, key, statuses)
        counts = await visible_counts(c, general_id)
        assert counts["ids"] == [] and counts["total"] == 0, name
        assert counts["lookup_total"] == 0 and counts["lookup_ids"] == [], name
        assert counts["collection_count"] == 0 and counts["shared_total"] == 0, name
        assert (await c.get(f"{API}/documents", params={"deleted": "true"})).json()["total"] == 0

    # The probes changed nothing.
    again = (await author.get(f"{API}/documents/{did}")).json()
    assert again["title"] == "secret" and again["visibility"] == "personal"
    assert again["current_version"] == 1 and again["deleted_at"] is None

    # Shared: now others see it, in lists, counts and entity lookups.
    assert (
        await author.patch(f"{API}/documents/{did}", json={"visibility": "shared"})
    ).status_code == 200
    for name in ("editor", "reader", "admin"):
        c = await client_for(others[name])
        counts = await visible_counts(c, general_id)
        assert counts["ids"] == [did] and counts["collection_count"] == 1, name
        assert counts["lookup_ids"] == [did] and counts["shared_total"] == 1, name
        assert (await c.get(f"{API}/documents/{did}")).status_code == 200
        assert (await c.get(f"{API}/documents/{did}/versions/1")).status_code == 200
        assert (await c.get(f"{API}/documents/{did}/original")).status_code == 200
        assert (await c.get(f"{API}/documents/{did}/entities")).status_code == 200

    # Personal again: gone for everyone else, immediately.
    assert (
        await author.patch(f"{API}/documents/{did}", json={"visibility": "personal"})
    ).status_code == 200
    for name, user in others.items():
        c = await client_for(user)
        statuses = await probe(c, did)
        for key in ("get", "original", "versions", "version1", "entities"):
            assert statuses[key] == 404, (name, key)
        counts = await visible_counts(c, general_id)
        assert counts["total"] == 0 and counts["lookup_total"] == 0, name
        assert counts["collection_count"] == 0, name


async def test_user_without_read_shared_sees_only_own_documents(
    make_user: MakeUser, client_for: ClientFor, general_id: str
) -> None:
    editor = await client_for(await make_user(role="editor"))
    shared = (
        await editor.post(
            f"{API}/documents",
            json={"title": "s", "collection_id": general_id, "visibility": "shared"},
        )
    ).json()
    writer = await client_for(await make_user(permissions=["documents.write_own"]))
    mine = (
        await writer.post(f"{API}/documents", json={"title": "m", "collection_id": general_id})
    ).json()
    listing = (await writer.get(f"{API}/documents")).json()
    assert [d["id"] for d in listing["items"]] == [mine["id"]]
    assert (await writer.get(f"{API}/documents/{shared['id']}")).status_code == 404
    collections = (await writer.get(f"{API}/collections")).json()["items"]
    assert collections[0]["document_count"] == 1


async def test_audit_log_does_not_expose_document_titles_or_content(
    make_user: MakeUser, client_for: ClientFor, general_id: str
) -> None:
    author = await client_for(await make_user(role="editor"))
    await author.post(
        f"{API}/documents",
        json={
            "title": "Private-Title-X1",
            "collection_id": general_id,
            "content": "Private-Body-X2",
        },
    )
    admin = await client_for(await make_user(role="admin"))
    body = (await admin.get(f"{API}/audit", params={"limit": 200})).text
    assert "Private-Title-X1" not in body and "Private-Body-X2" not in body
