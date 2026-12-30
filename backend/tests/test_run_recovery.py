"""Answers that survive the process that wrote them: resumed from their steps, by one process,
within the same limits. Negative cases: a write that may have happened is not made again
without a person, nothing is sent once who asked lost access or the AT Field forbids a source,
the answer of a process that lives is left alone, a process that lost an answer writes and runs
nothing more, somebody else does not go on with the rights of who asked."""

import asyncio
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import Any

import anyio
import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import live as live_module
from magi.casper import run_recovery
from magi.casper.clock import FakeClock
from magi.casper.models import Message, User
from magi.config import get_settings
from magi.db import get_sessionmaker
from magi.orchestrator import checkpoint, store, tool_runner
from magi.orchestrator import turn as turn_module
from magi.orchestrator.history import estimate_tokens
from magi.orchestrator.tools import ToolOutput
from tests.conftest import AuthHeaders, ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.helpers import set_locality
from tests.live_helpers import live, names, of, wait_for
from tests.sse_driver import parse_sse
from tests.test_api_keys import with_key  # noqa: F401  (a fixture)
from tests.test_nik_playbooks import Scene, scene  # noqa: F401  (a fixture)
from tests.test_orchestrator_api import KERBEROS, collection, contexts, new_session, shared_doc
from tests.test_participant_asking import ask_ok, invite, listed
from tests.test_runs import audited
from tests.test_user_deletion import delete
from tests.test_user_retention import purge
from tests.tool_helpers import (
    API,
    FakeTools,
    call,
    calls_of,
    decide,
    pending,
    registered,
    results,
    steps_of,
    until,
    wait_pending,
)

pytestmark = pytest.mark.integration

READ, WRITE = "fake__get_alert", "fake__isolate_host"


@pytest.fixture(autouse=True)
def _setup(
    fake_provider: FakeProvider, fake_embedder: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tool_runner, "POLL_SECONDS", 0.1)


@pytest.fixture
async def ann_user(make_user: MakeUser) -> User:
    return await make_user("ann", role="editor")


@pytest.fixture
async def ann(ann_user: User, client_for: ClientFor) -> AsyncClient:
    return await client_for(ann_user)


@dataclass
class Server:
    """The process that answers, as it stops and starts again."""

    db: AsyncSession
    clock: FakeClock
    monkeypatch: pytest.MonkeyPatch

    async def sql(self, statement: str, **values: Any) -> Any:
        found = await self.db.execute(text(statement), values)
        await self.db.commit()
        return found

    async def value(self, statement: str, **values: Any) -> Any:
        found = (await self.db.execute(text(statement), values)).scalar()
        await self.db.commit()
        return found

    async def stop(self) -> None:
        """A clean stop."""
        await live_module.manager.shutdown()
        assert not live_module.manager._running and not store.running_here

    async def crash(self, *, known: bool = True) -> None:
        """The process dies: its tasks end without the path of a clean stop, it writes nothing
        more, and is known to be gone after a while (``known``: that time is over)."""

        async def nothing(turn: turn_module.Turn, _progress: Any) -> None:
            turn.left = True

        entries = list(live_module.manager._running.values())
        assert entries
        with self.monkeypatch.context() as patch:
            patch.setattr(turn_module, "_stopped", nothing)
            for entry in entries:
                assert entry.task is not None
                entry.task.cancel()
            await asyncio.gather(*(e.task for e in entries if e.task), return_exceptions=True)
        assert not live_module.manager._running and not store.running_here
        assert await self.value("SELECT count(*) FROM message_runs WHERE instance_id IS NULL") == 0
        await (self.age() if known else self.seen())

    async def seen(self) -> None:
        """Its last sign of life is of now, for every clock."""
        await self.sql("UPDATE messages SET updated_at = now() + interval '30 days'")

    async def age(self) -> None:
        await self.sql(
            "UPDATE messages SET updated_at = timestamptz '2001-01-01' WHERE status = 'streaming'"
        )

    async def lose(self) -> None:
        """The others believe this process is gone, while it still writes its answer."""
        store.running_here.clear()
        await self.age()

    async def down(self, how: str) -> None:
        await (self.stop() if how == "stop" else self.crash())

    async def up(self) -> int:
        return await run_recovery.sweep(self.clock)

    async def ended(self) -> None:
        await until(lambda: not live_module.manager._running)


@pytest.fixture
def server(db_session: AsyncSession, clock: FakeClock, monkeypatch: pytest.MonkeyPatch) -> Server:
    return Server(db_session, clock, monkeypatch)


@asynccontextmanager
async def asking(c: AsyncClient, sid: str, content: str = "q") -> AsyncIterator[None]:
    """A question whose stream ends with the process that answers."""

    async def post() -> None:
        with anyio.fail_after(30):
            r = await c.post(f"{API}/sessions/{sid}/messages", json={"content": content})
            assert r.status_code == 200, r.text

    async with anyio.create_task_group() as tg:
        tg.start_soon(post)
        yield


async def last(c: AsyncClient, sid: str) -> dict[str, Any]:
    return (await listed(c, sid))[-1]


@dataclass
class Blocking:
    """The handler of a tool that never comes back the first ``times``."""

    times: int = 1
    ran: list[dict[str, Any]] = field(default_factory=list)
    started: anyio.Event = field(default_factory=anyio.Event)

    async def __call__(self, _ctx: Any, arguments: dict[str, Any]) -> ToolOutput:
        self.ran.append(arguments)
        if len(self.ran) <= self.times:
            self.started.set()
            await anyio.sleep(60)
        return ToolOutput("Returned.", summary="Returned")

    async def wait(self) -> None:
        with anyio.fail_after(10):
            await self.started.wait()


def hang(fake: FakeProvider, after: int = 1) -> Callable[[], None]:
    """The provider stops talking from now on. Returns what lets the next requests through."""
    fake.hang_after, fake.started = after, anyio.Event()

    def again() -> None:
        fake.hang_after = None

    return again


async def heard(fake: FakeProvider) -> None:
    # ``hang`` may be called meanwhile, with another event.
    await until(lambda: fake.started.is_set())


# --- the same context ----------------------------------------------------------------


