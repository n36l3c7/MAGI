"""A refresh of a Nik that gave its operations other names: the settings follow the method and path,
and nothing is less strict for it."""

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import anyio
import httpx2
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.db import get_sessionmaker
from magi.integrations import nik, openapi
from magi.integrations.models import Integration
from magi.orchestrator.models import ToolSetting
from tests.conftest import ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.mock_nik import MockNik, served
from tests.mock_nik import openapi as document
from tests.nik_helpers import API, NIK, nik_ready, ok, set_up
from tests.test_orchestrator_api import new_session
from tests.test_runs import Asking, audited
from tests.tool_helpers import call, decide, wait_pending

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _setup(fake_provider: FakeProvider, fake_embedder: Any) -> None:
    pass


@pytest.fixture
async def ann(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    held = [
        *("sessions.use", "sessions.collaborate", "sessions.tools.approve"),
        *("documents.read_shared", "integrations.nik.use", "integrations.nik.write"),
    ]
    return await client_for(await make_user("ann", permissions=held))


@pytest.fixture
async def boss(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    return await client_for(await make_user("boss", role="admin"))


def rename_all(mock: MockNik) -> None:
    """Every operation under another name, as an upgrade of Nik may do."""
    for item in mock.document["paths"].values():
        for operation in item.values():
            if "operationId" in operation:
                operation["operationId"] = f"v2_{operation['operationId']}"


async def operations(boss: AsyncClient) -> dict[tuple[str, str], dict[str, Any]]:
    found = await ok(await boss.get(f"{NIK}/operations?limit=200"))
    return {(o["method"], o["path"]): o for o in found["items"]}


MARKS = ("enabled", "force_write", "safe", "destructive", "needs_review")


def marks(found: dict[tuple[str, str], dict[str, Any]]) -> dict[tuple[str, str], tuple[Any, ...]]:
    return {place: tuple(o[m] for m in MARKS) for place, o in found.items()}


async def test_the_settings_follow_when_all_names_change(
    boss: AsyncClient, db_session: AsyncSession
) -> None:
    with served(MockNik()) as mock:
        await set_up(boss, operations=["add_note"])
        await ok(await boss.patch(f"{API}/tools/nik__add_note", json={"safe": True}))
        await ok(await boss.patch(f"{API}/tools/nik__get_ioc", json={"force_write": True}))
        before = await operations(boss)
        rename_all(mock)
        out = await ok(await boss.post(f"{NIK}/refresh"))
        after = await operations(boss)
    assert marks(after) == marks(before)
    note = after["POST", "/api/incidents/{incident_id}/notes"]
    assert (note["name"], note["enabled"], note["safe"]) == ("nik__v2_add_note", True, True)
    assert after["GET", "/api/iocs/{ioc_id}"]["force_write"] is True
    # Nothing that was off is on.
    assert {p for p, o in after.items() if o["enabled"]} == {
        p for p, o in before.items() if o["enabled"]
    }
    assert out["added"]["count"] == out["removed"]["count"] == 0
    assert out["changed"]["count"] == out["needs_review"]["count"] == 0
    assert {"from": "nik__add_note", "to": "nik__v2_add_note"} in out["renamed"]["names"]
    assert out["renamed"]["count"] >= len(out["renamed"]["names"]) > 0
    events = await audited(db_session, "integration.refreshed")
    (event,) = [e for e in events if e.details["renamed"]["count"]]
    assert event.details["renamed"] == out["renamed"]


async def test_a_rename_with_another_definition_is_reviewed(boss: AsyncClient) -> None:
    with served(MockNik()) as mock:
        await set_up(boss, operations=["quiet_read", "add_note"])
        await ok(await boss.patch(f"{API}/tools/nik__quiet_read", json={"safe": True}))
        await ok(await boss.patch(f"{API}/tools/nik__get_ioc", json={"force_write": True}))
        await ok(
            await boss.patch(f"{NIK}/operations/nik__list_sigma_rules", json={"enabled": False})
        )
        rename_all(mock)
        paths = mock.document["paths"]
        # From a write to a read, and another text on two more, one of them off.
        del paths["/api/hints/quiet"]["get"]["x-nik-tool"]
        paths["/api/iocs/{ioc_id}"]["get"]["description"] = "Ask nobody."
        paths["/api/sigma/rules"]["get"]["summary"] = "Changed"
        out = await ok(await boss.post(f"{NIK}/refresh"))
        after = await operations(boss)
    wanted = ["nik__v2_get_ioc", "nik__v2_quiet_read"]
    assert out["needs_review"] == {"count": 2, "names": wanted}
    assert out["changed"]["names"] == sorted([*wanted, "nik__v2_list_sigma_rules"])
    quiet = after["GET", "/api/hints/quiet"]
    assert (quiet["enabled"], quiet["safe"], quiet["needs_review"]) == (False, False, True)
    assert after["GET", "/api/iocs/{ioc_id}"]["force_write"] is True
    off = after["GET", "/api/sigma/rules"]
    assert (off["enabled"], off["needs_review"]) == (False, False)
    assert after["POST", "/api/incidents/{incident_id}/notes"]["enabled"] is True


async def test_names_that_are_swapped_keep_their_own_settings(boss: AsyncClient) -> None:
    with served(MockNik()) as mock:
        await set_up(boss, reads=False, operations=["add_note"])
        paths = mock.document["paths"]
        paths["/api/incidents/{incident_id}/notes"]["post"]["operationId"] = "create_ioc"
        paths["/api/iocs"]["post"]["operationId"] = "add_note"
        await ok(await boss.post(f"{NIK}/refresh"))
        after = await operations(boss)
    assert after["POST", "/api/iocs"]["enabled"] is False


async def test_approvals_and_waiting_calls_follow_the_rename(
    boss: AsyncClient, ann: AsyncClient, fake_provider: FakeProvider
) -> None:
    note = {"incident_id": "inc-1", "body": {"text": "x"}}
    async with nik_ready(boss, operations=["add_note"]) as mock:
        sid = await new_session(ann)
        name = "nik__add_note"
        fake_provider.script = lambda r: (
            "ok"
            if r.messages[-1].tool_results
            else [call("nik__call_operation", operation=name, arguments=note)]
        )
        async with Asking(ann, sid):
            item = await wait_pending(ann)
            rename_all(mock)
            await ok(await boss.post(f"{NIK}/refresh"))
            await ok(await decide(ann, item, "session"))
            # The approval was given under the old name: asked once more, under the new one.
            again = await wait_pending(ann, lambda c: c["tool"] == "nik__v2_add_note")
            assert mock.writes == []
            await ok(await decide(ann, again, "session"))
        assert len(mock.writes) == 1

        name = "nik__v3_add_note"
        mock.document["paths"]["/api/incidents/{incident_id}/notes"]["post"]["operationId"] = (
            "v3_add_note"
        )
        await ok(await boss.post(f"{NIK}/refresh"))
        async with Asking(ann, sid):
            pass
        # The approval for the session followed: nobody was asked.
        assert len(mock.writes) == 2
        listed = await ok(await ann.get(f"{API}/sessions/{sid}/tool-approvals"))
        assert [(a["tool"], a["active"]) for a in listed] == [(name, True)]


def test_more_than_one_candidate_carries_nothing() -> None:
    built = openapi.build(document())
    one = built.by_name["nik__add_note"]

    def holding(*names: str) -> openapi.Catalogue:
        found = tuple(replace(one, name=n) for n in names)
        return openapi.Catalogue("1", found, (), by_name={o.name: o for o in found})

    assert nik._renames(holding("a"), holding("b")) == {"a": "b"}
    assert nik._renames(holding("a", "b"), holding("c")) == {}
    assert nik._renames(holding("a"), holding("b", "c")) == {}


NOTES = "/api/incidents/{incident_id}/notes"


async def refresh_overlapped() -> None:
    """Two refreshes: the second has begun, and not yet stored, when the first runs whole."""
    now = datetime.now(UTC)

    async def first() -> None:
        async with get_sessionmaker()() as db:
            row = await nik.load(db)
            assert row is not None
            await nik.refresh(db, row, now, None)

    async with get_sessionmaker()() as db:
        row = await nik.load(db)
        assert row is not None
        await nik.refresh(db, row, now, None, first)


async def test_overlapping_refreshes_move_a_chain_of_names_once(boss: AsyncClient) -> None:
    with served(MockNik()) as mock:
        await set_up(boss, reads=False, operations=["add_note"])
        paths = mock.document["paths"]
        paths[NOTES]["post"]["operationId"] = "create_ioc"
        paths["/api/iocs"]["post"]["operationId"] = "v2_create_ioc"
        await refresh_overlapped()
        after = await operations(boss)
    assert [p for p, o in after.items() if o["enabled"]] == [("POST", NOTES)]


async def test_overlapping_refreshes_do_not_undo_a_swap(boss: AsyncClient) -> None:
    with served(MockNik()) as mock:
        await set_up(boss)
        await ok(await boss.patch(f"{API}/tools/nik__get_ioc", json={"force_write": True}))
        before = await operations(boss)
        paths = mock.document["paths"]
        paths["/api/iocs/{ioc_id}"]["get"]["operationId"] = "list_sigma_rules"
        paths["/api/sigma/rules"]["get"]["operationId"] = "get_ioc"
        await refresh_overlapped()
        after = await operations(boss)
    assert marks(after) == marks(before)
    assert after["GET", "/api/iocs/{ioc_id}"]["force_write"] is True


async def test_the_scheduled_refresh_audits_what_followed_a_rename(
    boss: AsyncClient, db_session: AsyncSession
) -> None:
    with served(MockNik()) as mock:
        await set_up(boss)
        rename_all(mock)
        async with get_sessionmaker()() as db:
            row = await nik.load(db)
            assert row is not None
            done = await nik.refresh(db, row, datetime.now(UTC), None)
    events = await audited(db_session, "integration.refreshed")
    (event,) = [e for e in events if e.details["renamed"]["count"]]
    assert event.actor_username == "system"
    # Every one that took a setting along, however many; the plain list stays short.
    carried = event.details["carried"]
    assert len(carried) == len(done.carried) > 0 and all(c["setting"] for c in carried)
    assert len(event.details["renamed"]["names"]) <= 50 < event.details["renamed"]["count"] + 50
    assert {"from": "nik__get_ioc", "to": "nik__v2_get_ioc"}.items() <= next(
        c for c in carried if c["from"] == "nik__get_ioc"
    ).items()


async def test_a_refresh_drops_settings_nobody_has_a_name_for(
    boss: AsyncClient, db_session: AsyncSession
) -> None:
    with served(MockNik()):
        await set_up(boss, reads=False)
        for name in ("nik__gone_long_ago", "nik__call_operation"):
            db_session.add(ToolSetting(name=name, enabled=False))
        await db_session.commit()
        await ok(await boss.post(f"{NIK}/refresh"))
    kept = set((await db_session.execute(select(ToolSetting.name))).scalars())
    assert kept == {"nik__call_operation"}


async def test_a_tool_of_nik_is_set_only_under_a_current_name_and_between_refreshes(
    boss: AsyncClient, db_session: AsyncSession
) -> None:
    with served(MockNik()) as mock:
        await set_up(boss, reads=False)
        rename_all(mock)
        await ok(await boss.post(f"{NIK}/refresh"))
        r = await boss.patch(f"{API}/tools/nik__get_ioc", json={"enabled": True})
        assert (r.status_code, r.json()["detail"]["code"]) == (404, "tool_not_found")

        answered: list[int] = []

        async def switch() -> None:
            r = await boss.patch(f"{API}/tools/nik__v2_get_ioc", json={"enabled": True})
            answered.append(r.status_code)

        # As a refresh holds it.
        await db_session.execute(select(Integration.id).with_for_update())
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(switch)
            await anyio.sleep(0.5)
            assert answered == []
            await db_session.commit()
    assert answered == [200]


async def test_a_renamed_path_parameter_makes_a_new_operation(boss: AsyncClient) -> None:
    with served(MockNik()) as mock:
        await set_up(boss)
        item = mock.document["paths"].pop("/api/iocs/{ioc_id}")
        item["get"]["operationId"] = "v2_get_ioc"
        item["get"]["parameters"][0]["name"] = "other"
        mock.document["paths"]["/api/iocs/{other}"] = {"get": item["get"]}
        out = await ok(await boss.post(f"{NIK}/refresh"))
        after = await operations(boss)
    assert out["renamed"]["count"] == 0 and "nik__v2_get_ioc" in out["added"]["names"]
    assert after["GET", "/api/iocs/{other}"]["enabled"] is False


async def test_an_operation_that_comes_back_later_is_off(boss: AsyncClient) -> None:
    with served(MockNik()) as mock:
        await set_up(boss, reads=False, operations=["add_note"])
        gone = mock.document["paths"][NOTES].pop("post")
        await ok(await boss.post(f"{NIK}/refresh"))
        mock.document["paths"][NOTES]["post"] = gone
        await ok(await boss.post(f"{NIK}/refresh"))
        after = await operations(boss)
    assert after["POST", NOTES]["enabled"] is False


async def test_an_approval_does_not_follow_a_rename_that_changes_the_arguments(
    boss: AsyncClient, ann: AsyncClient, fake_provider: FakeProvider
) -> None:
    note = {"incident_id": "inc-1", "body": {"text": "x"}}
    async with nik_ready(boss, operations=["add_note"]) as mock:
        sid = await new_session(ann)
        name = "nik__add_note"
        fake_provider.script = lambda r: (
            "ok"
            if r.messages[-1].tool_results
            else [call("nik__call_operation", operation=name, arguments=note)]
        )
        async with Asking(ann, sid):
            await ok(await decide(ann, await wait_pending(ann), "session"))
        rename_all(mock)
        mock.document["paths"][NOTES]["post"]["parameters"].append(
            {"name": "draft", "in": "query", "schema": {"type": "boolean"}}
        )
        await ok(await boss.post(f"{NIK}/refresh"))
        name = "nik__v2_add_note"
        await ok(await boss.patch(f"{NIK}/operations/{name}", json={"enabled": True}))
        listed = await ok(await ann.get(f"{API}/sessions/{sid}/tool-approvals"))
        assert [(a["tool"], a["active"]) for a in listed] == [(name, False)]
        async with Asking(ann, sid):
            await ok(await decide(ann, await wait_pending(ann), "deny"))
        assert len(mock.writes) == 1


async def test_a_call_of_unknown_outcome_is_still_asked_about_after_a_rename(
    boss: AsyncClient, ann: AsyncClient, fake_provider: FakeProvider
) -> None:
    note = {"incident_id": "inc-1", "body": {"text": "x"}}
    async with nik_ready(boss, operations=["add_note"]) as mock:
        await ok(await boss.patch(f"{API}/tools/nik__add_note", json={"safe": True}))
        sid = await new_session(ann)
        name = "nik__add_note"
        fake_provider.script = lambda r: (
            "ok"
            if r.messages[-1].tool_results
            else [call("nik__call_operation", operation=name, arguments=note)]
        )
        mock.answers["POST", "/api/incidents/inc-1/notes"] = httpx2.ReadTimeout("x")
        async with Asking(ann, sid):
            pass
        assert len(mock.writes) == 1
        rename_all(mock)
        await ok(await boss.post(f"{NIK}/refresh"))
        name = "nik__v2_add_note"
        # Safe, under the new name too, and yet asked.
        async with Asking(ann, sid):
            await ok(await decide(ann, await wait_pending(ann), "deny"))
        assert len(mock.writes) == 1
