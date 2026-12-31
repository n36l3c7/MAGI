"""Review dates: metadata, under the visibility of the document, that never moves an index."""

from datetime import timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.clock import FakeClock
from magi.casper.review_due import notify_reviews
from tests.conftest import ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.helpers import audit_events
from tests.test_orchestrator_api import KERBEROS, ask, new_session
from tests.test_search import make_doc
from tests.test_sources_api import assistant_id

pytestmark = pytest.mark.integration

API = "/api/v1"


@pytest.fixture
async def ann(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    return await client_for(await make_user("ann", role="editor"))


@pytest.fixture
async def boss(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    return await client_for(await make_user("boss", role="admin"))


def day(clock: FakeClock, days: int) -> str:
    return (clock.now().date() + timedelta(days=days)).isoformat()


async def dated(c: AsyncClient, where: str, review_by: str | None, **extra: Any) -> str:
    extra = {"visibility": "shared", **extra}
    did = await make_doc(c, where, extra.pop("text", "x"), **extra)
    r = await c.patch(f"{API}/documents/{did}", json={"review_by": review_by})
    assert r.status_code == 200, r.text
    return did


async def notices(c: AsyncClient) -> list[dict[str, Any]]:
    items = (await c.get(f"{API}/notifications")).json()["items"]
    return [i["params"] for i in items if i["kind"] == "document.review_due"]


async def test_due_overdue_none(
    ann: AsyncClient, boss: AsyncClient, general_id: str, clock: FakeClock
) -> None:
    days = {"due": (0, 7), "overdue": (-1, -400), "none": (None,)}
    ids = {
        state: {await dated(ann, general_id, None if d is None else day(clock, d)) for d in offsets}
        for state, offsets in days.items()
    }
    later = await dated(ann, general_id, day(clock, 8))
    hidden = await dated(ann, general_id, day(clock, -3), visibility="personal")
    for state, wanted in ids.items():
        r = (await boss.get(f"{API}/documents", params={"review": state})).json()
        assert {d["id"] for d in r["items"]} == wanted and r["total"] == len(wanted)
        assert {d["review_overdue"] for d in r["items"]} == {state == "overdue"}
        assert later not in str(r)
    counts = f"{API}/documents/review-counts"
    assert (await boss.get(counts)).json() == {"due": 2, "overdue": 2, "none": 1}
    # Its author counts the personal one; nobody else hears of it.
    assert (await ann.get(counts)).json() == {"due": 2, "overdue": 3, "none": 1}
    found = await ann.get(f"{API}/documents", params={"review": "overdue"})
    assert hidden in found.text
    other = (
        await boss.post(f"{API}/collections", json={"name": "C", "allowed_providers": []})
    ).json()
    r = await boss.get(counts, params={"collection_id": other["id"]})
    assert r.json() == {"due": 0, "overdue": 0, "none": 0}
    by_date: dict[str, str | int] = {"sort": "review_by", "order": "asc", "limit": 200}
    listed = (await boss.get(f"{API}/documents", params=by_date)).json()["items"]
    dates = [d["review_by"] for d in listed]
    assert dates == [*sorted(d for d in dates if d), None]


async def test_reviewed_moves_the_date_and_nothing_else(
    ann: AsyncClient,
    boss: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    general_id: str,
    clock: FakeClock,
    db_session: AsyncSession,
) -> None:
    did = await dated(ann, general_id, day(clock, -1))
    url = f"{API}/documents/{did}"
    before = (await ann.get(url)).json()
    r = await boss.patch(f"{API}/collections/{general_id}", json={"review_interval_days": 90})
    assert r.status_code == 200 and r.json()["review_interval_days"] == 90
    r = await ann.post(f"{url}/reviewed")
    after = r.json()
    assert r.status_code == 200 and after["review_by"] == day(clock, 90)
    assert after["last_reviewed_at"] and after["last_reviewed_by_name"]
    assert after["review_overdue"] is False
    for same in ("current_version", "current_version_id", "index_status"):
        assert after[same] == before[same]
    r = await ann.post(f"{url}/reviewed", json={"review_by": day(clock, 5)})
    assert r.json()["review_by"] == day(clock, 5)
    # No schedule any more: reviewed, with no next date.
    r = await boss.patch(f"{API}/collections/{general_id}", json={"review_interval_days": None})
    assert r.json()["review_interval_days"] is None
    assert (await ann.post(f"{url}/reviewed")).json()["review_by"] is None
    assert len(await audit_events(db_session, "document.reviewed")) == 3
    # Only who may edit it.
    reader = await client_for(await make_user(role="reader"))
    assert (await reader.post(f"{url}/reviewed")).status_code == 403
    for bad in (0, -1, 3651):
        r = await boss.patch(f"{API}/collections/{general_id}", json={"review_interval_days": bad})
        assert r.status_code == 422


async def test_the_review_owner_can_read_the_document(
    ann: AsyncClient, make_user: MakeUser, client_for: ClientFor, general_id: str
) -> None:
    bob, blind = await make_user(role="reader"), await make_user(permissions=["sessions.use"])
    did = await dated(ann, general_id, None)
    url = f"{API}/documents/{did}"
    r = await ann.patch(url, json={"review_owner_id": str(bob.id)})
    assert r.status_code == 200 and r.json()["review_owner_name"] == bob.display_name
    refusals = [
        await ann.patch(url, json={"review_owner_id": who})
        for who in (str(blind.id), "00000000-0000-0000-0000-000000000001")
    ]
    assert all(r.status_code == 422 for r in refusals)
    assert refusals[0].json() == refusals[1].json()
    assert (await ann.patch(url, json={"review_owner_id": None})).status_code == 200
    mine = await dated(ann, general_id, None, visibility="personal")
    r = await ann.patch(f"{API}/documents/{mine}", json={"review_owner_id": str(bob.id)})
    assert r.status_code == 422


async def test_one_notice_a_week_before_and_one_on_the_day(
    ann: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    general_id: str,
    clock: FakeClock,
    db_session: AsyncSession,
) -> None:
    bob_user = await make_user("bob", role="reader")
    bob = await client_for(bob_user)
    date = day(clock, 8)
    did = await dated(ann, general_id, date, title="Runbook")
    url = f"{API}/documents/{did}"
    await ann.patch(url, json={"review_owner_id": str(bob_user.id)})
    touched = (await ann.get(url)).json()["updated_at"]
    now = clock.now()
    assert await notify_reviews(now) == 0
    assert await notify_reviews(now + timedelta(days=1)) == 1
    assert await notify_reviews(now + timedelta(days=2)) == 0
    soon = {"document_title": "Runbook", "stage": "soon", "review_by": date}
    assert await notices(bob) == [soon]
    assert await notify_reviews(now + timedelta(days=8)) == 1
    assert await notify_reviews(now + timedelta(days=9)) == 0
    assert await notices(bob) == [{**soon, "stage": "due"}, soon]
    assert await notices(ann) == []
    assert (await ann.get(url)).json()["updated_at"] == touched
    # Another date, another round; and the author when the owner cannot read it now.
    await ann.patch(url, json={"review_by": day(clock, 9), "visibility": "personal"})
    assert await notices(bob) == [{}, {}]
    assert await notify_reviews(now + timedelta(days=9)) == 1
    assert [n["stage"] for n in await notices(ann)] == ["due"]
    assert len(await notices(bob)) == 2
    # Nobody hears of a deleted document.
    await ann.patch(url, json={"review_by": day(clock, 1)})
    assert (await ann.delete(url)).status_code == 204
    assert await notify_reviews(now + timedelta(days=30)) == 0
    n = await db_session.execute(text("SELECT count(*) FROM notifications"))
    assert n.scalar_one() == 3


async def test_sources_carry_the_review_state(
    ann: AsyncClient,
    general_id: str,
    clock: FakeClock,
    fake_provider: FakeProvider,
    fake_embedder: Any,
) -> None:
    did = await dated(ann, general_id, None, text=KERBEROS, title="Runbook")
    reviewed = (await ann.post(f"{API}/documents/{did}/reviewed")).json()["last_reviewed_at"]
    await ann.patch(f"{API}/documents/{did}", json={"review_by": day(clock, -1)})
    sid = await new_session(ann)
    await ann.put(f"{API}/sessions/{sid}/sources/{did}", json={"state": "pinned"})
    fake_provider.deltas = ["Per the runbook [S1]."]
    done = (await ask(ann, sid, "kerberoasting detection"))[-1][1]
    mid = await assistant_id(ann, sid)
    messages = (await ann.get(f"{API}/sessions/{sid}/messages")).json()["items"]
    context = (await ann.get(f"{API}/sessions/{sid}/messages/{mid}/context")).json()

    async def places() -> list[dict[str, Any]]:
        return list((await ann.get(f"{API}/sessions/{sid}/sources")).json()["items"])

    for source in (
        done["citations"][0],
        messages[-1]["citations"][0],
        context["items"][0],
        (await places())[0],
    ):
        assert source["review_overdue"] is True, source
        assert source["last_reviewed_at"][:19] == reviewed[:19], source
    # It is the state now, not when the answer was written.
    await ann.patch(f"{API}/documents/{did}", json={"review_by": None})
    assert (await places())[0]["review_overdue"] is False
