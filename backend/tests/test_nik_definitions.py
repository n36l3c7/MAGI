"""An approval of an operation of Nik is for all that Nik publishes of it, also what MAGI leaves out
of the arguments it offers, and for what the administrator was shown."""

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import httpx2
import pytest
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.models import AuditEvent
from magi.db import get_sessionmaker
from magi.integrations import nik, openapi
from magi.integrations.models import IntegrationSnapshot
from magi.orchestrator import runs
from magi.orchestrator.models import SessionToolApproval, ToolSetting
from magi.orchestrator.tools import registry
from tests.conftest import ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.mock_nik import URL, VERSION, MockNik, served
from tests.mock_nik import openapi as document
from tests.nik_helpers import API, NIK, definition, loosen, nik_ready, ok, set_up, switch_on
from tests.test_orchestrator_api import new_session
from tests.test_runs import Asking, audited, code
from tests.tool_helpers import call, decide, wait_pending

NOTES = "/api/incidents/{incident_id}/notes"
Change = Callable[[dict[str, Any]], None]


def with_large_body() -> dict[str, Any]:
    """``add_note`` takes a body MAGI has to cut to offer it."""
    doc = document()
    fields = {f"field_{i}": {"type": "string", "maxLength": 100 + i} for i in range(600)}
    parts = doc["components"]["schemas"]
    parts["Options"] = {"type": "object", "properties": {"note": {"type": "string"}, **fields}}
    parts["NoteIn"] = {
        "type": "object",
        "required": ["text"],
        "properties": {
            "text": {"type": "string"},
            "options": {"$ref": "#/components/schemas/Options"},
        },
    }
    return doc


def post(doc: dict[str, Any]) -> dict[str, Any]:
    found: dict[str, Any] = doc["paths"][NOTES]["post"]
    return found


def swap_nested(doc: dict[str, Any]) -> None:
    fields = doc["components"]["schemas"]["Options"]["properties"]
    del fields["note"]
    fields["delete_all"] = {"type": "boolean"}


def rename(doc: dict[str, Any]) -> None:
    post(doc)["operationId"] = "v2_add_note"


def only(doc: dict[str, Any]) -> openapi.Operation:
    return next(
        o for o in openapi.build(doc).operations if (o.method, o.template) == ("POST", NOTES)
    )


# --- the hash --------------------------------------------------------------------------


def test_what_is_cut_from_a_body_is_part_of_the_definition() -> None:
    doc = with_large_body()
    before = only(doc)
    assert "size" in before.loosened and before.cut
    swap_nested(doc)
    after = only(doc)
    # Nothing MAGI offers of it tells the two apart.
    assert replace(after, definition=None) == replace(before, definition=None)
    assert after.definition != before.definition


def _pattern(doc: dict[str, Any], value: str) -> None:
    doc["components"]["schemas"]["NoteIn"]["properties"]["text"]["pattern"] = value


def _far_text(doc: dict[str, Any], end: str) -> None:
    post(doc)["description"] = "x" * 3000 + end


def _of_the_path(doc: dict[str, Any], text: str) -> None:
    doc["paths"][NOTES]["parameters"] = [
        {"name": "X-Extra", "in": "header", "schema": {"type": "string"}, "description": text}
    ]


@pytest.mark.parametrize("change", [_pattern, _far_text, _of_the_path])
def test_what_is_left_out_is_part_of_the_definition(change: Callable[..., None]) -> None:
    one, other = document(), document()
    change(one, "a")
    change(other, "b")
    before, after = only(one), only(other)
    assert replace(after, definition=None) == replace(before, definition=None)
    assert after.definition != before.definition


