"""Personal API keys: authentication, scopes, exclusions, management, audit, expiry notice
and migration 0014. The route by route check is in ``test_rule_matrix_permissions``."""

import json
import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import timedelta
from functools import partial
from typing import Any

import anyio
import pytest
from alembic import command
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncSession

from magi import cli
from magi.casper import api_key_expiry, api_keys, instance_settings, security
from magi.casper.clock import FakeClock
from magi.casper.models import User
from magi.casper.permissions import (
    ALL_PERMISSIONS,
    KEY_ALLOWED_PERMISSIONS,
    READER_PERMISSIONS,
)
from magi.orchestrator import pipeline
from tests.conftest import DEFAULT_PASSWORD, AuthHeaders, ClientFor, MakeUser, alembic_config
from tests.fake_provider import FakeProvider
from tests.helpers import audit_events
from tests.live_helpers import live, names, of, wait_closed, wait_for
from tests.sse_driver import parse_sse
from tests.test_auth_mfa import code_for, secret_of
from tests.test_live_channel import invite, new_session
from tests.test_migration_0009 import columns, run, tables
from tests.test_orchestrator_api import KERBEROS
from tests.test_search import make_doc

pytestmark = pytest.mark.integration

API = "/api/v1"
KEYS = f"{API}/api-keys"
SESSIONS = f"{API}/sessions"


def bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


async def new_key(c: AsyncClient, **body: Any) -> dict[str, Any]:
    r = await c.post(
        KEYS,
        json={"name": "script", "expires_in_days": 30, "current_password": DEFAULT_PASSWORD} | body,
    )
    assert r.status_code == 201, r.text
    created: dict[str, Any] = r.json()
    return created


def code(r: Response) -> str:
    return str(r.json()["detail"]["code"])


async def sql(db: AsyncSession, statement: str, **params: Any) -> None:
    await db.execute(text(statement), params)
    await db.commit()


async def key_rows(db: AsyncSession) -> list[dict[str, Any]]:
    found = (await db.execute(text("SELECT * FROM api_keys ORDER BY created_at"))).mappings()
    rows = [dict(r) for r in found]
    await db.commit()
    return rows


async def shared_by_someone_else(
    make_user: MakeUser, client_for: ClientFor, general_id: str
) -> None:
    """A shared document the key's owner reads only through ``documents.read_shared``
    (authors always read their own)."""
    colleague = await client_for(await make_user(role="editor"))
    await make_doc(colleague, general_id, KERBEROS, visibility="shared")


KeyClient = Callable[[str], AsyncClient]


@pytest.fixture
def with_key(app: Any) -> KeyClient:
    """A client that sends only the key."""
    return lambda key: AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test", headers=bearer(key)
    )


# --- authentication ------------------------------------------------------------------


async def _nothing(db: AsyncSession, clock: FakeClock, user: User) -> None:
    pass


async def _expire(db: AsyncSession, clock: FakeClock, user: User) -> None:
    clock.advance(timedelta(days=30))


async def _revoke(db: AsyncSession, clock: FakeClock, user: User) -> None:
    await sql(db, "UPDATE api_keys SET revoked_at = now()")


async def _disable(db: AsyncSession, clock: FakeClock, user: User) -> None:
    await sql(db, "UPDATE users SET is_active = false WHERE id = :u", u=user.id)


async def _delete_owner(db: AsyncSession, clock: FakeClock, user: User) -> None:
    await sql(db, "DELETE FROM api_keys")  # what ON DELETE CASCADE leaves


async def _must_change(db: AsyncSession, clock: FakeClock, user: User) -> None:
    await sql(db, "UPDATE users SET must_change_password = true WHERE id = :u", u=user.id)


async def _lose_permission(db: AsyncSession, clock: FakeClock, user: User) -> None:
    await sql(
        db,
        "UPDATE roles SET permissions = array_remove(permissions, 'api_keys.use') WHERE id = :r",
        r=user.role_id,
    )


async def _must_enrol(db: AsyncSession, clock: FakeClock, user: User) -> None:
    await sql(db, "UPDATE roles SET mfa_required = true WHERE id = :r", r=user.role_id)


def _same(key: str) -> str:
    return key


def _wrong_secret(key: str) -> str:
    return key[:-1] + ("A" if key[-1] != "A" else "B")


Prepare = Callable[[AsyncSession, FakeClock, User], Awaitable[None]]
FAILURES: dict[str, tuple[Prepare, Callable[[str], str]]] = {
    "no secret": (_nothing, lambda k: k[:14]),
    "prefix only": (_nothing, lambda k: "magi_"),
    "short secret": (_nothing, lambda k: k[:-1]),
    "long secret": (_nothing, lambda k: k + "A"),
    "upper case id": (_nothing, lambda k: "magi_ABCDEFGH" + k[13:]),
    "odd characters": (_nothing, lambda k: k[:-1] + "%"),
    "unknown id": (_nothing, lambda k: "magi_zzzzzzzz" + k[13:]),
    "wrong secret": (_nothing, _wrong_secret),
    "no prefix": (_nothing, lambda k: k.removeprefix("magi_")),
    "upper case prefix": (_nothing, lambda k: k.replace("magi_", "MAGI_")),
    "expired": (_expire, _same),
    "revoked": (_revoke, _same),
    "disabled owner": (_disable, _same),
    "deleted owner": (_delete_owner, _same),
    "owner must change password": (_must_change, _same),
    "owner must enrol MFA": (_must_enrol, _same),
    "owner lost api_keys.use": (_lose_permission, _same),
}


@pytest.mark.parametrize("case", sorted(FAILURES))
async def test_every_refused_key_gets_the_same_401(
    case: str,
    make_user: MakeUser,
    client_for: ClientFor,
    api_client: AsyncClient,
    db_session: AsyncSession,
    clock: FakeClock,
) -> None:
    user = await make_user(role="editor")
    key = (await new_key(await client_for(user)))["key"]
    assert (await api_client.get(SESSIONS, headers=bearer(key))).status_code == 200
    prepare, mangle = FAILURES[case]
    await prepare(db_session, clock, user)
    r = await api_client.get(SESSIONS, headers=bearer(mangle(key)))
    reference = await api_client.get(SESSIONS, headers=bearer("not-a-token"))
    assert r.status_code == reference.status_code == 401
    assert r.content == reference.content
    assert r.headers["www-authenticate"] == reference.headers["www-authenticate"] == "Bearer"