@pytest.mark.parametrize("how", ["stop", "crash"])
async def test_a_run_goes_on_with_the_context_it_would_have_had(
    ann: AsyncClient, fake_provider: FakeProvider, general_id: str, server: Server, how: str
) -> None:
    await shared_doc(ann, general_id, KERBEROS, title="Kerberoasting")
    did = await shared_doc(ann, general_id, "Zebra stripes: a very different text.", title="Zebra")
    question = "How do I detect kerberoasting?"
    steps: list[Any] = [
        ["Reading.", call("read_document", "c1", document_id=did)],
        ["More.", call(READ, "c2", host="a"), call("nothing", "c3", x=1)],
    ]

    async with registered(FakeTools()) as tools:
        sent = []
        for interrupted in (False, True):
            sid = await new_session(ann)
            fake_provider.turns, fake_provider.requests = [], []
            await ask_ok(ann, sid, "Hello, an older question")
            again: Callable[[], None] | None = None

            async def handler(_ctx: Any, _args: Any, stops: bool = interrupted) -> ToolOutput:
                nonlocal again
                if stops:
                    again = hang(fake_provider)
                return ToolOutput("An alert.")

            tools.change(READ, handler=handler)
            fake_provider.requests = []
            if not interrupted:
                fake_provider.turns = [*steps, "The end [S1]."]
                await ask_ok(ann, sid, question)
            else:
                fake_provider.turns = [*steps, "Half of the", "The end [S1]."]
                async with asking(ann, sid, question):
                    await heard(fake_provider)
                    await server.down(how)
                assert (await last(ann, sid))["status"] == "streaming"
                assert again is not None
                again()
                assert await server.up() == 1
                await server.ended()
                assert len(fake_provider.requests) == 4
            sent.append((fake_provider.requests[-1], await last(ann, sid)))
    (whole, one), (resumed, other) = sent
    assert resumed == whole
    assert len(resumed.messages) == 7 and resumed.messages[-2].payload is not None
    for key in ("status", "content", "limit_reached", "input_tokens", "output_tokens"):
        assert one[key] == other[key], key
    assert [c["label"] for c in one["citations"]] == [c["label"] for c in other["citations"]]
    assert one["resumed_at"] is None and other["resumed_at"] is not None
    # The saved context is the same too, sources found by the tools included.
    assert one["status"] == "complete"
    run = await steps_of(ann, sid, other["id"])
    assert [(s["status"], s["interrupted"]) for s in run["steps"]] == [
        ("complete", False),
        ("complete", False),
        ("error", True),
        ("complete", False),
    ]
    if how == "stop":
        assert run["steps"][2]["text"] == "Half of the"
    # What a step was sent leaves the interrupted one out.
    r = await ann.get(f"{API}/sessions/{sid}/messages/{other['id']}/steps/4/context")
    assert [a["step"] for a in r.json()["appended"]] == [1, 2]
    saved = (await contexts(server.db, sid))[-1]
    assert saved.system_prompt == whole.system
    # Nothing that only a next step needs is kept.
    assert await server.value("SELECT count(*) FROM message_runs") == 0
    kept = "SELECT count(*) FROM message_steps WHERE model_turn IS NOT NULL"
    assert await server.value(kept) == 0
    assert await server.value("SELECT count(*) FROM tool_calls WHERE found IS NOT NULL") == 0
    (cut,) = await audited(server.db, "answer.interrupted")
    (back,) = await audited(server.db, "answer.resumed")
    assert cut.actor_username == back.actor_username == "system"
    assert back.details["run_id"] == other["id"] and back.details["automatic"] is True


async def test_an_answer_interrupted_in_its_first_step_starts_again(
    ann: AsyncClient, fake_provider: FakeProvider, general_id: str, server: Server
) -> None:
    await shared_doc(ann, general_id, KERBEROS, title="Kerberoasting")
    sid = await new_session(ann)
    fake_provider.turns = ["Half", "Whole [S1]"]
    again = hang(fake_provider)
    async with asking(ann, sid, "How do I detect kerberoasting?"):
        await heard(fake_provider)
        await server.crash()
    again()
    assert await server.up() == 1
    await server.ended()
    first, second = fake_provider.requests
    assert first == second
    answer = await last(ann, sid)
    assert (answer["status"], answer["content"]) == ("complete", "Whole [S1]")
    assert len(answer["citations"]) == 1


# --- calls that were being made ------------------------------------------------------


@pytest.mark.parametrize("how", ["stop", "crash"])
async def test_a_read_that_was_running_is_made_again(
    ann: AsyncClient, fake_provider: FakeProvider, server: Server, how: str
) -> None:
    async with registered(FakeTools()) as tools:
        slow = Blocking()
        tools.change(READ, handler=slow)
        sid = await new_session(ann)
        fake_provider.turns = [[call(READ, "c1", host="a"), call(READ, "c2", host="b")], "End."]
        async with asking(ann, sid):
            await slow.wait()
            await server.down(how)
        assert await server.up() == 1
        await server.ended()
        assert slow.ran == [{"host": "a"}, {"host": "a"}, {"host": "b"}]
        assert len(fake_provider.requests) == 2
        assert all("Returned." in r for r in results(fake_provider))
        answer = await last(ann, sid)
        assert answer["content"] == "End."
        made = await calls_of(ann, sid, answer["id"])
        assert [c["status"] for c in made] == ["done", "done"]


@pytest.mark.parametrize("how", ["stop", "crash"])
async def test_a_write_that_was_running_is_not_made_again_without_a_person(
    ann: AsyncClient, fake_provider: FakeProvider, server: Server, how: str
) -> None:
    async with registered(FakeTools()) as tools:
        slow = Blocking()
        tools.change(WRITE, handler=slow)
        # Marked as safe: nobody is asked, but for a call that may have been made.
        safe = next(t for t in await tools.tools(server.db, None) if t.name == WRITE)
        fingerprint = replace(safe, source="fake").fingerprint
        await server.sql(
            "UPDATE tool_settings SET safe_fingerprint = :f WHERE name = :n",
            f=fingerprint,
            n=WRITE,
        )
        sid = await new_session(ann)
        fake_provider.turns = [
            [call(WRITE, "c1", host="a")],
            [call(WRITE, "c2", host="a")],
            "End.",
        ]
        async with asking(ann, sid):
            await slow.wait()
            await server.down(how)
        assert await server.up() == 1
        item = await wait_pending(ann)
        assert slow.ran == [{"host": "a"}]
        (told,) = results(fake_provider)
        assert "not known" in told
        (first, second) = await calls_of(ann, sid, item["message_id"])
        assert (first["status"], first["error"]) == ("effect_unknown", "interrupted")
        assert second["status"] == "awaiting_confirmation"
        assert (await decide(ann, item, "once")).status_code == 200
        await server.ended()
        assert slow.ran == [{"host": "a"}] * 2
        assert (await last(ann, sid))["content"] == "End."
    ends = [e.details["status"] for e in await audited(server.db, "tool_call.finished")]
    assert sorted(ends) == ["done", "effect_unknown"]


# --- people --------------------------------------------------------------------------


