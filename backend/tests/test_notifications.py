"""In-app notifications: who gets which, never the actor, switches, deduplication, the
routes, read-time redaction (rules 1 and 6) and retention."""

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar import health
from magi.balthasar.models import ProviderRow
from magi.balthasar.provider_config import resolve
from magi.balthasar.types import ProviderHealth
from magi.casper import notify
from magi.casper.models import User
from magi.casper.permissions import EDITOR_PERMISSIONS
from magi.melchior import evaluation, indexer
from tests.conftest import ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.test_orchestrator_api import KERBEROS, ask, new_session, shared_doc

pytestmark = pytest.mark.integration

API = "/api/v1"
NOTES = f"{API}/notifications"
TITLE = "Secret Session Title"
DOC_TITLE = "Secret Doc Title"
ALL_KINDS = {
    "session.invited",
    "session.level_changed",
    "document.changed",
    "document.index_failed",
    "feedback.received",
    "provider.down",
    "provider.model_without_tools",
    "evaluation.run_finished",
    "budget.warning",
    "api_key.expiring",
    "comment.mention",
    "comment.reply",
    "comment.on_my_document",
    "share_request.created",
    "share_request.decided",
    "document.review_due",
    "session.owner_changed",
    "run.confirmation_wanted",
    "run.answer_wanted",
    "run.finished",
    "user_restore.requested",
    "user_restore.decided",
    "user_restore.rule_changed",
}
# Everything is on.
DEFAULTS = {**dict.fromkeys(ALL_KINDS, True), "session.team_shared": True}


async def rows(db: AsyncSession, user: User | None = None) -> list[dict[str, Any]]:
    """Raw rows of the table (optionally of one user), oldest first."""
    sql = "SELECT * FROM notifications"
    params: dict[str, Any] = {}
    if user is not None:
        sql += " WHERE user_id = :u"
        params["u"] = user.id
    found = (await db.execute(text(sql + " ORDER BY created_at, id"), params)).mappings().all()
    await db.commit()
    return [dict(r) for r in found]


async def kinds(db: AsyncSession, user: User) -> list[str]:
    return [r["kind"] for r in await rows(db, user)]


async def items(c: AsyncClient, **params: Any) -> dict[str, Any]:
    r = await c.get(NOTES, params=params)
    assert r.status_code == 200, r.text
    return dict(r.json())


async def titled_session(c: AsyncClient) -> str:
    sid = await new_session(c)
    r = await c.patch(f"{API}/sessions/{sid}", json={"title": TITLE})
    assert r.status_code == 200, r.text
    return sid


def no_text_stored(found: list[dict[str, Any]]) -> None:
    """Rows hold kinds, ids and scalars: never a title or any text."""
    flat = str(found)
    for forbidden in (TITLE, DOC_TITLE, "Kerberoasting", "kerberoasting", "ANSWERTEXT"):
        assert forbidden not in flat


class People:
    def __init__(self) -> None:
        self.users: dict[str, User] = {}
        self.clients: dict[str, AsyncClient] = {}

    def __getitem__(self, name: str) -> AsyncClient:
        return self.clients[name]


@pytest.fixture
async def p(make_user: MakeUser, client_for: ClientFor, fake_embedder: Any) -> People:
    people = People()
    for name, kwargs in (
        ("alice", {"role": "editor"}),
        ("bob", {"role": "editor"}),
        ("carol", {"role": "editor"}),
        ("boss", {"role": "admin"}),
        ("boss2", {"role": "admin"}),
        ("narrow", {"permissions": ["sessions.use"]}),
    ):
        user = await make_user(name, **kwargs)
        people.users[name] = user
        people.clients[name] = await client_for(user)
    return people


# --- sessions ------------------------------------------------------------------------