def test_what_a_reference_leads_to_is_part_of_the_definition() -> None:
    doc = document()
    parts = doc["components"]["schemas"]
    parts["NoteIn"] = {"type": "object", "properties": {"a": {"$ref": "#/components/schemas/A"}}}
    parts["A"] = {"type": "array", "items": {"$ref": "#/components/schemas/B"}}
    parts["B"] = {"type": "string", "x-meaning": "one"}
    built = openapi.build(doc)
    parts["B"]["x-meaning"] = "another"
    again = openapi.build(doc)
    changed = {n for n, o in again.by_name.items() if o.definition != built.by_name[n].definition}
    # Those that take a note, and no other.
    assert "nik__add_note" in changed and "nik__get_incident" not in changed
    assert again.definition != built.definition
    del parts["B"]
    assert only(doc).definition is None


def test_names_tags_and_answers_are_not_part_of_the_definition() -> None:
    doc = document()
    before = only(doc)
    post(doc).update(operationId="other", tags=["other"], responses={"201": {"description": "x"}})
    assert only(doc).definition == before.definition


def test_the_order_of_keys_does_not_count_and_the_place_does() -> None:
    doc = document()
    before = openapi.build(doc)
    doc["paths"][NOTES]["post"] = dict(reversed(post(doc).items()))
    assert only(doc).definition == before.by_name["nik__add_note"].definition
    # Two operations that say the same are still two.
    twins = [o.definition for o in before.operations if "/twin-" in o.template]
    assert len(set(twins)) == 2


def test_references_in_a_circle_end_and_give_the_same_hash() -> None:
    def circle(end: str) -> dict[str, Any]:
        doc = document()
        parts = doc["components"]["schemas"]
        parts["NoteIn"] = {
            "type": "object",
            "properties": {"b": {"$ref": "#/components/schemas/B"}},
        }
        parts["B"] = {
            "type": "object",
            "properties": {
                "back": {"$ref": "#/components/schemas/NoteIn"},
                "self": {"$ref": "#/components/schemas/B"},
                "end": {"type": end},
            },
        }
        return doc

    first = only(circle("string"))
    assert first.definition is not None
    assert only(circle("string")).definition == first.definition
    assert only(circle("integer")).definition != first.definition


