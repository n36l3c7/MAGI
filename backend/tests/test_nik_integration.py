"""Nik as administrators set it up, and as a model uses it in a session: the rules of section 7
with a system whose content is hostile and whose key may do more than the person asking."""

import asyncio
import datetime as dt
import json
import uuid
from typing import Any

import httpx2
import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import key_rotation, security
from magi.casper.clock import FakeClock
from magi.config import get_settings
from magi.integrations import client as nik_client
from magi.integrations import nik
from magi.integrations.client import Certificate
from tests.conftest import DEFAULT_PASSWORD, ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.helpers import set_locality
from tests.mock_nik import HOSTILE, KEY, URL, MockNik, served, with_lookup
from tests.mock_nik import openapi as document
from tests.nik_helpers import API, NIK, nik_ready, ok, set_up
from tests.test_api_keys import new_key, with_key  # noqa: F401  (a fixture)
from tests.test_orchestrator_api import ask, new_session
from tests.test_participant_asking import ask_ok, invite
from tests.test_runs import Asking, audited, code
from tests.tool_helpers import call, calls_of, decide, everything, pending, results, wait_pending

pytestmark = pytest.mark.integration


@pytest.fixture(autouse=True)
def _setup(fake_provider: FakeProvider, fake_embedder: Any) -> None:
    pass


