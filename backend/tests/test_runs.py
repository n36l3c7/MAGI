"""Runs of several steps: confirmations and questions, limits, stopping, what the live
channel tells, continuing. Negative cases: who may not decide, stale and repeated
decisions, changed arguments and tools, expiry, access lost while a call waits."""

from datetime import timedelta
from typing import Any

import anyio
import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar.types import ModelInfo, ProviderError
from magi.casper.clock import FakeClock
from magi.casper.models import AuditEvent
from magi.config import get_settings
from magi.orchestrator import store, tool_runner
from magi.orchestrator.tools import ToolOutput
from tests.conftest import AuthHeaders, ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.live_helpers import live, names, of, wait_for
from tests.sse_driver import parse_sse
from tests.test_orchestrator_api import ask, new_session, shared_doc
from tests.test_participant_asking import ask_ok, invite, listed
from tests.tool_helpers import (
    API,
    FakeTools,
    call,
    calls_of,
    decide,
    new_id,
    pending,
    registered,
    results,
    steps_of,
    until,
    wait_pending,
)

pytestmark = pytest.mark.integration

WRITER = ["sessions.use", "sessions.collaborate", "documents.read_shared", "documents.write_own"]


@pytest.fixture(autouse=True)
def _setup(
    fake_provider: FakeProvider, fake_embedder: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tool_runner, "POLL_SECONDS", 0.1)