@pytest.mark.parametrize("limit", ["MAX_PARTS", "MAX_DEFINED_CHARS"])
def test_what_is_too_large_to_hash_is_unavailable(
    limit: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(openapi, limit, 0)
    found = only(document())
    assert found.definition is None and found.parameters is None
    assert "too large" in str(found.unavailable)


REFERENCES: list[dict[str, Any]] = [
    {"$ref": "https://nik.test/schemas/x.json"},
    {"$ref": "x.json#/a"},
    {"$ref": "#Anchor"},
    {"$ref": "#"},
    {"$ref": "#/components/schemas/Nothing"},
    {"$dynamicRef": "#node"},
    {"$recursiveRef": "#"},
    {"oneOf": [], "discriminator": {"propertyName": "k", "mapping": {"a": "x.json"}}},
    {"oneOf": [], "discriminator": {"propertyName": "k", "mapping": {"a": "Nothing"}}},
]


@pytest.mark.parametrize("schema", REFERENCES, ids=str)
@pytest.mark.parametrize("behind", [False, True])
def test_what_leads_out_of_the_document_is_unavailable(
    schema: dict[str, Any], behind: bool
) -> None:
    doc = document()
    parts = doc["components"]["schemas"]
    # Somebody defines the anchors: they are not looked for.
    parts["Known"] = {"$anchor": "Anchor", "$dynamicAnchor": "node", "type": "string"}
    if behind:
        parts["Between"] = {"type": "array", "items": schema}
        schema = {"$ref": "#/components/schemas/Between"}
    parts["NoteIn"] = {"type": "object", "properties": {"text": schema}}
    found = only(doc)
    assert found.definition is None and found.parameters is None and found.unavailable
    # In an answer it says nothing of what the call does.
    parts["NoteIn"] = {"type": "object"}
    post(doc)["responses"] = {"200": {"content": {"application/json": {"schema": schema}}}}
    assert only(doc).unavailable is None


@pytest.mark.parametrize("named", ["#/components/schemas/Cat", "Cat"])
def test_what_a_discriminator_names_is_part_of_the_definition(named: str) -> None:
    def of(kind: str) -> str | None:
        doc = document()
        doc["components"]["schemas"]["Cat"] = {"type": "object", "x-kind": kind}
        doc["components"]["schemas"]["NoteIn"] = {
            "type": "object",
            "discriminator": {"propertyName": "k", "mapping": {"cat": named}},
        }
        return only(doc).definition

    assert of("a") is not None and of("a") == of("a") != of("b")


# --- a refresh -------------------------------------------------------------------------


@pytest.fixture
def _fakes(fake_provider: FakeProvider, fake_embedder: Any) -> None:
    pass


@pytest.fixture
async def boss(_fakes: None, make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    return await client_for(await make_user("boss", role="admin"))


@pytest.fixture
async def ann(_fakes: None, make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    held = [
        *("sessions.use", "sessions.collaborate", "sessions.tools.approve"),
        *("documents.read_shared", "integrations.nik.use", "integrations.nik.write"),
    ]
    return await client_for(await make_user("ann", permissions=held))


async def shown(boss: AsyncClient, method: str = "POST", path: str = NOTES) -> dict[str, Any]:
    found = await ok(await boss.get(f"{NIK}/operations?limit=200"))
    return next(dict(o) for o in found["items"] if (o["method"], o["path"]) == (method, path))


def state(o: dict[str, Any]) -> tuple[bool, bool, bool]:
    return o["enabled"], o["safe"], o["needs_review"]


async def reviews(db: AsyncSession) -> list[AuditEvent]:
    """The refreshes that sent something to review."""
    return [e for e in await audited(db, "integration.refreshed") if e.details["reviewed"]]


@pytest.mark.integration
@pytest.mark.parametrize("renamed", [False, True])
@pytest.mark.parametrize("change", [swap_nested, lambda d: _pattern(d, "^b+$")])
async def test_a_change_magi_does_not_show_ends_the_approval(
    boss: AsyncClient, db_session: AsyncSession, change: Change, renamed: bool
) -> None:
    with served(MockNik(document=with_large_body())) as mock:
        _pattern(mock.document, "^a+$")
        await set_up(boss, reads=False, operations=["add_note"])
        await loosen(boss, "nik__add_note", safe=True)
        assert state(await shown(boss)) == (True, True, False)
        change(mock.document)
        if renamed:
            rename(mock.document)
        out = await ok(await boss.post(f"{NIK}/refresh"))
        name = "nik__v2_add_note" if renamed else "nik__add_note"
        assert out["needs_review"] == {"count": 1, "names": [name]}
        assert name in out["changed"]["names"]
        after = await shown(boss)
    assert after["name"] == name and state(after) == (False, False, True)
    (event,) = await reviews(db_session)
    assert event.details["reviewed"] == [{"name": name, "reason": "changed"}]


@pytest.mark.integration
async def test_a_change_of_name_tags_and_answers_keeps_the_approval(boss: AsyncClient) -> None:
    with served(MockNik(document=with_large_body())) as mock:
        await set_up(boss, reads=False, operations=["add_note"])
        await loosen(boss, "nik__add_note", safe=True)
        rename(mock.document)
        post(mock.document).update(tags=["other"], responses={})
        out = await ok(await boss.post(f"{NIK}/refresh"))
        assert out["needs_review"]["count"] == 0
        assert state(await shown(boss)) == (True, True, False)


@pytest.mark.integration
@pytest.mark.parametrize("renamed", [False, True])
async def test_approvals_of_sessions_and_waiting_calls_do_not_outlive_a_hidden_change(
    boss: AsyncClient, ann: AsyncClient, fake_provider: FakeProvider, renamed: bool
) -> None:
    arguments = {"incident_id": "inc-1", "body": {"text": "x"}}
    name = "nik__add_note"
    async with nik_ready(boss, reads=False) as mock:
        mock.document = with_large_body()
        await ok(await boss.post(f"{NIK}/refresh"))
        await switch_on(boss, name)
        sid = await new_session(ann)
        fake_provider.script = lambda r: (
            "ok"
            if r.messages[-1].tool_results
            else [call("nik__call_operation", operation=name, arguments=arguments)]
        )
        async with Asking(ann, sid):
            await ok(await decide(ann, await wait_pending(ann), "session"))
        assert len(mock.writes) == 1

        async def reshape() -> None:
            nonlocal name
            swap_nested(mock.document)
            if renamed:
                rename(mock.document)
                name = "nik__v2_add_note"
            await ok(await boss.post(f"{NIK}/refresh"))
            await switch_on(boss, name)

        await reshape()
        async with Asking(ann, sid):
            # The approval for the session is not for this one: asked. And what is asked is not
            # carried out once it is another operation again.
            item = await wait_pending(ann)
            post(mock.document)["x-changed"] = True
            await ok(await boss.post(f"{NIK}/refresh"))
            await switch_on(boss, name)
            await ok(await decide(ann, item, "once"))
            again = await wait_pending(ann, lambda c: c["id"] == item["call"]["id"])
            assert len(mock.writes) == 1
            await ok(await decide(ann, again, "deny"))
        assert len(mock.writes) == 1


NUMBERS = (
    "[1e16, 1E+16, 1e22, 1.5e300, 1e308, -1e16, -0.0, 0.0, 1.0, -1.0, 100e-2, 1e-7, 5e-324, 0.1,"
    " 1e-400, 123456789012345678901234567890, 1.7976931348623157e308,"
    ' [[1e16, [-0.0]], {"a": 1e16}]]'
)


def say_raw(mock: MockNik, text: str) -> None:
    """The description with ``text``, as it is, in the place of ``"RAW"``."""
    content = json.dumps(mock.document).replace('"RAW"', text).encode()
    mock.answers["GET", "/api/openapi.json"] = lambda _: httpx2.Response(
        200, content=content, headers={"Content-Type": "application/json"}
    )


async def stored_and_built(db: AsyncSession) -> tuple[str, Any, openapi.Catalogue]:
    """What the database gives back, built with nothing kept in memory."""
    nik._built.clear()
    row = (await db.execute(select(IntegrationSnapshot))).scalar_one()
    found = await nik.catalogue_of(db, row.integration_id)
    assert found is not None
    return row.digest, row.document, found[1]


@pytest.mark.integration
async def test_the_definition_is_the_same_once_it_was_stored(
    boss: AsyncClient, db_session: AsyncSession
) -> None:
    with served(MockNik()) as mock:
        # As it is on the wire. The escapes are of a pair, of half of one, and of NUL.
        text = r'"\ud83d\ude00 \ud83d \u0000 \u00e8 \/"'
        extra = f'{{"n": {NUMBERS}, "t": {text}, "twice": 1e16, "twice": 2.0}}'
        body = {"type": "object", "properties": {"text": {"type": "integer", "maximum": 1e16}}}
        mock.document["components"]["schemas"]["NoteIn"] = body | {"x-extra": "RAW"}
        say_raw(mock, extra)
        await set_up(boss, reads=False, operations=["add_note"])
        before = await shown(boss)
        listed = (await ok(await boss.get(f"{NIK}/operations")))["definition"]
        fetched = nik._built[next(reversed(nik._built))]
        digest, stored, again = await stored_and_built(db_session)
        assert openapi.digest(stored) == digest
        assert again.definition == fetched.definition == listed
        assert again.by_name["nik__add_note"] == fetched.by_name["nik__add_note"]
        kept = stored["components"]["schemas"]["NoteIn"]["x-extra"]
        assert kept["n"][:3] == [10**16, 10**16, 10**22] and kept["twice"] == 2
        assert not [n for n in kept["n"] if isinstance(n, float) and n.is_integer()]
        # After a restart what was shown is still accepted, and nothing goes to review.
        nik._built.clear()
        sent = {"enabled": True, "definition": before["definition"]}
        await ok(await boss.patch(f"{NIK}/operations/nik__add_note", json=sent))
        nik._built.clear()
        out = await ok(await boss.post(f"{NIK}/refresh"))
        assert out["needs_review"]["count"] == out["changed"]["count"] == 0


@pytest.mark.integration
async def test_a_document_stored_with_numbers_in_another_form_is_the_same(
    boss: AsyncClient, db_session: AsyncSession
) -> None:
    with served(MockNik()) as mock:
        mock.document["components"]["schemas"]["NoteIn"]["x-limit"] = 1.0
        await set_up(boss, reads=False, operations=["add_note"])
        row = (await db_session.execute(select(IntegrationSnapshot))).scalar_one()
        raw = json.loads(json.dumps(row.document))
        raw["components"]["schemas"]["NoteIn"]["x-limit"] = 1.0
        row.document, row.digest = raw, openapi.digest(raw)
        await db_session.commit()
        nik._built.clear()
        out = await ok(await boss.post(f"{NIK}/refresh"))
        assert out["needs_review"]["count"] == out["changed"]["count"] == 0
        assert (await shown(boss))["enabled"] is True


@pytest.mark.parametrize("number", ["NaN", "Infinity", "-Infinity", "1e400", "-1e400"])
def test_a_number_that_is_none_is_refused(number: str) -> None:
    with pytest.raises(ValueError):
        nik._storable({"a": [json.loads(number)]})


@pytest.mark.integration
@pytest.mark.parametrize("number", ["NaN", "1e400"])
async def test_a_description_with_such_a_number_changes_nothing(
    boss: AsyncClient, number: str
) -> None:
    with served(MockNik()) as mock:
        await set_up(boss, reads=False, operations=["add_note"])
        before = await shown(boss)
        post(mock.document)["x-extra"] = "RAW"
        say_raw(mock, number)
        r = await boss.post(f"{NIK}/refresh")
        assert (r.status_code, code(r)) == (502, "not_openapi")
        assert await shown(boss) == before


# --- after an upgrade ------------------------------------------------------------------


async def as_before_the_upgrade(db: AsyncSession, *names: str) -> None:
    """The settings and approvals of ``names`` as a version without definitions left them."""
    tools = await registry.collect(db, None)
    settings = await runs.tool_settings(db)
    for name in names:
        tool = runs.as_set(tools[name], settings[name])
        assert tool.http is not None
        place = " ".join(tool.http)
        old = replace(tool, implementation=f"{place} v{VERSION} at {URL}").fingerprint
        assert old != tool.fingerprint
        if settings[name].safe_fingerprint is not None:
            settings[name].safe_fingerprint = old
        await db.execute(
            update(SessionToolApproval)
            .where(SessionToolApproval.tool == name)
            .values(fingerprint=old)
        )
    await db.execute(update(ToolSetting).values(definition=None))
    await db.commit()


async def refresh_by_itself() -> nik.Refreshed:
    async with get_sessionmaker()() as db:
        row = await nik.load(db)
        assert row is not None
        return await nik.refresh(db, row, datetime.now(UTC), None)


@pytest.mark.integration
@pytest.mark.parametrize("renamed", [False, True])
async def test_after_an_upgrade_what_was_compared_whole_stays_on(
    boss: AsyncClient,
    ann: AsyncClient,
    fake_provider: FakeProvider,
    db_session: AsyncSession,
    renamed: bool,
) -> None:
    async with nik_ready(boss, reads=False, operations=["enrich_ioc"]) as mock:
        sid = await new_session(ann)
        name = "nik__enrich_ioc"
        fake_provider.script = lambda r: (
            "ok"
            if r.messages[-1].tool_results
            else [call("nik__call_operation", operation=name, arguments={"ioc_id": "i1"})]
        )
        async with Asking(ann, sid):
            await ok(await decide(ann, await wait_pending(ann), "session"))
        await loosen(boss, name, safe=True)
        await as_before_the_upgrade(db_session, name)
        path = "/api/iocs/{ioc_id}/enrich"
        # Until the refresh it asks again.
        assert state(await shown(boss, path=path)) == (True, False, False)
        if renamed:
            mock.document["paths"][path]["post"]["operationId"] = "v2_enrich_ioc"
            name = "nik__v2_enrich_ioc"
        assert (await refresh_by_itself()).needs_review == ()
        after = await shown(boss, path=path)
        assert (after["name"], *state(after)) == (name, True, True, False)
        stored = await db_session.execute(
            select(ToolSetting.definition).where(ToolSetting.name == name)
        )
        assert stored.scalar_one() == after["definition"]
        listed = await ok(await ann.get(f"{API}/sessions/{sid}/tool-approvals"))
        assert [(a["tool"], a["active"]) for a in listed["items"]] == [(name, True)]


@pytest.mark.integration
@pytest.mark.parametrize("renamed", [False, True])
async def test_after_an_upgrade_what_was_cut_is_reviewed_once(
    boss: AsyncClient, db_session: AsyncSession, renamed: bool
) -> None:
    with served(MockNik(document=with_large_body())) as mock:
        await set_up(boss, reads=False, operations=["add_note", "by_pattern", "get_incident"])
        await loosen(boss, "nik__add_note", safe=True)
        await as_before_the_upgrade(db_session, "nik__add_note", "nik__by_pattern")
        if renamed:
            rename(mock.document)
        name = "nik__v2_add_note" if renamed else "nik__add_note"
        done = await refresh_by_itself()
        assert set(done.needs_review) == {name, "nik__by_pattern"}
        # Said also when Nik published nothing new and nobody asked for the refresh.
        (event,) = await reviews(db_session)
        assert event.actor_username == "system"
        assert event.details["reviewed"] == [
            {"name": n, "reason": "not_compared"} for n in sorted([name, "nik__by_pattern"])
        ]
        assert state(await shown(boss)) == (False, False, True)
        assert (await shown(boss, "GET", "/api/incidents/{incident_id}"))["enabled"] is True
        await switch_on(boss, name)
        assert (await refresh_by_itself()).needs_review == ()
        assert (await shown(boss))["enabled"] is True


@pytest.mark.integration
async def test_after_an_upgrade_a_change_is_still_a_change(
    boss: AsyncClient, db_session: AsyncSession
) -> None:
    with served(MockNik()) as mock:
        await set_up(boss, reads=False, operations=["enrich_ioc"])
        await as_before_the_upgrade(db_session, "nik__enrich_ioc")
        mock.document["paths"]["/api/iocs/{ioc_id}/enrich"]["post"]["summary"] = "Other"
        done = await refresh_by_itself()
    assert done.reviewed == (("nik__enrich_ioc", "changed"),)


# --- what was shown is what is allowed ---------------------------------------------------


@pytest.mark.integration
@pytest.mark.parametrize("route", ["integrations/nik/operations", "tools"])
async def test_only_what_was_shown_is_switched_on(
    boss: AsyncClient, db_session: AsyncSession, route: str
) -> None:
    url = f"{API}/{route}/nik__add_note"
    with served(MockNik(document=with_large_body())) as mock:
        await set_up(boss, reads=False)
        seen = await definition(boss, "nik__add_note")
        swap_nested(mock.document)
        await ok(await boss.post(f"{NIK}/refresh"))
        r = await boss.patch(url, json={"enabled": True})
        assert (r.status_code, code(r)) == (422, "definition_required")
        for wrong in (seen, "0" * 64, ""):
            r = await boss.patch(url, json={"enabled": True, "definition": wrong})
            assert (r.status_code, code(r)) == (409, "operation_changed")
        assert (await shown(boss))["enabled"] is False
        assert await audited(db_session, "tool.updated") == []
        now_is = await definition(boss, "nik__add_note")
        out = await ok(await boss.patch(url, json={"enabled": True, "definition": now_is}))
        assert (out["enabled"], out["definition"]) == (True, now_is)
        await db_session.rollback()
        stored = await db_session.execute(select(ToolSetting.definition))
        assert stored.scalars().all() == [now_is]
        # Switching off asks for nothing.
        assert (await ok(await boss.patch(url, json={"enabled": False})))["enabled"] is False


@pytest.mark.integration
async def test_marks_that_loosen_need_what_was_shown_and_the_others_do_not(
    boss: AsyncClient, db_session: AsyncSession
) -> None:
    with served(MockNik()):
        await set_up(boss, operations=["add_note"])
        for name, tighter in (
            ("nik__add_note", {"safe": False, "destructive": True}),
            ("nik__get_ioc", {"force_write": True}),
        ):
            await ok(await boss.patch(f"{API}/tools/{name}", json=tighter))
        before = len(await audited(db_session, "tool.updated"))
        for name, looser in (
            ("nik__add_note", {"destructive": False}),
            ("nik__add_note", {"safe": True}),
            ("nik__get_ioc", {"force_write": False}),
            # Nothing of what goes with it is written either.
            ("nik__get_ioc", {"enabled": False, "force_write": False}),
        ):
            url = f"{API}/tools/{name}"
            r = await boss.patch(url, json=looser)
            assert (r.status_code, code(r)) == (422, "definition_required"), looser
            r = await boss.patch(url, json={**looser, "definition": "0" * 64})
            assert (r.status_code, code(r)) == (409, "operation_changed"), looser
        assert len(await audited(db_session, "tool.updated")) == before
        out = await loosen(boss, "nik__add_note", destructive=False, safe=True)
        assert (out["destructive"], out["safe"]) == (False, True)


@pytest.mark.integration
async def test_nothing_of_a_group_is_switched_on_when_one_of_it_changed(
    boss: AsyncClient, db_session: AsyncSession
) -> None:
    url = f"{NIK}/operations"
    reads = {"enabled": True, "kind": "read"}
    with served(MockNik()) as mock:
        r = await boss.post(f"{url}/bulk", json={**reads, "definition": "0" * 64})
        assert r.status_code == 404
        await set_up(boss, reads=False)
        seen = (await ok(await boss.get(url)))["definition"]
        # It does not depend on what is asked for.
        assert (await ok(await boss.get(f"{url}?q=note&limit=1")))["definition"] == seen
        mock.document["paths"]["/api/odd/pattern"]["get"]["parameters"][0]["schema"] = {
            **{"type": "string", "pattern": "^b+$"}
        }
        await ok(await boss.post(f"{NIK}/refresh"))
        r = await boss.post(f"{url}/bulk", json=reads)
        assert (r.status_code, code(r)) == (422, "definition_required")
        r = await boss.post(f"{url}/bulk", json={**reads, "definition": seen})
        assert (r.status_code, code(r)) == (409, "operation_changed")
        listed = await ok(await boss.get(url))
        assert listed["enabled"] == 0 and await audited(db_session, "tool.updated") == []
        sent = {**reads, "definition": listed["definition"]}
        done = await ok(await boss.post(f"{url}/bulk", json=sent))
        assert done["changed"] == done["matched"] > 10
        await db_session.rollback()
        kept = (await db_session.execute(select(ToolSetting.definition))).scalars().all()
        assert len(kept) == done["changed"] and None not in kept
        # Off, without a definition.
        assert (await ok(await boss.post(f"{url}/bulk", json={"enabled": False})))["changed"] > 10