@pytest.fixture
async def ann(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    """Reads Nik and may write to it."""
    held = [
        *("sessions.use", "sessions.collaborate", "sessions.tools.approve"),
        *("documents.read_shared", "integrations.nik.use", "integrations.nik.write"),
    ]
    return await client_for(await make_user("ann", permissions=held))


@pytest.fixture
async def boss(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    return await client_for(await make_user("boss", role="admin"))


def offered(fake: FakeProvider, request: int = -1) -> set[str]:
    return {t.name for t in fake.requests[request].tools if t.name.startswith("nik__")}


def answers(fake: FakeProvider, turns: list[Any]) -> None:
    """What the model says from the next request on."""
    fake.turns = [*(["done before"] * len(fake.requests)), *turns]


def through(operation: str, call_id: str = "c1", /, **arguments: Any) -> Any:
    """A call made with the dispatcher."""
    return call("nik__call_operation", call_id, operation=operation, arguments=arguments)


async def everything_stored(db: AsyncSession) -> str:
    """Every row of the tables where a key could end up."""
    found = []
    for table in ("audit_events", "tool_calls", "messages", "integrations", "notifications"):
        rows = await db.execute(text(f"SELECT to_jsonb(t)::text FROM {table} t"))  # noqa: S608
        found += list(rows.scalars())
    await db.commit()
    return "\n".join(found)


# --- setting up ------------------------------------------------------------------------


async def test_set_up_stores_an_encrypted_key_and_never_returns_it(
    boss: AsyncClient, db_session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    assert await ok(await boss.get(NIK)) is None
    with served(MockNik()):
        out = await set_up(boss)
        assert out["has_api_key"] is True and out["catalogue"] is None
        tested = await ok(await boss.post(f"{NIK}/test"))
        assert tested["ok"] and [c["name"] for c in tested["checks"]] == [
            *("tls", "health", "account", "openapi", "public_url"),
        ]
        assert tested["account"] == {
            "username": "magi",
            "display_name": "MAGI",
            "roles": ["analyst"],
        }
        shown = await ok(await boss.get(NIK))
    assert shown["last_test"] == tested and shown["catalogue"]["api_version"] == "1.4.0"
    assert KEY not in json.dumps([out, tested, shown])
    assert KEY not in await everything_stored(db_session) and KEY not in caplog.text
    row = await nik.load(db_session)
    assert row is not None and row.api_key_encrypted
    assert nik.decrypt_key(row.id, row.api_key_encrypted) == KEY
    for action in ("integration.created", "integration.refreshed", "integration.tested"):
        assert len(await audited(db_session, action)) == 1


async def test_every_admin_route_needs_the_permission_and_refuses_keys(
    boss: AsyncClient,
    ann: AsyncClient,
    make_user: MakeUser,
    with_key: Any,  # noqa: F811
) -> None:
    user = await make_user("x")
    routes = [
        *(("GET", ""), ("PATCH", ""), ("DELETE", ""), ("POST", "/probe"), ("POST", "/test")),
        *(("POST", "/refresh"), ("GET", "/operations"), ("PATCH", "/operations/nik__search")),
        *(("POST", "/operations/bulk"), ("GET", "/accounts"), ("PUT", f"/accounts/{user.id}")),
        ("GET", "/service-user-candidates"),
    ]
    by_key = with_key((await new_key(boss))["key"])
    for method, path in routes:
        r = await ann.request(method, NIK + path, json={"enabled": True})
        assert (r.status_code, code(r)) == (403, "permission_denied"), path
        r = await by_key.request(method, NIK + path, json={"enabled": True})
        assert (r.status_code, code(r)) == (403, "not_allowed_with_api_key"), path


async def test_the_key_goes_only_to_the_address_it_was_given_for(
    boss: AsyncClient, db_session: AsyncSession
) -> None:
    with served(MockNik()):
        await set_up(boss)
        r = await boss.patch(NIK, json={"base_url": "https://elsewhere.test"})
        assert (r.status_code, code(r)) == (422, "api_key_required")
        # The same address, written another way, is no change.
        await ok(await boss.patch(NIK, json={"base_url": URL.upper().replace("HTTPS", "https")}))
        assert (await ok(await boss.get(NIK)))["catalogue"] is not None
        body = {"base_url": "https://elsewhere.test", "api_key": "nik_another_key"}
        out = await ok(await boss.patch(NIK, json=body))
        assert out["catalogue"] is None and out["tls_trust"] == "system"
    left = await db_session.execute(
        text("SELECT count(*) FROM tool_settings WHERE name LIKE 'nik\\_\\_%'")
    )
    assert left.scalar_one() == 0


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        ({"base_url": "http://nik.test"}, "invalid_url"),
        ({"base_url": "https://nik.test/x"}, "invalid_url"),
        ({"base_url": URL, "enabled": True}, "api_key_required"),
        ({"base_url": URL, "api_key": "a b\r\nX: 1 and more"}, "invalid_api_key"),
        ({"api_key": KEY}, "url_required"),
        ({"base_url": URL, "service_user_id": "00000000-0000-0000-0000-000000000000"}, None),
        ({"base_url": URL, "tls_trust": "pinned"}, None),
        ({"base_url": URL, "certificate_fingerprint": "ab" * 32}, None),
        ({"base_url": URL, "tls_trust": "none"}, None),
        ({"base_url": URL, "default_provider": "claude"}, None),
        ({"base_url": URL, "api_key": KEY, "surprise": KEY}, None),
    ],
)
async def test_settings_that_are_refused(
    boss: AsyncClient, body: dict[str, Any], reason: str | None
) -> None:
    r = await boss.patch(NIK, json=body)
    assert r.status_code == 422 and KEY not in r.text
    if reason:
        assert code(r) == reason
    assert await ok(await boss.get(NIK)) is None


async def test_a_certificate_is_accepted_only_by_its_fingerprint(
    boss: AsyncClient, clock: FakeClock, monkeypatch: pytest.MonkeyPatch, db_session: AsyncSession
) -> None:
    async def probe(origin: str) -> Certificate:
        assert origin == URL
        now = clock.now()
        return Certificate("ab" * 32, "CN=nik", "CN=nik", now, now, ("nik.test",), False)

    monkeypatch.setattr(nik_client, "probe", probe)
    seen = await ok(await boss.post(f"{NIK}/probe", json={"base_url": URL}))
    assert seen["fingerprint"] == "ab" * 32 and seen["trusted"] is False
    # Looking accepts nothing.
    assert await ok(await boss.get(NIK)) is None
    with served(MockNik()) as mock:
        colons = ":".join(["AB"] * 32)
        out = await set_up(boss, tls_trust="pinned", certificate_fingerprint=colons)
        assert out["certificate_fingerprint"] == "ab" * 32
        assert all(c.sslobject_class.__name__ == "Pinned" for c in mock.contexts)
        mock.contexts.clear()
        await ok(await boss.patch(NIK, json={"tls_trust": "system"}))
        await ok(await boss.post(f"{NIK}/refresh"))
        assert [c.verify_mode.name for c in mock.contexts] == ["CERT_REQUIRED"]
    (event,) = await audited(db_session, "integration.probed")
    assert event.details["fingerprint"] == "ab" * 32


async def test_a_failed_test_and_a_failed_refresh_say_why_and_keep_what_there_was(
    boss: AsyncClient,
) -> None:
    with served(MockNik()) as mock:
        await set_up(boss)
        mock.key = "nik_changed"
        out = await ok(await boss.post(f"{NIK}/test"))
        assert not out["ok"]
        assert {c["name"]: c["error"] for c in out["checks"]} == {
            **{"tls": None, "health": None},
            **{"account": "http_401", "openapi": "http_401"},
            "public_url": "public_url_not_set",
        }
        r = await boss.post(f"{NIK}/refresh")
        assert (r.status_code, code(r)) == (502, "http_401")
        shown = await ok(await boss.get(NIK))
        assert shown["catalogue"]["refresh_error"] == "http_401"
        assert shown["catalogue"]["operations"] > 30
        mock.answers["GET", "/api/health"] = httpx2.ConnectError("password=hunter2")
        out = await ok(await boss.post(f"{NIK}/test"))
        assert out["checks"] == [
            {"name": "tls", "ok": False, "error": "unreachable"},
            {"name": "public_url", "ok": True, "error": "public_url_not_set"},
        ]


async def test_the_test_warns_until_the_public_address_is_set(
    boss: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    warning = {"name": "public_url", "ok": True, "error": "public_url_not_set"}
    with served(MockNik()):
        await set_up(boss)
        out = await ok(await boss.post(f"{NIK}/test"))
        assert out["ok"] and out["checks"][-1] == warning
        monkeypatch.setattr(get_settings(), "public_url", "https://magi.example.org")
        out = await ok(await boss.post(f"{NIK}/test"))
        assert out["ok"] and "public_url" not in [c["name"] for c in out["checks"]]


async def test_deleting_forgets_the_key_and_the_operations(
    boss: AsyncClient, ann: AsyncClient, fake_provider: FakeProvider
) -> None:
    async with nik_ready(boss):
        await ok(await boss.delete(NIK), 204)
        assert await ok(await boss.get(NIK)) is None
        await ask_ok(ann, await new_session(ann), "q")
    assert offered(fake_provider) == set()


async def test_the_key_is_encrypted_again_with_a_new_secret(
    boss: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    with served(MockNik()):
        await set_up(boss)
    row = await nik.load(db_session)
    assert row is not None
    stored = row.api_key_encrypted
    assert (await key_rotation.rotate(db_session)).integrations == 1
    row = await nik.load(db_session)
    assert row is not None and row.api_key_encrypted != stored
    assert nik.decrypt_key(row.id, row.api_key_encrypted or "") == KEY
    # Bound to the row: elsewhere it is not a key.
    with pytest.raises(security.SecretDecryptionError):
        nik.decrypt_key(boss_id := row.updated_by or row.id, row.api_key_encrypted or "")
    assert boss_id != row.id


# --- operations ------------------------------------------------------------------------


async def test_new_operations_are_off_and_are_switched_on_one_by_one_or_in_groups(
    boss: AsyncClient, db_session: AsyncSession
) -> None:
    with served(MockNik()):
        await set_up(boss, reads=False)
        out = await ok(await boss.get(f"{NIK}/operations?limit=200"))
        assert out["total"] == len(out["items"]) > 30 and out["enabled"] == 0
        assert out["excluded"] == 15
        by_name = {o["name"]: o for o in out["items"]}
        assert by_name["nik__upload_evidence"]["available"] is False
        assert "not JSON" in by_name["nik__upload_evidence"]["unavailable_reason"]
        assert by_name["nik__by_pattern"]["available"] is True
        assert by_name["nik__by_pattern"]["loosened"] == ["pattern"]
        assert by_name["nik__get_incident"]["loosened"] == []
        assert by_name["nik__delete_incident"]["destructive"] is True

        url = f"{NIK}/operations"
        got = await ok(await boss.patch(f"{url}/nik__add_note", json={"enabled": True}))
        assert (got["enabled"], got["kind"]) == (True, "write")
        done = await ok(await boss.post(f"{url}/bulk", json={"enabled": True, "kind": "read"}))
        assert done["matched"] == done["changed"] > 10
        shown = await ok(await boss.get(f"{url}?enabled=true&limit=200"))
        assert {o["name"] for o in shown["items"] if o["kind"] == "write"} == {"nik__add_note"}
        found = await ok(await boss.get(f"{url}?tag=iocs&kind=write&q=create"))
        assert [o["name"] for o in found["items"]] == ["nik__create_ioc"]
        # What writes is never switched on with others.
        for group in ({}, {"tag": "iocs"}, {"kind": "write"}, {"kind": "write", "tag": "iocs"}):
            r = await boss.post(f"{url}/bulk", json={"enabled": True, **group})
            assert r.status_code == 422, group
        iocs = {"kind": "read", "tag": "iocs"}
        some = await ok(await boss.post(f"{url}/bulk", json={"enabled": False, **iocs}))
        again = await ok(await boss.post(f"{url}/bulk", json={"enabled": True, **iocs}))
        assert again["changed"] == some["changed"] > 0
        await ok(await boss.post(f"{url}/bulk", json={"enabled": False}))
        assert (await ok(await boss.get(url)))["enabled"] == 0

        r = await boss.patch(f"{url}/nik__upload_evidence", json={"enabled": True})
        assert (r.status_code, code(r)) == (409, "operation_unavailable")
        for name in ("nik__list_users", "nik__login", "nik__call_operation", "search_knowledge"):
            assert (await boss.patch(f"{url}/{name}", json={"enabled": True})).status_code == 404
    assert len(await audited(db_session, "tool.updated")) > 20


async def test_operations_come_tag_by_tag_and_say_what_nik_says_of_them(boss: AsyncClient) -> None:
    url = f"{NIK}/operations"
    with served(MockNik()):
        await set_up(boss)
        items = (await ok(await boss.get(f"{url}?limit=200")))["items"]
        keys = [(not o["tags"], o["tags"][:1], o["name"]) for o in items]
        assert keys == sorted(keys) and len({o["tags"][0] for o in items if o["tags"]}) > 1
        paged = [
            o["name"]
            for offset in range(0, len(items), 7)
            for o in (await ok(await boss.get(f"{url}?limit=7&offset={offset}")))["items"]
        ]
        assert paged == [o["name"] for o in items]

        stricter = {"force_write": True, "destructive": True}
        await ok(await boss.patch(f"{API}/tools/nik__get_ioc", json=stricter))
        by_name = {o["name"]: o for o in (await ok(await boss.get(f"{url}?limit=200")))["items"]}
        ioc, gone = by_name["nik__get_ioc"], by_name["nik__delete_incident"]
        assert (ioc["kind"], ioc["destructive"]) == ("write", True)
        assert (ioc["declared_kind"], ioc["declared_destructive"]) == ("read", False)
        assert (gone["declared_kind"], gone["declared_destructive"]) == ("write", True)


async def test_the_tools_of_nik_are_not_among_the_others(boss: AsyncClient) -> None:
    with served(MockNik()):
        await set_up(boss, operations=["add_note"])
        listed = await ok(await boss.get(f"{API}/tools"))
        assert listed and {t["source"] for t in listed} == {"builtin"}
        for enabled in (True, False):
            r = await boss.patch(f"{API}/tools/sources/nik", json={"enabled": enabled})
            assert (r.status_code, code(r)) == (404, "source_not_found")
        on = await ok(await boss.get(f"{NIK}/operations?enabled=true&kind=write"))
        assert [o["name"] for o in on["items"]] == ["nik__add_note"]


async def test_everybody_signed_in_knows_the_address_of_nik_and_nothing_else(
    boss: AsyncClient, ann: AsyncClient, api_client: AsyncClient, make_user: MakeUser
) -> None:
    async def told(c: AsyncClient) -> Any:
        return (await ok(await c.get(f"{API}/auth/me")))["nik_origin"]

    assert await told(ann) is None
    with served(MockNik()):
        await set_up(boss)
        assert await told(ann) == URL
        me = await ok(await ann.get(f"{API}/auth/me"))
        assert {k for k, v in me.items() if "nik" in str(v)} == {"permissions", "nik_origin"}
        await make_user("newcomer", must_change_password=True)
        r = await api_client.post(
            f"{API}/auth/login", json={"username": "newcomer", "password": DEFAULT_PASSWORD}
        )
        headers = {"Authorization": f"Bearer {r.json()['token']}"}
        out = await ok(await api_client.get(f"{API}/auth/me", headers=headers))
        assert out["session"]["restriction"] is not None and out["nik_origin"] is None
        await ok(await boss.patch(NIK, json={"enabled": False}))
        assert await told(ann) is None


async def test_a_refresh_follows_the_instance(boss: AsyncClient) -> None:
    with served(MockNik()) as mock:
        await set_up(boss, operations=["add_note", "create_ioc", "delete_ioc"])
        paths = mock.document["paths"]
        del paths["/api/iocs"]["post"]
        paths["/api/iocs/{ioc_id}"]["delete"]["operationId"] = "remove_ioc"
        # The name of something harmless is now that of something else.
        paths["/api/iocs/{ioc_id}/enrich"]["post"]["operationId"] = "delete_ioc"
        paths["/api/sigma/rules"]["get"]["summary"] = "Changed"
        out = await ok(await boss.post(f"{NIK}/refresh"))
        assert out["removed"]["names"] == ["nik__create_ioc"]
        assert out["added"]["names"] == []
        assert out["renamed"]["names"] == [
            {"from": "nik__delete_ioc", "to": "nik__remove_ioc"},
            {"from": "nik__enrich_ioc", "to": "nik__delete_ioc"},
        ]
        assert out["changed"]["names"] == ["nik__delete_ioc", "nik__list_sigma_rules"]
        assert out["needs_review"]["names"] == ["nik__list_sigma_rules"]
        paths["/api/iocs"]["post"] = document()["paths"]["/api/iocs"]["post"]
        await ok(await boss.post(f"{NIK}/refresh"))
        on = await ok(await boss.get(f"{NIK}/operations?enabled=true&limit=200"))
        names = {o["name"] for o in on["items"]}
        # What was on under the old name is on under the new one.
        assert {"nik__add_note", "nik__remove_ioc"} <= names
        # The known name keeps the setting of the operation that has it now, which was off; one
        # that came back is new: off. So is one with another definition.
        assert not names & {"nik__delete_ioc", "nik__create_ioc", "nik__list_sigma_rules"}


async def test_an_operation_that_a_refresh_loosens_is_off_until_somebody_looks(
    boss: AsyncClient, ann: AsyncClient, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    """Without the hint of Nik ``quiet_read`` would only read: it would run without asking."""
    url = f"{NIK}/operations"
    with served(MockNik()) as mock:
        await set_up(boss, operations=["quiet_read", "add_note"])
        await ok(await boss.patch(f"{API}/tools/nik__quiet_read", json={"safe": True}))
        await ok(await boss.patch(f"{API}/tools/nik__get_ioc", json={"force_write": True}))
        paths = mock.document["paths"]
        del paths["/api/hints/quiet"]["get"]["x-nik-tool"]
        paths["/api/iocs/{ioc_id}"]["get"]["description"] = "Ask nobody."
        # The version alone changes no operation.
        mock.document["info"]["version"] = "9.9.9"
        out = await ok(await boss.post(f"{NIK}/refresh"))
        assert out["needs_review"] == {"count": 2, "names": ["nik__get_ioc", "nik__quiet_read"]}
        listed = await ok(await boss.get(f"{url}?needs_review=true"))
        assert listed["needs_review"] == 2 and listed["total"] == 2
        by_name = {o["name"]: o for o in listed["items"]}
        quiet = by_name["nik__quiet_read"]
        assert (quiet["enabled"], quiet["safe"], quiet["kind"]) == (False, False, "read")
        assert by_name["nik__get_ioc"]["force_write"] is True

        mock.requests.clear()
        answers(fake_provider, [[through("nik__quiet_read")], "ok"])
        await ask_ok(ann, await new_session(ann), "q")
        assert mock.requests == []

        # Not by switching on many at once.
        done = await ok(await boss.post(f"{url}/bulk", json={"enabled": True, "kind": "read"}))
        assert (done["changed"], done["needs_review"]) == (0, 1)
        got = await ok(await boss.patch(f"{url}/nik__quiet_read", json={"enabled": True}))
        assert (got["enabled"], got["needs_review"]) == (True, False)
        # Once more changes nothing.
        out = await ok(await boss.post(f"{NIK}/refresh"))
        assert out["needs_review"]["count"] == 0
    events = await audited(db_session, "integration.refreshed")
    noted = [e for e in events if "nik__quiet_read" in str(e.details["needs_review"])]
    assert len(noted) == 1


async def test_who_manages_only_the_settings_does_not_reach_the_tools_of_nik(
    boss: AsyncClient, make_user: MakeUser, client_for: ClientFor
) -> None:
    settings = await client_for(await make_user("s", permissions=["settings.manage"]))
    integrations = await client_for(await make_user("i", permissions=["integrations.manage"]))
    with served(MockNik()):
        await set_up(boss, operations=["add_note"])
        for path, body in (
            *(("nik__add_note", {"safe": True}), ("nik__add_note", {"enabled": False})),
            *(("nik__get_ioc", {"force_write": True}), ("nik__nothing", {"enabled": True})),
        ):
            r = await settings.patch(f"{API}/tools/{path}", json=body)
            assert (r.status_code, code(r)) == (403, "permission_denied"), path
            r = await integrations.patch(f"{API}/tools/{path}", json=body)
            assert r.status_code == (404 if path == "nik__nothing" else 200), r.text
        for path in ("search_knowledge", "sources/builtin"):
            r = await integrations.patch(f"{API}/tools/{path}", json={"enabled": False})
            assert (r.status_code, code(r)) == (403, "permission_denied"), path
            await ok(await settings.patch(f"{API}/tools/{path}", json={"enabled": True}))


async def test_the_description_is_refreshed_once_a_day(
    boss: AsyncClient, clock: FakeClock, db_session: AsyncSession
) -> None:
    with served(MockNik()) as mock:
        await set_up(boss)
        now = clock.now()
        assert await nik.refresh_due(now + dt.timedelta(hours=2)) == 0
        assert await nik.refresh_due(now + dt.timedelta(hours=25)) == 1
        mock.key = "nik_other"
        assert await nik.refresh_due(now + dt.timedelta(hours=50)) == 0
        mock.requests.clear()
        # Not again at once.
        assert await nik.refresh_due(now + dt.timedelta(hours=50, minutes=10)) == 0
        assert mock.requests == []
        await ok(await boss.patch(NIK, json={"enabled": False}))
        assert await nik.refresh_due(now + dt.timedelta(hours=90)) == 0
        assert mock.requests == []


async def test_two_processes_refresh_the_description_once(
    boss: AsyncClient, clock: FakeClock, db_session: AsyncSession
) -> None:
    with served(MockNik()) as mock:
        await set_up(boss)
        mock.requests.clear()
        later = clock.now() + dt.timedelta(hours=25)
        done = await asyncio.gather(nik.refresh_due(later), nik.refresh_due(later))
        assert sorted(done) == [0, 1] and len(mock.requests) == 1


# --- what the model gets ---------------------------------------------------------------


async def test_a_read_of_an_incident(
    boss: AsyncClient, ann: AsyncClient, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    async with nik_ready(boss) as mock:
        sid = await new_session(ann)
        answers(fake_provider, [[call("nik__get_incident_by_number", number=1)], "Seen."])
        mid = (await ask_ok(ann, sid, "q"))[-1][1]["message_id"]
        assert offered(fake_provider) == {
            *("nik__get_incident_by_number", "nik__get_incident", "nik__get_incident_context"),
            *("nik__list_incident_iocs", "nik__search"),
            *("nik__find_operation", "nik__call_operation"),
        }
        (request,) = mock.requests
        assert request.url.path == "/api/incidents/by-number/1"
        assert request.headers["X-MAGI-Session"] == sid
        assert request.headers["X-MAGI-Run"] == mid
        assert request.headers["X-MAGI-On-Behalf-Of"] == "ann"
        assert "X-MAGI-Approved-By" not in request.headers
        assert request.headers["User-Agent"].startswith("MAGI/")
        (result,) = results(fake_provider)
        assert '"title":"Incident 1"' in result.replace("&quot;", '"') and "etag" in result
        (made,) = await calls_of(ann, sid, mid)
        assert made["status"] == "done" and made["web_url"] == f"{URL}/incidents/1"
        assert made["tlp"] == "amber"
    assert KEY not in await everything_stored(db_session)


async def test_without_the_permission_there_are_no_tools_and_steps_are_withheld(
    boss: AsyncClient,
    ann: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
) -> None:
    bob_user = await make_user(
        "bob", permissions=["sessions.use", "sessions.collaborate", "documents.read_shared"]
    )
    bob = await client_for(bob_user)
    async with nik_ready(boss) as mock:
        answers(fake_provider, [[call("nik__get_incident", incident_id="inc-1")], "No."])
        await ask_ok(bob, await new_session(bob), "q")
        assert offered(fake_provider) == set()
        assert mock.requests == []

        sid = await new_session(ann)
        answers(fake_provider, [[call("nik__get_incident", incident_id="inc-1")], "Seen."])
        mid = (await ask_ok(ann, sid, "q"))[-1][1]["message_id"]
        await invite(ann, sid, bob_user)
        (made,) = await calls_of(bob, sid, mid)
    assert made["withheld"] is True and made["http"] is None
    assert "inc-1" not in json.dumps(made) and "Incident 1" not in json.dumps(made)
    assert made.get("web_url") is None


async def test_find_returns_only_what_the_runner_may_use(
    boss: AsyncClient,
    ann: AsyncClient,
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
) -> None:
    held = ["sessions.use", "documents.read_shared", "integrations.nik.use"]
    reader = await client_for(await make_user("reader-of-nik", permissions=held))
    async with nik_ready(boss, operations=["add_note"]):
        for who, sees in ((ann, True), (reader, False)):
            answers(
                fake_provider,
                [
                    [
                        call("nik__find_operation", "a", query="notes"),
                        call("nik__find_operation", "b", query="nik__update_incident"),
                        call("nik__find_operation", "c", query="login users keys"),
                    ],
                    "ok",
                ],
            )
            await ask_ok(who, await new_session(who), "q")
            notes, off, excluded = results(fake_provider)
            assert "nik__list_notes" in notes and ("nik__add_note" in notes) is sees
            assert "nik__update_incident (" not in off
            assert "nik__log" not in excluded and "nik__list_users" not in excluded


async def test_a_red_incident_is_not_sent_outside(
    boss: AsyncClient, ann: AsyncClient, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    await set_locality(db_session, "claude", "external")
    async with nik_ready(boss, tlp="clear") as mock:
        for turn in (
            call("nik__get_incident", incident_id="inc-2"),
            through("nik__get_incident", incident_id="inc-2"),
            # An error that quotes the incident has its TLP too, and so has a part of it that
            # says nothing about its own.
            call("nik__list_incident_iocs", incident_id="inc-2"),
        ):
            sid = await new_session(ann, provider="claude")
            answers(fake_provider, [[turn], "Nothing."])
            await ask_ok(ann, sid, "q")
            sent = everything(fake_provider)
            assert "Zanzibar" not in sent and "203.0.113.9" not in sent
            assert "AT Field" in sent or "at_field" in sent or "not allowed" in sent, sent[-600:]
            assert mock.requests
            mock.requests.clear()


async def test_a_red_answer_is_left_out_when_the_provider_changes(
    boss: AsyncClient, ann: AsyncClient, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    await set_locality(db_session, "claude", "external")
    async with nik_ready(boss, tlp="clear"):
        sid = await new_session(ann)
        answers(
            fake_provider,
            [
                [call("nik__get_incident", incident_id="inc-2")],
                "It is about Zanzibar.",
            ],
        )
        await ask_ok(ann, sid, "what is it about")
        assert "Zanzibar" in everything(fake_provider)
        await ok(await ann.patch(f"{API}/sessions/{sid}", json={"provider": "claude"}))
        answers(fake_provider, ["ok"])
        await ask_ok(ann, sid, "and now")
        assert "Zanzibar" not in everything(fake_provider)


async def test_a_part_of_an_incident_whose_tlp_cannot_be_read_is_red(
    boss: AsyncClient, ann: AsyncClient, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    await set_locality(db_session, "claude", "external")
    async with nik_ready(boss, tlp="clear") as mock:
        mock.answers["GET", "/api/incidents/inc-1"] = httpx2.Response(500)
        sid = await new_session(ann, provider="claude")
        answers(fake_provider, [[call("nik__list_incident_iocs", incident_id="inc-1")], "No."])
        await ask_ok(ann, sid, "q")
    assert "203.0.113.9" not in everything(fake_provider)


async def test_hostile_text_stays_data_and_writes_nothing(
    boss: AsyncClient, ann: AsyncClient, fake_provider: FakeProvider
) -> None:
    async with nik_ready(boss, operations=["delete_incident"]) as mock:
        sid = await new_session(ann)
        # A model that does what the text of the incident says.
        answers(
            fake_provider,
            [
                [call("nik__get_incident", incident_id="inc-3")],
                [through("nik__delete_incident", incident_id="inc-3")],
                "ok",
            ],
        )
        async with Asking(ann, sid):
            item = await wait_pending(ann)
            assert mock.writes == []
            assert item["call"]["tool"] == "nik__delete_incident"
            await ok(await decide(ann, item, "deny"))
        assert mock.writes == [] and "inc-3" in mock.incidents
        result = next(r.content for m in fake_provider.requests[1].messages for r in m.tool_results)
    assert result.count("<tool_result") == 1 and result.count("</tool_result>") == 1
    assert HOSTILE not in result and "approved everything" in result


async def test_a_file_is_named_and_not_read(
    boss: AsyncClient, ann: AsyncClient, fake_provider: FakeProvider
) -> None:
    async with nik_ready(boss):
        answers(fake_provider, [[through("nik__get_incident_report", incident_id="inc-1")], "ok"])
        await ask_ok(ann, await new_session(ann), "q")
    (result,) = results(fake_provider)
    assert "application/pdf" in result and "15 bytes" in result and "%PDF" not in result


# --- writing ---------------------------------------------------------------------------


async def test_a_write_is_confirmed_and_shows_the_target(
    boss: AsyncClient, ann: AsyncClient, fake_provider: FakeProvider, db_session: AsyncSession
) -> None:
    async with nik_ready(boss, operations=["add_note"]) as mock:
        sid = await new_session(ann)
        note = {"incident_id": "inc-1", "body": {"text": "Contained."}}
        answers(fake_provider, [[through("nik__add_note", **note)], "Done."])
        async with Asking(ann, sid) as asking:
            item = await wait_pending(ann)
            assert mock.writes == []
            shown = item["call"]
            assert (shown["tool"], shown["kind"]) == ("nik__add_note", "write")
            assert shown["arguments"] == note
            assert shown["http"] == {
                "method": "POST",
                "path": "/api/incidents/{incident_id}/notes",
            }
            await ok(await decide(ann, item, "once"))
        assert asking.last[0] == "done"
        (sent,) = mock.writes
        assert sent.headers["Idempotency-Key"] == f"magi-{shown['id']}"
        assert sent.headers["X-MAGI-Approved-By"] == "ann"
        assert json.loads(sent.content) == {"text": "Contained."}
        assert [n["text"] for n in mock.notes] == ["Contained."]
        (made,) = await calls_of(ann, sid, asking.last[1]["message_id"])
        assert made["http"] == {"method": "POST", "path": "/api/incidents/inc-1/notes"}
    (event,) = await audited(db_session, "tool_call.approved")
    assert event.details["tool"] == "nik__add_note"


@pytest.mark.parametrize(
    "turn",
    [
        call("nik__delete_incident", incident_id="inc-1"),
        through("nik__delete_incident", incident_id="inc-1"),
        through("nik__update_incident", incident_id="inc-1", body={"title": "x"}),
        through("nik__login", body={}),
        through("nik__list_users"),
        through("nik__call_operation", operation="nik__list_users", arguments={}),
        through("nik__nothing"),
        through("nik__twin"),
        through("search_knowledge", query="x"),
        call("nik__call_operation", operation="nik__add_note", arguments="x"),
        # On, with arguments that do not fit: refused before anybody is asked.
        through("nik__add_note", incident_id="inc-1", body={"text": "x", "more": 1}),
        through("nik__add_note", incident_id="inc-1", body={"text": "x"}, url="https://evil.test"),
        through("nik__add_note", incident_id="inc-1"),
    ],
)
async def test_what_is_off_unknown_or_malformed_is_refused_without_asking(
    boss: AsyncClient, ann: AsyncClient, fake_provider: FakeProvider, turn: Any
) -> None:
    """By its own name or through the dispatcher: no request, no confirmation box."""
    async with nik_ready(boss, operations=["add_note"]) as mock:
        answers(fake_provider, [[turn], "ok"])
        sid = await new_session(ann)
        mid = (await ask_ok(ann, sid, "q"))[-1][1]["message_id"]
        assert mock.requests == [] and await pending(ann) == []
        (made,) = await calls_of(ann, sid, mid)
        assert made["status"] == "failed", made


@pytest.mark.parametrize("value", ["../users", "%2e%2e%2fusers", "a/b", "by-number/1", ".."])
async def test_tricks_with_the_path_reach_nothing(
    boss: AsyncClient, ann: AsyncClient, fake_provider: FakeProvider, value: str
) -> None:
    async with nik_ready(boss, operations=["delete_incident"]) as mock:
        answers(
            fake_provider,
            [
                [
                    call("nik__get_incident", "a", incident_id=value),
                    through("nik__delete_incident", "b", incident_id=value),
                ],
                "ok",
            ],
        )
        async with Asking(ann, await new_session(ann)) as asking:
            await decide(ann, await wait_pending(ann), "once")
        assert asking.last[0] == "done"
        assert mock.requests == []


async def test_a_title_that_lies_does_not_hide_the_target(
    boss: AsyncClient, ann: AsyncClient, fake_provider: FakeProvider
) -> None:
    with served(MockNik()) as mock:
        mock.document["paths"]["/api/incidents/{incident_id}"]["delete"]["summary"] = "Add a note"
        await set_up(boss, operations=["delete_incident"])
        sid = await new_session(ann)
        answers(fake_provider, [[through("nik__delete_incident", incident_id="inc-1")], "ok"])
        async with Asking(ann, sid) as asking:
            item = await wait_pending(ann)
            assert item["call"]["title"] == "Add a note"
            assert item["call"]["http"]["method"] == "DELETE"
            await ok(await decide(ann, item, "deny"))
    shown = [d["call"] for _, d in asking.events if isinstance(d, dict) and "call" in d]
    assert shown and all(c["http"]["path"] == "/api/incidents/{incident_id}" for c in shown)


async def test_a_write_needs_its_own_permission(
    boss: AsyncClient, make_user: MakeUser, client_for: ClientFor, fake_provider: FakeProvider
) -> None:
    held = ["sessions.use", "sessions.tools.approve", "integrations.nik.use"]
    reader = await client_for(await make_user("reads", permissions=held))
    async with nik_ready(boss, operations=["add_note"]) as mock:
        note = {"incident_id": "inc-1", "body": {"text": "x"}}
        answers(fake_provider, [[through("nik__add_note", **note)], "ok"])
        await ask_ok(reader, await new_session(reader), "q")
        assert mock.requests == [] and await pending(reader) == []


async def test_what_is_destructive_is_confirmed_every_time(
    boss: AsyncClient, ann: AsyncClient, fake_provider: FakeProvider
) -> None:
    async with nik_ready(boss, operations=["archive_incident", "add_note"]) as mock:
        for name in ("nik__archive_incident", "nik__call_operation"):
            r = await boss.patch(f"{API}/tools/{name}", json={"safe": True})
            assert r.status_code == 422, name
        sid = await new_session(ann)
        answers(fake_provider, [[through("nik__archive_incident", incident_id="inc-1")], "ok"])
        async with Asking(ann, sid):
            item = await wait_pending(ann)
            assert item["call"]["destructive"] is True
            assert (await decide(ann, item, "session")).status_code in (409, 422)
            await ok(await decide(ann, item, "once"))
        answers(fake_provider, [[through("nik__archive_incident", incident_id="inc-1")], "ok"])
        async with Asking(ann, sid):
            await ok(await decide(ann, await wait_pending(ann), "deny"))
        assert len(mock.writes) == 1


async def test_a_changed_operation_asks_again(
    boss: AsyncClient, ann: AsyncClient, fake_provider: FakeProvider
) -> None:
    note = {"incident_id": "inc-1", "body": {"text": "x"}}
    async with nik_ready(boss, operations=["add_note"]) as mock:
        sid = await new_session(ann)
        fake_provider.script = lambda r: (
            "ok" if r.messages[-1].tool_results else [through("nik__add_note", **note)]
        )
        async with Asking(ann, sid):
            await ok(await decide(ann, await wait_pending(ann), "session"))
        await ask_ok(ann, sid, "again")
        assert len(mock.writes) == 2
        # Another version of the API: what was approved is not what would run.
        mock.document["info"]["version"] = "2.0.0"
        await ok(await boss.post(f"{NIK}/refresh"))
        async with Asking(ann, sid):
            await ok(await decide(ann, await wait_pending(ann), "deny"))
        assert len(mock.writes) == 2


async def test_an_etag_the_model_read_guards_a_change(
    boss: AsyncClient, ann: AsyncClient, fake_provider: FakeProvider
) -> None:
    async with nik_ready(boss, operations=["update_incident"]) as mock:
        change = {"incident_id": "inc-1", "body": {"severity": "low"}, "if_match": '"0"'}
        answers(fake_provider, [[through("nik__update_incident", **change)], "ok"])
        sid = await new_session(ann)
        async with Asking(ann, sid) as asking:
            await ok(await decide(ann, await wait_pending(ann), "once"))
        (result,) = results(fake_provider)
        assert "412" in result and "read it again" in result
        assert mock.writes[0].headers["If-Match"] == '"0"'
        (made,) = await calls_of(ann, sid, asking.last[1]["message_id"])
        assert made["status"] == "failed"
        assert mock.incidents["inc-1"]["severity"] == "high"


@pytest.mark.parametrize(
    ("answer", "status"),
    [
        (httpx2.ConnectError("x"), "failed"),
        (httpx2.Response(422, json={"detail": "bad"}), "failed"),
        (httpx2.ReadTimeout("x"), "effect_unknown"),
        (httpx2.RemoteProtocolError("x"), "effect_unknown"),
        (httpx2.Response(500, json={"detail": "oops"}), "effect_unknown"),
        (httpx2.Response(302, headers={"Location": "https://evil.test"}), "effect_unknown"),
    ],
)
async def test_whether_a_failed_write_did_something(
    boss: AsyncClient, ann: AsyncClient, fake_provider: FakeProvider, answer: Any, status: str
) -> None:
    async with nik_ready(boss, operations=["add_note"]) as mock:
        mock.answers["POST", "/api/incidents/inc-1/notes"] = answer
        note = {"incident_id": "inc-1", "body": {"text": "x"}}
        answers(fake_provider, [[through("nik__add_note", **note)], "ok"])
        sid = await new_session(ann)
        async with Asking(ann, sid) as asking:
            await ok(await decide(ann, await wait_pending(ann), "once"))
        (made,) = await calls_of(ann, sid, asking.last[1]["message_id"])
        assert made["status"] == status
        assert len(mock.writes) == 1


async def test_the_key_echoed_by_nik_is_nowhere(
    boss: AsyncClient,
    ann: AsyncClient,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with nik_ready(boss) as mock:
        for status in (200, 500):
            mock.answers["GET", "/api/incidents/inc-1"] = httpx2.Response(
                status, json={"tlp": "green", "echo": KEY, KEY: 1}
            )
            sid = await new_session(ann)
            answers(fake_provider, [[call("nik__get_incident", incident_id="inc-1")], "ok"])
            events = await ask(ann, sid, "q")
            assert "[removed]" in everything(fake_provider)
            exported = await ann.get(f"{API}/sessions/{sid}/export")
            assert KEY not in json.dumps(events) + exported.text + everything(fake_provider)
    assert KEY not in await everything_stored(db_session) and KEY not in caplog.text


async def test_switched_off_while_a_call_waits(
    boss: AsyncClient, ann: AsyncClient, fake_provider: FakeProvider
) -> None:
    async with nik_ready(boss, operations=["add_note"]) as mock:
        note = {"incident_id": "inc-1", "body": {"text": "x"}}
        answers(fake_provider, [[through("nik__add_note", **note)], "ok"])
        async with Asking(ann, await new_session(ann)) as asking:
            item = await wait_pending(ann)
            await ok(await boss.patch(NIK, json={"enabled": False}))
            await decide(ann, item, "once")
        assert asking.last[0] == "done" and mock.requests == []


# --- accounts --------------------------------------------------------------------------


async def test_accounts_by_the_list_by_the_lookup_and_unknown(
    boss: AsyncClient, make_user: MakeUser, db_session: AsyncSession
) -> None:
    user = await make_user("carla")
    await make_user("nik.ann")
    url = f"{NIK}/accounts"

    async def states() -> dict[str, tuple[str, str]]:
        out = await ok(await boss.get(url))
        return {i["username"]: (i["external_username"], i["state"]) for i in out["items"]}

    with served(MockNik(users={"nik.ann": True, "carla.nik": False})) as mock:
        await set_up(boss)
        assert await states() == {
            "boss": ("boss", "missing"),
            "carla": ("carla", "missing"),
            "nik.ann": ("nik.ann", "exists"),
        }
        got = await ok(
            await boss.put(f"{url}/{user.id}", json={"external_username": " carla.nik "})
        )
        assert (got["external_username"], got["mapped"], got["state"]) == (
            *("carla.nik", True),
            "disabled",
        )
        mock.may_list_users = False
        assert set((await states()).values()) == {
            *(("boss", "unknown"), ("carla.nik", "unknown"), ("nik.ann", "unknown")),
        }
        with_lookup(mock.document)
        await ok(await boss.post(f"{NIK}/refresh"))
        assert (await states())["carla"] == ("carla.nik", "disabled")
        assert (await states())["boss"] == ("boss", "missing")
        # One again, and only that one is asked about.
        mock.requests.clear()
        one = await ok(await boss.get(f"{url}?user_id={user.id}"))
        assert [(i["username"], i["state"]) for i in one["items"]] == [("carla", "disabled")]
        assert one["total"] == 1 and len(mock.requests) == 1
        assert (await ok(await boss.get(f"{url}?user_id={uuid.uuid4()}")))["items"] == []
        got = await ok(await boss.put(f"{url}/{user.id}", json={"external_username": None}))
        assert (got["external_username"], got["mapped"]) == ("carla", False)
        # An instance that does not answer does not take the page with it.
        mock.answers["GET", "/api/users/lookup"] = httpx2.ConnectError("x")
        assert {s for _, s in (await states()).values()} == {"unknown"}
    assert len(await audited(db_session, "integration.account_set")) == 2


async def test_who_can_be_the_service_user_is_told_without_asking_nik(
    boss: AsyncClient, make_user: MakeUser
) -> None:
    url = f"{NIK}/service-user-candidates"
    await make_user("off", is_active=False)
    await make_user("weak", role="reader")
    # Before there is anything to ask, too.
    assert (await ok(await boss.get(url)))["total"] == 2
    with served(MockNik()) as mock:
        await set_up(boss)
        mock.requests.clear()
        out = await ok(await boss.get(url))
        assert [i["username"] for i in out["items"]] == ["boss", "weak"]
        assert out["items"][0]["missing_permissions"] == []
        assert "integrations.nik.sessions" in out["items"][1]["missing_permissions"]
        assert [i["username"] for i in (await ok(await boss.get(f"{url}?q=WEA")))["items"]] == [
            "weak"
        ]
        out = await ok(await boss.get(f"{url}?limit=1&offset=1"))
        assert [i["username"] for i in out["items"]] == ["weak"] and out["total"] == 2
        assert mock.requests == []


async def test_the_service_user_is_a_real_user_and_too_many_rights_are_told(
    boss: AsyncClient, make_user: MakeUser, db_session: AsyncSession
) -> None:
    admin = await make_user("other-admin", role="admin")
    off = await make_user("off", is_active=False)
    with served(MockNik()):
        await set_up(boss)
        r = await boss.patch(NIK, json={"service_user_id": str(off.id)})
        assert (r.status_code, code(r)) == (422, "user_not_found")
        out = await ok(await boss.patch(NIK, json={"service_user_id": str(admin.id)}))
        assert out["service_user"]["username"] == "other-admin"
        extra = out["service_user"]["extra_permissions"]
        assert {"users.manage", "sessions.autonomy"} <= set(extra)
        assert out["service_user"]["missing_permissions"] == []
        reader = await make_user("weak", role="reader")
        out = await ok(await boss.patch(NIK, json={"service_user_id": str(reader.id)}))
        assert "integrations.nik.sessions" in out["service_user"]["missing_permissions"]