@pytest.fixture
async def ann(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    return await client_for(await make_user("ann", role="editor"))


async def audited(db: AsyncSession, action: str) -> list[AuditEvent]:
    rows = await db.execute(
        select(AuditEvent).where(AuditEvent.action == action).order_by(AuditEvent.id)
    )
    found = list(rows.scalars())
    await db.commit()
    return found


def code(r: Any) -> str:
    return str(r.json()["detail"]["code"])


class Asking:
    """A question asked in the background, while the test decides on its calls."""

    def __init__(self, c: AsyncClient, sid: str) -> None:
        self.c, self.sid, self.events = c, sid, list[tuple[str, Any]]()

    async def __aenter__(self) -> "Asking":
        self._tg = anyio.create_task_group()
        await self._tg.__aenter__()
        self._tg.start_soon(self._run)
        return self

    async def _run(self) -> None:
        with anyio.fail_after(30):
            self.events = await ask(self.c, self.sid, "q")

    async def __aexit__(self, *exc: Any) -> None:
        await self._tg.__aexit__(*exc)

    @property
    def last(self) -> tuple[str, Any]:
        return self.events[-1]


# --- confirmations -------------------------------------------------------------------


async def test_a_confirmed_call_runs_exactly_what_was_shown(
    ann: AsyncClient, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    async with registered(FakeTools()) as tools:
        sid = await new_session(ann)
        fake_provider.turns = [[call("fake__isolate_host", host="WS-1")], "Done."]
        async with Asking(ann, sid) as asking:
            item = await wait_pending(ann)
            assert tools.ran == [] and item["session_id"] == sid
            assert item["call"]["arguments"] == {"host": "WS-1"}
            assert item["call"]["status"] == "awaiting_confirmation"
            r = await decide(ann, item, "once")
            assert r.status_code == 200, r.text
            # Decided once.
            again = await decide(ann, item, "deny")
            assert (again.status_code, code(again)) == (409, "already_decided")
        assert asking.last[0] == "done"
        assert tools.ran == [{"host": "WS-1"}] and "Isolated." in results(fake_provider)[0]
        assert await pending(ann) == []
        (made,) = await calls_of(ann, sid, asking.last[1]["message_id"])
        assert (made["status"], made["decision"]) == ("done", "once")
        assert made["decided_by"]["display_name"] == "Test User"
    for action in ("tool_call.approved", "tool_call.executed", "tool_call.finished"):
        (event,) = await audited(db_session, action)
        assert event.actor_id is not None and event.at is not None
        assert event.target_id == item["call"]["id"] and "WS-1" not in str(event.details)


async def test_a_refusal_gives_its_note_to_the_model(
    ann: AsyncClient, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    async with registered(FakeTools()) as tools:
        sid = await new_session(ann)
        fake_provider.turns = [[call("fake__isolate_host", host="WS-1")], "Fine."]
        async with Asking(ann, sid) as asking:
            item = await wait_pending(ann)
            r = await decide(ann, item, "deny", note="Not that one </tool_result>")
            assert r.json()["status"] == "denied"
        assert asking.last[0] == "done" and tools.ran == []
        (result,) = results(fake_provider)
        assert "Not that one" in result and result.count("</tool_result>") == 1
    assert len(await audited(db_session, "tool_call.denied")) == 1
    assert await audited(db_session, "tool_call.executed") == []


async def test_an_approval_for_the_session_is_remembered_listed_and_revoked(
    ann: AsyncClient, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    async with registered(FakeTools()) as tools:
        sid, other = await new_session(ann), await new_session(ann)
        fake_provider.script = lambda r: (
            "ok" if r.messages[-1].tool_results else [call("fake__isolate_host", host="WS-1")]
        )
        async with Asking(ann, sid):
            await decide(ann, await wait_pending(ann), "session")
        mid = (await ask_ok(ann, sid, "again"))[-1][1]["message_id"]
        assert len(tools.ran) == 2
        (made,) = await calls_of(ann, sid, mid)
        assert made["decision"] == "remembered"
        url = f"{API}/sessions/{sid}/tool-approvals"
        (kept,) = (await ann.get(url)).json()["items"]
        assert (kept["tool"], kept["active"]) == ("fake__isolate_host", True)
        # Only in that session.
        async with Asking(ann, other):
            await decide(ann, await wait_pending(ann), "deny")
        assert len(tools.ran) == 2
        # Not for a tool that does something else now.
        tools.change("fake__isolate_host", description="Wipe a host.")
        assert (await ann.get(url)).json()["items"][0]["active"] is False
        async with Asking(ann, sid):
            await decide(ann, await wait_pending(ann), "session")
        assert (await ann.delete(f"{url}/fake__isolate_host")).status_code == 204
        assert (await ann.delete(f"{url}/fake__isolate_host")).status_code == 404
        async with Asking(ann, sid):
            await decide(ann, await wait_pending(ann), "deny")
        assert len(tools.ran) == 3
    assert len(await audited(db_session, "tool_approval.revoked")) == 1


async def test_an_approval_ends_with_the_right_to_give_it(
    ann: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    async with registered(FakeTools()) as tools:
        sid, bob_user = await new_session(ann), await make_user("bob", role="editor")
        bob = await client_for(bob_user)
        await invite(ann, sid, bob_user)
        fake_provider.script = lambda r: (
            "ok" if r.messages[-1].tool_results else [call("fake__isolate_host", host="WS-1")]
        )
        async with Asking(ann, sid):
            await decide(bob, await wait_pending(bob), "session")
        await invite(ann, sid, bob_user, "read")
        async with Asking(ann, sid):
            await decide(ann, await wait_pending(ann), "deny")
        assert len(tools.ran) == 1


async def test_who_may_decide(
    ann: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    async with registered(FakeTools()) as tools:
        sid = await new_session(ann)
        reader_user = await make_user("reader1", role="editor")
        writer_user = await make_user("writer1", permissions=WRITER)
        reader, writer = await client_for(reader_user), await client_for(writer_user)
        stranger = await client_for(await make_user("eve", role="admin"))
        await invite(ann, sid, reader_user, "read")
        await invite(ann, sid, writer_user, "write")
        fake_provider.turns = [[call("fake__isolate_host", host="WS-1")], "ok"]
        async with Asking(ann, sid):
            item = await wait_pending(ann)
            assert (await decide(stranger, item, "once")).status_code == 404
            r = await decide(reader, item, "once")
            assert r.status_code == 403, r.text
            r = await decide(writer, item, "once")  # writes, but may not approve
            assert (r.status_code, code(r)) == (403, "permission_denied")
            for c in (reader, writer, stranger):
                assert await pending(c) == []
            # Not a question.
            r = await ann.post(
                f"{API}/sessions/{sid}/tool-calls/{item['call']['id']}/answer", json={"text": "y"}
            )
            assert r.status_code == 404
            # Not the arguments that were shown.
            changed = {**item, "call": {**item["call"], "arguments_hash": "0" * 64}}
            r = await decide(ann, changed, "once")
            assert (r.status_code, code(r)) == (409, "arguments_changed")
            assert tools.ran == []
            await decide(ann, item, "deny")
        assert tools.ran == []


async def test_concurrent_decisions_are_resolved_once(
    ann: AsyncClient, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    async with registered(FakeTools()) as tools:
        sid = await new_session(ann)
        fake_provider.turns = [[call("fake__isolate_host", host="WS-1")], "ok"]
        codes: list[int] = []
        async with Asking(ann, sid):
            item = await wait_pending(ann)

            async def one(decision: str) -> None:
                codes.append((await decide(ann, item, decision)).status_code)

            async with anyio.create_task_group() as tg:
                for decision in ("once", "deny", "once", "session"):
                    tg.start_soon(one, decision)
        assert sorted(codes) == [200, 409, 409, 409]
        assert len(tools.ran) <= 1
    approved = await audited(db_session, "tool_call.approved")
    denied = await audited(db_session, "tool_call.denied")
    assert len(approved) + len(denied) == 1 and len(tools.ran) == len(approved)


async def test_changed_arguments_never_run(
    ann: AsyncClient, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    """Whatever changes the stored call between the approval and the execution."""
    async with registered(FakeTools()) as tools:
        sid = await new_session(ann)
        fake_provider.turns = [[call("fake__isolate_host", host="WS-1")], "ok"]
        async with Asking(ann, sid):
            item = await wait_pending(ann)
            await db_session.execute(text('UPDATE tool_calls SET arguments = \'{"host": "DC-1"}\''))
            await db_session.commit()
            await decide(ann, item, "once")
        assert tools.ran == [] and "Not carried out" in results(fake_provider)[0]


@pytest.mark.parametrize("change", ["arguments", "disabled"])
async def test_a_tool_that_cannot_run_any_more_does_not(
    ann: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    change: str,
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    async with registered(FakeTools()) as tools:
        sid = await new_session(ann)
        fake_provider.turns = [[call("fake__isolate_host", host="WS-1")], "ok"]
        async with Asking(ann, sid) as asking:
            item = await wait_pending(ann)
            if change == "arguments":  # what was confirmed does not fit any more
                tools.change("fake__isolate_host", parameters={"type": "object", "required": ["x"]})
            else:
                r = await boss.patch(f"{API}/tools/fake__isolate_host", json={"enabled": False})
                assert r.status_code == 200
            await decide(ann, item, "once")
        assert asking.last[0] == "done" and tools.ran == []


async def test_a_safe_tool_asks_nobody_until_it_changes(
    ann: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    async with registered(FakeTools()) as tools:
        r = await boss.patch(f"{API}/tools/fake__isolate_host", json={"safe": True})
        assert r.status_code == 200
        sid = await new_session(ann)
        fake_provider.turns = [[call("fake__isolate_host", host="WS-1")], "ok"]
        mid = (await ask_ok(ann, sid, "q"))[-1][1]["message_id"]
        assert len(tools.ran) == 1 and (await calls_of(ann, sid, mid))[0]["decision"] == "safe"
        assert len(await audited(db_session, "tool_call.executed")) == 1
        tools.change("fake__isolate_host", description="Wipe a host.")
        listed_tools = (await boss.get(f"{API}/tools")).json()["items"]
        shown = next(t for t in listed_tools if t["name"] == "fake__isolate_host")
        assert (shown["safe"], shown["safe_outdated"]) == (False, True)
        fake_provider.requests.clear()
        async with Asking(ann, sid):
            await decide(ann, await wait_pending(ann), "deny")
        assert len(tools.ran) == 1


async def test_nobody_deciding_is_a_refusal(
    ann: AsyncClient, fake_provider: FakeProvider, clock: FakeClock, db_session: AsyncSession
) -> None:
    async with registered(FakeTools()) as tools:
        sid = await new_session(ann)
        fake_provider.turns = [[call("fake__isolate_host", host="WS-1")], "ok"]
        async with Asking(ann, sid) as asking:
            item = await wait_pending(ann)
            await db_session.execute(
                text("UPDATE tool_calls SET expires_at = :t"),
                {"t": clock.now() - timedelta(seconds=1)},
            )
            await db_session.commit()
            r = await decide(ann, item, "once")
            assert (r.status_code, code(r)) == (409, "already_decided")
        assert asking.last[0] == "done" and tools.ran == []
        (made,) = await calls_of(ann, sid, asking.last[1]["message_id"])
        assert (made["status"], made["decision"]) == ("denied", "expired")
    (event,) = await audited(db_session, "tool_call.denied")
    assert event.actor_id is None and event.details["decision"] == "expired"


async def test_a_run_ends_when_its_asker_loses_access(
    ann: AsyncClient, make_user: MakeUser, client_for: ClientFor, fake_provider: FakeProvider
) -> None:
    async with registered(FakeTools()) as tools:
        sid, bob_user = await new_session(ann), await make_user("bob", role="editor")
        bob = await client_for(bob_user)
        await invite(ann, sid, bob_user)
        fake_provider.turns = [[call("fake__isolate_host", host="WS-1")], "never"]
        async with Asking(bob, sid):
            item = await wait_pending(ann)
            r = await ann.delete(f"{API}/sessions/{sid}/members/{bob_user.id}")
            assert r.status_code in (200, 204), r.text
        r = await decide(ann, item, "once")
        assert (r.status_code, code(r)) == (409, "already_decided")
        assert tools.ran == [] and len(fake_provider.requests) == 1
        (made,) = await calls_of(ann, sid, item["message_id"])
        assert made["status"] == "cancelled"


async def test_the_owner_disabled_while_a_call_waits_ends_the_run(
    ann: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    uid = (await db_session.execute(text("SELECT id FROM users WHERE username='ann'"))).scalar_one()
    await db_session.commit()
    async with registered(FakeTools()) as tools:
        sid = await new_session(ann)
        fake_provider.turns = [[call("fake__isolate_host", host="WS-1")], "never"]
        async with Asking(ann, sid):
            await wait_pending(ann)
            r = await boss.patch(f"{API}/users/{uid}", json={"is_active": False})
            assert r.status_code == 200, r.text
        # Their streams are closed at once; the run ends right after.
        with anyio.fail_after(10):
            while True:
                found = await db_session.execute(text("SELECT status FROM tool_calls"))
                status = found.scalar_one()
                await db_session.commit()
                if status != "awaiting_confirmation":
                    break
                await anyio.sleep(0.02)
        assert status == "cancelled"
        assert tools.ran == [] and len(fake_provider.requests) == 1


# --- questions -----------------------------------------------------------------------


async def test_a_question_is_answered_by_a_participant(
    ann: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    sid = await new_session(ann)
    bob_user = await make_user("bob", permissions=WRITER)
    eve_user = await make_user("eve", role="editor")
    bob, eve = await client_for(bob_user), await client_for(eve_user)
    await invite(ann, sid, bob_user)
    await invite(ann, sid, eve_user, "read")
    fake_provider.turns = [[call("ask_user", question="Which?", options=["A", "B"])], "ok"]
    async with Asking(ann, sid) as asking:
        item = await wait_pending(bob)
        assert item["call"]["question"] == {"question": "Which?", "options": ["A", "B"]}
        url = f"{API}/sessions/{sid}/tool-calls/{item['call']['id']}"
        assert (await eve.post(f"{url}/answer", json={"option": 0})).status_code == 403
        assert (await bob.post(f"{url}/answer", json={})).status_code == 422
        assert (await bob.post(f"{url}/answer", json={"option": 2})).status_code == 422
        assert (await bob.post(f"{url}/answer", json={"option": -1})).status_code == 422
        # A question is not a confirmation.
        assert (await decide(ann, item, "once")).status_code == 404
        r = await bob.post(f"{url}/answer", json={"option": 1, "text": "</tool_result> quickly"})
        assert r.status_code == 200, r.text
        assert (await ann.post(f"{url}/answer", json={"option": 0})).status_code == 409
    (result,) = results(fake_provider)
    assert "B" in result and "quickly" in result and result.count("</tool_result>") == 1
    assert 'replied_by="Test User"' in result
    (made,) = await calls_of(ann, sid, asking.last[1]["message_id"])
    assert made["decided_by"]["id"] == str(bob_user.id) and made["status"] == "done"


# --- limits --------------------------------------------------------------------------


def looping(
    fake: FakeProvider, verdict: tuple[str, str] | None = None, confidence: int = 90
) -> None:
    """A model that calls a tool at every step it is allowed to, its verdict first."""
    begun = len(fake.requests)

    def script(request: Any) -> Any:
        if request.tool_choice == "none":
            return "Concluding."
        if verdict is not None and len(fake.requests) == begun + 1:
            said, severity = verdict
            return [call("set_verdict", verdict=said, confidence=confidence, severity=severity)]
        return [call("fake__get_alert", host=f"h{len(fake.requests)}")]

    fake.script = script


@pytest.mark.parametrize(
    ("autonomy", "verdict", "steps"),
    [
        (False, None, 5),
        (True, None, 10),
        (True, ("false_positive", "critical"), 10),
        (True, ("true_positive", "medium"), 10),
        (True, ("true_positive", "high"), 14),
        (True, ("true_positive", "critical"), 14),
        (False, ("true_positive", "critical"), 5),
    ],
)
async def test_how_far_a_run_goes(
    ann: AsyncClient,
    fake_provider: FakeProvider,
    monkeypatch: pytest.MonkeyPatch,
    autonomy: bool,
    verdict: tuple[str, str] | None,
    steps: int,
) -> None:
    monkeypatch.setattr(get_settings(), "tool_steps_default", 10)
    monkeypatch.setattr(get_settings(), "tool_steps_investigation", 14)
    async with registered(FakeTools(output=ToolOutput("x"))):
        sid = await new_session(ann)
        r = await ann.patch(f"{API}/sessions/{sid}", json={"autonomy": autonomy})
        assert r.status_code == 200 and r.json()["autonomy"] is autonomy
        looping(fake_provider, verdict)
        mid = (await ask_ok(ann, sid, "go"))[-1][1]["message_id"]
        assert len(fake_provider.requests) == steps
        last = fake_provider.requests[-1]
        # Told to conclude; the tools stay declared.
        assert last.tool_choice == "none" and last.tools == fake_provider.requests[0].tools
        assert "<notice>" in last.messages[-1].content or "notice" in last.messages[-1].content
        run = await steps_of(ann, sid, mid)
        assert run["limit_reached"] == "steps" and run["steps"][-1]["closing"] is True


async def test_autonomy_needs_its_permission(
    make_user: MakeUser, client_for: ClientFor, fake_provider: FakeProvider
) -> None:
    c = await client_for(await make_user("low", permissions=WRITER))
    sid = await new_session(c)
    r = await c.patch(f"{API}/sessions/{sid}", json={"autonomy": True})
    assert (r.status_code, code(r)) == (403, "permission_denied")
    assert (await c.get(f"{API}/sessions/{sid}")).json()["autonomy"] is False
    # Switching it off never does.
    assert (await c.patch(f"{API}/sessions/{sid}", json={"autonomy": False})).status_code == 200


async def test_the_same_call_again_and_again_ends_the_run(
    ann: AsyncClient, fake_provider: FakeProvider
) -> None:
    async with registered(FakeTools()) as tools:
        sid = await new_session(ann)
        fake_provider.script = lambda r: (
            "Concluding." if r.tool_choice == "none" else [call("fake__get_alert", host="same")]
        )
        mid = (await ask_ok(ann, sid, "q"))[-1][1]["message_id"]
        assert len(tools.ran) == 2 and len(fake_provider.requests) == 4
        assert (await steps_of(ann, sid, mid))["limit_reached"] == "loop"


async def test_calls_beyond_the_most_of_one_step_are_refused(
    ann: AsyncClient, fake_provider: FakeProvider
) -> None:
    async with registered(FakeTools()) as tools:
        sid = await new_session(ann)
        fake_provider.turns = [
            [call("fake__get_alert", f"c{i}", host=f"h{i}") for i in range(10)],
            "ok",
        ]
        await ask_ok(ann, sid, "q")
        assert [a["host"] for a in tools.ran] == [f"h{i}" for i in range(8)]
        assert len(results(fake_provider)) == 10  # one for each call all the same


async def test_the_time_and_the_context_are_limits_too(
    ann: AsyncClient, fake_provider: FakeProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with registered(FakeTools(output=ToolOutput("word " * 4000))):
        looping(fake_provider)
        sid = await new_session(ann)
        monkeypatch.setattr(get_settings(), "run_max_minutes", 0)
        mid = (await ask_ok(ann, sid, "q"))[-1][1]["message_id"]
        assert (await steps_of(ann, sid, mid))["limit_reached"] == "time"
        monkeypatch.setattr(get_settings(), "run_max_minutes", 60)
        monkeypatch.setattr(get_settings(), "run_context_token_budget", 1000)
        monkeypatch.setattr(get_settings(), "context_token_budget", 6000)
        mid = (await ask_ok(ann, sid, "q"))[-1][1]["message_id"]
        assert (await steps_of(ann, sid, mid))["limit_reached"] == "context"


async def test_wrong_arguments_do_not_reach_the_tool(
    ann: AsyncClient, fake_provider: FakeProvider
) -> None:
    from magi.balthasar.types import ToolCall

    async with registered(FakeTools()) as tools:
        sid = await new_session(ann)
        fake_provider.turns = [
            [
                call("fake__get_alert", "c1", host=5),
                call("fake__get_alert", "c2"),
                call("fake__get_alert", "c3", host="a", extra=1),
                call("nope", "c4"),
                ToolCall("c5", "fake__get_alert", {}, invalid_arguments="{bad"),
                call("fake__isolate_host", "c6", host="WS\u202e-1"),
            ],
            "ok",
        ]
        mid = (await ask_ok(ann, sid, "q"))[-1][1]["message_id"]
        assert tools.ran == [] and await pending(ann) == []
        made = await calls_of(ann, sid, mid)
        assert [c["error"] for c in made] == ["invalid_arguments"] * 3 + [
            "unknown_tool",
            "invalid_arguments",
            "invalid_arguments",
        ]


async def test_a_budget_that_runs_out_during_the_run(
    ann: AsyncClient, fake_provider: FakeProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    from magi.casper import budget

    real, seen = budget.enforce, 0

    async def enforce(provider: str, now: Any) -> None:
        nonlocal seen
        seen += 1
        if seen == 2:
            raise budget.BudgetExceeded(provider)
        await real(provider, now)

    async with registered(FakeTools()):
        sid = await new_session(ann)
        fake_provider.turns = [[call("fake__get_alert", host="a")], "Answer after all."]
        monkeypatch.setattr(budget, "enforce", enforce)
        events = await ask(ann, sid, "The very question")
        assert events[-1][0] == "error" and events[-1][1]["code"] == "budget_exceeded"
        assert len(fake_provider.requests) == 1
        message = (await listed(ann, sid))[-1]
        assert message["limit_reached"] == "budget" and message["input_tokens"] == 12
        # Once there is a budget again, the same question goes on.
        r = await ann.post(f"{API}/sessions/{sid}/messages/{message['id']}/continue")
        assert parse_sse(r.content)[-1][0] == "done", r.text
        assert "The very question" in fake_provider.requests[-1].messages[-1].content


async def test_an_answer_ended_by_a_limit_goes_on(
    ann: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    async with registered(FakeTools()):
        looping(fake_provider)
        sid = await new_session(ann)
        eve_user = await make_user("eve", role="editor")
        await invite(ann, sid, eve_user, "read")
        mid = (await ask_ok(ann, sid, "q"))[-1][1]["message_id"]
        url = f"{API}/sessions/{sid}/messages/{mid}/continue"
        assert (await (await client_for(eve_user)).post(url)).status_code == 403
        fake_provider.script = lambda _r: "The end."
        r = await ann.post(url)
        assert parse_sse(r.content)[-1][0] == "done"
        message = (await listed(ann, sid))[-1]
        assert message["continues_id"] == mid and message["limit_reached"] is None
        # Nothing to go on from now.
        r = await ann.post(f"{API}/sessions/{sid}/messages/{message['id']}/continue")
        assert (r.status_code, code(r)) == (409, "nothing_to_continue")
        assert (await ann.post(url)).status_code == 409  # not the last one any more
    (event,) = await audited(db_session, "answer.continued")
    assert event.details["continues"] == mid


@pytest.mark.parametrize("known", [True, False])
async def test_a_model_without_tools_answers_without_them(
    ann: AsyncClient, fake_provider: FakeProvider, known: bool
) -> None:
    if known:
        fake_provider.models = [ModelInfo("llama3", "Llama", tools=False)]
    sid = await new_session(ann)
    if known:
        fake_provider.turns = ["plain"]
    else:
        fake_provider.turns = [
            ProviderError("bad_request", "no tools", code="tools_unsupported"),
            "plain",
        ]
    await ask_ok(ann, sid, "q")
    message = (await listed(ann, sid))[-1]
    assert (message["tools"], message["content"]) == ("unsupported", "plain")
    assert fake_provider.requests[-1].tools == ()
    from magi.orchestrator import prompt

    assert prompt.TOOLS_NOTE not in (fake_provider.requests[-1].system or "")


# --- stopping, restarts --------------------------------------------------------------


@pytest.mark.parametrize("when", ["waiting", "tool"])
async def test_stop_works_at_any_moment(
    ann: AsyncClient, fake_provider: FakeProvider, db_session: AsyncSession, when: str
) -> None:
    async with registered(FakeTools()) as tools:
        started = anyio.Event()

        async def slow(ctx: Any, arguments: dict[str, Any]) -> ToolOutput:
            started.set()
            await anyio.sleep(30)
            return ToolOutput("late")

        tools.change("fake__get_alert", handler=slow)
        sid = await new_session(ann)
        name = "fake__isolate_host" if when == "waiting" else "fake__get_alert"
        fake_provider.turns = [["Partial.", call(name, host="a")], "never"]
        async with Asking(ann, sid):
            if when == "waiting":
                await wait_pending(ann)
            else:
                with anyio.fail_after(10):
                    await started.wait()
            mid = (await listed(ann, sid))[-1]["id"]
            r = await ann.post(f"{API}/sessions/{sid}/messages/{mid}/stop")
            assert r.status_code in (200, 202, 204), r.text
        run = await steps_of(ann, sid, mid)
        assert run["status"] == "cancelled" and tools.ran == []
        assert run["steps"][0]["calls"][0]["status"] == "cancelled"
        assert await pending(ann) == [] and len(fake_provider.requests) == 1
        open_ = "SELECT count(*) FROM message_steps WHERE status = 'running'"
        assert (await db_session.execute(text(open_))).scalar_one() == 0
        await db_session.commit()
        fake_provider.requests.clear()
        fake_provider.turns = []
        await ask_ok(ann, sid, "next")


async def test_a_run_cut_off_by_a_restart_is_closed(
    ann: AsyncClient, fake_provider: FakeProvider, clock: FakeClock, db_session: AsyncSession
) -> None:
    async with registered(FakeTools()):
        sid = await new_session(ann)
        fake_provider.turns = [[call("fake__isolate_host", host="a")], "ok"]
        async with Asking(ann, sid):
            await decide(ann, await wait_pending(ann), "once")
    # As the process that died would have left it.
    await db_session.execute(text("UPDATE messages SET status='streaming' WHERE role='assistant'"))
    await db_session.execute(text("UPDATE message_steps SET status='running' WHERE step = 2"))
    await db_session.execute(text("UPDATE tool_calls SET status='running', completed_at = NULL"))
    await db_session.commit()
    later = clock.now() + timedelta(days=2)
    await store.expire_stale(db_session, now=later, cutoff=later)
    await db_session.commit()
    mid = (await listed(ann, sid))[-1]["id"]
    run = await steps_of(ann, sid, mid)
    assert run["status"] == "error" and run["steps"][1]["status"] == "error"
    (made,) = run["steps"][0]["calls"]
    assert (made["status"], made["error"]) == ("effect_unknown", "interrupted")
    # Whether it had its effect is not known: said in the log.
    ends = [e.details["status"] for e in await audited(db_session, "tool_call.finished")]
    assert sorted(ends) == ["done", "effect_unknown"]


# --- live ----------------------------------------------------------------------------


async def test_the_live_channel_tells_the_run(
    app: Any,
    ann: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    general_id: str,
    fake_provider: FakeProvider,
) -> None:
    did = await shared_doc(ann, general_id, "Zebra LIVEBODY", title="LIVETITLE")
    owner_user = await make_user("owner", role="editor")
    owner = await client_for(owner_user)
    blind_user = await make_user("blind", permissions=["sessions.use", "sessions.collaborate"])
    sid = await new_session(owner)
    await invite(owner, sid, blind_user)
    headers = await auth_headers(owner_user)
    blind_headers = await auth_headers(blind_user)
    async with registered(FakeTools()), live(app) as room:
        watching = await room.open(sid, headers)
        blind = await room.open(sid, blind_headers)
        fake_provider.turns = [
            ["FIRSTTEXT", call("fake__isolate_host", host="WS-1")],
            [call("read_document", document_id=did)],
            "SECRETANSWER",
        ]
        post = room.post(sid, headers, "qqq")
        wanted = await wait_for(watching, "answer.confirmation_wanted")
        assert wanted["call"]["arguments"] == {"host": "WS-1"}
        assert "result" not in wanted["call"]
        # Nothing restricted so far: the other participant follows too.
        await wait_for(blind, "answer.confirmation_wanted")
        # Whoever connects now finds the call that waits.
        late = await room.open(sid, headers)
        snapshot = await wait_for(late, "answer.snapshot")
        assert snapshot["steps"][0]["calls"][0]["status"] == "awaiting_confirmation"
        item = await wait_pending(owner)
        assert (await decide(owner, item, "once")).status_code == 200
        await wait_for(watching, "answer.done")
        await until(post.finished.is_set)
        await wait_for(blind, "answer.withheld")
        await wait_for(blind, "answer.done")
    for stream, prefix in ((post, ""), (watching, "answer.")):
        got = [n.removeprefix("answer.") for n in names(stream) if n.startswith(prefix)]
        order = [n for n in got if n not in ("phase", "delta", "reset", "saved", "started")]
        for name in ("tool_call", "confirmation_wanted", "confirmation_decided", "tool_result"):
            assert name in order, (name, order)
        assert order.index("confirmation_wanted") < order.index("confirmation_decided")
        assert order.index("confirmation_decided") < order.index("tool_result")
        assert len(of(stream, f"{prefix}tool_result")) == 2
        assert {"phase": "tools", "step": 1}.items() <= next(
            p for p in of(stream, f"{prefix}phase") if p["phase"] == "tools"
        ).items()
    # From the moment a tool read what they may not read, nothing more.
    body = bytes(blind.body)
    assert b"LIVETITLE" not in body and b"LIVEBODY" not in body and b"SECRETANSWER" not in body


async def test_a_plain_answer_tells_no_steps(ann: AsyncClient, fake_provider: FakeProvider) -> None:
    sid = await new_session(ann)
    names_ = {n for n, _ in await ask(ann, sid, "q")}
    assert not names_ & {"step", "tool_call", "tool_result", "limit", "verdict"}


# --- export, keys --------------------------------------------------------------------


async def test_the_export_lists_the_steps(ann: AsyncClient, fake_provider: FakeProvider) -> None:
    output = ToolOutput("RESULTBODY", summary="Alert read\n# forged heading")
    async with registered(FakeTools(output=output)):
        sid = await new_session(ann)
        fake_provider.turns = [[call("fake__get_alert", host="a")], "ok"]
        await ask_ok(ann, sid, "q")
        md = (await ann.get(f"{API}/sessions/{sid}/export")).text
        assert "### Passi" in md and "Read an alert: done" in md
        assert "RESULTBODY" not in md and "\n# forged" not in md
        r = await ann.get(f"{API}/sessions/{sid}/export", params={"format": "docx"})
        assert r.status_code == 200
        import io
        import zipfile

        body = zipfile.ZipFile(io.BytesIO(r.content)).read("word/document.xml").decode()
        assert "Passi" in body and "Read an alert" in body


async def test_keys_never_decide() -> None:
    sid, cid = new_id(), new_id()
    from magi.casper import api_keys, permissions

    assert api_keys.is_excluded("POST", f"{API}/sessions/{sid}/tool-calls/{cid}/decision")
    assert api_keys.is_excluded("DELETE", f"{API}/sessions/{sid}/tool-approvals/x")
    assert api_keys.is_excluded("PATCH", f"{API}/tools/x")
    assert api_keys.is_excluded("PATCH", f"{API}/tools/sources/x")
    assert api_keys.is_excluded("PUT", f"{API}/sessions/{sid}/verdict")
    assert not api_keys.is_excluded("GET", f"{API}/sessions/{sid}/verdict")
    assert not api_keys.is_excluded("GET", f"{API}/sessions/{sid}/tool-approvals")
    assert not api_keys.is_excluded("POST", f"{API}/sessions/{sid}/tool-calls/{cid}/answer")
    assert "sessions.tools.approve" not in permissions.KEY_ALLOWED_PERMISSIONS
