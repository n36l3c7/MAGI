"""Suggested follow-ups: off by default, stored with the answer, withheld with it, never
asked for an answer without material, and subject to the AT Field like any other call."""

import json
from typing import Any

import anyio
import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar.types import ChatRequest, ProviderError
from magi.casper import live as live_channel
from magi.casper.models import User
from magi.orchestrator import pipeline, suggestions
from tests.conftest import AuthHeaders, ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.helpers import (
    audit_events,
    settings_patch,
)
from tests.live_helpers import live, of, wait_for
from tests.test_disclosure_rules import messages, pin, share
from tests.test_orchestrator_api import KERBEROS, ask, collection, new_session, shared_doc

API = "/api/v1"
FOLLOWUPS = ["Which hosts were involved?", "How is RC4 disabled?"]
QUESTION = "How do I detect kerberoasting?"


# --- parsing -------------------------------------------------------------------------


def test_parse_keeps_three_clean_lines() -> None:
    reply = json.dumps(
        {
            "questions": [
                "  First\n question?\u202e ",
                "first question?",
                QUESTION.upper(),
                "x" * 201,
                7,
                "",
                "Second?",
                "Third <b>?</b>",
                "Fourth?",
            ]
        }
    )
    assert suggestions.parse(reply, QUESTION) == ["First question?", "Second?", "Third <b>?</b>"]
    assert suggestions.parse(f"```json\n{reply}\n```", "q")[0] == "First question?"
    for bad in ("", "Sure! 1. What?", "[]", '["a?"]', '{"questions": "a?"}', "{" * 5000):
        assert suggestions.parse(bad, "q") == []


# --- through the API -----------------------------------------------------------------


@pytest.fixture
async def boss(make_user: MakeUser, client_for: ClientFor, fake_embedder: Any) -> AsyncClient:
    return await client_for(await make_user("boss", role="admin"))


@pytest.fixture
async def on(boss: AsyncClient) -> None:
    r = await boss.patch(f"{API}/settings", json=settings_patch({"suggestions_enabled": True}))
    assert r.status_code == 200, r.text


def is_suggestion(request: ChatRequest) -> bool:
    return request.system == suggestions.SYSTEM_PROMPT


@pytest.fixture
def model(fake_provider: FakeProvider) -> FakeProvider:
    def reply(request: ChatRequest) -> str | Exception:
        if is_suggestion(request):
            return json.dumps({"questions": FOLLOWUPS})
        return "ANSWERBODY look at 4769 [S1]."

    fake_provider.script = reply
    return fake_provider


async def settled() -> None:
    """Wait for the background work of the live hub."""
    with anyio.fail_after(5):
        while live_channel.hub._tasks:  # noqa: ASYNC110 - no event to wait on
            await anyio.sleep(0.01)


async def last_answer(c: AsyncClient, sid: str) -> dict[str, Any]:
    return (await messages(c, sid))[-1]


@pytest.mark.integration
async def test_stored_with_the_answer_and_counted(
    boss: AsyncClient, on: None, general_id: str, model: FakeProvider, db_session: AsyncSession
) -> None:
    await shared_doc(boss, general_id, KERBEROS + " DOCBODY", title="Kerb")
    sid = await new_session(boss)
    assert (await ask(boss, sid, QUESTION))[-1][0] == "done"
    await settled()
    assert (await last_answer(boss, sid))["suggestions"] == FOLLOWUPS
    assert (await messages(boss, sid))[0]["suggestions"] == []
    request = model.requests[-1]
    assert is_suggestion(request) and "DOCBODY" not in str(request)
    assert request.max_tokens == suggestions.MAX_TOKENS
    rows = (await db_session.execute(text("SELECT purpose FROM usage_events ORDER BY 1"))).all()
    assert [r[0] for r in rows] == ["answer", "suggestions"]
    assert len(await messages(boss, sid)) == 2  # nothing is sent by itself