async def test_a_key_needs_no_csrf_header_and_a_cookie_next_to_it_is_ignored(
    make_user: MakeUser,
    client_for: ClientFor,
    api_client: AsyncClient,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
) -> None:
    user = await make_user(role="reader")
    key = (await new_key(await client_for(user)))["key"]
    token = (await auth_headers(user))["Authorization"].removeprefix("Bearer ")
    body = {"title": "T", "provider": "local", "model": "m"}
    r = await api_client.post(SESSIONS, json=body, headers=bearer(key))
    assert r.status_code == 201, r.text
    # A valid cookie does not rescue a bad key, nor lift the exclusions of a good one.
    cookie = {"Cookie": f"magi_session={token}"}
    r = await api_client.get(SESSIONS, headers=bearer(_wrong_secret(key)) | cookie)
    assert r.status_code == 401
    r = await api_client.get(f"{API}/auth/me", headers=bearer(key) | cookie)
    assert r.status_code == 403 and code(r) == "not_allowed_with_api_key"
    # A key is a bearer token, never a cookie.
    r = await api_client.get(SESSIONS, headers={"Cookie": f"magi_session={key}"})
    assert r.status_code == 401


async def test_failed_attempts_are_rate_limited_per_address(
    make_user: MakeUser,
    client_for: ClientFor,
    app: Any,
    clock: FakeClock,
) -> None:
    session = await client_for(await make_user(role="reader"))
    key = (await new_key(session))["key"]

    def at(address: str) -> AsyncClient:
        return AsyncClient(
            transport=ASGITransport(app=app, client=(address, 1)), base_url="http://test"
        )

    bad, good = bearer(_wrong_secret(key)), bearer(key)
    async with at("198.51.100.1") as here, at("198.51.100.2") as elsewhere:
        for _ in range(api_keys.failures.limit * 2):
            assert (await here.get(SESSIONS, headers=good)).status_code == 200
        for _ in range(api_keys.failures.limit):
            assert (await here.get(SESSIONS, headers=bad)).status_code == 401
        for headers in (bad, bearer("magi_x")):
            r = await here.get(SESSIONS, headers=headers)
            assert r.status_code == 429 and code(r) == "too_many_requests"
            assert 1 <= int(r.headers["retry-after"]) <= 60
        # A valid key is not held back by the failures of someone else.
        assert (await here.get(SESSIONS, headers=good)).status_code == 200
        # Other addresses, and login sessions, are not concerned.
        assert (await elsewhere.get(SESSIONS, headers=bad)).status_code == 401
        assert (await session.get(SESSIONS)).status_code == 200
        clock.advance(timedelta(seconds=60))
        assert (await here.get(SESSIONS, headers=bad)).status_code == 401


def test_the_failure_limiter_is_bounded(clock: FakeClock) -> None:
    limiter = api_keys.FailureLimiter(2, timedelta(minutes=1), max_addresses=3)
    for i in range(10):
        limiter.record(f"a{i}", clock.now())
    assert set(limiter._failures) == {"a7", "a8", "a9"}
    limiter.record(None, clock.now())
    limiter.record(None, clock.now())
    assert limiter.retry_after(None, clock.now()) == 60
    clock.advance(timedelta(minutes=1))
    assert limiter.retry_after(None, clock.now()) is None


async def test_last_use_is_written_at_most_once_a_minute(
    make_user: MakeUser,
    client_for: ClientFor,
    with_key: KeyClient,
    db_session: AsyncSession,
    clock: FakeClock,
) -> None:
    session = await client_for(await make_user(role="reader"))
    c = with_key((await new_key(session))["key"])
    assert (await key_rows(db_session))[0]["last_used_at"] is None
    first = clock.now()
    seen = []
    for seconds in (0, 30, 29, 1):
        clock.advance(timedelta(seconds=seconds))
        assert (await c.get(SESSIONS)).status_code == 200
        seen.append((await key_rows(db_session))[0]["last_used_at"])
    assert seen == [first, first, first, first + timedelta(seconds=60)]
    item = (await session.get(KEYS)).json()["items"][0]
    assert item["last_used_ip"] == "127.0.0.1" and item["last_used_at"] is not None


# --- permissions ---------------------------------------------------------------------


async def test_a_scope_narrower_than_the_role(
    make_user: MakeUser, client_for: ClientFor, with_key: KeyClient
) -> None:
    session = await client_for(await make_user(role="editor"))
    created = await new_key(session, scopes=["documents.read_shared", "documents.read_shared"])
    assert created["scopes"] == ["documents.read_shared"]
    c = with_key(created["key"])
    assert (await c.get(f"{API}/documents")).status_code == 200
    r = await c.get(SESSIONS)
    assert r.status_code == 403 and code(r) == "permission_denied"
    assert (await session.get(SESSIONS)).status_code == 200


@pytest.mark.parametrize("scopes", [None, ["documents.read_shared", "sessions.use"]])
async def test_a_permission_the_role_loses_is_lost_by_the_key_at_once(
    make_user: MakeUser,
    client_for: ClientFor,
    with_key: KeyClient,
    db_session: AsyncSession,
    scopes: list[str] | None,
) -> None:
    held = ["api_keys.use", "documents.read_shared", "sessions.use"]
    user = await make_user(permissions=held)
    c = with_key((await new_key(await client_for(user), scopes=scopes))["key"])
    assert (await c.get(SESSIONS)).status_code == 200
    change = "UPDATE roles SET permissions = :p WHERE id = :r"
    await sql(db_session, change, p=held[:2], r=user.role_id)
    r = await c.get(SESSIONS)
    assert r.status_code == 403 and code(r) == "permission_denied"
    assert (await c.get(f"{API}/documents")).status_code == 200
    # A permission gained later never reaches an existing key.
    await sql(db_session, change, p=[*held, "feedback.read"], r=user.role_id)
    assert (await c.get(SESSIONS)).status_code == 200
    assert (await c.get(f"{API}/feedback")).status_code == 403


async def test_an_admin_key_does_not_open_personal_documents_of_others(
    make_user: MakeUser,
    client_for: ClientFor,
    with_key: KeyClient,
    general_id: str,
) -> None:
    author = await client_for(await make_user("author", role="editor"))
    did = await make_doc(author, general_id, "PERSONALCANARY host 203.0.113.77", title="Hidden")
    admin = with_key((await new_key(await client_for(await make_user(role="admin"))))["key"])
    r = await admin.get(f"{API}/documents/{did}")
    missing = await admin.get(f"{API}/documents/{uuid.uuid4()}")
    assert r.status_code == missing.status_code == 404 and r.json() == missing.json()
    assert (await admin.get(f"{API}/documents")).json()["total"] == 0
    r = await admin.post(f"{API}/search", json={"query": "203.0.113.77"})
    assert r.status_code == 200 and did not in r.text and "PERSONALCANARY" not in r.text
    # The author's own key does see it.
    own = with_key((await new_key(author))["key"])
    assert (await own.get(f"{API}/documents/{did}")).status_code == 200


