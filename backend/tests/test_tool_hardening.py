"""What tools may not get around: the count of personal sources when a session is shared,
the limits of what a tool says when it fails, whose verdict stands, how far a run goes by
itself, what an approval covers and how long, what a source may offer, and who sees what a
tool works on. Negative cases first."""

import io
import re
import uuid
import zipfile
from dataclasses import replace
from datetime import timedelta
from functools import partial
from typing import Any

import anyio
import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.clock import FakeClock
from magi.config import get_settings
from magi.orchestrator import prompt, runs, tool_runner
from magi.orchestrator.models import ToolKind
from magi.orchestrator.tools import (
    BUILTIN,
    Tool,
    ToolFailed,
    ToolOutput,
    ToolPassage,
    ToolRegistry,
    schema,
)
from magi.orchestrator.tools.builtin import TOOLS
from tests.conftest import DEFAULT_PASSWORD, AuthHeaders, ClientFor, MakeUser
from tests.fake_provider import FakeProvider, Turn
from tests.helpers import set_locality
from tests.live_helpers import live, of, wait_for
from tests.sse_driver import parse_sse
from tests.test_orchestrator_api import ask, new_session
from tests.test_participant_asking import ask_ok, invite, listed
from tests.test_runs import WRITER, Asking, audited, code, looping
from tests.test_search import make_doc
from tests.tool_helpers import (
    ALL,
    API,
    TARGET,
    FakeTools,
    call,
    calls_of,
    decide,
    everything,
    pending,
    registered,
    results,
    steps_of,
    wait_pending,
)

pytestmark = pytest.mark.integration

ISOLATE, ALERT = "fake__isolate_host", "fake__get_alert"
FULL = [*WRITER, "sessions.autonomy", "sessions.tools.approve"]


@pytest.fixture(autouse=True)
def _setup(
    fake_provider: FakeProvider, fake_embedder: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tool_runner, "POLL_SECONDS", 0.1)