@pytest.mark.integration
async def test_off_by_default_and_per_session(
    boss: AsyncClient, general_id: str, model: FakeProvider, db_session: AsyncSession
) -> None:
    await shared_doc(boss, general_id, KERBEROS, title="Kerb")
    sid = await new_session(boss)
    assert (await boss.get(f"{API}/auth/me")).json()["suggestions_enabled"] is False
    await ask(boss, sid, QUESTION)
    await settled()
    await boss.patch(f"{API}/settings", json=settings_patch({"suggestions_enabled": True}))
    assert (await boss.get(f"{API}/auth/me")).json()["suggestions_enabled"] is True
    assert (await boss.get(f"{API}/sessions/{sid}")).json()["suggestions_enabled"] is True
    r = await boss.patch(f"{API}/sessions/{sid}", json={"suggestions_enabled": False})
    assert r.status_code == 200 and r.json()["suggestions_enabled"] is False
    event = (await audit_events(db_session, "session.updated"))[-1]
    assert event.details["changed"] == ["suggestions_enabled"]
    assert event.details["suggestions_enabled"] is False
    await ask(boss, sid, QUESTION)
    await settled()
    created = await boss.post(
        f"{API}/sessions",
        json={"title": "t", "provider": "local", "model": "m", "suggestions_enabled": False},
    )
    assert created.json()["suggestions_enabled"] is False
    recorded = {
        str(e.target_id): e.details["suggestions_enabled"]
        for e in await audit_events(db_session, "session.created")
    }
    assert recorded == {sid: True, created.json()["id"]: False}
    assert not any(is_suggestion(r) for r in model.requests)
    r = await boss.patch(f"{API}/sessions/{sid}", json={"suggestions_enabled": None})
    assert r.status_code == 422


@pytest.mark.integration
async def test_none_without_material_or_after_a_failure(
    boss: AsyncClient, on: None, general_id: str, model: FakeProvider
) -> None:
    sid = await new_session(boss)
    await ask(boss, sid, "zzqx plugh")
    await settled()
    assert not any(is_suggestion(r) for r in model.requests)
    await shared_doc(boss, general_id, KERBEROS, title="Kerb")
    model.script = lambda r: (
        ProviderError("unavailable", "down") if is_suggestion(r) else "Fine [S1]."
    )
    assert (await ask(boss, sid, QUESTION))[-1][0] == "done"
    await settled()
    assert any(is_suggestion(r) for r in model.requests)
    last = await last_answer(boss, sid)
    assert last["status"] == "complete" and last["suggestions"] == []


@pytest.mark.integration
async def test_withheld_with_the_answer_live_and_saved(
    boss: AsyncClient,
    on: None,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    general_id: str,
    model: FakeProvider,
    app: Any,
    db_session: AsyncSession,
) -> None:
    bob = await client_for(await make_user("bob", role="editor"))
    narrow = await client_for(await make_user("narrow", permissions=["sessions.use"]))
    await shared_doc(boss, general_id, KERBEROS, title="Kerb")
    sid = await new_session(boss)
    await share(boss, sid)

    async def headers(name: str) -> dict[str, str]:
        user = (await db_session.execute(select(User).where(User.username == name))).scalar_one()
        return await auth_headers(user)

    async with live(app) as room:
        mine = await room.open(sid, await headers("boss"))
        reader = await room.open(sid, await headers("bob"))
        blind = await room.open(sid, await headers("narrow"))
        await ask(boss, sid, QUESTION)
        for stream in (mine, reader):
            event = await wait_for(stream, "answer.suggestions")
            assert event["suggestions"] == FOLLOWUPS
        await settled()
        await wait_for(blind, "answer.done")
        assert of(blind, "answer.suggestions") == [] and FOLLOWUPS[0].encode() not in blind.body
        answer = await last_answer(boss, sid)
        assert of(reader, "answer.suggestions")[0]["message_id"] == answer["id"]
    assert (await last_answer(bob, sid))["suggestions"] == FOLLOWUPS
    withheld = await last_answer(narrow, sid)
    assert withheld["redacted"] and withheld["suggestions"] == []


