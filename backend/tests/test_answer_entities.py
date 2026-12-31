"""``GET /sessions/{sid}/messages/{mid}/entities``: entities of an answer that a cited, readable
document holds. Negative cases: an entity only an unreadable, deleted, AT-Field-excluded or
uncited document holds; a withheld answer; an answer of a session the caller cannot read."""

import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from tests.conftest import ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.test_orchestrator_api import KERBEROS, ask, collection, new_session
from tests.test_search import make_doc
from tests.test_sources_api import assistant_id

pytestmark = pytest.mark.integration

API = "/api/v1"
KNOWN = "198.51.100.31"  # in the cited document
KNOWN_CVE = "CVE-2099-3131"
INVENTED = "198.51.100.32"  # in no document
EXCLUDED = "198.51.100.33"  # only in a collection the provider may not read
PRIVATE = "198.51.100.34"  # only in someone else's personal document


@pytest.fixture
async def alice(make_user: MakeUser, client_for: ClientFor, fake_embedder: Any) -> AsyncClient:
    return await client_for(await make_user("alice", role="admin"))


async def found(c: AsyncClient, sid: str, mid: str) -> list[tuple[str, str]]:
    r = await c.get(f"{API}/sessions/{sid}/messages/{mid}/entities")
    assert r.status_code == 200, r.text
    assert r.json()["message_id"] == mid
    return [(i["type"], i["value"]) for i in r.json()["items"]]


async def scene(
    alice: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    general_id: str,
) -> tuple[str, str, str]:
    """A shared session with one answer naming every address: ``(sid, mid, did)``."""
    bob = await client_for(await make_user("bob", role="editor"))
    did = await make_doc(
        alice, general_id, f"{KERBEROS} From {KNOWN}, {KNOWN_CVE}.", visibility="shared"
    )
    cloud = await collection(alice, "Cloud only", ["claude"])
    await make_doc(alice, cloud, f"{KERBEROS} From {EXCLUDED}.", visibility="shared")
    await make_doc(bob, general_id, f"{KERBEROS} From {PRIVATE}.", visibility="personal")
    fake_provider.deltas = [
        f"Seen 198.51.100[.]31 and {KNOWN} [S1], {KNOWN_CVE.lower()}, ",
        f"{INVENTED}, {EXCLUDED}, {PRIVATE}.",
    ]
    sid = await new_session(alice)
    await ask(alice, sid, "kerberoasting detection")
    r = await alice.patch(f"{API}/sessions/{sid}", json={"team_access": "read"})
    assert r.status_code == 200, r.text
    return sid, await assistant_id(alice, sid), did


async def test_only_entities_of_cited_readable_documents(
    alice: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    general_id: str,
) -> None:
    sid, mid, did = await scene(alice, make_user, client_for, fake_provider, general_id)
    expected = [("ip", KNOWN), ("cve", KNOWN_CVE)]
    assert await found(alice, sid, mid) == expected
    items = (await alice.get(f"{API}/sessions/{sid}/messages/{mid}/entities")).json()["items"]
    stored = await db_session.execute(
        text("SELECT id FROM entities WHERE type = 'ip' AND value = :v"), {"v": KNOWN}
    )
    assert items[0] == {"id": str(stored.scalar_one()), "type": "ip", "value": KNOWN}
    await db_session.commit()
    # Not even for the author of the personal document that holds one of the others:
    # the answer did not cite it.
    bob = await client_for_user(make_user, client_for, "carol", role="reader")
    assert await found(bob, sid, mid) == expected

    # A question has none; a correction that removes the entity removes the link.
    messages = (await alice.get(f"{API}/sessions/{sid}/messages")).json()["items"]
    assert await found(alice, sid, messages[0]["id"]) == []
    r = await alice.post(
        f"{API}/documents/{did}/entities/overrides",
        json={"type": "ip", "value": KNOWN, "action": "remove"},
    )
    assert r.status_code == 201, r.text
    assert await found(alice, sid, mid) == [("cve", KNOWN_CVE)]
    # Deleted: its entity pages are gone, so are the links.
    assert (await alice.delete(f"{API}/documents/{did}")).status_code == 204
    assert await found(alice, sid, mid) == []


async def client_for_user(
    make_user: MakeUser, client_for: ClientFor, name: str, **kw: Any
) -> AsyncClient:
    return await client_for(await make_user(name, **kw))


async def test_nothing_from_what_the_caller_may_not_read(
    alice: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    general_id: str,
) -> None:
    sid, mid, did = await scene(alice, make_user, client_for, fake_provider, general_id)
    reader = await client_for_user(make_user, client_for, "rita", role="reader")
    assert len(await found(reader, sid, mid)) == 2
    # Withheld: a reader who may not read shared documents.
    blind = await client_for_user(make_user, client_for, "blind", permissions=["sessions.use"])
    assert await found(blind, sid, mid) == []
    # The cited document becomes its author's alone: acknowledged or not, no entity of it.
    await db_session.execute(
        text("UPDATE documents SET visibility = 'personal' WHERE id = :d"), {"d": did}
    )
    await db_session.commit()
    assert await found(reader, sid, mid) == []
    assert len(await found(alice, sid, mid)) == 2
    # The session is private again: the same 404 as for a message that never existed.
    r = await alice.patch(f"{API}/sessions/{sid}", json={"team_access": "none"})
    assert r.status_code == 200, r.text
    hidden = await reader.get(f"{API}/sessions/{sid}/messages/{mid}/entities")
    missing = await reader.get(f"{API}/sessions/{sid}/messages/{uuid.uuid4()}/entities")
    assert hidden.status_code == missing.status_code == 404
    assert hidden.json() == missing.json()
    no_use = await client_for_user(make_user, client_for, "np", permissions=["audit.read"])
    assert (await no_use.get(f"{API}/sessions/{sid}/messages/{mid}/entities")).status_code == 403