async def test_search_through_a_key_equals_the_session(
    make_user: MakeUser,
    client_for: ClientFor,
    with_key: KeyClient,
    general_id: str,
    fake_provider: FakeProvider,
) -> None:
    admin = await client_for(await make_user(role="admin"))
    r = await admin.post(
        f"{API}/collections", json={"name": "Cloud", "allowed_providers": ["claude"]}
    )
    cloud = str(r.json()["id"])
    shared = await make_doc(admin, general_id, KERBEROS, visibility="shared")
    refused = await make_doc(admin, cloud, KERBEROS + " CLOUDONLYCANARY", visibility="shared")
    session = await client_for(await make_user(role="reader"))
    mine = await make_doc(session, general_id, KERBEROS + " MINECANARY")
    key = with_key((await new_key(session))["key"])
    a = await session.post(f"{API}/search", json={"query": "kerberoasting detection"})
    b = await key.post(f"{API}/search", json={"query": "kerberoasting detection"})
    assert a.status_code == b.status_code == 200, a.text
    assert a.json()["items"] == b.json()["items"]
    assert {i["document_id"] for i in b.json()["items"]} >= {shared, refused, mine}
    # The AT Field of a session on ``local`` holds back the cloud-only document.
    for c in (session, key):
        sid = await new_session(c)
        r = await c.post(f"{SESSIONS}/{sid}/messages", json={"content": "kerberoasting detection"})
        events = parse_sse(r.content)
        assert events[-1][0] == "done"
        (phase,) = [d for e, d in events if e == "phase" and d["phase"] == "at_field"]
        assert [x["id"] for x in phase["excluded"]] == [cloud]
        sent = repr(fake_provider.requests[-1])
        assert "CLOUDONLYCANARY" not in sent and "MINECANARY" in sent


# --- questions and live streams ------------------------------------------------------


