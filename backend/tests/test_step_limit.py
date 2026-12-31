"""A session's own limit of steps: how far a run goes with it, and who may set it (negative
cases: without ``sessions.autonomy``, above the instance's default, on another's session)."""

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.config import get_settings
from magi.orchestrator import tool_runner
from magi.orchestrator.tools import ToolOutput
from tests.conftest import ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.helpers import settings_patch
from tests.test_orchestrator_api import new_session
from tests.test_participant_asking import ask_ok, invite
from tests.test_runs import WRITER, audited, code, looping
from tests.tool_helpers import API, FakeTools, registered, steps_of

pytestmark = pytest.mark.integration

AUTONOMOUS = [*WRITER, "sessions.autonomy"]
ADMIN = [*AUTONOMOUS, "settings.manage"]


@pytest.fixture(autouse=True)
def _setup(
    fake_provider: FakeProvider, fake_embedder: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(tool_runner, "POLL_SECONDS", 0.1)
    monkeypatch.setattr(get_settings(), "tool_steps_default", 8)
    monkeypatch.setattr(get_settings(), "tool_steps_investigation", 12)


async def patch(c: AsyncClient, sid: str, **body: Any) -> Any:
    return await c.patch(f"{API}/sessions/{sid}", json=body)


async def read(c: AsyncClient, sid: str) -> tuple[Any, Any]:
    found = (await c.get(f"{API}/sessions/{sid}")).json()
    return found["step_limit"], found["step_allowance"]


def test_the_default_is_fifty() -> None:
    fields = type(get_settings()).model_fields
    assert fields["tool_steps_default"].default == 50


@pytest.mark.parametrize(
    ("autonomy", "limit", "verdict", "investigation", "steps"),
    [
        (True, None, None, 12, 8),
        (True, 3, None, 12, 3),
        (True, 6, ("true_positive", "critical"), 12, 6),
        (True, None, ("true_positive", "critical"), 12, 12),
        # A grave verdict never leaves fewer steps than the default.
        (True, None, ("true_positive", "critical"), 4, 8),
        # Without autonomy the limit does not count.
        (False, 3, None, 12, 5),
    ],
)
async def test_how_far_a_run_goes_with_a_limit(
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    monkeypatch: pytest.MonkeyPatch,
    autonomy: bool,
    limit: int | None,
    verdict: tuple[str, str] | None,
    investigation: int,
    steps: int,
) -> None:
    monkeypatch.setattr(get_settings(), "tool_steps_investigation", investigation)
    c = await client_for(await make_user("ann", permissions=AUTONOMOUS))
    async with registered(FakeTools(output=ToolOutput("x"))):
        sid = await new_session(c)
        assert (await patch(c, sid, autonomy=autonomy, step_limit=limit)).status_code == 200
        looping(fake_provider, verdict)
        mid = (await ask_ok(c, sid, "go"))[-1][1]["message_id"]
        assert len(fake_provider.requests) == steps
        assert fake_provider.requests[-1].tool_choice == "none"
        assert (await steps_of(c, sid, mid))["limit_reached"] == "steps"


async def test_who_may_set_the_limit(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    c = await client_for(await make_user("ann", permissions=AUTONOMOUS))
    sid = await new_session(c)
    assert await read(c, sid) == (None, 8)
    for value in (2, 8):
        r = await patch(c, sid, step_limit=value)
        assert r.status_code == 200, r.text
        assert (r.json()["step_limit"], r.json()["step_allowance"]) == (value, value)
    r = await patch(c, sid, step_limit=9, title="Not this either")
    assert (r.status_code, code(r)) == (403, "step_limit_above_default")
    assert await read(c, sid) == (8, 8)
    assert (await c.get(f"{API}/sessions/{sid}")).json()["title"] == "Triage"
    wrong: tuple[Any, ...] = (1, 501, "many")
    for bad in wrong:
        assert (await patch(c, sid, step_limit=bad)).status_code == 422
    assert (await patch(c, sid, step_limit=None)).status_code == 200
    assert await read(c, sid) == (None, 8)
    events = await audited(db_session, "session.updated")
    # The clock stands still: the order of the events says nothing.
    assert sorted(str(e.details["step_limit"]) for e in events) == ["2", "8", "None"]
    assert all(e.details["changed"] == ["step_limit"] for e in events)


async def test_a_limit_above_the_default(make_user: MakeUser, client_for: ClientFor) -> None:
    boss = await client_for(await make_user("boss", permissions=ADMIN))
    sid = await new_session(boss)
    assert (await patch(boss, sid, step_limit=500)).status_code == 200
    assert await read(boss, sid) == (500, 500)
    assert (await patch(boss, sid, step_limit=9)).status_code == 200
    assert await read(boss, sid) == (9, 9)


async def test_a_limit_set_by_an_administrator_stays(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    c = await client_for(await make_user("ann", permissions=AUTONOMOUS))
    sid = await new_session(c)
    await db_session.execute(text("UPDATE sessions SET step_limit = 300"))
    await db_session.commit()
    # Other fields, and the value it already has.
    assert (await patch(c, sid, title="Renamed", step_limit=300)).status_code == 200
    assert (await patch(c, sid, autonomy=True)).status_code == 200
    assert await read(c, sid) == (300, 300)
    for value in (301, 299):
        r = await patch(c, sid, step_limit=value)
        assert (r.status_code, code(r)) == (403, "step_limit_above_default")
    assert (await patch(c, sid, step_limit=None)).status_code == 200
    r = await patch(c, sid, step_limit=300)
    assert (r.status_code, code(r)) == (403, "step_limit_above_default")


async def test_the_limit_needs_autonomy_and_the_session(
    make_user: MakeUser, client_for: ClientFor
) -> None:
    low = await client_for(await make_user("low", permissions=WRITER))
    own = await new_session(low)
    r = await patch(low, own, step_limit=3)
    assert (r.status_code, code(r)) == (403, "permission_denied")
    assert await read(low, own) == (None, 8)

    ann = await client_for(await make_user("ann", permissions=AUTONOMOUS))
    sid = await new_session(ann)
    other = await make_user("bob", permissions=ADMIN)
    bob = await client_for(other)
    assert (await patch(bob, sid, step_limit=3)).status_code == 404
    await invite(ann, sid, other)
    r = await patch(bob, sid, step_limit=3)
    assert (r.status_code, code(r)) == (403, "not_session_owner")
    assert await read(ann, sid) == (None, 8)


async def test_an_administrator_stores_a_higher_default(
    make_user: MakeUser, client_for: ClientFor
) -> None:
    c = await client_for(await make_user("boss", permissions=["settings.manage"]))
    r = await c.patch(f"{API}/settings", json=settings_patch({"tool_steps_default": 300}))
    assert r.status_code == 200, r.text
    (found,) = [e for e in r.json()["editable"] if e["key"] == "tool_steps_default"]
    assert (found["value"], found["max"]) == (300, 500)
    r = await c.patch(f"{API}/settings", json=settings_patch({"tool_steps_default": 501}))
    assert r.status_code == 422