@pytest.mark.integration
async def test_access_lost_before_the_suggestions_arrive(
    boss: AsyncClient,
    on: None,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    general_id: str,
    model: FakeProvider,
    app: Any,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Decided again when they are sent, not when the answer was streamed."""
    bob_user = await make_user("bob", role="editor")
    # Written by somebody else: the session owner's own documents were acknowledged.
    carol = await client_for(await make_user("carol", role="editor"))
    doc = await shared_doc(carol, general_id, KERBEROS, title="Kerb")
    sid = await new_session(boss)
    await share(boss, sid)
    original = suggestions.generate

    async def meanwhile(*args: Any) -> list[str]:
        found = await original(*args)
        await db_session.execute(
            text("UPDATE documents SET visibility = 'personal' WHERE id = :d"), {"d": doc}
        )
        await db_session.commit()
        return found

    monkeypatch.setattr(suggestions, "generate", meanwhile)
    async with live(app) as room:
        reader = await room.open(sid, await auth_headers(bob_user))
        await ask(boss, sid, QUESTION)
        await settled()
        await wait_for(reader, "answer.done")
        assert of(reader, "answer.delta") and of(reader, "answer.suggestions") == []


@pytest.mark.integration
async def test_the_at_field_applies_to_the_answer_sent_back(
    boss: AsyncClient,
    on: None,
    general_id: str,
    model: FakeProvider,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cid = await collection(boss, "Closing", ["local"])
    doc = await shared_doc(boss, cid, KERBEROS, title="Kerb")
    sid = await new_session(boss)
    await pin(boss, sid, doc)
    original = pipeline.barrier
    calls = 0

    async def closing(*args: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 2:
            await db_session.execute(
                text("UPDATE collections SET allowed_providers = '{}' WHERE id = :c"), {"c": cid}
            )
            await db_session.commit()
        return await original(*args)

    monkeypatch.setattr(pipeline, "barrier", closing)
    assert (await ask(boss, sid, QUESTION))[-1][0] == "done"
    await settled()
    assert calls == 2 and not any(is_suggestion(r) for r in model.requests)
    assert (await last_answer(boss, sid))["suggestions"] == []


@pytest.mark.integration
@pytest.mark.parametrize("asker_owns", [False, True])
async def test_a_participant_who_asked_is_checked_again_too(
    boss: AsyncClient,
    on: None,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    general_id: str,
    model: FakeProvider,
    app: Any,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    asker_owns: bool,
) -> None:
    """Having asked is enough for the session owner only, as in the message list."""
    bob_user = await make_user("bob", role="editor")
    bob = await client_for(bob_user)
    carol = await client_for(await make_user("carol", role="editor"))
    doc = await shared_doc(carol, general_id, KERBEROS, title="Kerb")
    asker, owner = bob, bob if asker_owns else boss
    sid = await new_session(owner)
    r = await owner.patch(f"{API}/sessions/{sid}", json={"team_access": "write"})
    assert r.status_code == 200, r.text
    original = suggestions.generate

    async def meanwhile(*args: Any) -> list[str]:
        found = await original(*args)
        await db_session.execute(
            text("UPDATE documents SET visibility = 'personal' WHERE id = :d"), {"d": doc}
        )
        await db_session.commit()
        return found

    monkeypatch.setattr(suggestions, "generate", meanwhile)
    async with live(app) as room:
        stream = await room.open(sid, await auth_headers(bob_user))
        await ask(asker, sid, QUESTION)
        await settled()
        await wait_for(stream, "answer.done")
        assert of(stream, "answer.delta")
        if asker_owns:
            await wait_for(stream, "answer.suggestions")
        else:
            assert of(stream, "answer.suggestions") == []
    assert (await last_answer(asker, sid))["suggestions"] == (FOLLOWUPS if asker_owns else [])