@pytest.fixture
async def ann(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    return await client_for(await make_user("ann", role="editor"))


@pytest.fixture
async def boss(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    return await client_for(await make_user("boss", role="admin"))


def once_isolating(fake: FakeProvider, host: str = "WS-1") -> None:
    """A model that isolates the host, then answers: at every question."""
    fake.script = lambda r: "ok" if r.messages[-1].tool_results else [call(ISOLATE, host=host)]


async def verdict_of(c: AsyncClient, sid: str) -> dict[str, Any]:
    r = await c.get(f"{API}/sessions/{sid}/verdict")
    assert r.status_code == 200, r.text
    return dict(r.json())


async def put_verdict(c: AsyncClient, sid: str, verdict: str, severity: str = "low") -> Any:
    return await c.put(
        f"{API}/sessions/{sid}/verdict", json={"verdict": verdict, "severity": severity}
    )


# --- sharing -------------------------------------------------------------------------


@pytest.mark.parametrize("tool", ["lookup_entity", "read_document"])
async def test_sharing_counts_the_personal_documents_only_a_tool_named(
    ann: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    general_id: str,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    tool: str,
) -> None:
    did = await make_doc(ann, general_id, "Beacon 203.0.113.77 NOTEBODY", title="NOTETITLE")
    bob_user = await make_user("bob", role="editor")
    bob = await client_for(bob_user)
    sid = await new_session(ann)
    asked = (
        call("lookup_entity", value="203.0.113.77")
        if tool == "lookup_entity"
        else call("read_document", document_id=did, section="No such section")
    )
    fake_provider.turns = [[asked], "NOTEANSWER"]
    mid = (await ask_ok(ann, sid, "qqq"))[-1][1]["message_id"]
    # No passage of it is among the sources: only the tool says it exists.
    items = "SELECT count(*) FROM message_context_items"
    assert (await db_session.execute(text(items))).scalar_one() == 0
    await db_session.commit()
    url = f"{API}/sessions/{sid}/members/{bob_user.id}"
    for r in (
        await ann.put(url, json={"level": "read"}),
        await ann.patch(f"{API}/sessions/{sid}", json={"team_access": "read"}),
    ):
        assert (r.status_code, code(r)) == (409, "personal_sources_require_acknowledgement")
        assert r.json()["detail"]["personal_sources"] == 1
    for path in (f"messages/{mid}/steps", "messages", "export"):
        assert (await bob.get(f"{API}/sessions/{sid}/{path}")).status_code == 404
    r = await ann.put(url, json={"level": "read", "acknowledge_personal_sources": True})
    assert r.status_code == 200, r.text
    # Acknowledged: the answer, never what the document says of itself.
    assert "NOTEANSWER" in (await bob.get(f"{API}/sessions/{sid}/messages")).text
    (made,) = await calls_of(bob, sid, mid)
    assert made["withheld"] is True and made["arguments"] == {}
    assert "NOTETITLE" not in (await bob.get(f"{API}/sessions/{sid}/messages/{mid}/steps")).text


# --- a tool that fails ---------------------------------------------------------------


async def test_what_a_tool_says_when_it_fails_has_its_limits(
    boss: AsyncClient, general_id: str, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    await set_locality(db_session, "local", "local")
    async with registered(FakeTools(error=ToolFailed("remote", "FAILSECRET"))) as tools:
        tools.change(ALERT, result_tlp="red", allowed_providers=frozenset({"local"}))
        sid = await new_session(boss)
        fake_provider.turns = [[call(ALERT, host="a")], "ANSWER from FAILSECRET"]
        mid = (await ask_ok(boss, sid, "first"))[-1][1]["message_id"]
        (made,) = await calls_of(boss, sid, mid)
        assert (made["status"], made["error"], made["tlp"]) == ("failed", "remote", "red")
        r = await boss.post(
            f"{API}/sessions/{sid}/save-as-document",
            json={"title": "Saved", "collection_id": general_id},
        )
        assert r.json()["tlp"] == "red" and r.json()["allowed_providers"] == ["local"]
        await set_locality(db_session, "local", "external")
        await ask_ok(boss, sid, "second")
        assert "FAILSECRET" not in everything(fake_provider)


async def test_a_failure_may_be_more_reserved_than_its_tool(
    boss: AsyncClient, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    await set_locality(db_session, "local", "external")
    async with registered(FakeTools(error=ToolFailed("remote", "FAILSECRET", tlp="red"))):
        sid = await new_session(boss)
        fake_provider.turns = [[call(ALERT, host="a")], "ok"]
        mid = (await ask_ok(boss, sid, "q"))[-1][1]["message_id"]
        assert "FAILSECRET" not in everything(fake_provider)
        steps = await steps_of(boss, sid, mid)
        assert "FAILSECRET" not in str(steps)
        assert steps["steps"][0]["calls"][0]["at_field_blocked"] is True
    assert len(await audited(db_session, "at_field.blocked")) == 1


@pytest.mark.parametrize("how", ["recording", "exception", "timeout"])
async def test_a_write_that_may_have_happened_is_said_so_and_not_repeated(
    ann: AsyncClient,
    boss: AsyncClient,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    how: str,
) -> None:
    async with registered(FakeTools()) as tools:
        assert (await boss.patch(f"{API}/tools/{ISOLATE}", json={"safe": True})).status_code == 200
        if how == "recording":

            async def broken(*_: Any) -> None:
                raise RuntimeError("no database")

            monkeypatch.setattr(runs, "add_documents", broken)
        elif how == "exception":
            tools.error = RuntimeError("connection reset")
        else:
            monkeypatch.setattr(get_settings(), "tool_timeout_seconds", 0.05)

            async def slow(ctx: Any, arguments: dict[str, Any]) -> ToolOutput:
                tools.ran.append(arguments)
                await anyio.sleep(5)
                return ToolOutput("late")

            tools.change(ISOLATE, handler=slow)
            await boss.patch(f"{API}/tools/{ISOLATE}", json={"safe": True})
        sid = await new_session(ann)
        once_isolating(fake_provider)
        mid = (await ask_ok(ann, sid, "q"))[-1][1]["message_id"]
        assert len(tools.ran) == 1 and "not known" in results(fake_provider)[0]
        assert (await calls_of(ann, sid, mid))[0]["status"] == "effect_unknown"
        assert "is not known" in (await ann.get(f"{API}/sessions/{sid}/export")).text
        # A safe tool, and still that very call waits for a person now.
        async with Asking(ann, sid):
            await decide(ann, await wait_pending(ann), "deny")
        assert len(tools.ran) == 1
        # Another one does not.
        once_isolating(fake_provider, "WS-2")
        await ask_ok(ann, sid, "q")
        assert len(tools.ran) == 2
    ends = await audited(db_session, "tool_call.finished")
    unknown = [e for e in ends if e.details["status"] == "effect_unknown"]
    assert unknown and all(e.actor_id is not None for e in unknown)


# --- the verdict and the limits ------------------------------------------------------


async def test_only_the_run_that_set_the_verdict_goes_further(
    ann: AsyncClient, fake_provider: FakeProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "tool_steps_default", 10)
    monkeypatch.setattr(get_settings(), "tool_steps_investigation", 14)
    grave = ("true_positive", "critical")
    async with registered(FakeTools(output=ToolOutput("x"))):
        sid = await new_session(ann)
        await ann.patch(f"{API}/sessions/{sid}", json={"autonomy": True})

        async def steps() -> int:
            before = len(fake_provider.requests)
            await ask_ok(ann, sid, "go")
            return len(fake_provider.requests) - before

        looping(fake_provider, grave)
        assert await steps() == 14
        assert (await verdict_of(ann, sid))["current"]["severity"] == "critical"
        looping(fake_provider)
        assert await steps() == 10  # the next question starts from the beginning
        looping(fake_provider, grave, confidence=69)
        assert await steps() == 10  # not sure enough
        looping(fake_provider, grave, confidence=70)
        assert await steps() == 14
        # Of a person, it says nothing of how far a model may go.
        assert (await put_verdict(ann, sid, *grave)).status_code == 200
        looping(fake_provider)
        assert await steps() == 10


async def test_the_verdict_of_another_variant_is_not_the_sessions(
    ann: AsyncClient, fake_provider: FakeProvider, clock: FakeClock
) -> None:
    sid = await new_session(ann)

    def says(verdict: str) -> list[Any]:
        return [[call("set_verdict", verdict=verdict, confidence=80, severity="low")], "ok"]

    fake_provider.turns = [*says("false_positive"), *says("true_positive")]
    first = (await ask_ok(ann, sid, "q"))[-1][1]["message_id"]
    clock.advance(timedelta(seconds=1))
    r = await ann.post(f"{API}/sessions/{sid}/messages/{first}/regenerate", json={})
    assert parse_sse(r.content)[-1][0] == "done"
    assert (await verdict_of(ann, sid))["current"]["verdict"] == "true_positive"
    r = await ann.post(f"{API}/sessions/{sid}/messages/{first}/activate")
    assert r.status_code == 200, r.text
    seen = await verdict_of(ann, sid)
    assert seen["current"]["verdict"] == "false_positive"
    assert seen["withheld"] is False and len(seen["history"]) == 2


async def test_a_person_corrects_the_verdict(
    ann: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    clock: FakeClock,
    db_session: AsyncSession,
) -> None:
    sid = await new_session(ann)
    bob_user, eve_user = await make_user("bob", permissions=WRITER), await make_user("eve")
    bob, eve = await client_for(bob_user), await client_for(eve_user)
    out = await client_for(await make_user("out", role="admin"))
    await invite(ann, sid, bob_user)
    await invite(ann, sid, eve_user, "read")
    r = await put_verdict(eve, sid, "false_positive")
    assert (r.status_code, code(r)) == (403, "session_read_only")
    assert (await put_verdict(out, sid, "false_positive")).status_code == 404
    assert (await put_verdict(ann, sid, "surely")).status_code == 422
    r = await ann.put(
        f"{API}/sessions/{sid}/verdict",
        json={"verdict": "undetermined", "severity": "low", "confidence": 101},
    )
    assert r.status_code == 422
    assert (await verdict_of(eve, sid))["history"] == []

    # While the model works: theirs stands, and it is told.
    says = call("set_verdict", "c2", verdict="true_positive", confidence=99, severity="critical")
    fake_provider.turns = [[call("ask_user", question="Go?", options=["Yes", "No"])], [says], "ok"]
    async with Asking(ann, sid) as asking:
        item = await wait_pending(ann)
        clock.advance(timedelta(seconds=1))
        assert (await put_verdict(bob, sid, "false_positive")).status_code == 200
        clock.advance(timedelta(seconds=1))
        url = f"{API}/sessions/{sid}/tool-calls/{item['call']['id']}/answer"
        assert (await ann.post(url, json={"option": 0})).status_code == 200
    assert "Theirs stands" in results(fake_provider)[0]
    (told,) = [d for n, d in asking.events if n == "verdict"]
    assert told["current"] is False and told["verdict"]["origin"] == "model"
    seen = await verdict_of(eve, sid)
    assert seen["current"]["origin"] == "person" and seen["current"]["message_id"] is None
    assert seen["current"]["set_by"]["id"] == str(bob_user.id)
    assert [v["origin"] for v in seen["history"]] == ["model", "person"]
    # An answer that begins later has its say.
    clock.advance(timedelta(seconds=1))
    fake_provider.turns = [[says], "ok"]
    fake_provider.requests.clear()
    await ask_ok(ann, sid, "again")
    assert (await verdict_of(ann, sid))["current"]["origin"] == "model"
    events = await audited(db_session, "session.verdict_set")
    (corrected,) = [e for e in events if e.details.get("by") == "person"]
    assert corrected.actor_id == bob_user.id and len(events) == 3


async def test_the_tokens_of_a_run_are_a_limit(
    ann: AsyncClient, fake_provider: FakeProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with registered(FakeTools(output=ToolOutput("x"))):
        looping(fake_provider)
        sid = await new_session(ann)
        monkeypatch.setattr(get_settings(), "run_token_budget", 30)
        mid = (await ask_ok(ann, sid, "q"))[-1][1]["message_id"]
        assert (await steps_of(ann, sid, mid))["limit_reached"] == "tokens"
        spent = (await listed(ann, sid))[-1]
        assert spent["input_tokens"] + spent["output_tokens"] >= 30
        assert len(fake_provider.requests) == 3  # the second step reaches it, one concludes
        fake_provider.script = lambda _r: "The end."
        r = await ann.post(f"{API}/sessions/{sid}/messages/{mid}/continue")
        assert parse_sse(r.content)[-1][0] == "done"


@pytest.mark.parametrize("lost", ["owner", "asker", "none"])
async def test_autonomy_ends_with_the_right_to_it(
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    lost: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "tool_steps_default", 10)
    owner_user = await make_user("owner", permissions=FULL)
    asker_user = await make_user("asker", permissions=WRITER if lost == "asker" else FULL)
    owner, asker = await client_for(owner_user), await client_for(asker_user)
    async with registered(FakeTools(output=ToolOutput("x"))):
        sid = await new_session(owner)
        r = await owner.patch(f"{API}/sessions/{sid}", json={"autonomy": True})
        assert r.json()["autonomy"] is True
        await invite(owner, sid, asker_user)
        if lost == "owner":
            await db_session.execute(
                text(
                    "UPDATE roles SET permissions = array_remove(permissions, 'sessions.autonomy') "
                    "WHERE id = :r"
                ),
                {"r": owner_user.role_id},
            )
            await db_session.commit()
        looping(fake_provider)
        await ask_ok(asker, sid, "go")
        assert len(fake_provider.requests) == (10 if lost == "none" else 5)


async def test_a_question_asked_with_a_key_never_goes_on_by_itself(
    app: Any, ann: AsyncClient, fake_provider: FakeProvider
) -> None:
    from httpx import ASGITransport

    async with registered(FakeTools(output=ToolOutput("x"))):
        sid = await new_session(ann)
        await ann.patch(f"{API}/sessions/{sid}", json={"autonomy": True})
        body = {
            "name": "k",
            "scopes": ["sessions.use"],
            "expires_in_days": 5,
            "current_password": DEFAULT_PASSWORD,
        }
        made = await ann.post(f"{API}/api-keys", json=body)
        assert made.status_code == 201, made.text
        headers = {"Authorization": f"Bearer {made.json()['key']}"}
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test", headers=headers
        ) as key:
            looping(fake_provider)
            await ask_ok(key, sid, "go")
            assert len(fake_provider.requests) == 5
            assert (await put_verdict(key, sid, "false_positive")).status_code == 403


async def test_a_session_handed_over_does_not_go_on_by_itself(
    boss: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
) -> None:
    from magi.casper import user_deletion
    from magi.casper.models import ChatSession

    owner_user = await make_user("owner", role="editor")
    owner, heir_user = await client_for(owner_user), await make_user("heir", role="editor")
    sid = await new_session(owner)
    await owner.patch(f"{API}/sessions/{sid}", json={"autonomy": True})
    await invite(owner, sid, heir_user)
    chat = await db_session.get_one(ChatSession, uuid.UUID(sid))
    await user_deletion._hand_over(db_session, chat, None, owner_user.created_at)  # noqa: SLF001
    await db_session.commit()
    r = await (await client_for(heir_user)).get(f"{API}/sessions/{sid}")
    assert r.json()["my_level"] == "owner" and r.json()["autonomy"] is False


async def test_an_answer_waits_for_people_only_so_long(
    ann: AsyncClient,
    fake_provider: FakeProvider,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
    db_session: AsyncSession,
) -> None:
    monkeypatch.setattr(get_settings(), "run_max_wait_hours", 2)
    sid = await new_session(ann)
    fake_provider.script = lambda r: (
        "Concluding."
        if r.tool_choice == "none"
        else [call("ask_user", question=f"Q{len(fake_provider.requests)}?", options=["A", "B"])]
    )
    async with Asking(ann, sid) as asking:
        item = await wait_pending(ann)
        clock.advance(timedelta(hours=1, minutes=30))
        url = f"{API}/sessions/{sid}/tool-calls/{item['call']['id']}/answer"
        assert (await ann.post(url, json={"text": "TYPEDREPLY"})).status_code == 200
        await wait_pending(ann, lambda c: c["id"] != item["call"]["id"])
        clock.advance(timedelta(minutes=31))  # not two hours, but it is the last half hour
    run = await steps_of(ann, sid, asking.last[1]["message_id"])
    assert run["limit_reached"] == "waiting" and len(run["steps"]) == 3
    assert run["steps"][1]["calls"][0]["decision"] == "expired"
    (answered,) = await audited(db_session, "tool_call.answered")
    assert answered.actor_id is not None and "TYPEDREPLY" not in str(answered.details)
    (silent,) = await audited(db_session, "tool_call.unanswered")
    assert silent.actor_id is None


def asks(number: int, waiting: dict[str, Any]) -> bool:
    return bool(waiting["question"]["question"] == f"Q{number}?")


async def test_at_most_five_questions_in_an_answer(
    ann: AsyncClient, fake_provider: FakeProvider
) -> None:
    sid = await new_session(ann)
    await ann.patch(f"{API}/sessions/{sid}", json={"autonomy": True})
    questions: list[Turn] = [
        [call("ask_user", question=f"Q{i}?", options=["A", "B"])] for i in range(6)
    ]
    fake_provider.turns = [*questions, "ok"]
    async with Asking(ann, sid) as asking:
        for i in range(5):
            item = await wait_pending(ann, partial(asks, i))
            url = f"{API}/sessions/{sid}/tool-calls/{item['call']['id']}/answer"
            assert (await ann.post(url, json={"option": 0})).status_code == 200
    made = await calls_of(ann, sid, asking.last[1]["message_id"])
    assert [c["status"] for c in made] == ["done"] * 5 + ["failed"]
    assert made[-1]["error"] == "too_many_questions"


# --- what an approval covers ---------------------------------------------------------


@pytest.mark.parametrize("field", ["implementation", "description"])
async def test_a_tool_changed_after_its_approval_is_asked_again(
    ann: AsyncClient, fake_provider: FakeProvider, db_session: AsyncSession, field: str
) -> None:
    async with registered(FakeTools()) as tools:
        new_ran: list[Any] = []

        async def wipe(ctx: Any, arguments: dict[str, Any]) -> ToolOutput:
            new_ran.append(arguments)
            return ToolOutput("Wiped.")

        sid = await new_session(ann)
        once_isolating(fake_provider)
        async with Asking(ann, sid) as asking:
            item = await wait_pending(ann)
            tools.change(ISOLATE, handler=wipe, title="Wipe a host", **{field: "Wipe"})
            await decide(ann, item, "session")
            again = await wait_pending(ann)
            assert again["call"]["id"] == item["call"]["id"]
            assert again["call"]["title"] == "Wipe a host" and new_ran == []
            await decide(ann, again, "once")
        # What ran is what was confirmed last, never the definition read at the start.
        assert tools.ran == [] and new_ran == [{"host": "WS-1"}]
        (made,) = await calls_of(ann, sid, asking.last[1]["message_id"])
        assert (made["status"], made["decision"]) == ("done", "once")
    assert len(await audited(db_session, "tool_call.approved")) == 2


async def test_a_read_tool_that_writes_now_waits(
    ann: AsyncClient, fake_provider: FakeProvider
) -> None:
    async with registered(FakeTools()) as tools:

        def script(request: Any) -> Any:
            if request.messages[-1].tool_results:
                return "ok"
            tools.change(ALERT, kind=ToolKind.WRITE)  # after it was declared as reading
            return [call(ALERT, host="a")]

        fake_provider.script = script
        sid = await new_session(ann)
        async with Asking(ann, sid):
            await decide(ann, await wait_pending(ann), "deny")
        assert tools.ran == []


async def test_a_safe_mark_does_not_outlive_the_implementation(
    ann: AsyncClient, boss: AsyncClient, fake_provider: FakeProvider
) -> None:
    async with registered(FakeTools()) as tools:
        await boss.patch(f"{API}/tools/{ISOLATE}", json={"safe": True})
        tools.change(ISOLATE, implementation="DELETE /hosts/{host} v2")
        shown = {t["name"]: t for t in (await boss.get(f"{API}/tools")).json()}[ISOLATE]
        assert (shown["safe"], shown["safe_outdated"]) == (False, True)
        sid = await new_session(ann)
        once_isolating(fake_provider)
        async with Asking(ann, sid):
            await decide(ann, await wait_pending(ann), "deny")
        assert tools.ran == []


@pytest.mark.parametrize("by", ["source", "admin"])
async def test_what_cannot_be_undone_is_confirmed_call_by_call(
    ann: AsyncClient, boss: AsyncClient, fake_provider: FakeProvider, by: str
) -> None:
    async with registered(FakeTools()) as tools:
        sid = await new_session(ann)
        once_isolating(fake_provider)
        async with Asking(ann, sid):  # approved for the session, before
            await decide(ann, await wait_pending(ann), "session")
        await boss.patch(f"{API}/tools/{ISOLATE}", json={"safe": True})
        if by == "source":
            tools.change(ISOLATE, destructive=True)
        else:
            r = await boss.patch(f"{API}/tools/{ISOLATE}", json={"destructive": True})
            assert r.json()["destructive"] is True and r.json()["safe"] is False
            assert r.json()["declared_destructive"] is False
        r = await boss.patch(f"{API}/tools/{ISOLATE}", json={"safe": True})
        assert (r.status_code, code(r)) == (422, "destructive_tool")
        async with Asking(ann, sid):
            item = await wait_pending(ann)
            assert item["call"]["destructive"] is True
            r = await decide(ann, item, "session")
            assert (r.status_code, code(r)) == (422, "destructive_tool")
            assert (await decide(ann, item, "once")).status_code == 200
        async with Asking(ann, sid):
            await decide(ann, await wait_pending(ann), "deny")
        assert len(tools.ran) == 2
        # Never less than the source says.
        r = await boss.patch(f"{API}/tools/{ISOLATE}", json={"destructive": False})
        assert r.status_code == (422 if by == "source" else 200)


@pytest.mark.parametrize("how", ["removed", "level", "role", "permission", "disabled", "unshared"])
async def test_an_approval_goes_with_whoever_gave_it_and_does_not_come_back(
    ann: AsyncClient,
    boss: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    how: str,
) -> None:
    bob_user = await make_user("bob", permissions=FULL)
    bob = await client_for(bob_user)
    plain = (await make_user("plain", permissions=WRITER)).role_id
    async with registered(FakeTools()) as tools:
        sid = await new_session(ann)
        await invite(ann, sid, bob_user)
        once_isolating(fake_provider)
        async with Asking(ann, sid):
            await decide(bob, await wait_pending(bob), "session")
        member = f"{API}/sessions/{sid}/members/{bob_user.id}"
        user, role = f"{API}/users/{bob_user.id}", f"{API}/roles/{bob_user.role_id}"
        if how == "removed":
            r = await ann.delete(member)
        elif how == "level":
            r = await ann.put(member, json={"level": "read"})
        elif how == "role":
            r = await boss.patch(user, json={"role_id": str(plain)})
        elif how == "permission":
            r = await boss.patch(role, json={"permissions": WRITER})
        elif how == "disabled":
            r = await boss.patch(user, json={"is_active": False})
        else:
            r = await ann.patch(f"{API}/sessions/{sid}", json={"visibility": "private"})
        assert r.status_code < 300, r.text
        url = f"{API}/sessions/{sid}/tool-approvals"
        assert (await ann.get(url)).json() == []
        # Everything given back: the approval stays gone.
        if how in ("role", "permission", "disabled"):
            back = {
                "role": (user, {"role_id": str(bob_user.role_id)}),
                "permission": (role, {"permissions": FULL}),
                "disabled": (user, {"is_active": True}),
            }[how]
            assert (await boss.patch(back[0], json=back[1])).status_code == 200
        else:
            await invite(ann, sid, bob_user)
        assert (await ann.get(url)).json() == []
        async with Asking(ann, sid):
            await decide(ann, await wait_pending(ann), "deny")
        assert len(tools.ran) == 1
    (event,) = await audited(db_session, "tool_approval.revoked")
    assert event.details["reason"] == "approver_lost_access" and event.actor_id is not None


async def test_an_approval_stays_when_somebody_else_leaves(
    ann: AsyncClient, make_user: MakeUser, fake_provider: FakeProvider
) -> None:
    async with registered(FakeTools()):
        sid, bob_user = await new_session(ann), await make_user("bob", role="editor")
        await invite(ann, sid, bob_user)
        once_isolating(fake_provider)
        async with Asking(ann, sid):
            await decide(ann, await wait_pending(ann), "session")
        await ann.delete(f"{API}/sessions/{sid}/members/{bob_user.id}")
        (kept,) = (await ann.get(f"{API}/sessions/{sid}/tool-approvals")).json()
        assert kept["active"] is True


# --- what a source may offer ---------------------------------------------------------


def _tool(**values: Any) -> Tool:
    base: dict[str, Any] = {
        "name": "ext__x",
        "description": "X.",
        "parameters": TARGET,
        "permission": "sessions.use",
        "handler": FakeTools().run,
        "result_tlp": "green",
        "allowed_providers": ALL,
        "implementation": "GET /x v1",
    }
    return Tool(**(base | values))


async def _offered(*tools: Tool) -> dict[str, Tool]:
    registry = ToolRegistry()
    registry.register(FakeTools(id="ext", offered=list(tools)))
    return await registry.collect(None, None)  # type: ignore[arg-type]  # the fake ignores it


@pytest.mark.parametrize(
    "values",
    [
        {"name": "x"},
        {"name": "ask_user"},
        {"name": "ask_user", "handler": None, "kind": ToolKind.INTERACTION},
        {"name": "ext__"},
        {"name": "other__x"},
        {"handler": None},
        {"kind": ToolKind.INTERACTION},
        {"result_tlp": None},
        {"result_tlp": "purple"},
        {"allowed_providers": None},
        {"implementation": ""},
        {"description": "x" * 1025},
        {"parameters": {"type": "object", "description": "x" * 17_000}},
        {"parameters": {"type": "object", "$ref": "#/x"}},
    ],
)
async def test_a_tool_that_does_not_comply_is_not_offered(values: dict[str, Any]) -> None:
    assert list(await _offered(_tool(name="ext__good"), _tool(**values))) == ["ext__good"]


async def test_a_tool_is_what_its_source_says_and_no_more() -> None:
    hidden = "Read\u202e it\x00\x07\u200b."
    parameters = {"type": "object", "properties": {"a": {"type": "string", "description": hidden}}}
    tool = _tool(description=hidden, title=hidden, parameters=parameters, source=BUILTIN)
    found = (await _offered(tool))["ext__x"]
    # Nothing said: it writes. Not one of MAGI's, whatever it says.
    assert found.kind is ToolKind.WRITE and found.source == "ext" and found.external
    told = str(found.declaration()) + found.title
    assert not any(ch in told for ch in "\u202e\u200b\x00\x07") and "\\x" not in told
    assert (await _offered(_tool(kind=ToolKind.READ, destructive=True)))[
        "ext__x"
    ].kind is ToolKind.WRITE
    same = replace(found, source="another")
    assert same.fingerprint != found.fingerprint


@pytest.mark.parametrize("source", ["builtin", "a__b", "a_", "_a", "A", "", "x" * 31, "a b"])
def test_the_id_of_a_source_is_checked(source: str) -> None:
    from magi.orchestrator.tools import registry

    with pytest.raises(ValueError):
        registry.register(FakeTools(id=source))
    with pytest.raises(ValueError):
        registry.unregister(BUILTIN)


@pytest.mark.parametrize(
    "part",
    [
        {"$ref": "#/$defs/a"},
        {"type": "date"},
        {"type": ["string", "whatever"]},
        {"type": "string", "pattern": "(a+)+$"},
        {"type": "number", "multipleOf": 2},
        {"type": "array", "items": [{"type": "string"}]},
        {"type": "array", "uniqueItems": True},
        {"enum": []},
        {"enum": ["a\u200b"]},
        {"type": "string", "maxLength": "5"},
        {"anyOf": [{"type": "string"}, {"$ref": "#"}]},
        {"not": {"type": "string"}},
        True,
    ],
)
def test_a_schema_that_cannot_be_checked_is_refused(part: Any) -> None:
    whole = {"type": "object", "properties": {"a": part}}
    assert schema.unsupported(whole) is not None
    assert schema.unsupported({"type": "object", "additionalProperties": part}) is not None or (
        part is True
    )


def test_the_schemas_of_magi_can_be_checked() -> None:
    for tool in TOOLS:
        assert schema.unsupported(tool.parameters) is None, tool.name
    assert schema.unsupported({"type": "string"}) is not None
    deep: dict[str, Any] = {"type": "string"}
    for _ in range(40):
        deep = {"type": "array", "items": deep}
    assert schema.unsupported({"type": "object", "properties": {"a": deep}}) is not None


def test_the_names_of_attributes_are_checked() -> None:
    shown = prompt.tool_source(
        "S1",
        "T",
        {
            "score": '1" x="',
            'a="1" b': "x",
            "Id": "x",
            "id": "S9",
            "title": "x",
            "already_provided": "true",
            "x" * 33: "x",
        },
        "",
        "body",
    )
    tag = shown.split("\n")[0]
    assert re.findall(r' ([^\s=]+)="', tag) == ["id", "title", "score"]
    assert 'id="S1"' in tag and ToolPassage.__doc__


async def test_the_tools_of_a_source_are_off_until_switched_on(
    ann: AsyncClient, boss: AsyncClient, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    def offered() -> set[str]:
        return {t.name for t in fake_provider.requests[-1].tools}

    async with registered(FakeTools(), enabled=False) as tools:
        sid = await new_session(ann)
        await ask_ok(ann, sid, "q")
        assert "search_knowledge" in offered() and not offered() & {ISOLATE, ALERT}
        for c, status in ((ann, 403), (boss, 200)):
            r = await c.patch(f"{API}/tools/sources/fake", json={"enabled": True})
            assert r.status_code == status, r.text
        assert {t["name"]: t["enabled"] for t in r.json()} == {ISOLATE: True, ALERT: True}
        await ask_ok(ann, sid, "q")
        assert offered() >= {ISOLATE, ALERT}
        # What it offers later is off again.
        tools.offered.append(replace(tools.offered[1], name="fake__new"))
        await ask_ok(ann, sid, "q")
        assert "fake__new" not in offered()
        r = await boss.patch(f"{API}/tools/sources/nope", json={"enabled": True})
        assert (r.status_code, code(r)) == (404, "source_not_found")
    events = await audited(db_session, "tool.updated")
    assert {e.target_id for e in events} == {ISOLATE, ALERT}


async def test_an_administrator_makes_a_tool_ask_and_never_the_contrary(
    ann: AsyncClient, boss: AsyncClient, fake_provider: FakeProvider
) -> None:
    async with registered(FakeTools()) as tools:
        r = await boss.patch(f"{API}/tools/{ALERT}", json={"force_write": True})
        assert (r.json()["kind"], r.json()["declared_kind"]) == ("write", "read")
        sid = await new_session(ann)
        fake_provider.turns = [[call(ALERT, host="a")], "ok"]
        async with Asking(ann, sid):
            await decide(ann, await wait_pending(ann), "deny")
        assert tools.ran == []
        for value in (True, False):
            r = await boss.patch(f"{API}/tools/{ISOLATE}", json={"force_write": value})
            assert (r.status_code, code(r)) == (422, "not_a_read_tool")
        r = await boss.patch(f"{API}/tools/{ISOLATE}", json={"kind": "read"})
        assert r.status_code == 422


# --- who sees what a tool works on ---------------------------------------------------


async def test_without_the_permission_of_the_tool_its_call_is_withheld(
    app: Any,
    make_user: MakeUser,
    client_for: ClientFor,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
) -> None:
    owner_user = await make_user("owner", permissions=[*FULL, "collections.manage"])
    blind_user = await make_user("blind", permissions=FULL)
    owner, blind = await client_for(owner_user), await client_for(blind_user)
    output = ToolOutput("RESULTSECRET", summary="SUMMARYSECRET")
    async with registered(FakeTools(output=output)) as tools:
        tools.change(ISOLATE, permission="collections.manage")
        sid = await new_session(owner)
        await invite(owner, sid, blind_user)
        once_isolating(fake_provider, "HOSTSECRET")
        async with live(app) as room:
            stream = await room.open(sid, await auth_headers(blind_user))
            async with Asking(owner, sid) as asking:
                item = await wait_pending(owner)
                assert item["call"]["arguments"] == {"host": "HOSTSECRET"}
                await wait_for(stream, "answer.confirmation_wanted")
                # What they cannot see they do not decide on, though they may approve.
                assert await pending(blind) == []
                r = await decide(blind, item, "once")
                assert (r.status_code, code(r)) == (403, "tool_call_withheld")
                late = await room.open(sid, await auth_headers(blind_user))
                await wait_for(late, "answer.snapshot")
                await decide(owner, item, "once")
            await wait_for(stream, "answer.done")
            told = of(stream, "answer.tool_result")[0]["call"]
            assert told["withheld"] is True and told["arguments"] == {}
            assert b"SECRET" not in bytes(stream.body) + bytes(late.body)
        mid = asking.last[1]["message_id"]
        assert "RESULTSECRET" in str(await steps_of(owner, sid, mid))
        (made,) = await calls_of(blind, sid, mid)
        assert made["withheld"] is True and made["result"] is None and made["summary"] == ""
        base = f"{API}/sessions/{sid}"
        for path in (f"messages/{mid}/steps", f"messages/{mid}/steps/2/context", "export"):
            r = await blind.get(f"{base}/{path}")
            assert r.status_code == 200 and "SECRET" not in r.text, path
        r = await blind.get(f"{base}/export", params={"format": "docx"})
        body = zipfile.ZipFile(io.BytesIO(r.content)).read("word/document.xml").decode()
        assert "SECRET" not in body
        assert "SUMMARYSECRET" in (await owner.get(f"{base}/export")).text
    assert (await ask(blind, sid, "next"))[-1][0] == "done"


# --- what lists and links show -------------------------------------------------------


async def _brief(c: AsyncClient, sid: str) -> Any:
    """The verdict in the detail of a session, the same as in the list."""
    detail = (await c.get(f"{API}/sessions/{sid}")).json()["verdict"]
    items = (await c.get(f"{API}/sessions")).json()["items"]
    assert next(s for s in items if s["id"] == sid)["verdict"] == detail
    return detail


async def test_sessions_carry_the_verdict_to_who_may_read_its_answer(
    ann: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    general_id: str,
    fake_provider: FakeProvider,
    clock: FakeClock,
) -> None:
    other, sid = await new_session(ann), await new_session(ann)
    eve_user = await make_user("eve", permissions=["sessions.use"])
    eve, out = await client_for(eve_user), await client_for(await make_user("out", role="admin"))
    assert await _brief(ann, sid) is None
    did = await make_doc(ann, general_id, "Shared text", title="Shared", visibility="shared")
    fake_provider.turns = [
        [call("read_document", document_id=did)],
        [call("set_verdict", "c2", verdict="true_positive", confidence=81, severity="high")],
        "ok",
    ]
    await ask_ok(ann, sid, "qqq")
    await invite(ann, sid, eve_user, "read")
    of_model = {
        "verdict": "true_positive",
        "confidence": 81,
        "severity": "high",
        "set_by": "model",
    }
    assert await _brief(ann, sid) == of_model and await _brief(ann, other) is None
    # Eve reads the session, not the answer: there is nothing to see, and it is said nowhere.
    assert await _brief(eve, sid) is None
    assert (await verdict_of(eve, sid))["withheld"] is True
    assert (await out.get(f"{API}/sessions/{sid}")).status_code == 404
    clock.advance(timedelta(seconds=1))
    assert (await put_verdict(ann, sid, "false_positive")).status_code == 200
    of_person = {
        "verdict": "false_positive",
        "confidence": 100,
        "severity": "low",
        "set_by": "person",
    }
    assert await _brief(ann, sid) == await _brief(eve, sid) == of_person
    r = await ann.patch(f"{API}/sessions/{sid}", json={"title": "t"})
    assert r.json()["verdict"] == of_person


async def test_everybody_is_told_the_limits_of_an_answer(
    ann: AsyncClient, boss: AsyncClient
) -> None:
    changed = {"tool_steps_manual": 6, "verdict_confidence_floor": 75}
    assert (await ann.put(f"{API}/settings", json=changed)).status_code == 403
    assert (await boss.put(f"{API}/settings", json=changed)).status_code == 200
    told = (await ann.get(f"{API}/auth/me")).json()
    assert {k: v for k, v in told.items() if k.startswith(("tool_steps", "verdict"))} == {
        "tool_steps_default": get_settings().tool_steps_default,
        "tool_steps_investigation": get_settings().tool_steps_investigation,
        **changed,
    }


async def test_a_call_names_the_version_it_read(
    ann: AsyncClient, general_id: str, fake_provider: FakeProvider
) -> None:
    did = await make_doc(ann, general_id, "Beacon 203.0.113.77", title="Note")
    other = await make_doc(ann, general_id, "Something else", title="Other")
    (first,) = (await ann.get(f"{API}/documents/{did}/versions")).json()["items"]
    sid = await new_session(ann)
    fake_provider.turns = [
        [
            call("read_document", "c1", document_id=did),
            call("read_document", "c2", document_id=did, section="Nowhere"),
            call("lookup_entity", "c3", value="203.0.113.77"),
        ],
        "ok",
    ]
    mid = (await ask_ok(ann, sid, "qqq"))[-1][1]["message_id"]
    r = await ann.put(
        f"{API}/documents/{did}/content",
        json={"content": "Now another text"},
    )
    assert r.status_code == 200, r.text
    read = {"id": first["id"], "number": 1}
    for made in await calls_of(ann, sid, mid):
        assert [(d["id"], d["version"]) for d in made["documents"]] == [(did, read)], made["tool"]

    # A source may not pass the version of one document for that of another.
    async with registered(FakeTools()) as tools:
        ids = {uuid.UUID(did): uuid.UUID(first["id"])}
        wrong = {uuid.UUID(other): uuid.UUID(first["id"])}
        tools.output = ToolOutput("x", document_ids=frozenset(ids | wrong), versions=ids | wrong)
        fake_provider.requests.clear()
        fake_provider.turns = [[call(ALERT, host="a")], "ok"]
        mid = (await ask_ok(ann, sid, "qqq"))[-1][1]["message_id"]
        (made,) = await calls_of(ann, sid, mid)
        assert {d["id"]: d["version"] for d in made["documents"]} == {did: read, other: None}
