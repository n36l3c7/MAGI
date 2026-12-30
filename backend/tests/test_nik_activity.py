"""What MAGI did through Nik, as people read it: the structured view of the results and
``GET /sessions/{id}/nik-activity``. The view is content of Nik like the result: the same
readers, the same restrictions, and never given to the model."""

import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import user_deletion
from tests.conftest import ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.helpers import set_locality
from tests.mock_nik import MockNik, _body, _json, _op, _ref, served
from tests.mock_nik import openapi as document
from tests.nik_helpers import API, ok, set_up
from tests.test_orchestrator_api import new_session
from tests.test_participant_asking import ask_ok, invite
from tests.tool_helpers import call, calls_of, everything, results

pytestmark = pytest.mark.integration

COMMAND = "es-search host=WS-77"
ROW = "Quokka-4471"
ANSWER = {"status": "done", "command": COMMAND, "output": [{"host": ROW, "count": 3}]}
# What the model is given for ``ANSWER``: the same as before there was a view.
GIVEN = json.dumps(ANSWER, separators=(",", ":"), sort_keys=True)


@pytest.fixture(autouse=True)
def _setup(fake_provider: FakeProvider, fake_embedder: Any) -> None:
    pass


@pytest.fixture
async def ann(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    held = [
        *("sessions.use", "sessions.collaborate", "sessions.tools.approve", "documents.write_own"),
        *("documents.read_shared", "integrations.nik.use", "integrations.nik.write"),
    ]
    return await client_for(await make_user("ann", permissions=held))


@pytest.fixture
async def boss(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    return await client_for(await make_user("boss", role="admin"))


@asynccontextmanager
async def nik(boss: AsyncClient, **more: Any) -> AsyncIterator[MockNik]:
    """``more``: fields the answer of the query has besides the usual ones."""
    described = document()
    described["paths"]["/api/playground/query"] = {
        "post": _op("run_command", "playground", body=_body(_ref("Query")))
    }
    mock = MockNik(document=described)
    mock.answers[("POST", "/api/playground/query")] = lambda _: _json({**ANSWER, **more})
    with served(mock):
        await set_up(boss)
        yield mock


def query(call_id: str = "c1") -> Any:
    return call("nik__run_command", call_id, body={"query": COMMAND})


async def activity(c: AsyncClient, sid: str, **params: Any) -> dict[str, Any]:
    return dict(await ok(await c.get(f"{API}/sessions/{sid}/nik-activity", params=params)))


async def asked(c: AsyncClient, fake: FakeProvider, turns: list[Any], **session: Any) -> Any:
    sid = await new_session(c, **session)
    fake.turns = [*(["before"] * len(fake.requests)), *turns, "Done."]
    events = await ask_ok(c, sid, "q")
    return sid, events[-1][1]["message_id"], events


async def test_a_query_ends_with_its_view_stored_and_the_model_text_unchanged(
    boss: AsyncClient, ann: AsyncClient, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    async with nik(boss):
        sid, mid, events = await asked(ann, fake_provider, [[query()]])
        (given,) = results(fake_provider)
        assert given.replace("&quot;", '"').count("HTTP 200\n" + GIVEN) == 1
        assert "result_view" not in everything(fake_provider)
        (made,) = await calls_of(ann, sid, mid)
    view = {
        "kind": "table",
        "columns": ["host", "count"],
        "rows": [[ROW, "3"]],
        "total": 1,
        "shown": 1,
    }
    assert made["result_view"] == view and made["source"] == "nik"
    assert made["operation"] == {"method": "POST", "path": "/api/playground/query"}
    stored = (await db_session.execute(text("SELECT result_view FROM tool_calls"))).scalar_one()
    await db_session.commit()
    assert stored == view
    # Events of the run carry neither the result nor its view.
    told = [data["call"] for name, data in events if name in ("tool_call", "tool_result")]
    assert told and all("result_view" not in c and "result" not in c for c in told)


async def test_the_activity_of_a_session(
    boss: AsyncClient, ann: AsyncClient, fake_provider: FakeProvider
) -> None:
    async with nik(boss):
        sid, mid, _ = await asked(
            ann,
            fake_provider,
            [
                [query("a"), call("nik__get_incident", "b", incident_id="inc-1")],
                [call("nik__search", "c", q="phishing")],
            ],
        )
        fake_provider.turns = [
            *(["before"] * len(fake_provider.requests)),
            [call("nik__find_operation", "d", query="notes"), call("search_knowledge", query="x")],
            "Done.",
        ]
        second = (await ask_ok(ann, sid, "again"))[-1][1]["message_id"]
        out = await activity(ann, sid)
        assert (out["total"], out["limit"], out["offset"]) == (4, 50, 0)
        items = out["items"]
        assert [i["tool"] for i in items] == [
            *("nik__run_command", "nik__get_incident", "nik__search", "nik__find_operation"),
        ]
        assert [i["category"] for i in items] == ["query", "incident", "search", "other"]
        assert [i["message_id"] for i in items] == [mid, mid, mid, second]
        assert [(i["step"], i["ordinal"]) for i in items[:3]] == [(1, 1), (1, 2), (2, 1)]
        first, incident, search, _ = items
        assert first["arguments"] == {"body": {"query": COMMAND}}
        assert first["summary"] == "HTTP 200" and first["status"] == "done"
        assert first["result_view"]["rows"] == [[ROW, "3"]] and not first["withheld"]
        assert incident["result_view"]["kind"] == "record" and incident["web_url"]
        assert search["result_view"]["kind"] == "table"

        page = await activity(ann, sid, limit=2, offset=1)
        assert page["total"] == 4 and page["items"] == items[1:3]
        r = await ann.get(f"{API}/sessions/{sid}/nik-activity", params={"limit": 201})
        assert r.status_code == 422


async def test_who_may_read_the_session(
    boss: AsyncClient,
    ann: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
) -> None:
    held = ["sessions.use", "sessions.collaborate", "documents.read_shared"]
    user = await make_user("eve", permissions=[*held, "integrations.nik.use"])
    eve = await client_for(user)
    without = await make_user("bob", permissions=held)
    bob = await client_for(without)
    async with nik(boss):
        sid, mid, _ = await asked(ann, fake_provider, [[query()]])

        # Not a member: the same as a session that does not exist.
        hidden = await eve.get(f"{API}/sessions/{sid}/nik-activity")
        missing = await eve.get(f"{API}/sessions/{uuid.uuid4()}/nik-activity")
        assert hidden.status_code == missing.status_code == 404
        assert hidden.json() == missing.json()

        await invite(ann, sid, user, "read")
        (item,) = (await activity(eve, sid))["items"]
        assert item["result_view"]["rows"] == [[ROW, "3"]] and not item["withheld"]

        # A member without the permission of the tool: the call, and nothing of it.
        await invite(ann, sid, without, "read")
        out = await activity(bob, sid)
        (item,) = out["items"]
        assert item["withheld"] is True and item["arguments"] == {} and item["summary"] == ""
        assert item["result_view"] is None and item["operation"] is None
        assert item["web_url"] is None and item["tlp"] is None
        assert ROW not in json.dumps(out) and COMMAND not in json.dumps(out)
        (made,) = await calls_of(bob, sid, mid)
        assert made["result_view"] is None and ROW not in json.dumps(made)
        r = await bob.get(f"{API}/sessions/{sid}/messages/{mid}/steps/2/context")
        assert ROW not in r.text


async def test_a_result_the_at_field_blocks_has_no_view(
    boss: AsyncClient, ann: AsyncClient, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    await set_locality(db_session, "claude", "external")
    async with nik(boss, tlp="red"):  # the answer says it is TLP:RED
        sid, _, _ = await asked(ann, fake_provider, [[query()]], provider="claude")
        out = await activity(ann, sid)
    (item,) = out["items"]
    assert item["at_field_blocked"] is True and item["result_view"] is None
    assert ROW not in json.dumps(out) and ROW not in everything(fake_provider)
    stored = await db_session.execute(text("SELECT result_view FROM tool_calls"))
    assert stored.scalar_one() is None
    await db_session.commit()


async def test_the_view_is_in_no_export_and_no_saved_research(
    boss: AsyncClient, ann: AsyncClient, fake_provider: FakeProvider
) -> None:
    collection = await ok(
        await boss.post(
            f"{API}/collections", json={"name": "Research", "allowed_providers": ["local"]}
        ),
        201,
    )
    async with nik(boss):
        sid, _, _ = await asked(ann, fake_provider, [[query()]], provider="local")
    for form in ("markdown", "docx"):
        r = await ann.get(f"{API}/sessions/{sid}/export", params={"format": form})
        assert r.status_code == 200, r.text
        assert ROW.encode() not in r.content
    saved = await ann.post(
        f"{API}/sessions/{sid}/save-as-document",
        json={"title": "Saved", "collection_id": collection["id"]},
    )
    assert saved.status_code == 201, saved.text
    assert ROW not in saved.text
    exported = await ann.get(f"{API}/documents/{saved.json()['id']}/export")
    assert exported.status_code == 200 and ROW not in exported.text


async def test_erasing_the_result_text_erases_the_view(
    boss: AsyncClient, ann: AsyncClient, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    """The deletion of a user empties what was made from their documents, view included."""
    collection = await ok(
        await boss.post(
            f"{API}/collections", json={"name": "Notes", "allowed_providers": ["local"]}
        ),
        201,
    )
    async with nik(boss):
        await asked(ann, fake_provider, [[query()]], provider="local")
    note = await ok(
        await ann.post(
            f"{API}/documents",
            json={"collection_id": collection["id"], "title": "Mine", "content": "Text."},
        ),
        201,
    )
    await db_session.execute(
        text(
            "INSERT INTO tool_call_documents (tool_call_id, document_id) "
            "SELECT id, :d FROM tool_calls"
        ),
        {"d": note["id"]},
    )
    await user_deletion._empty_documents(db_session, {uuid.UUID(note["id"])}, datetime.now(UTC))
    stored = await db_session.execute(text("SELECT result_text, result_view FROM tool_calls"))
    assert stored.one() == ("", None)
    await db_session.commit()