async def test_invite_and_level_change(
    p: People, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    alice, bob = p.users["alice"], p.users["bob"]
    sid = await titled_session(p["alice"])
    r = await p["alice"].put(f"{API}/sessions/{sid}/members/{bob.id}", json={"level": "read"})
    assert r.status_code == 200, r.text
    assert await kinds(db_session, bob) == ["session.invited"]
    assert await kinds(db_session, alice) == []
    (row,) = await rows(db_session, bob)
    assert row["actor_id"] == alice.id and str(row["session_id"]) == sid
    assert row["data"] == {"level": "read"}
    # Same level again: nothing new.
    await p["alice"].put(f"{API}/sessions/{sid}/members/{bob.id}", json={"level": "read"})
    assert await kinds(db_session, bob) == ["session.invited"]
    await p["alice"].put(f"{API}/sessions/{sid}/members/{bob.id}", json={"level": "write"})
    assert await kinds(db_session, bob) == ["session.invited", "session.level_changed"]
    assert (await rows(db_session, bob))[1]["data"] == {"level": "write"}

    listed = await items(p["bob"])
    assert listed["total"] == 2 and listed["unread"] == 2
    newest = listed["items"][0]
    assert newest["kind"] == "session.level_changed" and newest["read_at"] is None
    assert newest["params"] == {"session_title": TITLE, "actor_name": "Test User", "level": "write"}
    assert newest["link"] == {"type": "session", "id": sid}
    no_text_stored(await rows(db_session))

    # Removed from the session: the title and the link are gone at read time.
    assert (await p["alice"].delete(f"{API}/sessions/{sid}/members/{bob.id}")).status_code == 204
    for item in (await items(p["bob"]))["items"]:
        assert item["params"] == {} and item["link"] is None


async def test_sharing_with_the_team_invites_everybody_who_can_open_it(
    p: People,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    make_user: MakeUser,
    client_for: ClientFor,
) -> None:
    alice, bob, carol = (p.users[n] for n in ("alice", "bob", "carol"))
    # Not invited: the owner, a named member, someone who may not use sessions, a
    # deactivated account, and whoever switched one of the two switches off.
    blocked = await make_user("blocked", permissions=["documents.read_shared"])
    p.clients["blocked"] = await client_for(blocked)
    await make_user("gone", is_active=False)
    for name, kind in (("carol", "session.team_shared"), ("narrow", "session.invited")):
        r = await p[name].patch(f"{NOTES}/preferences", json={kind: False})
        assert r.status_code == 200 and r.json()[kind] is False
    sid = await titled_session(p["alice"])
    boss = p.users["boss"]
    r = await p["alice"].put(f"{API}/sessions/{sid}/members/{boss.id}", json={"level": "read"})
    assert r.status_code == 200, r.text
    before = {r["id"] for r in await rows(db_session)}

    r = await p["alice"].patch(f"{API}/sessions/{sid}", json={"team_access": "read"})
    assert r.status_code == 200, r.text
    added = [r for r in await rows(db_session) if r["id"] not in before]
    everybody = {bob.id, p.users["boss2"].id}
    assert len(added) == 2 and {x["user_id"] for x in added} == everybody
    assert {x["kind"] for x in added} == {"session.invited"}
    assert added[0]["data"] == {"level": "read", "scope": "team"}
    assert added[0]["actor_id"] == alice.id
    assert await rows(db_session, carol) == [] and await rows(db_session, blocked) == []
    no_text_stored(added)
    (shown,) = (await items(p["bob"]))["items"]
    assert shown["params"] == {
        "session_title": TITLE,
        "actor_name": alice.display_name,
        "level": "read",
        "scope": "team",
    }
    # Another level, or closing and opening again while unread: nothing new.
    for access in ("write", "none", "read"):
        r = await p["alice"].patch(f"{API}/sessions/{sid}", json={"team_access": access})
        assert r.status_code == 200, r.text
    assert len(await rows(db_session)) == len(before) + 2
    # Closed again: the notification shows nothing.
    await p["alice"].patch(f"{API}/sessions/{sid}", json={"team_access": "none"})
    (shown,) = (await items(p["bob"]))["items"]
    assert shown["params"] == {} and shown["link"] is None


async def test_preferences_suppress_and_validate(
    p: People, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    bob = p.users["bob"]
    r = await p["bob"].get(f"{NOTES}/preferences")
    assert r.status_code == 200 and r.json() == DEFAULTS
    r = await p["bob"].patch(f"{NOTES}/preferences", json={"session.invited": False})
    assert r.status_code == 200
    assert r.json() == {**DEFAULTS, "session.invited": False}
    # Full map, and an unknown kind changes nothing.
    full = {**DEFAULTS, "session.invited": False, "provider.down": False}
    assert (await p["bob"].patch(f"{NOTES}/preferences", json=full)).json() == full
    r = await p["bob"].patch(f"{NOTES}/preferences", json={"session.invited": True, "spam": True})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "unknown_kind"
    assert (await p["bob"].get(f"{NOTES}/preferences")).json() == full
    r = await p["bob"].patch(f"{NOTES}/preferences", json={"session.invited": "maybe"})
    assert r.status_code == 422
    # Another user's switches are their own.
    assert (await p["alice"].get(f"{NOTES}/preferences")).json() == DEFAULTS

    sid = await titled_session(p["alice"])
    await p["alice"].put(f"{API}/sessions/{sid}/members/{bob.id}", json={"level": "read"})
    assert await kinds(db_session, bob) == []
    # Level changes are still on.
    await p["alice"].put(f"{API}/sessions/{sid}/members/{bob.id}", json={"level": "write"})
    assert await kinds(db_session, bob) == ["session.level_changed"]


# --- routes --------------------------------------------------------------------------


async def test_read_read_all_delete_and_ownership(
    p: People, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    bob = p.users["bob"]
    sids = [await titled_session(p["alice"]) for _ in range(3)]
    for sid in sids:
        await p["alice"].put(f"{API}/sessions/{sid}/members/{bob.id}", json={"level": "read"})
    listed = await items(p["bob"])
    assert listed["total"] == 3 and listed["unread"] == 3
    first, second, third = (i["id"] for i in listed["items"])

    # Someone else's notification: the 404 of an unknown one, and nothing changes.
    for c in (p["alice"], p["boss"]):
        assert (await c.post(f"{NOTES}/{first}/read")).status_code == 404
        assert (await c.delete(f"{NOTES}/{first}")).status_code == 404
        assert (await items(c))["total"] == 0
    r = await p["alice"].post(f"{NOTES}/{uuid.uuid4()}/read")
    assert r.status_code == 404 and r.json()["detail"]["code"] == "notification_not_found"
    assert (await items(p["bob"]))["unread"] == 3

    assert (await p["bob"].post(f"{NOTES}/{first}/read")).status_code == 204
    read_at = (await items(p["bob"]))["items"][0]["read_at"]
    assert read_at is not None
    # Reading again keeps the first time.
    assert (await p["bob"].post(f"{NOTES}/{first}/read")).status_code == 204
    assert (await items(p["bob"]))["items"][0]["read_at"] == read_at
    only_unread = await items(p["bob"], unread="true")
    assert [i["id"] for i in only_unread["items"]] == [second, third]
    assert only_unread["total"] == 2 and only_unread["unread"] == 2
    # ``unread`` is the caller's whole count, whatever the page.
    paged = await items(p["bob"], limit=1, offset=2)
    assert len(paged["items"]) == 1 and paged["total"] == 3 and paged["unread"] == 2

    assert (await p["bob"].post(f"{NOTES}/read-all")).status_code == 204
    assert (await items(p["bob"]))["unread"] == 0
    assert (await p["bob"].delete(f"{NOTES}/{second}")).status_code == 204
    assert (await p["bob"].delete(f"{NOTES}/{second}")).status_code == 404
    assert [i["id"] for i in (await items(p["bob"]))["items"]] == [first, third]
    r = await p["bob"].get(NOTES, params={"limit": 101})
    assert r.status_code == 422


async def test_notifications_need_a_full_login(api_client: AsyncClient) -> None:
    assert (await api_client.get(NOTES)).status_code == 401
    assert (await api_client.get(f"{NOTES}/preferences")).status_code == 401


# --- documents -----------------------------------------------------------------------


async def _cite(c: AsyncClient, fake: FakeProvider, sid: str, question: str) -> None:
    fake.deltas = ["ANSWERTEXT [S1]."]
    events = await ask(c, sid, question)
    assert events[-1][0] == "done"
    assert events[-1][1]["citations"], events[-1]


async def test_document_changed_to_pinners_and_citers_once(
    p: People, general_id: str, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    alice, bob, carol = p.users["alice"], p.users["bob"], p.users["carol"]
    doc = await shared_doc(p["carol"], general_id, KERBEROS, title=DOC_TITLE)
    # Alice's answer cites it; bob pinned it; carol (the editor) cites it herself.
    await _cite(p["alice"], fake_provider, await new_session(p["alice"]), "kerberoasting?")
    bob_sid = await new_session(p["bob"])
    r = await p["bob"].put(f"{API}/sessions/{bob_sid}/sources/{doc}", json={"state": "pinned"})
    assert r.status_code == 200, r.text
    await _cite(p["carol"], fake_provider, await new_session(p["carol"]), "kerberoasting?")

    async def edit(c: AsyncClient, n: int) -> None:
        r = await c.put(f"{API}/documents/{doc}/content", json={"content": f"{KERBEROS} v{n}"})
        assert r.status_code == 200 and r.json()["created"], r.text

    await edit(p["carol"], 2)
    assert await kinds(db_session, alice) == ["document.changed"]
    assert await kinds(db_session, bob) == ["document.changed"]
    assert await kinds(db_session, carol) == []  # the actor
    assert await kinds(db_session, p.users["boss"]) == []  # no relation to the document
    (row,) = await rows(db_session, alice)
    assert str(row["document_id"]) == doc and row["actor_id"] == carol.id

    # One unread per user and document: a second edit adds nothing.
    await edit(p["carol"], 3)
    assert await kinds(db_session, alice) == ["document.changed"]
    item = (await items(p["alice"]))["items"][0]
    assert item["params"] == {"document_title": DOC_TITLE, "actor_name": "Test User"}
    assert item["link"] == {"type": "document", "id": doc}
    assert (await p["alice"].post(f"{NOTES}/{item['id']}/read")).status_code == 204
    # Read: the next version is news again. Alice edits now: carol cited it, she hears.
    await edit(p["alice"], 4)
    assert await kinds(db_session, alice) == ["document.changed"]
    assert await kinds(db_session, carol) == ["document.changed"]
    await edit(p["carol"], 5)
    assert await kinds(db_session, alice) == ["document.changed", "document.changed"]
    no_text_stored(await rows(db_session))

    # The document turns personal: nothing to show any more, and no new notification.
    r = await p["carol"].patch(f"{API}/documents/{doc}", json={"visibility": "personal"})
    assert r.status_code == 200, r.text
    for entry in (await items(p["alice"]))["items"]:
        assert entry["params"] == {} and entry["link"] is None
    before = len(await rows(db_session))
    await edit(p["carol"], 6)
    assert len(await rows(db_session)) == before


async def test_document_changed_needs_read_shared(
    p: People, general_id: str, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    """A recipient whose role lost ``documents.read_shared`` is not told."""
    alice = p.users["alice"]
    doc = await shared_doc(p["carol"], general_id, KERBEROS, title=DOC_TITLE)
    await _cite(p["alice"], fake_provider, await new_session(p["alice"]), "kerberoasting?")
    narrow_role = await db_session.execute(
        text(
            "INSERT INTO roles (name, permissions) VALUES ('no-shared', ARRAY['sessions.use']) "
            "RETURNING id"
        )
    )
    await db_session.execute(
        text("UPDATE users SET role_id = :r WHERE id = :u"),
        {"r": narrow_role.scalar_one(), "u": alice.id},
    )
    await db_session.commit()
    r = await p["carol"].put(f"{API}/documents/{doc}/content", json={"content": "new text"})
    assert r.status_code == 200, r.text
    assert await kinds(db_session, alice) == []


async def test_index_failure_goes_to_the_author_once(
    p: People, general_id: str, db_session: AsyncSession
) -> None:
    carol = p.users["carol"]
    r = await p["carol"].post(
        f"{API}/documents",
        json={
            "title": DOC_TITLE,
            "collection_id": general_id,
            "content": "x",
            "visibility": "personal",
        },
    )
    assert r.status_code == 201, r.text
    doc = uuid.UUID(r.json()["id"])
    for _ in range(2):
        claim = await indexer.claim(db_session, doc)
        assert claim is not None
        await indexer._fail(db_session, claim, RuntimeError("boom"))
    assert await kinds(db_session, carol) == ["document.index_failed"]
    assert [r["user_id"] for r in await rows(db_session)] == [carol.id]
    item = (await items(p["carol"]))["items"][0]
    assert item["params"] == {"document_title": DOC_TITLE}
    assert item["link"] == {"type": "document", "id": str(doc)}
    # A personal document: nobody else could render it, even if it were theirs.
    assert (await items(p["boss"]))["total"] == 0
    no_text_stored(await rows(db_session))


# --- feedback ------------------------------------------------------------------------


async def test_feedback_to_the_owner_only_for_answers_they_may_read(
    p: People, general_id: str, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    alice, bob = p.users["alice"], p.users["bob"]
    team = await shared_doc(p["alice"], general_id, KERBEROS, title="Team")
    sid = await titled_session(p["alice"])
    await _cite(p["alice"], fake_provider, sid, "kerberoasting?")
    r = await p["alice"].put(f"{API}/sessions/{sid}/members/{bob.id}", json={"level": "write"})
    assert r.status_code == 200, r.text
    # Bob asks in alice's session with his own shared document.
    bobs = await shared_doc(p["bob"], general_id, KERBEROS + " BOBDOC", title="Bob")
    await p["alice"].put(f"{API}/sessions/{sid}/sources/{team}", json={"state": "excluded"})
    await p["alice"].put(f"{API}/sessions/{sid}/sources/{bobs}", json={"state": "pinned"})
    await _cite(p["bob"], fake_provider, sid, "bob asks about kerberoasting")
    msgs = (await p["alice"].get(f"{API}/sessions/{sid}/messages")).json()["items"]
    first, second = [m["id"] for m in msgs if m["role"] == "assistant"]

    def url(mid: str) -> str:
        return f"{API}/sessions/{sid}/messages/{mid}/feedback"

    # The owner's own feedback: nothing.
    assert (await p["alice"].put(url(first), json={"rating": "up"})).status_code == 200
    assert await kinds(db_session, alice) == []
    # Bob's: one, and changing it adds nothing.
    assert (await p["bob"].put(url(first), json={"rating": "down"})).status_code == 200
    assert (await p["bob"].put(url(first), json={"rating": "up"})).status_code == 200
    assert (await p["bob"].put(url(second), json={"rating": "up"})).status_code == 200
    assert await kinds(db_session, alice) == ["feedback.received", "feedback.received"]
    assert await kinds(db_session, bob) == ["session.invited"]
    listed = (await items(p["alice"]))["items"]
    by_message = {i["link"]["message_id"]: i for i in listed}
    assert set(by_message) == {first, second}
    assert by_message[first]["params"] == {"session_title": TITLE, "actor_name": "Test User"}
    no_text_stored(await rows(db_session))

    # Bob's document turns personal: his answer is now withheld from alice. The
    # notification keeps the session, not the answer nor who left the feedback.
    r = await p["bob"].patch(f"{API}/documents/{bobs}", json={"visibility": "personal"})
    assert r.status_code == 200, r.text
    msgs = (await p["alice"].get(f"{API}/sessions/{sid}/messages")).json()["items"]
    assert [m["redacted"] for m in msgs if m["role"] == "assistant"] == [False, True]
    listed = (await items(p["alice"]))["items"]
    hidden = [i for i in listed if "message_id" not in (i["link"] or {})]
    (entry,) = hidden
    assert entry["params"] == {"session_title": TITLE}
    assert entry["link"] == {"type": "session", "id": sid}
    # New feedback on an answer withheld from alice is not sent to her at all.
    before = await kinds(db_session, alice)
    assert (await p["bob"].delete(url(second))).status_code == 204
    assert (await p["bob"].put(url(second), json={"rating": "down"})).status_code == 200
    assert await kinds(db_session, alice) == before


# --- providers and evaluation --------------------------------------------------------


async def _record(
    db: AsyncSession, status: Literal["ok", "down"], actor: uuid.UUID | None = None
) -> None:
    row = (await db.execute(text("SELECT id FROM providers WHERE id = 'local'"))).scalar_one()
    provider = await db.get(ProviderRow, row, populate_existing=True)
    assert provider is not None
    await health.record(db, resolve(provider), ProviderHealth(status, "detail"), actor_id=actor)
    await db.commit()


async def test_provider_down_once_per_outage_to_managers(
    p: People, db_session: AsyncSession
) -> None:
    boss, boss2 = p.users["boss"], p.users["boss2"]
    await _record(db_session, "down", actor=boss.id)
    # Holders of providers.manage, not who ran the check, nobody else.
    assert await kinds(db_session, boss2) == ["provider.down"]
    assert await kinds(db_session, boss) == []
    assert {r["user_id"] for r in await rows(db_session)} == {boss2.id}
    # Still down: the same outage.
    await _record(db_session, "down")
    assert await kinds(db_session, boss2) == ["provider.down"]
    assert await kinds(db_session, boss) == []
    # Back up, then down while the first one is unread: still one.
    await _record(db_session, "ok")
    await _record(db_session, "down")
    assert await kinds(db_session, boss2) == ["provider.down"]
    assert await kinds(db_session, boss) == ["provider.down"]
    item = (await items(p["boss2"]))["items"][0]
    assert item["link"] == {"type": "provider", "id": "local"}
    assert set(item["params"]) == {"provider_name"}
    # Read, up, down: a new outage.
    await p["boss2"].post(f"{NOTES}/read-all")
    await _record(db_session, "ok")
    await _record(db_session, "down")
    assert await kinds(db_session, boss2) == ["provider.down", "provider.down"]


async def test_evaluation_run_finished_to_the_starter(
    p: People, db_session: AsyncSession, make_user: MakeUser, client_for: ClientFor
) -> None:
    manager = await make_user(
        "mgr", permissions=sorted(EDITOR_PERMISSIONS | {"evaluation.manage", "evaluation.read"})
    )
    c = await client_for(manager)
    r = await c.post(f"{API}/evaluation/cases", json={"question": "unrelated", "kind": "off_topic"})
    assert r.status_code == 201, r.text
    try:
        r = await c.post(f"{API}/evaluation/runs", json={"label": "nightly"})
        assert r.status_code == 202, r.text
        await evaluation.manager.join()
    finally:
        await evaluation.manager.shutdown()
    run_id = r.json()["id"]
    assert await kinds(db_session, manager) == ["evaluation.run_finished"]
    assert [x["user_id"] for x in await rows(db_session)] == [manager.id]
    item = (await items(c))["items"][0]
    assert item["params"] == {
        "run_label": "nightly",
        "status": "done",
        "outcome": "done",
        "cases": "1",
        "failed_cases": "0",
        "off_topic_rejection": "1.0",
    }
    assert item["link"] == {"type": "run", "id": run_id}
    # A run that failed says so, without figures.
    await db_session.execute(text("UPDATE eval_runs SET status = 'failed', metrics = NULL"))
    await db_session.commit()
    item = (await items(c))["items"][0]
    assert item["params"] == {
        "run_label": "nightly",
        "status": "failed",
        "outcome": "failed",
    }
    # Without evaluation.read any more, nothing to show.
    await db_session.execute(
        text("UPDATE roles SET permissions = ARRAY['sessions.use'] WHERE id = :r"),
        {"r": manager.role_id},
    )
    await db_session.commit()
    item = (await items(c))["items"][0]
    assert item["params"] == {} and item["link"] is None


# --- retention -----------------------------------------------------------------------


async def test_retention_keeps_500_dropping_oldest_read_first(
    p: People, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    bob = p.users["bob"]
    base = datetime(2026, 1, 1, tzinfo=UTC)
    await db_session.execute(
        text(
            "INSERT INTO notifications (user_id, kind, created_at, read_at, provider_id) "
            "SELECT :u, 'provider.down', CAST(:base AS timestamptz) + make_interval(secs => g), "
            "CASE WHEN g % 2 = 0 THEN CAST(:base AS timestamptz) + make_interval(secs => g) END, "
            "'p' || g "
            "FROM generate_series(1, 500) g"
        ),
        {"u": bob.id, "base": base},
    )
    await db_session.commit()
    sid = await titled_session(p["alice"])
    await p["alice"].put(f"{API}/sessions/{sid}/members/{bob.id}", json={"level": "read"})
    kept = await rows(db_session, bob)
    assert len(kept) == notify.MAX_PER_USER
    # The oldest read one went (g = 2); the oldest unread one (g = 1) stayed.
    providers = {r["provider_id"] for r in kept}
    assert "p2" not in providers and "p1" in providers and "p4" in providers
    assert kept[-1]["kind"] == "session.invited"
    # Other users are untouched.
    assert await rows(db_session, p.users["alice"]) == []


async def test_every_kind_renders_neutral_without_access(
    p: People, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    """Rows pointing at things the reader may not read render as a neutral line."""
    narrow = p.users["narrow"]
    alice = p.users["alice"]
    sid = await new_session(p["alice"])
    await db_session.execute(
        text(
            "INSERT INTO notifications (user_id, kind, session_id, provider_id, actor_id, "
            "created_at) VALUES "
            "(:u, 'session.invited', :s, NULL, :a, :t), "
            "(:u, 'feedback.received', :s, NULL, :a, :t + interval '1 second'), "
            "(:u, 'provider.down', NULL, 'local', NULL, :t + interval '2 second')"
        ),
        {"u": narrow.id, "s": sid, "a": alice.id, "t": datetime.now(UTC) - timedelta(hours=1)},
    )
    await db_session.commit()
    listed = await items(p["narrow"])
    assert listed["total"] == 3
    for item in listed["items"]:
        assert item["params"] == {} and item["link"] is None


# --- second read ---------------------------------------------------------------------


async def test_feedback_cycles_notify_once_per_answer_and_author(
    p: People, general_id: str, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    alice, bob = p.users["alice"], p.users["bob"]
    await shared_doc(p["alice"], general_id, KERBEROS, title="Team")
    sid = await titled_session(p["alice"])
    await _cite(p["alice"], fake_provider, sid, "kerberoasting?")
    await p["alice"].put(f"{API}/sessions/{sid}/members/{bob.id}", json={"level": "read"})
    msgs = (await p["alice"].get(f"{API}/sessions/{sid}/messages")).json()["items"]
    answer = next(m["id"] for m in msgs if m["role"] == "assistant")
    url = f"{API}/sessions/{sid}/messages/{answer}/feedback"
    for rating in ("up", "down", "up"):
        assert (await p["bob"].put(url, json={"rating": rating})).status_code == 200
        assert (await p["bob"].delete(url)).status_code == 204
        # Even once read, the same author on the same answer is not news again.
        await p["alice"].post(f"{NOTES}/read-all")
    assert await kinds(db_session, alice) == ["feedback.received"]


async def test_notifications_need_the_permission_to_read_the_target(
    p: People,
    general_id: str,
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    """Without ``sessions.use`` no session title; without a document read permission
    no document title, even for a session open to the team or a shared document."""
    sid = await titled_session(p["alice"])
    await p["alice"].patch(f"{API}/sessions/{sid}", json={"team_access": "read"})
    doc = await shared_doc(p["alice"], general_id, KERBEROS, title=DOC_TITLE)
    holder = await make_user("holder", permissions=["providers.manage"])
    control = await make_user("control", role="editor")
    for user in (holder, control):
        await db_session.execute(
            text(
                "INSERT INTO notifications (user_id, kind, session_id, document_id) VALUES "
                "(:u, 'session.invited', :s, NULL), (:u, 'document.changed', NULL, :d)"
            ),
            {"u": user.id, "s": sid, "d": doc},
        )
    await db_session.commit()
    seen = (await items(await client_for(holder)))["items"]
    assert len(seen) == 2 and all(i["params"] == {} and i["link"] is None for i in seen)
    shown = (await items(await client_for(control)))["items"]
    assert {i["link"]["type"] for i in shown} == {"session", "document"}


async def test_document_changed_not_for_personal_or_deleted_documents(
    p: People, general_id: str, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    doc = await shared_doc(p["carol"], general_id, KERBEROS, title=DOC_TITLE)
    await _cite(p["alice"], fake_provider, await new_session(p["alice"]), "kerberoasting?")
    carol = p.users["carol"]
    # Soft-deleted: the emitter sends nothing (the editor cannot edit it anyway).
    await db_session.execute(
        text("UPDATE documents SET deleted_at = now() WHERE id = :d"), {"d": doc}
    )
    await notify.document_changed(db_session, document_id=uuid.UUID(doc), actor_id=carol.id)
    await db_session.commit()
    assert await rows(db_session) == []
    # Personal again live: nothing either.
    await db_session.execute(
        text("UPDATE documents SET deleted_at = NULL, visibility = 'personal' WHERE id = :d"),
        {"d": doc},
    )
    await notify.document_changed(db_session, document_id=uuid.UUID(doc), actor_id=carol.id)
    await db_session.commit()
    assert await rows(db_session) == []
    # Control: shared and live, alice hears.
    await db_session.execute(
        text("UPDATE documents SET visibility = 'shared' WHERE id = :d"), {"d": doc}
    )
    await notify.document_changed(db_session, document_id=uuid.UUID(doc), actor_id=carol.id)
    await db_session.commit()
    assert await kinds(db_session, p.users["alice"]) == ["document.changed"]


@pytest.fixture
def broken_notify(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every emitter fails with a database error inside its savepoint."""

    async def fail(db: AsyncSession, *args: Any, **kwargs: Any) -> list[uuid.UUID]:
        await db.execute(text("SELECT 1 / 0"))
        return []

    monkeypatch.setattr(notify, "_emit", fail)


async def test_background_state_changes_survive_a_failing_notification(
    p: People,
    general_id: str,
    db_session: AsyncSession,
    make_user: MakeUser,
    client_for: ClientFor,
    broken_notify: None,
) -> None:
    # Indexer failure: the document is still marked in error.
    r = await p["carol"].post(
        f"{API}/documents",
        json={"title": "D", "collection_id": general_id, "content": "x"},
    )
    doc = uuid.UUID(r.json()["id"])
    claim = await indexer.claim(db_session, doc)
    assert claim is not None
    await indexer._fail(db_session, claim, RuntimeError("boom"))
    status = await db_session.execute(
        text("SELECT index_status FROM documents WHERE id = :d"), {"d": doc}
    )
    assert status.scalar_one() == "error"
    # Health check: the result is recorded.
    await _record(db_session, "down")
    health_status = await db_session.execute(
        text("SELECT health_status FROM providers WHERE id = 'local'")
    )
    assert health_status.scalar_one() == "down"
    # Evaluation run: it ends.
    manager = await make_user(
        "mgr", permissions=sorted(EDITOR_PERMISSIONS | {"evaluation.manage", "evaluation.read"})
    )
    c = await client_for(manager)
    await c.post(f"{API}/evaluation/cases", json={"question": "q", "kind": "off_topic"})
    try:
        r = await c.post(f"{API}/evaluation/runs", json={})
        assert r.status_code == 202, r.text
        await evaluation.manager.join()
    finally:
        await evaluation.manager.shutdown()
    run = await c.get(f"{API}/evaluation/runs/{r.json()['id']}")
    assert run.json()["status"] == "done"
    await db_session.commit()
    assert await rows(db_session) == []


async def test_trim_leaves_users_under_the_limit_alone(
    p: People, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    bob = p.users["bob"]
    await db_session.execute(
        text(
            "INSERT INTO notifications (user_id, kind, read_at, provider_id) "
            "SELECT :u, 'provider.down', now(), 'p' || g FROM generate_series(1, 10) g"
        ),
        {"u": bob.id},
    )
    await db_session.commit()
    sid = await titled_session(p["alice"])
    await p["alice"].put(f"{API}/sessions/{sid}/members/{bob.id}", json={"level": "read"})
    assert len(await rows(db_session, bob)) == 11
