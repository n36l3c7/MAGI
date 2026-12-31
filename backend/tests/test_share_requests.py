"""Review before sharing: a reviewer reads one version, while it waits, and nothing else."""

import asyncio
import uuid
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import instance_settings
from magi.casper.models import InstanceSetting
from tests.conftest import DEFAULT_PASSWORD, ClientFor, MakeUser
from tests.helpers import (
    audit_events,
    settings_patch,
)
from tests.matrix_helpers import shape
from tests.test_search import make_doc

pytestmark = pytest.mark.integration

API = "/api/v1"
TITLE = "SHAREREQTITLE"
SECRET = "SHAREREQBODY"  # noqa: S105


@pytest.fixture
async def ann(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    return await client_for(await make_user("ann", role="editor"))


@pytest.fixture
async def boss(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    c = await client_for(await make_user("boss", role="admin"))
    r = await c.patch(f"{API}/settings", json=settings_patch({"sharing_review_required": True}))
    assert r.status_code == 200, r.text
    return c


def code(r: Any) -> str:
    return str(r.json()["detail"]["code"])


async def submit(c: AsyncClient, general_id: str, note: str = "please") -> tuple[str, str]:
    did = await make_doc(c, general_id, f"{SECRET} v1", title=TITLE, visibility="personal")
    r = await c.post(f"{API}/documents/{did}/share-requests", json={"note": note})
    assert r.status_code == 201, r.text
    return did, f"{API}/share-requests/{r.json()['id']}"


async def audited(db: AsyncSession, prefix: str = "share_request.") -> list[str]:
    return [e.action for e in await audit_events(db) if e.action.startswith(prefix)]


async def test_asked_read_approved(
    ann: AsyncClient, boss: AsyncClient, general_id: str, db_session: AsyncSession
) -> None:
    did, url = await submit(ann, general_id)
    mine = (await ann.get(f"{API}/documents/{did}")).json()
    assert mine["pending_share_request_id"] == url.rsplit("/", 1)[1]
    # The queue and the notification say who asks, not what the document is.
    queue = await boss.get(f"{API}/share-requests", params={"status": "pending"})
    item = queue.json()["items"][0]
    assert item["requested_by_name"] and item["note"] == "please" and item["can_decide"]
    assert item["document_id"] is None and item["document_title"] is None
    assert TITLE not in queue.text and did not in queue.text
    notes = await boss.get(f"{API}/notifications")
    note = notes.json()["items"][0]
    assert note["kind"] == "share_request.created" and TITLE not in notes.text
    assert note["link"] == {"type": "share_request", "id": item["id"]}
    assert "share_request.viewed" not in await audited(db_session)

    seen = (await boss.get(url)).json()
    assert seen["document"]["content"] == f"{SECRET} v1" and seen["document"]["title"] == TITLE
    assert seen["document"]["collection_id"] == general_id and seen["document"]["tlp"] == "amber"
    assert seen["version_changed"] is False
    await boss.get(url)
    assert (await audited(db_session)).count("share_request.viewed") == 2
    # The author reading their own request is no disclosure.
    assert (await ann.get(url)).json()["document"]["title"] == TITLE
    assert (await audited(db_session)).count("share_request.viewed") == 2

    r = await boss.post(f"{url}/approve")
    assert r.status_code == 200 and r.json()["status"] == "approved"
    after = (await boss.get(f"{API}/documents/{did}")).json()
    assert after["visibility"] == "shared" and after["pending_share_request_id"] is None
    for field in ("tlp", "collection_id", "allowed_providers", "current_version"):
        assert after[field] == mine[field]
    # Closed: the request itself is not the reviewer's to read any more.
    assert (await boss.get(url)).status_code == 404
    decided = (await ann.get(f"{API}/notifications")).json()["items"][0]
    assert decided["kind"] == "share_request.decided"
    assert decided["params"]["status"] == "approved"
    assert decided["params"]["document_title"] == TITLE
    assert (await ann.get(url)).json()["decided_by_name"]
    changed = await audit_events(db_session, "document.visibility_changed")
    assert changed[-1].details["to"] == "shared" and changed[-1].actor_username == "boss"


async def test_nothing_else_opens_to_the_reviewer(
    ann: AsyncClient, boss: AsyncClient, general_id: str, fake_embedder: Any
) -> None:
    did, url = await submit(ann, general_id)
    await ann.post(f"{API}/documents/{did}/comments", json={"body": f"{SECRET} comment"})
    await ann.put(f"{API}/documents/{did}/content", json={"content": f"{SECRET} v2"})
    other = await make_doc(ann, general_id, "x", title="OTHERTITLE", visibility="personal")
    for path in ("", "/versions", "/versions/1", "/original", "/entities", "/comments"):
        r = await boss.get(f"{API}/documents/{did}{path}")
        ghost = await boss.get(f"{API}/documents/{uuid.uuid4()}{path}")
        assert r.status_code == 404 and shape(r) == shape(ghost), path
    for path in ("/documents", "/collections", "/documents/review-counts", "/audit"):
        body = (await boss.get(API + path)).text
        assert TITLE not in body and did not in body and other not in body, path
    colls = (await boss.get(f"{API}/collections")).json()["items"]
    assert all(c["document_count"] == 0 for c in colls)
    r = await boss.post(f"{API}/search", json={"query": SECRET, "group_by_document": True})
    assert r.json()["items"] == []
    r = await boss.patch(f"{API}/documents/{did}", json={"visibility": "shared"})
    assert r.status_code == 404
    # The request shows the submitted version, not the newer one, and no comment.
    seen = await boss.get(url)
    assert f"{SECRET} v1" in seen.text and f"{SECRET} v2" not in seen.text
    assert f"{SECRET} comment" not in seen.text and "OTHERTITLE" not in seen.text


async def test_a_changed_version_is_not_approved(
    ann: AsyncClient, boss: AsyncClient, general_id: str
) -> None:
    did, url = await submit(ann, general_id)
    await ann.put(f"{API}/documents/{did}/content", json={"content": "something else"})
    r = await boss.post(f"{url}/approve")
    assert r.status_code == 409 and code(r) == "version_changed"
    still = (await boss.get(url)).json()
    assert still["status"] == "pending" and still["version_changed"] is True
    assert (await ann.get(f"{API}/documents/{did}")).json()["visibility"] == "personal"
    # The author takes it back and asks again.
    again = f"{API}/documents/{did}/share-requests"
    r = await ann.post(again, json={})
    assert r.status_code == 409 and code(r) == "share_request_pending"
    assert (await ann.post(f"{url}/withdraw")).json()["status"] == "withdrawn"
    r = await ann.post(again, json={})
    assert r.status_code == 201 and r.json()["version_number"] == 2


CHANGES: dict[str, dict[str, Any]] = {
    "title": {"title": "LATERTITLE"},
    "tlp": {"tlp": "red"},
    "tags": {"tags": ["latertag"]},
    "doc_type": {"doc_type": "incident_report"},
    "providers": {"allowed_providers": []},
    "collection": {},
}


@pytest.mark.parametrize("what", CHANGES)
async def test_the_reviewer_sees_and_approves_only_what_was_submitted(
    what: str, ann: AsyncClient, boss: AsyncClient, general_id: str
) -> None:
    did, url = await submit(ann, general_id)
    first = (await boss.get(url)).json()
    assert first["metadata_changed"] is False
    change = CHANGES[what]
    if what == "collection":
        r = await boss.post(
            f"{API}/collections", json={"name": "Elsewhere", "allowed_providers": ["local"]}
        )
        assert r.status_code == 201, r.text
        change = {"collection_id": r.json()["id"]}
    doc = f"{API}/documents/{did}"
    r = await ann.patch(doc, json=change)
    assert r.status_code == 200, r.text
    # What the document became since is not shown: only that it changed.
    seen = await boss.get(url)
    assert seen.json()["document"] == first["document"]
    assert seen.json()["metadata_changed"] is True and seen.json()["version_changed"] is False
    for later in ("LATERTITLE", "latertag", "Elsewhere"):
        assert later not in seen.text
    queue = (await boss.get(f"{API}/share-requests")).json()["items"][0]
    assert queue["metadata_changed"] is True and queue["document_title"] is None
    r = await boss.post(f"{url}/approve")
    assert r.status_code == 409 and code(r) == "metadata_changed"
    assert (await ann.get(doc)).json()["visibility"] == "personal"
    assert (await boss.get(url)).json()["status"] == "pending"
    # Withdrawn and asked again, as it is now.
    r = await ann.post(f"{url}/withdraw")
    assert r.status_code == 200 and r.json()["metadata_changed"] is False
    again = (await ann.post(f"{doc}/share-requests", json={})).json()
    assert again["metadata_changed"] is False
    r = await boss.post(f"{API}/share-requests/{again['id']}/approve")
    assert r.status_code == 200


async def test_the_reviewer_knows_what_else_opens(
    ann: AsyncClient, boss: AsyncClient, make_user: MakeUser, client_for: ClientFor, general_id: str
) -> None:
    _, url = await submit(ann, general_id)
    plain = (await boss.get(url)).json()
    keys = ("text_modified", "has_original", "earlier_versions", "comments_becoming_visible")
    assert [plain[k] for k in keys] == [False, False, 0, 0]

    r = await ann.post(
        f"{API}/documents/import",
        files={"file": ("n.md", b"# N\n\nfirst", "text/markdown")},
        data={"collection_id": general_id},
    )
    assert r.status_code == 201, r.text
    doc = f"{API}/documents/{r.json()['id']}"
    for text in ("second", "third"):
        assert (await ann.put(f"{doc}/content", json={"content": text})).status_code == 200
    # Once shared, commented by somebody else, and personal again with a private note.
    await boss.patch(f"{API}/settings", json=settings_patch({"sharing_review_required": False}))
    await ann.patch(doc, json={"visibility": "shared"})
    peer = await client_for(await make_user(role="reader"))
    for _ in range(2):
        assert (await peer.post(f"{doc}/comments", json={"body": "hi"})).status_code == 201
    gone = (await peer.post(f"{doc}/comments", json={"body": "oops"})).json()["id"]
    assert (await peer.delete(f"{API}/comments/{gone}")).status_code == 204
    await ann.patch(doc, json={"visibility": "personal"})
    assert (await ann.post(f"{doc}/comments", json={"body": "note"})).status_code == 201
    await boss.patch(f"{API}/settings", json=settings_patch({"sharing_review_required": True}))
    asked = (await ann.post(f"{doc}/share-requests", json={})).json()["id"]
    seen = (await boss.get(f"{API}/share-requests/{asked}")).json()
    assert [seen[k] for k in keys] == [True, True, 2, 2]
    # And that is what opens.
    assert (await boss.post(f"{API}/share-requests/{asked}/approve")).status_code == 200
    assert (await peer.get(doc)).json()["comment_count"] == 2
    assert (await peer.get(f"{doc}/versions/1")).status_code == 200


@pytest.mark.parametrize("how", ["demoted", "deactivated"])
async def test_who_asked_must_still_be_able_to_share(
    how: str,
    make_user: MakeUser,
    client_for: ClientFor,
    boss: AsyncClient,
    general_id: str,
) -> None:
    user = await make_user("eve", role="editor")
    eve = await client_for(user)
    did, url = await submit(eve, general_id)
    roles = {r["name"]: r["id"] for r in (await boss.get(f"{API}/roles")).json()["items"]}
    change = {"role_id": roles["reader"]} if how == "demoted" else {"is_active": False}
    r = await boss.patch(f"{API}/users/{user.id}", json=change)
    assert r.status_code == 200, r.text
    r = await boss.post(f"{url}/approve")
    assert r.status_code == 409 and code(r) == "requester_cannot_share"
    assert (await boss.get(url)).json()["status"] == "pending"
    assert (await boss.get(f"{API}/documents/{did}")).status_code == 404
    assert (await boss.post(f"{url}/reject", json={"note": "left"})).status_code == 200


@pytest.mark.parametrize("how", ["put", "reset"])
async def test_no_more_reviews_ends_every_request(
    how: str, ann: AsyncClient, boss: AsyncClient, general_id: str, db_session: AsyncSession
) -> None:
    asked = [await submit(ann, general_id) for _ in range(2)]
    setting = f"{API}/settings"
    if how == "put":
        r = await boss.patch(setting, json={"settings": {"sharing_review_required": False}})
    else:
        r = await boss.post(f"{setting}/sharing_review_required/reset")
    assert r.is_success, r.text
    for did, url in asked:
        for r in (await boss.get(url), await boss.post(f"{url}/approve")):
            assert r.status_code == 404
        mine = (await ann.get(url)).json()
        assert mine["status"] == "withdrawn" and "no longer needs a review" in mine["decision_note"]
        doc = (await ann.get(f"{API}/documents/{did}")).json()
        assert doc["visibility"] == "personal" and doc["pending_share_request_id"] is None
    notes = (await ann.get(f"{API}/notifications")).json()["items"]
    assert [(n["kind"], n["params"]["status"]) for n in notes] == [
        ("share_request.decided", "withdrawn")
    ] * 2
    assert (await audited(db_session)).count("share_request.withdrawn") == 2
    # Needed again: the old ones stay closed, and turning it on closes nothing.
    await boss.patch(setting, json={"settings": {"sharing_review_required": True}})
    assert (await boss.get(f"{API}/share-requests")).json()["total"] == 0
    _, url = await submit(ann, general_id)
    await boss.patch(setting, json={"settings": {"sharing_review_required": True}})
    assert (await boss.get(url)).status_code == 200


async def test_a_request_left_pending_without_reviews_opens_to_nobody(
    ann: AsyncClient, boss: AsyncClient, general_id: str, db_session: AsyncSession
) -> None:
    """The setting went off without closing it (the environment changed at a restart)."""
    did, url = await submit(ann, general_id)
    await db_session.execute(
        delete(InstanceSetting).where(InstanceSetting.key == "sharing_review_required")
    )
    await db_session.commit()
    await instance_settings.load(db_session)
    for r in (
        await boss.get(url),
        await boss.post(f"{url}/approve"),
        await boss.post(f"{url}/reject", json={"note": "x"}),
    ):
        assert r.status_code == 404
    assert (await boss.get(f"{API}/share-requests")).json()["total"] == 0
    note = (await boss.get(f"{API}/notifications")).json()["items"][0]
    assert note["params"] == {} and note["link"] is None
    assert (await ann.get(url)).json()["status"] == "pending"
    assert (await ann.patch(f"{API}/documents/{did}", json={"visibility": "shared"})).is_success
    assert (await ann.get(url)).json()["status"] == "withdrawn"


@pytest.mark.parametrize("end", ["reject", "withdraw", "delete", "direct"])
async def test_every_ending_closes_the_reviewers_access(
    end: str, ann: AsyncClient, boss: AsyncClient, general_id: str, db_session: AsyncSession
) -> None:
    did, url = await submit(ann, general_id)
    doc = f"{API}/documents/{did}"
    assert (await boss.get(url)).status_code == 200
    if end == "reject":
        assert (await boss.post(f"{url}/reject", json={})).status_code == 422
        r = await boss.post(f"{url}/reject", json={"note": "names a customer"})
        assert r.status_code == 200 and r.json()["document_title"] is None
        assert TITLE not in r.text and did not in r.text
        assert (await ann.get(url)).json()["decision_note"] == "names a customer"
    elif end == "withdraw":
        assert (await ann.post(f"{url}/withdraw")).status_code == 200
        r = await ann.post(f"{url}/withdraw")
        assert r.status_code == 409 and code(r) == "share_request_closed"
    elif end == "delete":
        assert (await ann.delete(doc)).status_code == 204
        # Restoring the document does not bring the request back.
        assert (await ann.post(f"{doc}/restore")).status_code == 200
    else:
        await boss.patch(f"{API}/settings", json=settings_patch({"sharing_review_required": False}))
        for visibility in ("shared", "personal"):
            assert (await ann.patch(doc, json={"visibility": visibility})).status_code == 200
    gone = await boss.get(url)
    assert gone.status_code == 404
    assert shape(gone) == shape(await boss.get(f"{API}/share-requests/{uuid.uuid4()}"))
    assert (await boss.get(f"{API}/share-requests")).json()["total"] == 0
    for action, body in (("approve", None), ("reject", {"note": "x"})):
        assert (await boss.post(f"{url}/{action}", json=body)).status_code == 404
    assert (await boss.get(doc)).status_code == 404
    note = (await boss.get(f"{API}/notifications")).json()["items"][-1]
    assert note["params"] == {} and note["link"] is None
    assert len(await audited(db_session)) == 3


async def test_nobody_decides_their_own_request(
    make_user: MakeUser, client_for: ClientFor, boss: AsyncClient, general_id: str
) -> None:
    _, url = await submit(boss, general_id)
    for action, body in (("approve", None), ("reject", {"note": "x"})):
        r = await boss.post(f"{url}/{action}", json=body)
        assert r.status_code == 403 and code(r) == "own_share_request"
    assert (await boss.get(url)).json()["can_decide"] is False
    second = await client_for(await make_user(role="admin"))
    assert (await second.post(f"{url}/approve")).status_code == 200


async def test_who_does_not_review_sees_only_their_own(
    ann: AsyncClient,
    boss: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    general_id: str,
) -> None:
    did, url = await submit(ann, general_id)
    peer = await client_for(await make_user(role="editor"))
    assert (await peer.get(f"{API}/share-requests")).json()["total"] == 0
    assert (await peer.get(url)).status_code == 404
    assert (await peer.post(f"{url}/withdraw")).status_code == 404
    assert (await boss.post(f"{url}/withdraw")).status_code == 404
    assert (await peer.post(f"{url}/approve")).status_code == 403
    r = await peer.post(f"{API}/documents/{did}/share-requests", json={})
    assert r.status_code == 404
    assert (await peer.get(f"{API}/notifications")).json()["total"] == 0


async def test_no_direct_way_around_the_review(
    ann: AsyncClient, boss: AsyncClient, general_id: str, db_session: AsyncSession
) -> None:
    async def attempts(c: AsyncClient) -> list[Any]:
        did = await make_doc(c, general_id, "x", visibility="personal")
        body = {"title": "D", "collection_id": general_id, "content": "x", "visibility": "shared"}
        return [
            await c.patch(f"{API}/documents/{did}", json={"visibility": "shared"}),
            await c.post(f"{API}/documents", json=body),
            await c.post(
                f"{API}/documents/import",
                files={"file": ("n.md", b"# N", "text/markdown")},
                data={"collection_id": general_id, "visibility": "shared"},
            ),
        ]

    for r in await attempts(ann):
        assert r.status_code == 403 and code(r) == "sharing_review_required"
    assert (await boss.get(f"{API}/documents")).json()["total"] == 0
    # Who could decide a request shares their own documents: allowed and in the log.
    assert all(r.is_success for r in await attempts(boss))
    assert await audit_events(db_session, "document.visibility_changed")
    # Not through a key: it never carries the permission.
    key = await boss.post(
        f"{API}/api-keys",
        json={"name": "k", "expires_in_days": 5, "current_password": DEFAULT_PASSWORD},
    )
    headers = {"Authorization": f"Bearer {key.json()['key']}"}
    body = {"title": "D", "collection_id": general_id, "content": "x", "visibility": "shared"}
    r = await boss.post(f"{API}/documents", json=body, headers=headers)
    assert r.status_code == 403 and code(r) == "sharing_review_required"
    # Switched off: as it always was.
    await boss.patch(f"{API}/settings", json=settings_patch({"sharing_review_required": False}))
    assert all(r.is_success for r in await attempts(ann))
    did = await make_doc(ann, general_id, "x", visibility="personal")
    r = await ann.post(f"{API}/documents/{did}/share-requests", json={})
    assert r.status_code == 409 and code(r) == "sharing_review_not_required"


async def test_everybody_is_told_whether_sharing_needs_a_review(
    ann: AsyncClient, boss: AsyncClient
) -> None:
    for required in (True, False):
        await boss.patch(
            f"{API}/settings", json=settings_patch({"sharing_review_required": required})
        )
        for c in (ann, boss):
            me = (await c.get(f"{API}/auth/me")).json()
            assert me["sharing_review_required"] is required


async def test_a_shared_document_needs_no_request(
    ann: AsyncClient, boss: AsyncClient, general_id: str
) -> None:
    did = await make_doc(boss, general_id, "x", visibility="shared")
    r = await ann.post(f"{API}/documents/{did}/share-requests", json={})
    assert r.status_code == 403
    r = await boss.post(f"{API}/documents/{did}/share-requests", json={})
    assert r.status_code == 409 and code(r) == "already_shared"


async def test_approval_and_edit_at_the_same_time(
    ann: AsyncClient, boss: AsyncClient, general_id: str
) -> None:
    """Whatever the order, a version nobody reviewed is never shared by the approval."""
    for _ in range(4):
        did, url = await submit(ann, general_id)
        approved, saved = await asyncio.gather(
            boss.post(f"{url}/approve"),
            ann.put(f"{API}/documents/{did}/content", json={"content": "late change"}),
        )
        assert saved.status_code == 200
        now = (await ann.get(f"{API}/documents/{did}")).json()
        if approved.status_code == 409:
            assert code(approved) == "version_changed" and now["visibility"] == "personal"
        else:
            # Approved first: the author then edited a shared document.
            assert approved.status_code == 200 and now["visibility"] == "shared"