@pytest.mark.parametrize("how", ["stop", "crash"])
@pytest.mark.parametrize("when", ["after", "meanwhile", "refused", "expired"])
async def test_a_confirmation_outlives_a_restart(
    ann: AsyncClient,
    fake_provider: FakeProvider,
    server: Server,
    clock: FakeClock,
    how: str,
    when: str,
) -> None:
    async with registered(FakeTools()) as tools:
        sid = await new_session(ann)
        fake_provider.turns = [[call(WRITE, host="a")], "End."]
        async with asking(ann, sid):
            item = await wait_pending(ann)
            await server.down(how)
        # Still there while nobody waits for it.
        assert await pending(ann) == [item]
        if when in ("meanwhile", "refused"):
            r = await decide(ann, item, "once" if when == "meanwhile" else "deny")
            assert r.status_code == 200, r.text
        elif when == "expired":
            await server.sql("UPDATE tool_calls SET expires_at = :t", t=clock.now())
        assert tools.ran == []
        assert await server.up() == 1
        if when == "after":
            assert await wait_pending(ann) == item  # the same expiry
            assert (await decide(ann, item, "once")).status_code == 200
        await server.ended()
        done = when in ("after", "meanwhile")
        assert tools.ran == ([{"host": "a"}] if done else [])
        (made,) = await calls_of(ann, sid, item["message_id"])
        assert made["status"] == ("done" if done else "denied")
        assert (await last(ann, sid))["content"] == "End."
        assert len(fake_provider.requests) == 2


async def test_a_question_outlives_a_restart(
    ann: AsyncClient, fake_provider: FakeProvider, server: Server
) -> None:
    sid = await new_session(ann)
    fake_provider.turns = [[call("ask_user", question="Which one?", options=["A", "B"])], "End."]
    async with asking(ann, sid):
        item = await wait_pending(ann)
        await server.stop()
    url = f"{API}/sessions/{sid}/tool-calls/{item['call']['id']}/answer"
    r = await ann.post(url, json={"option": 1, "text": "The second"})
    assert r.status_code == 200, r.text
    assert await server.up() == 1
    await server.ended()
    assert "The second" in results(fake_provider)[0]


# --- limits --------------------------------------------------------------------------


@pytest.mark.parametrize("limit", ["steps", "tokens"])
async def test_the_limits_of_a_run_carry_over(
    ann: AsyncClient,
    fake_provider: FakeProvider,
    server: Server,
    monkeypatch: pytest.MonkeyPatch,
    limit: str,
) -> None:
    if limit == "steps":
        monkeypatch.setattr(get_settings(), "tool_steps_manual", 3)
    else:  # 15 tokens a step
        monkeypatch.setattr(get_settings(), "run_token_budget", 30)
    async with registered(FakeTools()) as tools:
        slow = Blocking(times=0)

        async def second(ctx: Any, arguments: dict[str, Any]) -> ToolOutput:
            if len(slow.ran) == 1:
                slow.times = 2
            return await slow(ctx, arguments)

        tools.change(READ, handler=second)
        sid = await new_session(ann)
        numbers = iter(range(100))
        fake_provider.script = lambda r: (
            "Stopped." if r.tool_choice == "none" else [call(READ, host=str(next(numbers)))]
        )
        async with asking(ann, sid):
            await slow.wait()
            await server.crash()
        slow.times = 0
        assert await server.up() == 1
        await server.ended()
    answer = await last(ann, sid)
    assert (answer["limit_reached"], answer["content"]) == (limit, "Stopped.")
    assert answer["step_count"] == 3 and len(fake_provider.requests) == 3
    assert answer["input_tokens"] == 36


# --- checked again, as of now --------------------------------------------------------


@pytest.mark.parametrize("step", [1, 2])
async def test_nothing_is_sent_once_who_asked_lost_access(
    ann: AsyncClient, ann_user: User, fake_provider: FakeProvider, server: Server, step: int
) -> None:
    async with registered(FakeTools()):
        sid = await new_session(ann)
        fake_provider.turns = [[call(WRITE, host="a")], "End."]
        if step == 1:
            hang(fake_provider, 0)
        async with asking(ann, sid):
            await (heard(fake_provider) if step == 1 else wait_pending(ann))
            await server.crash()
        await server.sql("UPDATE users SET is_active = false WHERE id = :u", u=ann_user.id)
        before = len(fake_provider.requests)
        assert await server.up() == 1
        await server.ended()
    assert len(fake_provider.requests) == before
    row = await server.sql("SELECT status, error_kind FROM messages WHERE role = 'assistant'")
    assert row.one() == ("error", "access_revoked")
    assert await server.value("SELECT status FROM tool_calls") in (None, "cancelled")