async def test_a_question_through_a_key_uses_the_scopes_of_the_key(
    make_user: MakeUser,
    client_for: ClientFor,
    with_key: KeyClient,
    general_id: str,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    session = await client_for(await make_user(role="editor"))
    await shared_by_someone_else(make_user, client_for, general_id)
    question = {"content": "kerberoasting detection"}
    for scopes, expected in ((None, True), (["sessions.use"], False)):
        c = with_key((await new_key(session, scopes=scopes))["key"])
        sid = await new_session(c)
        r = await c.post(f"{SESSIONS}/{sid}/messages", json=question)
        assert parse_sse(r.content)[-1][0] == "done", r.text
        assert (KERBEROS[:40] in repr(fake_provider.requests[-1])) is expected


@pytest.mark.parametrize("change", ["revoke", "narrow"])
async def test_the_second_barrier_reads_the_key_again(
    make_user: MakeUser,
    client_for: ClientFor,
    with_key: KeyClient,
    general_id: str,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    session = await client_for(await make_user(role="editor"))
    await shared_by_someone_else(make_user, client_for, general_id)
    created = await new_key(session)
    c = with_key(created["key"])
    sid = await new_session(c)
    original = pipeline.second_barrier

    async def changed_meanwhile(inp: Any, assembly: Any, *behind: Any) -> Any:
        assert assembly.items
        if change == "revoke":
            await sql(db_session, "UPDATE api_keys SET revoked_at = now()")
        else:
            await sql(db_session, "UPDATE api_keys SET scopes = ARRAY['sessions.use']")
        return await original(inp, assembly, *behind)

    monkeypatch.setattr(pipeline, "second_barrier", changed_meanwhile)
    r = await c.post(f"{SESSIONS}/{sid}/messages", json={"content": "kerberoasting detection"})
    last = parse_sse(r.content)[-1]
    assert last[0] == "error"
    assert last[1]["kind"] == ("access_revoked" if change == "revoke" else "at_field")
    assert fake_provider.requests == []
    if change == "narrow":
        # Written outside the request, and still naming the key.
        (event,) = await audit_events(db_session, "at_field.blocked")
        assert event.api_key_public_id == created["public_id"]


async def test_a_key_may_listen_to_a_session_and_revoking_it_ends_the_stream(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    with_key: KeyClient,
    fake_provider: FakeProvider,
) -> None:
    session = await client_for(await make_user(role="editor"))
    sid = await new_session(session)
    other = await new_session(await client_for(await make_user(role="editor")))
    created = await new_key(session)
    headers = bearer(created["key"])
    async with live(app) as room:
        stream = await room.open(sid, headers)
        assert stream.status == 200
        # Someone else's session is a 404 through a key too.
        r = await with_key(created["key"]).get(f"{SESSIONS}/{other}/events")
        assert r.status_code == 404
        r = await session.delete(f"{KEYS}/{created['id']}")
        assert r.status_code == 204
        await wait_closed(stream)
        assert names(stream)[-1] == "revoked"


async def test_revoking_the_key_stops_the_answer_it_asked_for(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
) -> None:
    user = await make_user(role="editor")
    session = await client_for(user)
    sid = await new_session(session)
    created = await new_key(session)
    fake_provider.hang_after = 1
    fake_provider.release = anyio.Event()
    async with live(app) as room:
        watcher = await room.open(sid, await auth_headers(user))
        post = room.post(sid, bearer(created["key"]), "q")
        with anyio.fail_after(5):
            await post.first_delta.wait()
        assert (await session.delete(f"{KEYS}/{created['id']}")).status_code == 204
        done = await wait_for(watcher, "answer.done")
        assert done["status"] == "cancelled"
        await wait_closed(post)


async def test_a_narrow_key_does_not_hear_the_owners_answer_from_shared_documents(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    general_id: str,
    fake_provider: FakeProvider,
) -> None:
    user = await make_user(role="editor")
    session = await client_for(user)
    await shared_by_someone_else(make_user, client_for, general_id)
    sid = await new_session(session)
    narrow = (await new_key(session, scopes=["sessions.use"]))["key"]
    full = (await new_key(session))["key"]
    async with live(app) as room:
        deaf = await room.open(sid, bearer(narrow))
        hears = await room.open(sid, bearer(full))
        await wait_closed(room.post(sid, await auth_headers(user), "kerberoasting detection"))
        await wait_for(deaf, "answer.done")
        await wait_for(hears, "answer.done")
        assert of(deaf, "answer.withheld") and not of(deaf, "answer.delta")
        assert of(hears, "answer.delta") and not of(hears, "answer.withheld")


async def test_a_narrow_key_does_not_collaborate(
    make_user: MakeUser, client_for: ClientFor, with_key: KeyClient, fake_provider: FakeProvider
) -> None:
    owner = await client_for(await make_user(role="editor"))
    member = await make_user(role="editor")
    sid = await new_session(owner)
    await invite(owner, sid, member, "write")
    session = await client_for(member)
    c = with_key((await new_key(session, scopes=["sessions.use"]))["key"])
    assert (await c.get(f"{SESSIONS}/{sid}")).status_code == 200
    r = await c.post(f"{SESSIONS}/{sid}/messages", json={"content": "q"})
    assert r.status_code == 403 and code(r) == "session_read_only"


async def test_a_narrow_key_does_not_read_the_owners_answers_from_shared_documents(
    make_user: MakeUser,
    client_for: ClientFor,
    with_key: KeyClient,
    general_id: str,
    fake_provider: FakeProvider,
) -> None:
    session = await client_for(await make_user(role="editor"))
    await shared_by_someone_else(make_user, client_for, general_id)
    fake_provider.deltas = ["ANSWERCANARY from the runbook [S1]"]
    sid = await new_session(session)
    r = await session.post(
        f"{SESSIONS}/{sid}/messages", json={"content": "kerberoasting detection"}
    )
    assert parse_sse(r.content)[-1][0] == "done"
    messages = f"{SESSIONS}/{sid}/messages"
    mid = (await session.get(messages)).json()["items"][1]["id"]
    context = f"{API}/messages/{mid}/context"
    export = f"{SESSIONS}/{sid}/export"
    find = f"{SESSIONS}/search"
    narrow = with_key((await new_key(session, scopes=["sessions.use"]))["key"])
    full = with_key((await new_key(session))["key"])

    for c in (session, full):
        assert "ANSWERCANARY" in (await c.get(messages)).text
        assert "ANSWERCANARY" in (await c.get(export)).text
        assert (await c.get(find, params={"q": "ANSWERCANARY"})).json()["total"] == 1
        assert (await c.get(context)).json()["system_prompt"] is not None

    r = await narrow.get(messages)
    question, answer = r.json()["items"]
    assert question["content"] == "kerberoasting detection"
    assert answer["redacted"] is True and answer["content"] == ""
    r = await narrow.get(export)
    assert r.status_code == 200 and "ANSWERCANARY" not in r.text
    r = await narrow.get(find, params={"q": "ANSWERCANARY"})
    assert r.status_code == 200 and r.json()["total"] == 0 and r.json()["items"] == []
    # The question still matches: it is the owner's own text.
    r = await narrow.get(find, params={"q": "kerberoasting"})
    assert r.json()["total"] == 1 and "ANSWERCANARY" not in r.text
    r = await narrow.get(context)
    assert r.status_code == 200 and r.json()["items"] == []
    assert r.json()["system_prompt"] is None and r.json()["user_turn"] is None
    assert r.json()["composition"]["retrieved"] == 0


async def test_a_narrow_key_does_not_learn_which_session_cited_an_entity(
    make_user: MakeUser,
    client_for: ClientFor,
    with_key: KeyClient,
    general_id: str,
    fake_provider: FakeProvider,
) -> None:
    session = await client_for(await make_user(role="editor"))
    colleague = await client_for(await make_user(role="editor"))
    theirs = await make_doc(
        colleague, general_id, "Firewall note about host 203.0.113.9.", visibility="shared"
    )
    mine = await make_doc(session, general_id, "My triage of 203.0.113.9 during the outage.")
    fake_provider.deltas = ["See [S1] and [S2]"]
    sid = await new_session(session)
    r = await session.post(f"{SESSIONS}/{sid}/messages", json={"content": "203.0.113.9"})
    done = parse_sse(r.content)[-1]
    assert done[0] == "done"
    assert {x["document_id"] for x in done[1]["citations"]} == {theirs, mine}
    path, params = f"{API}/entities/ip/detail", {"value": "203.0.113.9"}
    narrow = await new_key(session, scopes=["sessions.use", "documents.write_own"])
    full = await new_key(session)
    for c, expected in ((session, 1), (with_key(full["key"]), 1), (with_key(narrow["key"]), 0)):
        r = await c.get(path, params=params)
        assert r.status_code == 200, r.text
        assert len(r.json()["sessions"]) == expected


async def test_a_key_reads_notifications_and_changes_nothing(
    make_user: MakeUser, client_for: ClientFor, with_key: KeyClient, clock: FakeClock
) -> None:
    session = await client_for(await make_user(role="reader"))
    c = with_key((await new_key(session, expires_in_days=5))["key"])
    assert await api_key_expiry.notify_expiring(clock.now()) == 1
    notes = f"{API}/notifications"
    (item,) = (await c.get(notes)).json()["items"]
    assert (await c.get(f"{notes}/preferences")).status_code == 200
    for r in (
        await c.post(f"{notes}/read-all"),
        await c.post(f"{notes}/{item['id']}/read"),
        await c.delete(f"{notes}/{item['id']}"),
        await c.put(f"{notes}/preferences", json={"api_key.expiring": False}),
    ):
        assert r.status_code == 403 and code(r) == "not_allowed_with_api_key"
    after = (await session.get(notes)).json()
    assert after["unread"] == after["total"] == 1


# --- creating ------------------------------------------------------------------------


async def test_creation_shape_and_that_the_secret_is_stored_only_as_a_hash(
    make_user: MakeUser,
    client_for: ClientFor,
    api_client: AsyncClient,
    db_session: AsyncSession,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    session = await client_for(await make_user(role="reader"))
    r = await session.post(
        KEYS, json={"name": "  CI  ", "expires_in_days": 90, "current_password": DEFAULT_PASSWORD}
    )
    assert r.status_code == 201 and r.headers["cache-control"] == "no-store"
    created = r.json()
    fields = {
        "id", "name", "public_id", "scopes", "created_at", "expires_at", "last_used_at",
        "last_used_ip", "revoked_at",
    }  # fmt: skip
    assert set(created) == fields | {"key"}
    assert created["name"] == "CI"
    # No scopes sent: the ones held now, written down.
    assert created["scopes"] == sorted(READER_PERMISSIONS)
    prefix, public_id, secret = created["key"].split("_", 2)
    assert (prefix, public_id, len(secret)) == ("magi", created["public_id"], 43)

    listed = await session.get(KEYS)
    assert set(listed.json()) == {
        "total",
        "items",
        "forbidden_scopes",
        "max_days",
        "max_keys",
        "mfa_required",
        "password_required",
    }
    assert set(listed.json()["items"][0]) == fields
    assert listed.json()["max_keys"] == 10 and listed.json()["max_days"] == 90
    assert listed.json()["mfa_required"] is False
    assert listed.json()["password_required"] is True

    for headers in (bearer(created["key"]), bearer(_wrong_secret(created["key"]))):
        await api_client.get(SESSIONS, headers=headers)
    (row,) = await key_rows(db_session)
    digest = security.hash_token(secret)
    assert row["secret_hash"] == digest
    assert secret not in json.dumps(row, default=str)
    events = [
        json.dumps([e.details, e.target_id, e.actor_username, e.api_key_public_id])
        for e in await audit_events(db_session)
    ]
    assert len(events) == 1
    # One character less also catches the wrong secret sent above.
    for haystack in (*events, caplog.text, listed.text):
        assert secret[:-1] not in haystack and digest not in haystack


@pytest.mark.parametrize(
    ("body", "status", "expected"),
    [
        ({"expires_in_days": 0}, 422, "invalid_expiry"),
        ({"expires_in_days": -1}, 422, "invalid_expiry"),
        ({"expires_in_days": 91}, 422, "invalid_expiry"),
        ({"expires_in_days": 10**12}, 422, "invalid_expiry"),
        ({"scopes": []}, 422, "invalid_scope"),
        ({"scopes": ["bogus"]}, 422, "invalid_scope"),
        ({"scopes": ["sessions.use", "feedback.read"]}, 422, "invalid_scope"),
        ({"name": "   "}, 422, None),
        ({"name": "x" * 81}, 422, None),
        ({"name": "a\u0000b"}, 422, None),
        ({"extra": 1}, 422, None),
    ],
)
async def test_invalid_creations(
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    body: dict[str, Any],
    status: int,
    expected: str | None,
) -> None:
    session = await client_for(await make_user(role="reader"))
    r = await session.post(KEYS, json={"name": "n", "expires_in_days": 5} | body)
    assert r.status_code == status, r.text
    if expected is not None:
        assert code(r) == expected
    assert await key_rows(db_session) == []


async def test_an_admin_cannot_scope_a_key_to_an_excluded_permission(
    make_user: MakeUser, client_for: ClientFor
) -> None:
    session = await client_for(await make_user(role="admin"))
    excluded = ALL_PERMISSIONS - KEY_ALLOWED_PERMISSIONS
    assert excluded == {
        "users.manage", "users.delete", "roles.manage", "providers.manage", "settings.manage",
        "collections.manage", "audit.read", "documents.review", "comments.moderate",
        "sessions.autonomy", "sessions.tools.approve", "integrations.manage",
    }  # fmt: skip
    for permission in excluded:
        r = await session.post(
            KEYS, json={"name": "n", "expires_in_days": 5, "scopes": [permission]}
        )
        assert r.status_code == 422 and code(r) == "invalid_scope"
    await new_key(session, scopes=sorted(KEY_ALLOWED_PERMISSIONS))


async def test_the_longest_life_is_the_instance_setting(
    make_user: MakeUser, client_for: ClientFor
) -> None:
    session = await client_for(await make_user(role="admin"))
    r = await session.put(f"{API}/settings", json={"api_key_max_days": 10})
    assert r.status_code == 200, r.text
    assert (await session.get(KEYS)).json()["max_days"] == 10
    r = await session.post(KEYS, json={"name": "n", "expires_in_days": 11})
    assert r.status_code == 422 and code(r) == "invalid_expiry"
    await new_key(session, expires_in_days=10)
    instance_settings.reset()


async def test_at_most_ten_active_keys(
    make_user: MakeUser, client_for: ClientFor, clock: FakeClock, auth_headers: AuthHeaders
) -> None:
    user = await make_user(role="reader")
    session = await client_for(user)
    made = [await new_key(session, expires_in_days=1 if i == 0 else 30) for i in range(10)]
    body = {"name": "n", "expires_in_days": 5, "current_password": DEFAULT_PASSWORD}
    r = await session.post(KEYS, json=body)
    assert r.status_code == 409 and code(r) == "too_many_keys"
    # A revoked key and an expired one no longer count.
    await session.delete(f"{KEYS}/{made[1]['id']}")
    await new_key(session)
    assert (await session.post(KEYS, json=body)).status_code == 409
    clock.advance(timedelta(days=1))
    session = await client_for(user)
    await new_key(session)
    assert (await session.post(KEYS, json=body)).status_code == 409


async def test_concurrent_creations_do_not_pass_the_limit(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    session = await client_for(await make_user(role="reader"))
    for _ in range(8):
        await new_key(session)
    statuses: list[int] = []

    async def create() -> None:
        r = await session.post(
            KEYS, json={"name": "n", "expires_in_days": 5, "current_password": DEFAULT_PASSWORD}
        )
        statuses.append(r.status_code)

    async with anyio.create_task_group() as tg:
        for _ in range(5):
            tg.start_soon(create)
    assert sorted(statuses) == [201, 201, 409, 409, 409]
    assert len(await key_rows(db_session)) == 10


async def test_without_the_permission_keys_are_listed_and_revoked_but_not_created(
    make_user: MakeUser,
    client_for: ClientFor,
    with_key: KeyClient,
    db_session: AsyncSession,
    clock: FakeClock,
) -> None:
    user = await make_user(permissions=["api_keys.use", "sessions.use"])
    session = await client_for(user)
    created = await new_key(session)
    await _lose_permission(db_session, clock, user)
    assert (await with_key(created["key"]).get(SESSIONS)).status_code == 401
    r = await session.post(
        KEYS, json={"name": "n", "expires_in_days": 5, "current_password": DEFAULT_PASSWORD}
    )
    assert r.status_code == 403 and code(r) == "permission_denied"
    r = await session.get(KEYS)
    assert [k["id"] for k in r.json()["items"]] == [created["id"]]
    assert (await session.delete(f"{KEYS}/{created['id']}")).status_code == 204
    assert (await key_rows(db_session))[0]["revoked_at"] is not None


async def test_a_restricted_session_neither_lists_nor_revokes_keys(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, clock: FakeClock
) -> None:
    user = await make_user(role="reader")
    session = await client_for(user)
    created = await new_key(session)
    await _must_change(db_session, clock, user)
    for r in (await session.get(KEYS), await session.delete(f"{KEYS}/{created['id']}")):
        assert r.status_code == 403, r.text
    assert (await key_rows(db_session))[0]["revoked_at"] is None


async def test_a_key_without_stored_scopes_grants_nothing(
    make_user: MakeUser, client_for: ClientFor, with_key: KeyClient, db_session: AsyncSession
) -> None:
    c = with_key((await new_key(await client_for(await make_user(role="admin"))))["key"])
    await sql(db_session, "UPDATE api_keys SET scopes = NULL")
    r = await c.get(SESSIONS)
    assert r.status_code == 403 and code(r) == "permission_denied"


# --- password ------------------------------------------------------------------------


async def test_creating_a_key_without_mfa_needs_the_password(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    session = await client_for(await make_user(role="reader"))
    body = {"name": "n", "expires_in_days": 5}
    # Nothing sent is refused, and is not a wrong guess.
    for extra in ({}, {"current_password": ""}, {"mfa_code": "123456"}):
        for _ in range(3):
            r = await session.post(KEYS, json=body | extra)
            assert r.status_code == 403 and code(r) == "invalid_password"
    assert await audit_events(db_session, "login.failed") == []
    await db_session.commit()
    # Wrong ones count toward the lockout, which ends the login sessions.
    for _ in range(5):
        r = await session.post(KEYS, json=body | {"current_password": "wrong"})
        assert r.status_code == 403 and code(r) == "invalid_password"
    r = await session.post(KEYS, json=body | {"current_password": DEFAULT_PASSWORD})
    assert r.status_code == 401
    assert len(await audit_events(db_session, "login.locked")) == 1
    assert await key_rows(db_session) == []


# --- MFA -----------------------------------------------------------------------------


@pytest.mark.parametrize("role_requires", [False, True])
async def test_creating_a_key_with_mfa_on_needs_a_fresh_code(
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    clock: FakeClock,
    role_requires: bool,
) -> None:
    user = await make_user(role="reader", mfa=True, role_mfa_required=role_requires)
    session = await client_for(user)
    secret = secret_of(user)
    listed = (await session.get(KEYS)).json()
    assert listed["mfa_required"] is True and listed["password_required"] is False
    # The password does not stand in for the code.
    body = {"name": "n", "expires_in_days": 5, "current_password": DEFAULT_PASSWORD}

    async def attempt(mfa_code: str | None) -> Response:
        extra = {} if mfa_code is None else {"mfa_code": mfa_code}
        return await session.post(KEYS, json=body | extra)

    good = code_for(secret, clock)
    wrong = f"{(int(good) + 1) % 10**6:06d}"
    for sent in (None, "", "  "):
        r = await attempt(sent)
        assert r.status_code == 403 and code(r) == "mfa_code_required"
    for sent in (wrong, "12", "abcdefgh", "\u0661\u0662\u0663\u0664\u0665\u0666"):
        r = await attempt(sent)
        assert r.status_code == 403 and code(r) == "invalid_mfa_code", sent
    assert await key_rows(db_session) == []
    # An invalid request does not use the code up.
    r = await session.post(KEYS, json=body | {"mfa_code": good, "scopes": ["bogus"]})
    assert code(r) == "invalid_scope"
    assert (await attempt(good)).status_code == 201
    # Replayed. The fifth wrong code locks the account and ends its login sessions.
    r = await attempt(good)
    assert r.status_code == 403 and code(r) == "invalid_mfa_code"
    clock.advance(timedelta(seconds=60))
    assert (await attempt(code_for(secret, clock))).status_code == 401
    assert len(await key_rows(db_session)) == 1
    assert len(await audit_events(db_session, "login.locked")) == 1


async def test_a_recovery_code_does_not_create_a_key(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    user = await make_user(role="reader", mfa=True)
    recovery = security.new_recovery_codes()
    await sql(
        db_session,
        "INSERT INTO recovery_codes (user_id, code_hash) VALUES (:u, :h)",
        u=user.id,
        h=recovery.hashes[0],
    )
    session = await client_for(user)
    body = {"name": "n", "expires_in_days": 5}
    r = await session.post(KEYS, json=body | {"mfa_code": recovery.codes[0]})
    assert r.status_code == 403 and code(r) == "invalid_mfa_code"
    r = await session.post(KEYS, json=body | {"recovery_code": recovery.codes[0]})
    assert r.status_code == 422


# --- revoking ------------------------------------------------------------------------


async def test_revoking_own_and_not_someone_elses(
    make_user: MakeUser,
    client_for: ClientFor,
    with_key: KeyClient,
    db_session: AsyncSession,
) -> None:
    owner = await make_user(role="reader")
    session = await client_for(owner)
    created = await new_key(session)
    stranger = await client_for(await make_user(role="admin"))
    r = await stranger.delete(f"{KEYS}/{created['id']}")
    unknown = await stranger.delete(f"{KEYS}/{uuid.uuid4()}")
    assert r.status_code == unknown.status_code == 404
    assert r.json() == unknown.json() and code(r) == "api_key_not_found"
    c = with_key(created["key"])
    assert (await c.get(SESSIONS)).status_code == 200
    for _ in range(2):  # idempotent
        assert (await session.delete(f"{KEYS}/{created['id']}")).status_code == 204
    assert (await c.get(SESSIONS)).status_code == 401
    assert (await session.get(KEYS)).json()["items"][0]["revoked_at"] is not None
    (event,) = await audit_events(db_session, "api_key.revoked")
    assert event.actor_id == owner.id and event.target_id == created["id"]
    assert event.details["public_id"] == created["public_id"]
    assert event.details["by"] == "owner" and event.details["reason"] == "requested"


async def test_an_administrator_lists_and_revokes_the_keys_of_a_user(
    make_user: MakeUser,
    client_for: ClientFor,
    with_key: KeyClient,
    db_session: AsyncSession,
) -> None:
    owner = await make_user(role="editor")
    other = await make_user(role="reader")
    created = await new_key(await client_for(owner))
    admin = await client_for(await make_user(role="admin"))
    limited_user = await make_user(permissions=["users.manage"])
    r = await admin.get(f"{API}/users/{owner.id}/api-keys")
    assert r.status_code == 200 and set(r.json()) == {"items", "total"}
    assert [k["id"] for k in r.json()["items"]] == [created["id"]]
    assert "key" not in r.json()["items"][0] and "secret_hash" not in r.text
    r = await admin.get(f"{API}/users/{uuid.uuid4()}/api-keys")
    assert r.status_code == 404 and code(r) == "user_not_found"
    # The key must be the named user's.
    r = await admin.delete(f"{API}/users/{other.id}/api-keys/{created['id']}")
    assert r.status_code == 404 and code(r) == "api_key_not_found"
    # Not without the permission; with it, also over someone holding more.
    path = f"{API}/users/{owner.id}/api-keys/{created['id']}"
    editor = await client_for(await make_user(role="editor"))
    r = await editor.delete(path)
    assert r.status_code == 403 and code(r) == "permission_denied"
    limited = await client_for(limited_user)
    assert (await with_key(created["key"]).get(SESSIONS)).status_code == 200
    for c in (limited, admin):
        assert (await c.delete(path)).status_code == 204
    assert (await with_key(created["key"]).get(SESSIONS)).status_code == 401
    (event,) = await audit_events(db_session, "api_key.revoked")
    assert event.actor_id == limited_user.id
    assert event.details["by"] == "administrator"
    assert event.details["owner_id"] == str(owner.id)
    (row,) = await key_rows(db_session)
    assert row["revoked_by"] == limited_user.id


async def _by_admin(admin: AsyncClient, user: User, action: str) -> Response:
    path = f"{API}/users/{user.id}"
    if action == "password_reset":
        return await admin.post(f"{path}/reset-password", json={"password": "a temporary phrase"})
    if action == "mfa_reset":
        return await admin.post(f"{path}/reset-mfa")
    return await admin.patch(path, json={"is_active": False})


@pytest.mark.parametrize("action", ["password_reset", "mfa_reset", "account_deactivated"])
async def test_an_administrators_reset_revokes_every_key(
    make_user: MakeUser,
    client_for: ClientFor,
    with_key: KeyClient,
    db_session: AsyncSession,
    action: str,
) -> None:
    admin_user = await make_user(role="admin")
    admin = await client_for(admin_user)
    user = await make_user(role="reader")
    session = await client_for(user)
    first, second = await new_key(session), await new_key(session)
    already = await new_key(session)
    await session.delete(f"{KEYS}/{already['id']}")
    bystander = with_key((await new_key(admin))["key"])
    r = await _by_admin(admin, user, action)
    assert r.status_code == 200, r.text
    events = await audit_events(db_session, "api_key.revoked")
    bulk = [e for e in events if e.details["reason"] == action]
    assert {e.target_id for e in bulk} == {first["id"], second["id"]} and len(events) == 3
    assert all(e.actor_id == admin_user.id for e in bulk)
    assert all(e.details["by"] == "administrator" for e in bulk)
    # Coming back does not bring the keys back.
    await sql(
        db_session,
        "UPDATE users SET is_active = true, must_change_password = false WHERE id = :u",
        u=user.id,
    )
    for key in (first, second, already):
        assert (await with_key(key["key"]).get(SESSIONS)).status_code == 401
    assert (await bystander.get(SESSIONS)).status_code == 200


async def test_reactivating_the_owner_does_not_bring_the_key_back(
    make_user: MakeUser, client_for: ClientFor, with_key: KeyClient
) -> None:
    admin = await client_for(await make_user(role="admin"))
    user = await make_user(role="reader")
    c = with_key((await new_key(await client_for(user)))["key"])
    for active in (False, True):
        r = await admin.patch(f"{API}/users/{user.id}", json={"is_active": active})
        assert r.status_code == 200, r.text
        assert (await c.get(SESSIONS)).status_code == 401


async def test_a_key_made_from_a_stolen_session_does_not_survive_the_reset(
    make_user: MakeUser, client_for: ClientFor, api_client: AsyncClient, with_key: KeyClient
) -> None:
    victim = await make_user("victim", role="editor")
    admin = await client_for(await make_user(role="admin"))
    stolen = with_key((await new_key(await client_for(victim)))["key"])
    assert (await stolen.get(SESSIONS)).status_code == 200
    r = await _by_admin(admin, victim, "password_reset")
    assert r.status_code == 200
    login = {"username": "victim", "password": "a temporary phrase"}
    token = (await api_client.post(f"{API}/auth/login", json=login)).json()["token"]
    r = await api_client.post(
        f"{API}/auth/password",
        json={"current_password": login["password"], "new_password": "the victim's own phrase"},
        headers=bearer(token),
    )
    assert r.status_code == 200 and r.json()["state"] == "full"
    assert (await stolen.get(SESSIONS)).status_code == 401


async def test_changing_the_own_password_revokes_every_key(
    make_user: MakeUser, client_for: ClientFor, with_key: KeyClient, db_session: AsyncSession
) -> None:
    user = await make_user(role="reader")
    session = await client_for(user)
    created = await new_key(session)
    body = {"current_password": "wrong", "new_password": "a different long passphrase"}
    assert (await session.post(f"{API}/auth/password", json=body)).status_code == 400
    assert (await with_key(created["key"]).get(SESSIONS)).status_code == 200
    body["current_password"] = DEFAULT_PASSWORD
    assert (await session.post(f"{API}/auth/password", json=body)).status_code == 200
    assert (await with_key(created["key"]).get(SESSIONS)).status_code == 401
    (event,) = await audit_events(db_session, "api_key.revoked")
    assert event.actor_id == user.id
    assert (event.details["by"], event.details["reason"]) == ("owner", "password_changed")
    # The session that changed it goes on, and makes a new key with the new password.
    await new_key(session, current_password=body["new_password"])


async def test_the_command_line_password_reset_revokes_every_key(
    make_user: MakeUser, client_for: ClientFor, with_key: KeyClient, db_session: AsyncSession
) -> None:
    user = await make_user("alice", role="reader")
    created = await new_key(await client_for(user))
    await cli.reset_password(db_session, "alice", "a temporary phrase")
    await sql(db_session, "UPDATE users SET must_change_password = false")
    assert (await with_key(created["key"]).get(SESSIONS)).status_code == 401
    (event,) = await audit_events(db_session, "api_key.revoked")
    assert event.actor_id is None and event.actor_username == "cli"
    assert event.details["reason"] == "password_reset"


@pytest.mark.parametrize("mfa", [False, True])
async def test_a_creation_waiting_behind_a_reset_leaves_no_key(
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    clock: FakeClock,
    mfa: bool,
) -> None:
    user = await make_user(role="reader", mfa=mfa)
    session = await client_for(user)
    body: dict[str, Any] = {"name": "n", "expires_in_days": 5}
    body |= (
        {"mfa_code": code_for(secret_of(user), clock)}
        if mfa
        else {"current_password": DEFAULT_PASSWORD}
    )
    statuses: list[int] = []

    async def create() -> None:
        statuses.append((await session.post(KEYS, json=body)).status_code)

    async with anyio.create_task_group() as tg:
        await db_session.execute(
            text("SELECT 1 FROM users WHERE id = :u FOR UPDATE"), {"u": user.id}
        )
        tg.start_soon(create)
        await anyio.sleep(0.5)
        assert statuses == []  # authenticated, and waiting for the user row
        await sql(db_session, "UPDATE login_sessions SET revoked_at = now()")
    assert statuses == [401]
    assert await key_rows(db_session) == []


# --- audit ---------------------------------------------------------------------------


async def test_audit_events_name_the_key_they_were_made_with(
    make_user: MakeUser,
    client_for: ClientFor,
    with_key: KeyClient,
    db_session: AsyncSession,
    general_id: str,
    fake_provider: FakeProvider,
    clock: FakeClock,
) -> None:
    user = await make_user(role="admin")
    session = await client_for(user)
    created = await new_key(session, scopes=["documents.write_own", "sessions.use"])
    (event,) = await audit_events(db_session, "api_key.created")
    assert event.api_key_public_id is None and event.target_type == "api_key"
    assert event.details == {
        "name": "script",
        "public_id": created["public_id"],
        "scopes": ["documents.write_own", "sessions.use"],
        "expires_at": event.details["expires_at"],
    }
    doc = {"title": "D", "collection_id": general_id, "content": "x"}
    c = with_key(created["key"])
    for client, expected in ((c, created["public_id"]), (session, None)):
        clock.advance(timedelta(seconds=1))
        r = await client.post(f"{API}/documents", json=doc)
        assert r.status_code == 201, r.text
        await new_session(client)
        for action in ("document.created", "session.created"):
            last = (await audit_events(db_session, action))[-1]
            assert last.actor_id == user.id and last.api_key_public_id == expected
    r = await session.get(f"{API}/audit", params={"action": "session.created"})
    shown = [e["api_key_public_id"] for e in r.json()["items"]]
    assert sorted(shown, key=str) == sorted([created["public_id"], None], key=str)


async def test_failed_attempts_are_not_audited(
    make_user: MakeUser, client_for: ClientFor, api_client: AsyncClient, db_session: AsyncSession
) -> None:
    key = (await new_key(await client_for(await make_user(role="reader"))))["key"]
    before = len(await audit_events(db_session))
    await db_session.commit()
    await api_client.get(SESSIONS, headers=bearer(_wrong_secret(key)))
    assert len(await audit_events(db_session)) == before


# --- expiry notice -------------------------------------------------------------------


async def test_the_owner_is_told_once_a_week_before(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, clock: FakeClock
) -> None:
    user = await make_user(role="reader")
    session = await client_for(user)
    soon = await new_key(session, name="Nightly", expires_in_days=30)
    revoked = await new_key(session, name="Revoked", expires_in_days=30)
    await session.delete(f"{KEYS}/{revoked['id']}")
    await new_key(session, name="Later", expires_in_days=60)
    notes = f"{API}/notifications"
    at = partial(lambda start, days: start + timedelta(days=days), clock.now())

    assert await api_key_expiry.notify_expiring(at(22)) == 0
    assert await api_key_expiry.notify_expiring(at(23)) == 1
    assert await api_key_expiry.notify_expiring(at(24)) == 0
    (item,) = (await session.get(notes)).json()["items"]
    assert item["kind"] == "api_key.expiring"
    assert item["params"] == {"key_name": "Nightly"}
    assert item["link"] == {"type": "api_keys", "id": soon["id"]}
    # Deleting the notification does not bring it back; an expired key gets none.
    await session.delete(f"{notes}/{item['id']}")
    assert await api_key_expiry.notify_expiring(at(25)) == 0
    assert (await session.get(notes)).json()["total"] == 0
    assert await api_key_expiry.notify_expiring(at(61)) == 0


async def test_a_disabled_owner_is_told_after_coming_back(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, clock: FakeClock
) -> None:
    user = await make_user(role="reader")
    await new_key(await client_for(user), expires_in_days=5)
    change = "UPDATE users SET is_active = :a WHERE id = :u"
    await sql(db_session, change, a=False, u=user.id)
    assert await api_key_expiry.notify_expiring(clock.now()) == 0
    await sql(db_session, change, a=True, u=user.id)
    assert await api_key_expiry.notify_expiring(clock.now()) == 1


# --- migration -----------------------------------------------------------------------


def test_0014_up_down_and_up_again(test_database: URL) -> None:
    cfg = alembic_config()

    def holders() -> dict[str, int]:
        found = run(test_database, "SELECT name, permissions FROM roles WHERE is_system")
        return {name: perms.count("api_keys.use") for name, perms in found}

    try:
        assert holders() == {"reader": 1, "editor": 1, "admin": 1}
        run(
            test_database,
            "INSERT INTO users (username, display_name, password_hash, role_id) "
            "SELECT 'mig14-u', 'U', 'x', id FROM roles WHERE name = 'admin'",
        )
        insert = (
            "INSERT INTO api_keys (user_id, public_id, secret_hash, name, created_at, expires_at) "
            "SELECT id, :p, 'h', 'n', now(), now() FROM users WHERE username = 'mig14-u'"
        )
        run(test_database, insert, p="abcd1234")
        for bad in ("abcd1234", "ABCD1234", "short"):
            with pytest.raises(Exception):  # noqa: B017 - any integrity error
                run(test_database, insert, p=bad)
        run(
            test_database,
            "INSERT INTO notifications (user_id, kind) "
            "SELECT id, 'api_key.expiring' FROM users WHERE username = 'mig14-u'",
        )
        command.downgrade(cfg, "0013")
        run(
            test_database,
            "INSERT INTO roles (name, permissions) VALUES "
            "('mig14-desk', ARRAY['users.manage', 'sessions.use']), "
            "('mig14-plain', ARRAY['sessions.use'])",
        )
        assert "api_keys" not in tables(test_database)
        assert "api_key_public_id" not in columns(test_database, "audit_events")
        assert holders() == {"reader": 0, "editor": 0, "admin": 0}
        assert run(test_database, "SELECT 1 FROM notifications WHERE kind LIKE 'api_key%'") == []
        command.upgrade(cfg, "head")
        assert "api_keys" in tables(test_database)
        assert "api_key_public_id" in columns(test_database, "audit_events")
        assert holders() == {"reader": 1, "editor": 1, "admin": 1}
        custom = run(test_database, "SELECT name, permissions FROM roles WHERE name LIKE 'mig14-%'")
        assert {name: "api_keys.use" in perms for name, perms in custom} == {
            "mig14-desk": True,
            "mig14-plain": False,
        }
    finally:
        command.upgrade(cfg, "head")
        run(test_database, "DELETE FROM users WHERE username = 'mig14-u'")
        run(test_database, "DELETE FROM roles WHERE name LIKE 'mig14-%'")
