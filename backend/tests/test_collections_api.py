"""Collections: listing, management, validation, audit."""

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import ClientFor, MakeUser
from tests.helpers import audit_events

pytestmark = pytest.mark.integration

API = "/api/v1"


async def test_seeded_general_collection(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    c = await client_for(await make_user(role="reader"))
    out = (await c.get(f"{API}/collections")).json()["items"]
    assert [x["name"] for x in out] == ["General"]
    providers = set((await db_session.execute(text("SELECT id FROM providers"))).scalars())
    assert {"claude", "local", "openai", "gemini"} <= providers
    # Providers added later are never allowed by default: only an administrator does that.
    assert set(out[0]["allowed_providers"]) == {"claude", "local"}
    assert out[0]["document_count"] == 0


async def test_create_update_and_audit(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    admin = await client_for(await make_user(role="admin"))
    r = await admin.post(
        f"{API}/collections",
        json={"name": "Incidents", "description": "d", "allowed_providers": ["local", "local"]},
    )
    assert r.status_code == 201 and r.json()["allowed_providers"] == ["local"]
    cid = r.json()["id"]

    dup = await admin.post(
        f"{API}/collections", json={"name": "Incidents", "allowed_providers": []}
    )
    assert dup.status_code == 409 and dup.json()["detail"]["code"] == "collection_name_taken"
    bad = await admin.post(f"{API}/collections", json={"name": "X", "allowed_providers": ["nope"]})
    assert bad.status_code == 422 and bad.json()["detail"]["code"] == "unknown_provider"

    r = await admin.patch(
        f"{API}/collections/{cid}",
        json={"allowed_providers": ["claude", "local"], "description": "e"},
    )
    assert r.status_code == 200 and r.json()["allowed_providers"] == ["claude", "local"]
    assert (
        await admin.patch(f"{API}/collections/{cid}", json={"name": "General"})
    ).status_code == 409
    assert (await admin.patch(f"{API}/collections/{cid}", json={"name": None})).status_code == 422
    assert (
        await admin.patch(
            f"{API}/collections/00000000-0000-0000-0000-000000000000", json={"name": "Z"}
        )
    ).status_code == 404
    # No change, no event.
    await admin.patch(f"{API}/collections/{cid}", json={"description": "e"})

    events = [e for e in await audit_events(db_session) if e.target_type == "collection"]
    by_action = {e.action: e for e in events}
    assert len(events) == 2 and set(by_action) == {"collection.created", "collection.updated"}
    updated = by_action["collection.updated"]
    assert updated.details["allowed_providers"] == {
        "before": ["local"],
        "after": ["claude", "local"],
    }
    assert updated.details["changed"] == ["description", "allowed_providers"]


async def test_permissions(make_user: MakeUser, client_for: ClientFor) -> None:
    body = {"name": "Nope", "allowed_providers": []}
    for role in ("reader", "editor"):
        c = await client_for(await make_user(role=role))
        assert (await c.get(f"{API}/collections")).status_code == 200
        assert (await c.post(f"{API}/collections", json=body)).status_code == 403
    only_manage = await client_for(await make_user(permissions=["collections.manage"]))
    assert (await only_manage.get(f"{API}/collections")).status_code == 403
    assert (await only_manage.post(f"{API}/collections", json=body)).status_code == 201
    nobody = await client_for(await make_user(permissions=[]))
    assert (await nobody.get(f"{API}/collections")).status_code == 403