@pytest.mark.parametrize("finished", [True, False])
async def test_a_document_forbidden_meanwhile_is_not_sent(
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    server: Server,
    finished: bool,
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    cid = await collection(boss, "Secret", ["local", "claude"])
    await shared_doc(boss, cid, f"{KERBEROS} CANARYTEXT", title="Kerberoasting")
    async with registered(FakeTools()) as tools:
        slow = Blocking()
        tools.change(READ, handler=slow)
        sid = await new_session(boss)
        fake_provider.turns = [[call(READ, host="a")] if finished else "Half", "End."]
        again = hang(fake_provider, 0) if not finished else (lambda: None)
        async with asking(boss, sid, "How do I detect kerberoasting?"):
            await (slow.wait() if finished else heard(fake_provider))
            await server.crash()
        again()
        assert "CANARYTEXT" in fake_provider.requests[0].messages[-1].content
        r = await boss.patch(f"{API}/collections/{cid}", json={"allowed_providers": ["claude"]})
        assert r.status_code == 200, r.text
        assert await server.up() == 1
        await server.ended()
    answer = await last(boss, sid)
    if finished:
        # What the model wrote already comes from it: as in any run, nothing more is sent.
        assert (answer["status"], answer["error_kind"]) == ("error", "at_field")
        assert len(fake_provider.requests) == 1
    else:
        assert answer["status"] == "complete" and len(fake_provider.requests) == 2
        assert "CANARYTEXT" not in str(fake_provider.requests[1])


async def test_a_tool_result_forbidden_meanwhile_is_not_sent(
    ann: AsyncClient, fake_provider: FakeProvider, server: Server
) -> None:
    async with registered(FakeTools()) as tools:
        tools.change(READ, result_tlp="amber")
        sid = await new_session(ann)
        fake_provider.turns = [
            [call(READ, "c1", host="a"), call(WRITE, "c2", host="a")],
            "End.",
        ]
        async with asking(ann, sid):
            await wait_pending(ann)
            await server.stop()
        await set_locality(server.db, "local", "external")
        # Before anything else: nobody is asked about the call that waited.
        assert await server.up() == 1
        await server.ended()
        assert await pending(ann) == [] and tools.ran == [{"host": "a"}]
    assert len(fake_provider.requests) == 1
    assert (await last(ann, sid))["error_kind"] == "at_field"


@pytest.mark.parametrize("change", ["disabled", "address", "key"])
async def test_each_step_asks_whether_the_provider_may_be_used(
    ann: AsyncClient, fake_provider: FakeProvider, server: Server, change: str
) -> None:
    """Changed in the database alone, as another process would have."""
    async with registered(FakeTools()) as tools:

        async def meanwhile(_ctx: Any, _args: Any) -> ToolOutput:
            await server.sql(
                "UPDATE providers SET enabled = :on, base_url = :url, api_key_encrypted = :key "
                "WHERE id = 'local'",
                on=change != "disabled",
                url="http://new:2" if change == "address" else None,
                key="unreadable" if change == "key" else None,
            )
            return ToolOutput("An alert.")

        tools.change(READ, handler=meanwhile)
        sid = await new_session(ann)
        fake_provider.turns = [[call(READ, host="a")], "End."]
        built = len(fake_provider.built_for)
        r = await ann.post(f"{API}/sessions/{sid}/messages", json={"content": "q"})
        events = parse_sse(r.content)
    answer = await last(ann, sid)
    if change == "address":
        # Goes on, with an adapter made for what is configured now.
        assert answer["status"] == "complete" and len(fake_provider.requests) == 2
        assert len(fake_provider.built_for) > built
        return
    assert events[-1][0] == "error" and events[-1][1]["kind"] == "unavailable"
    assert (answer["status"], answer["error_kind"]) == ("error", "unavailable")
    assert len(fake_provider.requests) == 1


@pytest.mark.parametrize("finished", [True, False])
async def test_a_run_is_not_resumed_with_a_provider_switched_off(
    ann: AsyncClient, fake_provider: FakeProvider, server: Server, finished: bool
) -> None:
    async with registered(FakeTools()):
        sid = await new_session(ann)
        fake_provider.turns = [[call(WRITE, host="a")], "End."]
        if not finished:
            hang(fake_provider, 0)
        async with asking(ann, sid):
            await (wait_pending(ann) if finished else heard(fake_provider))
            await server.stop()
        await server.sql("UPDATE providers SET enabled = false WHERE id = 'local'")
        await server.up()
        await server.ended()
        answer = await last(ann, sid)
        assert (answer["status"], answer["error_kind"]) == ("error", "unavailable")
        assert len(fake_provider.requests) == 1 and await pending(ann) == []
        assert await server.value("SELECT count(*) FROM message_runs") == 0
        assert await server.up() == 0


# --- who goes on with it -------------------------------------------------------------


async def test_the_answer_of_a_process_that_lives_is_left_alone(
    ann: AsyncClient, fake_provider: FakeProvider, server: Server, clock: FakeClock
) -> None:
    sid = await new_session(ann)
    fake_provider.turns = ["Half", "End."]
    again = hang(fake_provider)
    async with asking(ann, sid):
        await heard(fake_provider)
        # Of this process: silent for an hour, and still written here.
        await server.age()
        assert await server.up() == 0
        assert (await last(ann, sid))["status"] == "streaming"
        await server.crash()
    again()
    # Of another one, which says it lives.
    other = uuid.uuid4()
    await server.sql("INSERT INTO api_instances (id, seen_at) VALUES (:i, now())", i=other)
    await server.sql("UPDATE message_runs SET instance_id = :i", i=other)
    cutoff = clock.now() - timedelta(seconds=120)
    assert await store.expire_stale(server.db, now=clock.now(), cutoff=cutoff) == 0
    await server.db.commit()
    assert await server.up() == 0 and len(fake_provider.requests) == 1
    # Not heard of any more.
    await server.sql("UPDATE api_instances SET seen_at = now() - interval '130 seconds'")
    assert await server.up() == 1
    await server.ended()
    assert (await last(ann, sid))["content"] == "End."


async def test_only_one_process_takes_an_answer_over(
    ann: AsyncClient, fake_provider: FakeProvider, server: Server, clock: FakeClock
) -> None:
    sid = await new_session(ann)
    fake_provider.turns = ["Half", "End."]
    again = hang(fake_provider)
    async with asking(ann, sid):
        await heard(fake_provider)
        await server.stop()
    again()
    now, cutoff = clock.now(), clock.now() - timedelta(seconds=120)
    async with get_sessionmaker()() as one, get_sessionmaker()() as two:
        (found,) = await store.lost_answers(one, now=now, cutoff=cutoff)
        assert found.released and found.resumable
        # Looked at by one: the other goes past it without waiting.
        assert await store.lost_answers(two, now=now, cutoff=cutoff) == []
        await one.rollback()
    done: list[int] = []

    async def sweep() -> None:
        done.append(await server.up())

    async with anyio.create_task_group() as tg:
        for _ in range(4):
            tg.start_soon(sweep)
    await server.ended()
    assert sum(done) == 1 and len(fake_provider.requests) == 2
    assert len(await audited(server.db, "answer.resumed")) == 1


async def test_a_process_that_lost_an_answer_runs_nothing_more(
    ann: AsyncClient, fake_provider: FakeProvider, server: Server
) -> None:
    async with registered(FakeTools()) as tools:
        sid = await new_session(ann)
        fake_provider.turns = [[call(WRITE, host="a")], "End."]
        async with asking(ann, sid):
            item = await wait_pending(ann)
            # Another process believes this one is gone, and goes on.
            await server.sql("UPDATE message_runs SET claim_id = gen_random_uuid()")
            assert (await decide(ann, item, "once")).status_code == 200
            await server.ended()
        assert tools.ran == [] and len(fake_provider.requests) == 1
        (made,) = await calls_of(ann, sid, item["message_id"])
        assert made["status"] == "approved"
        assert (await last(ann, sid))["status"] == "streaming"


async def test_a_run_of_a_playbook_is_resumed(scene: Scene, server: Server) -> None:  # noqa: F811
    async with registered(FakeTools()) as tools:
        slow = Blocking()
        tools.change(READ, handler=slow)
        scene.fake.turns = [[call(READ, host="a")], "It is real."]
        started = await scene.start()
        await slow.wait()
        await server.stop()
        assert (await scene.run(started["run_id"]))["status"] == "running"
        assert await server.up() == 1
        done = await scene.until(started["run_id"], "done", "failed")
        assert (done["status"], done["answer"]) == ("done", "It is real.")


# --- how often, and by whom ----------------------------------------------------------


async def interrupted_for_good(
    ann: AsyncClient, fake: FakeProvider, server: Server, sid: str
) -> dict[str, Any]:
    """A run that waits for a confirmation, interrupted until nothing resumes it."""
    fake.turns = [[call(WRITE, host="a")], "End."]
    async with asking(ann, sid):
        await wait_pending(ann)
        await server.stop()
    while await server.up():
        await wait_pending(ann)
        await server.stop()
    return await last(ann, sid)


@pytest.mark.parametrize("most", [0, 1, 2])
async def test_a_run_is_resumed_so_many_times_then_by_who_asked(
    ann: AsyncClient,
    fake_provider: FakeProvider,
    server: Server,
    monkeypatch: pytest.MonkeyPatch,
    most: int,
) -> None:
    monkeypatch.setattr(get_settings(), "run_auto_resume_max", most)
    async with registered(FakeTools()) as tools:
        sid = await new_session(ann)
        answer = await interrupted_for_good(ann, fake_provider, server, sid)
        assert (answer["status"], answer["error_kind"]) == ("error", "interrupted")
        assert len(await audited(server.db, "answer.resumed")) == most
        # Nobody waits for it now.
        assert await pending(ann) == [] and await server.up() == 0

        url = f"{API}/sessions/{sid}/messages/{answer['id']}/continue"
        events: list[Any] = []

        async def go_on() -> None:
            r = await ann.post(url)
            assert r.status_code == 200, r.text
            events.extend(parse_sse(r.content))

        async with anyio.create_task_group() as tg:
            tg.start_soon(go_on)
            await decide(ann, await wait_pending(ann), "once")
        assert events[-1][0] == "done" and tools.ran == [{"host": "a"}]
        messages = await listed(ann, sid)
        # The same answer, not another one.
        assert len(messages) == 2 and messages[-1]["id"] == answer["id"]
        assert (messages[-1]["status"], messages[-1]["content"]) == ("complete", "End.")
        assert messages[-1]["error_kind"] is None and len(fake_provider.requests) == 2
        by = [
            (e.actor_username, e.details["automatic"])
            for e in await audited(server.db, "answer.resumed")
        ]
        assert sorted(by) == [("ann", False), *[("system", True)] * most]
        assert (await ann.post(url)).status_code == 409


async def test_somebody_else_asks_the_question_again(
    ann: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    server: Server,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "run_auto_resume_max", 0)
    async with registered(FakeTools()) as tools:
        sid = await new_session(ann)
        bob_user, eve_user = await make_user("bob", role="editor"), await make_user("eve")
        await invite(ann, sid, bob_user)
        await invite(ann, sid, eve_user, "read")
        answer = await interrupted_for_good(ann, fake_provider, server, sid)
        url = f"{API}/sessions/{sid}/messages/{answer['id']}/continue"
        assert (await (await client_for(eve_user)).post(url)).status_code == 403
        r = await (await client_for(bob_user)).post(url)
        assert parse_sse(r.content)[-1][0] == "done", r.text
        new = await last(ann, sid)
        assert new["id"] != answer["id"] and new["continues_id"] == answer["id"]
        # What the interrupted one waited for is over.
        assert tools.ran == [] and await pending(ann) == []
        (made,) = await calls_of(ann, sid, answer["id"])
        assert made["status"] == "cancelled"
        assert await server.value("SELECT count(*) FROM message_runs") == 0


async def test_an_interrupted_answer_can_be_stopped(
    ann: AsyncClient, fake_provider: FakeProvider, server: Server
) -> None:
    async with registered(FakeTools()):
        sid = await new_session(ann)
        fake_provider.turns = [[call(WRITE, host="a")], "End."]
        async with asking(ann, sid):
            item = await wait_pending(ann)
            await server.stop()
        r = await ann.post(f"{API}/sessions/{sid}/messages/{item['message_id']}/stop")
        assert r.status_code == 204, r.text
        assert await server.up() == 0 and await pending(ann) == []
        assert (await last(ann, sid))["status"] == "cancelled"


async def test_a_run_whose_context_was_erased_is_not_resumed(
    ann: AsyncClient, fake_provider: FakeProvider, server: Server
) -> None:
    async with registered(FakeTools()):
        sid = await new_session(ann)
        fake_provider.turns = [[call(WRITE, host="a")], "End."]
        async with asking(ann, sid):
            await wait_pending(ann)
            await server.stop()
        async with get_sessionmaker()() as db:
            await checkpoint.forget(db, Message.session_id == uuid.UUID(sid))
            await db.commit()
        assert await server.up() == 0
        answer = await last(ann, sid)
        assert answer["error_kind"] == "interrupted" and await pending(ann) == []
        assert (await calls_of(ann, sid, answer["id"]))[0]["status"] == "cancelled"


async def test_who_listens_gets_the_answer_again(
    app: Any,
    ann: AsyncClient,
    ann_user: User,
    auth_headers: AuthHeaders,
    fake_provider: FakeProvider,
    server: Server,
) -> None:
    async with registered(FakeTools()), live(app) as room:
        sid = await new_session(ann)
        fake_provider.turns = [["Look.", call(WRITE, host="a")], "The end."]
        before = await room.open(sid, await auth_headers(ann_user))
        async with asking(ann, sid):
            item = await wait_pending(ann)
            await server.stop()
        # Nobody is told that it is over.
        assert "answer.done" not in names(before) and "answer.error" not in names(before)
        after = await room.open(sid, await auth_headers(ann_user))
        assert await server.up() == 1
        await wait_for(after, "answer.started")
        await wait_for(after, "answer.confirmation_wanted")
        joined = await room.open(sid, await auth_headers(ann_user))
        (seen,) = of(joined, "answer.snapshot")
        assert seen["steps"][0]["calls"][0]["id"] == item["call"]["id"]
        await decide(ann, item, "once")
        for stream in (before, after, joined):
            assert (await wait_for(stream, "answer.done"))["status"] == "complete"
            assert "".join(d["text"] for d in of(stream, "answer.delta"))[-8:] == "The end."


# --- a write is made at most once ----------------------------------------------------


async def take_over(clock: FakeClock, before_commit: Callable[[], Any] | None = None) -> None:
    """What another process does with a lost answer, up to going on with it."""
    now = clock.now()
    async with get_sessionmaker()() as db:
        (found,) = await store.lost_answers(db, now=now, cutoff=now - timedelta(seconds=120))
        await store.take_over(db, found.message_id, now, automatic=True)
        if before_commit is not None:
            await before_commit()
        await db.commit()


async def test_a_stalled_owner_cannot_begin_a_write_while_its_answer_is_taken_over(
    ann: AsyncClient,
    fake_provider: FakeProvider,
    server: Server,
    clock: FakeClock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """It wakes right after the other process looked for the writes that were running."""
    async with registered(FakeTools()) as tools:
        sid = await new_session(ann)
        fake_provider.turns = [[call(WRITE, host="a")], "End."]
        looked = store.interrupt
        item: dict[str, Any] = {}

        async def interrupt(db: AsyncSession, message_id: uuid.UUID, now: Any) -> None:
            await looked(db, message_id, now)
            assert (await decide(ann, item, "once")).status_code == 200
            await anyio.sleep(1)
            assert tools.ran == []

        async with asking(ann, sid):
            item |= await wait_pending(ann)
            await server.lose()
            with monkeypatch.context() as patch:
                patch.setattr(store, "interrupt", interrupt)
                await take_over(clock)
            await server.ended()
        assert tools.ran == [] and len(fake_provider.requests) == 1
        # Whoever goes on makes it, once.
        await server.age()
        assert await server.up() == 0  # taken over once already: parked
        monkeypatch.setattr(get_settings(), "run_auto_resume_max", 5)
        r = await ann.post(f"{API}/sessions/{sid}/messages/{item['message_id']}/continue")
        assert parse_sse(r.content)[-1][0] == "done", r.text
        assert tools.ran == [{"host": "a"}]


@pytest.mark.parametrize("closing", ["resumed", "stopped"])
async def test_a_write_begun_before_the_take_over_is_not_made_again(
    ann: AsyncClient,
    fake_provider: FakeProvider,
    server: Server,
    clock: FakeClock,
    closing: str,
) -> None:
    async with registered(FakeTools()) as tools:
        slow = Blocking()
        tools.change(WRITE, handler=slow)
        sid = await new_session(ann)
        fake_provider.turns = [
            [call(WRITE, "c1", host="a")],
            [call(WRITE, "c2", host="a")],
            "End.",
        ]
        async with asking(ann, sid):
            item = await wait_pending(ann)
            assert (await decide(ann, item, "session")).status_code == 200
            await slow.wait()
            await server.lose()
            if closing == "stopped":
                now = clock.now()
                async with get_sessionmaker()() as db:
                    ids = [uuid.UUID(item["message_id"])]
                    cutoff = now - timedelta(seconds=120)
                    assert await store.close_lost(db, ids, now=now, cutoff=cutoff) == ids
                    await db.commit()
            else:
                await take_over(clock)
            (made,) = await calls_of(ann, sid, item["message_id"])
            assert made["status"] == "effect_unknown"
            await server.crash()
        assert slow.ran == [{"host": "a"}]
        if closing == "stopped":
            assert await server.up() == 0
            assert (await last(ann, sid))["status"] == "cancelled"
            return
        server.monkeypatch.setattr(get_settings(), "run_auto_resume_max", 5)
        assert await server.up() == 1
        # Approved for the session, and yet somebody is asked.
        again = await wait_pending(ann)
        assert again["call"]["id"] != item["call"]["id"] and len(slow.ran) == 1
        assert (await decide(ann, again, "once")).status_code == 200
        await server.ended()
        assert len(slow.ran) == 2


async def test_a_write_found_running_is_never_made_again(
    ann: AsyncClient, fake_provider: FakeProvider, server: Server
) -> None:
    """Whatever left it so: the second line behind ``store.interrupt``."""
    async with registered(FakeTools()) as tools:
        sid = await new_session(ann)
        fake_provider.turns = [[call(WRITE, host="a")], "End."]
        async with asking(ann, sid):
            item = await wait_pending(ann)
            await server.stop()

        async def nothing(*_args: Any) -> None:
            return None

        await server.sql("UPDATE tool_calls SET status = 'running'")
        with server.monkeypatch.context() as patch:
            patch.setattr(store, "interrupt", nothing)
            assert await server.up() == 1
            await server.ended()
        assert tools.ran == [] and "not known" in results(fake_provider)[0]
        (made,) = await calls_of(ann, sid, item["message_id"])
        assert made["status"] == "effect_unknown"


async def test_a_superseded_process_sends_no_request(
    ann: AsyncClient, fake_provider: FakeProvider, server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    renew = turn_module._renew_lease

    async def slowly(turn: turn_module.Turn) -> None:
        # After the step was opened, before its request.
        await server.sql("UPDATE message_runs SET claim_id = gen_random_uuid()")
        await renew(turn)

    monkeypatch.setattr(turn_module, "_renew_lease", slowly)
    sid = await new_session(ann)
    async with asking(ann, sid):
        await until(lambda: bool(live_module.manager._running))
        await server.ended()
    assert fake_provider.requests == []
    assert (await last(ann, sid))["status"] == "streaming"


# --- stopped -------------------------------------------------------------------------


@pytest.mark.parametrize("approved", [False, True])
async def test_a_stop_holds_after_a_crash(
    ann: AsyncClient, fake_provider: FakeProvider, server: Server, approved: bool
) -> None:
    async with registered(FakeTools()) as tools:
        sid = await new_session(ann)
        fake_provider.turns = [[call(WRITE, host="a")], "End."]
        async with asking(ann, sid):
            item = await wait_pending(ann)
            await server.crash(known=False)
        if approved:
            assert (await decide(ann, item, "once")).status_code == 200
        # Nobody knows yet that its process is gone.
        url = f"{API}/sessions/{sid}/messages/{item['message_id']}/stop"
        assert await server.up() == 0
        assert (await ann.post(url)).status_code == 204
        assert (await last(ann, sid))["status"] == "streaming"
        assert (await ann.post(url)).status_code == 204
        if not approved:
            assert (await decide(ann, item, "once")).status_code == 409
        await server.age()
        assert await server.up() == 0
        assert (await last(ann, sid))["status"] == "cancelled"
        assert await server.up() == 0 and await pending(ann) == []
        assert tools.ran == [] and len(fake_provider.requests) == 1
        assert (await ann.post(url)).status_code == 409
        assert await server.value("SELECT count(*) FROM message_runs") == 0


async def test_the_process_that_writes_sees_a_stop_it_was_not_told(
    ann: AsyncClient, fake_provider: FakeProvider, server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "chat_heartbeat_seconds", 0.2)
    sid = await new_session(ann)
    fake_provider.turns = ["Half", "End."]
    hang(fake_provider)
    async with asking(ann, sid):
        await heard(fake_provider)
        await server.sql("UPDATE message_runs SET stop_requested_at = now()")
        await server.ended()
    answer = await last(ann, sid)
    assert (answer["status"], answer["content"]) == ("cancelled", "Half")


async def test_a_stop_is_seen_before_an_approved_write(
    ann: AsyncClient, fake_provider: FakeProvider, server: Server
) -> None:
    async with registered(FakeTools()) as tools:
        sid = await new_session(ann)
        fake_provider.turns = [[call(WRITE, host="a")], "End."]
        async with asking(ann, sid):
            item = await wait_pending(ann)
            await server.sql("UPDATE message_runs SET stop_requested_at = now()")
            await server.sql(
                "UPDATE tool_calls SET status = 'approved', decision = 'once', decided_at = now()"
            )
            await server.ended()
        assert tools.ran == [] and (await last(ann, sid))["status"] == "cancelled"
        (made,) = await calls_of(ann, sid, item["message_id"])
        assert made["status"] == "cancelled"


async def test_a_playbook_stops_a_run_whose_process_is_gone(scene: Scene, server: Server) -> None:  # noqa: F811
    async with registered(FakeTools()) as tools:
        slow = Blocking()
        tools.change(READ, handler=slow)
        scene.fake.turns = [[call(READ, host="a")], "It is real."]
        started = await scene.start()
        await slow.wait()
        await server.crash(known=False)
        r = await scene.key.post(f"{API}/integrations/nik/runs/{started['run_id']}/stop")
        # Not closed yet, and it says so.
        assert (r.status_code, r.json()["status"], r.json()["pending"]) == (200, "running", [])
        await server.age()
        assert await server.up() == 0
        assert (await scene.run(started["run_id"]))["status"] == "stopped"
        assert len(slow.ran) == 1 and len(scene.fake.requests) == 1


async def test_a_playbook_is_told_when_a_run_could_not_be_stopped(
    scene: Scene,  # noqa: F811
    server: Server,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fails(_message_id: uuid.UUID) -> bool:
        return False

    async with registered(FakeTools()) as tools:
        slow = Blocking()
        tools.change(READ, handler=slow)
        scene.fake.turns = [[call(READ, host="a")], "It is real."]
        started = await scene.start()
        await slow.wait()
        with monkeypatch.context() as patch:
            patch.setattr(live_module, "stop_answer", fails)
            r = await scene.key.post(f"{API}/integrations/nik/runs/{started['run_id']}/stop")
        assert (r.status_code, r.json()["detail"]["code"]) == (409, "stop_failed")
        await server.stop()


# --- approvals that do not stand any more --------------------------------------------


@pytest.mark.parametrize(
    "change", ["none", "expired", "inactive", "gone", "permission", "access", "level"]
)
async def test_an_approval_is_looked_at_again(
    ann: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    server: Server,
    clock: FakeClock,
    change: str,
) -> None:
    held = ["sessions.use", "sessions.collaborate", "sessions.tools.approve"]
    bob_user = await make_user("bob", permissions=held)
    bob = await client_for(bob_user)
    async with registered(FakeTools()) as tools:
        sid = await new_session(ann)
        await invite(ann, sid, bob_user)
        fake_provider.turns = [[call(WRITE, host="a")], "End."]
        async with asking(ann, sid):
            item = await wait_pending(ann)
            await server.stop()
        assert (await decide(bob, item, "once")).status_code == 200
        changes: dict[str, tuple[str, dict[str, Any]]] = {
            "none": ("SELECT 1", {}),
            "expired": ("UPDATE tool_calls SET expires_at = :t", {"t": clock.now()}),
            "inactive": ("UPDATE users SET is_active = false WHERE id = :u", {"u": bob_user.id}),
            "gone": ("UPDATE tool_calls SET decided_by = NULL", {}),
            "permission": (
                "UPDATE roles SET permissions = array_remove(permissions, 'sessions.tools.approve')"
                " WHERE id = :r",
                {"r": bob_user.role_id},
            ),
            "access": ("DELETE FROM session_members WHERE user_id = :u", {"u": bob_user.id}),
            "level": (
                "UPDATE session_members SET level = 'read' WHERE user_id = :u",
                {"u": bob_user.id},
            ),
        }
        what, values = changes[change]
        await server.sql(what, **values)
        assert await server.up() == 1
        if change != "none":
            again = await wait_pending(ann)
            assert again["call"]["id"] == item["call"]["id"] and tools.ran == []
            assert again["call"]["expires_at"] > clock.now().isoformat()
            assert (await decide(ann, again, "once")).status_code == 200
        await server.ended()
        assert tools.ran == [{"host": "a"}]
        assert (await last(ann, sid))["content"] == "End."


# --- what is kept, and for how long --------------------------------------------------

KEPT = (
    "SELECT (SELECT count(*) FROM message_runs WHERE checkpoint IS NOT NULL), "
    "(SELECT count(*) FROM message_steps WHERE model_turn IS NOT NULL), "
    "(SELECT count(*) FROM tool_calls WHERE found IS NOT NULL)"
)


async def parked_with_everything(
    ann: AsyncClient, fake: FakeProvider, server: Server, general_id: str
) -> tuple[str, dict[str, Any]]:
    """An interrupted answer that nothing resumes, with all that is kept to resume it."""
    did = await shared_doc(ann, general_id, "Zebra stripes: a very different text.", title="Z")
    sid = await new_session(ann)
    fake.turns = [
        [call("read_document", "c1", document_id=did), call(WRITE, "c2", host="a")],
        "End.",
        "Again.",
    ]
    async with asking(ann, sid):
        item = await wait_pending(ann)
        await server.stop()
    assert await server.up() == 0
    assert (await server.sql(KEPT)).one() == (1, 1, 1)
    return sid, item


async def test_what_is_kept_to_resume_is_erased_after_a_while(
    ann: AsyncClient,
    fake_provider: FakeProvider,
    server: Server,
    clock: FakeClock,
    general_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "run_auto_resume_max", 0)
    async with registered(FakeTools()):
        sid, item = await parked_with_everything(ann, fake_provider, server, general_id)
        clock.advance(timedelta(days=6))
        await server.up()
        assert (await server.sql(KEPT)).one() == (1, 1, 1)
        clock.advance(timedelta(days=2))
        await server.up()
        assert (await server.sql(KEPT)).one() == (0, 0, 0)
        assert await server.value("SELECT count(*) FROM message_runs") == 0
        assert await server.value("SELECT count(*) FROM tool_calls WHERE status = 'cancelled'") == 1
        row = await server.sql("SELECT status, error_kind FROM messages WHERE role = 'assistant'")
        assert row.one() == ("error", "interrupted")


async def test_the_purge_of_a_user_erases_what_is_kept(
    ann: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    server: Server,
    general_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "run_auto_resume_max", 0)
    boss = await client_for(await make_user("boss", role="admin"))
    bob_user = await make_user("bob", role="editor")
    async with registered(FakeTools()):
        await parked_with_everything(ann, fake_provider, server, general_id)
        # Bob took part in the run, so what is kept may name him.
        await server.sql(
            "UPDATE tool_calls SET decided_by = :u WHERE tool = :t",
            u=bob_user.id,
            t="read_document",
        )
        assert (await delete(boss, bob_user)).status_code == 204
        await purge(boss, bob_user)
        assert (await server.sql(KEPT)).one() == (0, 0, 0)


# --- checked before a call that was left ---------------------------------------------


@pytest.mark.parametrize("change", ["asker", "collection", "provider"])
async def test_an_approved_write_is_not_made_for_a_run_that_may_not_go_on(
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    server: Server,
    change: str,
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    ann_user = await make_user("ann", role="editor")
    ann = await client_for(ann_user)
    cid = await collection(boss, "Secret", ["local", "claude"])
    await shared_doc(boss, cid, KERBEROS, title="Kerberoasting")
    async with registered(FakeTools()) as tools:
        sid = await new_session(ann)
        fake_provider.turns = [[call(WRITE, host="a")], "End."]
        async with asking(ann, sid, "How do I detect kerberoasting?"):
            item = await wait_pending(ann)
            await server.crash()
        assert (await decide(ann, item, "once")).status_code == 200
        if change == "asker":
            await server.sql("UPDATE users SET is_active = false WHERE id = :u", u=ann_user.id)
        elif change == "collection":
            url = f"{API}/collections/{cid}"
            r = await boss.patch(url, json={"allowed_providers": ["claude"]})
            assert r.status_code == 200, r.text
        else:
            await server.sql("UPDATE providers SET enabled = false WHERE id = 'local'")
        await server.up()
        await server.ended()
        assert tools.ran == [] and len(fake_provider.requests) == 1
    row = await server.sql("SELECT error_kind FROM messages WHERE role = 'assistant'")
    kinds = {"asker": "access_revoked", "collection": "at_field", "provider": "unavailable"}
    assert row.scalar_one() == kinds[change]
    assert await server.value("SELECT status FROM tool_calls") == "cancelled"


@pytest.mark.parametrize("finished", [True, False])
@pytest.mark.parametrize("change", ["deleted", "personal"])
async def test_a_document_taken_away_meanwhile_is_not_sent(
    ann: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    server: Server,
    general_id: str,
    change: str,
    finished: bool,
) -> None:
    boss = await client_for(await make_user("boss", role="admin"))
    did = await shared_doc(boss, general_id, f"{KERBEROS} CANARYTEXT", title="Kerberoasting")
    async with registered(FakeTools()) as tools:
        sid = await new_session(ann)
        fake_provider.turns = [[call(WRITE, host="a")] if finished else "Half", "End."]
        again = hang(fake_provider, 0) if not finished else (lambda: None)
        async with asking(ann, sid, "How do I detect kerberoasting?"):
            await (wait_pending(ann) if finished else heard(fake_provider))
            await server.crash()
        again()
        assert "CANARYTEXT" in fake_provider.requests[0].messages[-1].content
        url = f"{API}/documents/{did}"
        r = await (
            boss.delete(url)
            if change == "deleted"
            else boss.patch(url, json={"visibility": "personal"})
        )
        assert r.status_code in (200, 204), r.text
        assert await server.up() == 1
        await server.ended()
        assert tools.ran == []
    row = await server.sql("SELECT status, error_kind FROM messages WHERE role = 'assistant'")
    if finished:
        assert row.one() == ("error", "at_field") and len(fake_provider.requests) == 1
    else:
        assert row.one() == ("complete", None)
        assert "CANARYTEXT" not in str(fake_provider.requests[1])


async def test_a_run_ends_with_the_key_it_was_started_with(scene: Scene, server: Server) -> None:  # noqa: F811
    async with registered(FakeTools()) as tools:
        slow = Blocking()
        tools.change(READ, handler=slow)
        scene.fake.turns = [[call(READ, host="a")], "It is real."]
        await scene.start()
        await slow.wait()
        await server.crash()
        await server.sql("UPDATE api_keys SET revoked_at = now()")
        assert await server.up() == 1
        await server.ended()
        assert len(slow.ran) == 1 and len(scene.fake.requests) == 1
    row = await server.sql("SELECT status, error_kind FROM messages WHERE role = 'assistant'")
    assert row.one() == ("error", "access_revoked")


# --- crashes one after the other -----------------------------------------------------


@pytest.mark.parametrize("most", [1, 3])
async def test_a_run_that_crashes_each_time_is_resumed_so_many_times(
    ann: AsyncClient,
    fake_provider: FakeProvider,
    server: Server,
    monkeypatch: pytest.MonkeyPatch,
    most: int,
) -> None:
    monkeypatch.setattr(get_settings(), "run_auto_resume_max", most)
    # Every word is saved at once: a crash loses what was not.
    monkeypatch.setattr(turn_module, "PERSIST_INTERVAL_SECONDS", 0)
    sid = await new_session(ann)
    fake_provider.script = lambda _: "Half"
    hang(fake_provider)
    async with asking(ann, sid):
        await heard(fake_provider)
        await server.crash()
    for done in range(1, most + 1):
        fake_provider.started = anyio.Event()
        assert await server.up() == 1
        await heard(fake_provider)
        assert len(fake_provider.requests) == done + 1
        await server.crash()
    assert await server.up() == 0
    answer = await last(ann, sid)
    assert (answer["status"], answer["error_kind"]) == ("error", "interrupted")
    assert len(fake_provider.requests) == most + 1
    # What each of them used counts, as an estimate.
    rows = await server.sql(
        "SELECT purpose, provider_id, input_tokens, output_tokens, user_id FROM usage_events"
    )
    found = rows.all()
    assert len(found) == most + 1
    assert {r.purpose for r in found} == {"interrupted"} and all(r.user_id for r in found)
    sent = fake_provider.requests[0]
    whole = estimate_tokens(sent.system or "") + estimate_tokens(sent.messages[-1].content)
    assert {(r.input_tokens, r.output_tokens) for r in found} == {(whole, estimate_tokens("Half"))}
    run = await steps_of(ann, sid, answer["id"])
    assert all(s["interrupted"] and s["input_tokens"] == whole for s in run["steps"])


@pytest.mark.parametrize("finished", [0, 1])
async def test_crashes_do_not_get_a_run_past_its_tokens(
    ann: AsyncClient,
    fake_provider: FakeProvider,
    server: Server,
    monkeypatch: pytest.MonkeyPatch,
    finished: int,
) -> None:
    monkeypatch.setattr(get_settings(), "run_auto_resume_max", 5)
    async with registered(FakeTools()) as tools:
        sid = await new_session(ann)
        fake_provider.usage = None
        fake_provider.turns = [[call(READ, host="a")]] * finished
        fake_provider.script = lambda _: "Half"

        async def then_hang(_ctx: Any, _args: Any) -> ToolOutput:
            hang(fake_provider)
            return ToolOutput("An alert.")

        tools.change(READ, handler=then_hang)
        if not finished:
            hang(fake_provider)
        async with asking(ann, sid):
            await heard(fake_provider)
            await server.crash()
        await server.up()
        assert await server.value("SELECT count(*) FROM message_steps") >= finished + 1
        await heard(fake_provider)
        await server.crash()
        used = await server.value("SELECT sum(input_tokens + output_tokens) FROM usage_events")
        # Enough for what was used so far, and no more.
        monkeypatch.setattr(get_settings(), "run_token_budget", used)
        before = len(fake_provider.requests)
        for _ in range(3):
            await server.up()
            await server.ended()
        assert len(fake_provider.requests) == before
    answer = await last(ann, sid)
    assert (answer["error_kind"], answer["limit_reached"]) == ("no_answer", "tokens")
