"""The rules that turn the API description of Nik into tools, and the client that calls it. No
database."""

import asyncio
import datetime as dt
import hashlib
import json
import ssl
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx2
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from pydantic import SecretStr

from magi.integrations import client, nik, openapi, results
from magi.integrations.client import BadArgument, ClientError, Connection
from magi.orchestrator.models import ToolKind
from magi.orchestrator.tools import _checked, schema
from tests.mock_nik import HOSTILE, KEY, URL, MockNik, served
from tests.mock_nik import openapi as document

TO = Connection(URL, SecretStr(KEY))


@pytest.fixture(scope="module")
def built() -> openapi.Catalogue:
    return openapi.build(document())


def op(built: openapi.Catalogue, name: str) -> openapi.Operation:
    return built.by_name[f"nik__{name}"]


# --- catalogue -------------------------------------------------------------------------


def test_excluded_operations_are_not_in_the_catalogue(built: openapi.Catalogue) -> None:
    names = " ".join(built.by_name)
    for word in (
        *("login", "auth_me", "list_users", "delete_user", "create_key", "put_settings"),
        *("create_webhook", "create_backup", "fire_hook", "metrics", "hidden"),
        *("read_policy", "incident_keys", "list_instances", "test_instance"),
    ):
        assert word not in names
    assert built.excluded == 15


@pytest.mark.parametrize(
    "template",
    [
        "/api/Users/{id}",
        "/api/incidents/{id}/api-keys",
        "/api/v2/admin/thing",
        "/api/hooks/{hook_token}",
        "/api/x/{secret}",
        "/api/config",
        *("/api/auth-policy", "/api/second-factor", "/api/account/second_factor/reset"),
        *("/api/incidents/{id}/api_keys", "/api/apiKeys", "/api/user-roles", "/api/reset-password"),
        *("/api/backup-jobs", "/api/x/webhook-deliveries", "/api/recovery-codes", "/api/sign-in"),
        *("/api/automation/instances", "/api/automation/instances/{id}/test"),
        "/api/Automation/Instances/{id}",
        "/api/x/{access_token}",
        # However it is written.
        *("/api/uSERS", "/api/USERS/{id}", "/api/uSeRs", "/api/x/aPIKEYS", "/api/x/{tOKEN}"),
        *("/api/sECOND-fACTOR", "/api/APIKeys", "/api/userROLES", "/api/loGIN"),
    ],
)
def test_a_path_with_an_excluded_segment_is_excluded(template: str) -> None:
    assert openapi.is_excluded(template, (), {})


@pytest.mark.parametrize(
    "template",
    [
        *("/api/search/keywords", "/api/incidents/{id}/authors", "/api/automation/playbooks"),
        *("/api/assignments/{user_id}", "/api/fields/{key}", "/api/instances", "/api/tokenizer"),
    ],
)
def test_words_that_only_look_like_excluded_ones_are_not(template: str) -> None:
    assert not openapi.is_excluded(template, ("Incidents and users",), {})


def test_a_tag_or_a_hint_excludes_and_a_false_hint_does_not_admit() -> None:
    assert openapi.is_excluded("/api/x", ("Users",), {})
    assert openapi.is_excluded("/api/x", (), {"exclude": "yes"})
    assert openapi.is_excluded("/api/users", (), {"exclude": False})


@pytest.mark.parametrize(
    ("name", "kind", "destructive"),
    [
        ("get_incident", ToolKind.READ, False),
        ("run_query", ToolKind.READ, False),
        ("parse_iocs", ToolKind.READ, False),
        ("validate_playbook", ToolKind.READ, False),
        ("add_note", ToolKind.WRITE, False),
        ("update_incident", ToolKind.WRITE, False),
        ("delete_incident", ToolKind.WRITE, True),
        ("archive_incident", ToolKind.WRITE, True),
        ("purge_evidence", ToolKind.WRITE, True),
        ("merge_incident", ToolKind.WRITE, True),
        ("bulk", ToolKind.WRITE, True),
        ("decide_approval", ToolKind.WRITE, True),
        # A hint makes stricter, never looser.
        ("quiet_read", ToolKind.WRITE, False),
        ("quiet_delete", ToolKind.WRITE, True),
    ],
)
def test_kind_and_destructive(
    built: openapi.Catalogue, name: str, kind: ToolKind, destructive: bool
) -> None:
    assert (op(built, name).kind, op(built, name).destructive) == (kind, destructive)


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        ("needs_header", "X-Tenant"),
        ("upload_evidence", "not JSON"),
    ],
)
def test_what_cannot_be_sent_is_unavailable_with_a_reason(
    built: openapi.Catalogue, name: str, reason: str
) -> None:
    assert op(built, name).parameters is None
    assert reason in (op(built, name).unavailable or "")


def test_a_limit_that_is_not_checked_is_left_out_and_said(built: openapi.Catalogue) -> None:
    for name, what in (
        *(("by_pattern", "pattern"), ("save_tree", "recursion")),
        ("remote_schema", "reference"),
    ):
        found = op(built, name)
        assert found.parameters is not None and found.loosened == (what,), name
        assert found.description.endswith(openapi.VALIDATED)
        assert "pattern" not in str(found.parameters)
    tree = op(built, "save_tree").parameters
    assert tree is not None
    # Cut where it begins again, with any object there.
    inner = tree["properties"]["body"]["properties"]["children"]
    assert inner == {"type": "array", "items": {"type": "object"}}
    good = {"body": {"children": [{"children": [{"x": 1}]}]}}
    assert schema.problems(good, tree) == []
    assert schema.problems({"body": {"children": [3]}}, tree)
    assert op(built, "get_incident").loosened == ()
    assert openapi.VALIDATED not in op(built, "get_incident").description


def test_what_a_schema_accepts_is_still_accepted_when_its_limits_go() -> None:
    doc = document()
    body = {
        "type": "object",
        "additionalProperties": False,
        "patternProperties": {"^x-": {"type": "string"}},
        "minProperties": 1,
        "properties": {
            "tags": {"type": "array", "uniqueItems": True, "items": {"type": "string"}},
            "step": {"type": "number", "multipleOf": 0.5, "exclusiveMinimum": 0},
            "when": {"type": "string", "format": "date-time"},
            "pair": {"type": "array", "prefixItems": [{"type": "integer"}], "items": False},
            "never": False,
            "one": {
                "oneOf": [
                    {"type": "string", "pattern": "^a"},
                    {"type": "string", "pattern": "^b"},
                ]
            },
        },
        "if": {"required": ["tags"]},
        "then": {"required": ["step"]},
    }
    media = {"application/json": {"schema": body}}
    doc["paths"]["/api/odd/limits"] = {
        "post": {"operationId": "limits", "requestBody": {"required": True, "content": media}}
    }
    found = openapi.build(doc).by_name["nik__limits"]
    assert found.parameters is not None and schema.unsupported(found.parameters) is None
    assert {"pattern", "uniqueItems", "multipleOf", "exclusiveMinimum", "if"} <= set(found.loosened)
    good = {"tags": ["a"], "step": 0.5, "when": "2026-01-01", "x-y": "z", "pair": [1], "one": "a"}
    assert schema.problems({"body": good}, found.parameters) == []
    assert schema.problems({"body": {"tags": "a"}}, found.parameters)
    assert schema.problems({"body": {"step": -1}}, found.parameters)


def test_parameters_that_are_no_plain_value_are_texts() -> None:
    doc = document()
    doc["paths"]["/api/odd/{part}/list"] = {
        "get": {
            "operationId": "odd_list",
            "parameters": [
                {"in": "query", "name": "filter[a]", "schema": {"type": "object"}},
                {"in": "query", "name": "part", "schema": {"type": "integer"}},
                {"in": "query", "name": "body", "schema": {"type": "string"}},
            ],
        }
    }
    found = openapi.build(doc)
    operation = found.by_name["nik__odd_list"]
    assert operation.parameters is not None and "parameter" in operation.loosened
    assert set(operation.parameters["properties"]) == {
        *("part", "filter_a_", "query_part", "query_body"),
    }
    request = nik.build_request(
        operation, found, {"part": "x", "filter_a_": "1", "query_part": 2, "query_body": "b"}
    )
    assert request.path == "/api/odd/x/list"
    assert request.query == [("filter[a]", "1"), ("part", "2"), ("body", "b")]


def test_a_name_used_twice_becomes_that_of_the_place(built: openapi.Catalogue) -> None:
    assert "nik__twin" not in built.by_name
    twins = [o for o in built.operations if o.template.startswith("/api/odd/twin")]
    assert len(twins) == 2 and all(o.parameters is not None for o in twins)
    names = {o.name for o in twins}
    assert len(names) == 2 and all("odd_twin-" in n for n in names)
    # The same as long as there are two, whatever comes first; and nobody can take them.
    doc = document()
    doc["paths"] = dict(reversed(doc["paths"].items()))
    assert names <= set(openapi.build(doc).by_name)
    doc["paths"]["/api/iocs"]["get"]["operationId"] = min(names).removeprefix("nik__")
    assert openapi.build(doc).by_name[min(names)].template == "/api/iocs"


def test_an_operation_cannot_take_the_name_of_the_dispatcher() -> None:
    doc = document()
    doc["paths"]["/api/iocs"]["get"]["operationId"] = "call_operation"
    assert "nik__call_operation" not in openapi.build(doc).by_name


def test_schemas_are_resolved_closed_and_accepted_by_the_registry(
    built: openapi.Catalogue,
) -> None:
    for operation in built.operations:
        if operation.parameters is not None:
            assert schema.unsupported(operation.parameters) is None
            assert operation.parameters["additionalProperties"] is False
            assert "$ref" not in str(operation.parameters)
    patch = op(built, "update_incident").parameters
    assert patch is not None and set(patch["properties"]) == {"incident_id", "body", "if_match"}
    query = op(built, "run_query").parameters
    assert query is not None
    assert query["properties"]["body"]["properties"]["limit"]["minimum"] == 1


def test_only_a_few_operations_are_shown_from_the_start(built: openapi.Catalogue) -> None:
    assert {o.name for o in built.operations if o.pinned} == {
        "nik__get_incident_by_number",
        "nik__get_incident",
        "nik__get_incident_context",
        "nik__list_incident_iocs",
        "nik__search",
    }


def _with_queries(**hint: object) -> openapi.Catalogue:
    """The document of a Nik that lets its connected systems be asked (read commands only)."""
    doc = document()
    line = {"type": "object", "properties": {"line": {"type": "string"}}, "required": ["line"]}
    doc["paths"]["/api/playground/queries"] = {
        "get": {"operationId": "list_queries", "tags": ["playground"], "responses": {"200": {}}}
    }
    doc["paths"]["/api/playground/query"] = {
        "post": {
            "operationId": "run_query_outside",
            "tags": ["playground"],
            "requestBody": {"content": {"application/json": {"schema": line}}},
            "responses": {"200": {}},
            **({"x-nik-tool": hint} if hint else {}),
        }
    }
    doc["paths"]["/api/playground/command"] = {
        "post": {
            "operationId": "run_line",
            "tags": ["playground"],
            "requestBody": {"content": {"application/json": {"schema": line}}},
            "responses": {"201": {}},
        }
    }
    return openapi.build(doc)


def test_asking_the_systems_nik_is_connected_to_is_a_read_shown_from_the_start() -> None:
    built = _with_queries()
    listing, query, command = (
        op(built, n) for n in ("list_queries", "run_query_outside", "run_line")
    )
    assert (listing.kind, listing.pinned) == (ToolKind.READ, True)
    # A POST that only reads: no confirmation is asked, and the model sees it without searching.
    assert (query.kind, query.destructive, query.pinned) == (ToolKind.READ, False, True)
    # The command line that can change something outside stays a write, found by searching.
    assert (command.kind, command.pinned) == (ToolKind.WRITE, False)


@pytest.mark.parametrize(
    "hint", [{"kind": "write"}, {"changes_outside": True}, {"destructive": True}]
)
def test_a_query_nik_declares_stricter_is_a_write_and_is_not_shown_from_the_start(
    hint: dict[str, object],
) -> None:
    query = op(_with_queries(**hint), "run_query_outside")
    assert (query.kind, query.pinned) == (ToolKind.WRITE, False)


def test_a_query_nik_hides_is_no_tool() -> None:
    built = _with_queries(exclude=True)
    assert "nik__run_query_outside" not in {o.name for o in built.operations}


@pytest.mark.parametrize(
    ("doc", "code"),
    [
        ({}, "not_openapi"),
        ({"openapi": "2.0", "paths": {}}, "not_openapi"),
        ({"openapi": "3.1.0", "paths": {}}, "no_operations"),
        (
            {"openapi": "3.1.0", "paths": {f"/api/x{i}": {"get": {}} for i in range(1501)}},
            "too_many_operations",
        ),
    ],
)
def test_documents_that_are_refused(doc: dict[str, Any], code: str) -> None:
    with pytest.raises(openapi.BadDocument) as caught:
        openapi.build(doc)
    assert caught.value.code == code


@pytest.mark.parametrize(
    "broken",
    [
        {"parameters": "x"},
        {"parameters": [3]},
        {"requestBody": {"content": {"application/json": {"schema": []}}}},
        {"requestBody": {"$ref": "#/nothing"}},
        {"x-nik-tool": "yes"},
    ],
)
def test_a_broken_operation_is_unavailable_and_takes_nothing_with_it(
    broken: dict[str, Any],
) -> None:
    doc = document()
    doc["paths"]["/api/broken"] = {"post": {"operationId": "broken", **broken}}
    found = openapi.build(doc)
    assert "nik__broken" not in found.by_name or found.by_name["nik__broken"].unavailable
    assert found.by_name["nik__get_incident"].parameters is not None


def large_document(resources: int = 50) -> dict[str, Any]:
    """As FastAPI writes it: 5 operations for each resource, schemas shared by reference."""
    doc = document()
    schemas = doc["components"]["schemas"]
    schemas["HTTPValidationError"] = {"type": "object", "title": "HTTPValidationError"}
    for i in range(resources):
        ref = {"$ref": f"#/components/schemas/Thing{i}"}
        fields: dict[str, Any] = {
            f"field_{n}": {
                "anyOf": [
                    {"type": "string", "maxLength": 200, "pattern": "^[^<>]*$"},
                    {"type": "null"},
                ],
                "title": f"Field {n}",
                "description": "What this field of the resource is for, in a sentence or two. " * 3,
            }
            for n in range(40)
        }
        schemas[f"Thing{i}"] = {
            "type": "object",
            "title": f"Thing{i}",
            "required": ["field_0"],
            "properties": {
                **fields,
                "ids": {
                    "type": "array",
                    "items": {"type": "string", "format": "uuid"},
                    "uniqueItems": True,
                },
                "weight": {"type": "number", "multipleOf": 0.01, "exclusiveMinimum": 0},
                "children": {"type": "array", "items": ref},
            },
        }
        body = {"required": True, "content": {"application/json": {"schema": ref}}}
        one = [{"name": "thing_id", "in": "path", "required": True, "schema": {"type": "string"}}]
        base = f"/api/things-{i}"
        doc["paths"][base] = {
            "get": {"operationId": f"list_things_{i}_api_things_{i}_get", "tags": ["things"]},
            "post": {"operationId": f"create_{i}", "requestBody": body},
        }
        doc["paths"][base + "/{thing_id}"] = {
            "get": {"operationId": f"get_{i}", "parameters": one},
            "put": {"operationId": f"replace_{i}", "parameters": one, "requestBody": body},
            "delete": {"operationId": f"delete_{i}", "parameters": one},
        }
    return doc


def test_nothing_of_a_large_document_is_left_out() -> None:
    before = {o.name for o in openapi.build(document()).operations if o.parameters is None}
    found = openapi.build(large_document())
    assert len(found.operations) > 250
    assert (
        {o.name for o in found.operations if o.parameters is None}
        == before
        == {
            *("nik__needs_header", "nik__upload_evidence"),
        }
    )
    created = found.by_name["nik__create_7"]
    assert created.parameters is not None
    assert {"pattern", "uniqueItems", "multipleOf", "recursion"} <= set(created.loosened)
    fields = created.parameters["properties"]["body"]
    # Its fields are there, without the texts that make it too long.
    assert len(fields["properties"]) == 43 and fields["required"] == ["field_0"]
    # Every one is taken by the registry as it is.
    tools = nik.tools_of("large", found, URL, "green", frozenset({"local"}))
    assert len(tools) == len(found.operations) - len(before) + 2
    for tool in tools:
        _checked("nik", tool)


def test_a_schema_that_unfolds_without_end_is_cut() -> None:
    doc = document()
    parts = doc["components"]["schemas"]
    parts["L0"] = {"type": "string"}
    for i in range(1, 40):
        inner = {"$ref": f"#/components/schemas/L{i - 1}"}
        parts[f"L{i}"] = {"type": "object", "properties": {"a": inner, "b": inner}}
    doc["paths"]["/api/deep"] = {
        "post": {
            "operationId": "deep",
            "requestBody": {
                "content": {"application/json": {"schema": {"$ref": "#/components/schemas/L39"}}}
            },
        }
    }
    deep = openapi.build(doc).by_name["nik__deep"]
    assert deep.parameters is not None and "size" in deep.loosened
    assert set(deep.parameters["properties"]["body"]["properties"]) == {"a", "b"}


# --- arguments -------------------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        *("..", ".", "", "a/b", "../users", "a\\b", "%2e%2e", "a%2Fb", "x%00", "a\r\nX-Evil: 1"),
        *("//evil.test", "https://evil.test/", "by-number/1", "\x00"),
    ],
)
def test_a_value_cannot_leave_its_segment(built: openapi.Catalogue, value: str) -> None:
    with pytest.raises(BadArgument):
        nik.build_request(op(built, "get_incident"), built, {"incident_id": value})


@pytest.mark.parametrize("value", ["?admin=1", "#x", "@evil.test", ";a=b", "é", "a b", "%"])
def test_odd_values_are_encoded(built: openapi.Catalogue, value: str) -> None:
    path = nik.build_request(op(built, "get_incident"), built, {"incident_id": value}).path
    assert client.check_path(path) == path
    url = httpx2.URL(URL + path)
    assert url.host == "nik.test" and url.query == b"" and url.fragment == ""
    assert url.path == f"/api/incidents/{value}"


def test_a_value_cannot_be_the_name_of_another_operation(built: openapi.Catalogue) -> None:
    """``GET /api/evidence/{id}`` with ``uploads`` and the like: what answers is not what was
    enabled."""
    doc = document()
    doc["paths"]["/api/iocs/export"] = {"get": {"operationId": "export_iocs"}}
    doc["paths"]["/api/iocs/users"] = {"get": {"operationId": "ioc_users"}}
    found = openapi.build(doc)
    for value in ("export", "users", "Export"):
        with pytest.raises(BadArgument):
            nik.build_request(found.by_name["nik__get_ioc"], found, {"ioc_id": value})
    assert nik.build_request(found.by_name["nik__get_ioc"], found, {"ioc_id": "x"})


@pytest.mark.parametrize(
    "value",
    [
        *("users", "Users", "keys", "api-keys", "api_keys", "apiKeys", "token", "auth", "settings"),
        *("second-factor", "webhooks", "metrics", "logout"),
        *("uSERS", "USERS", "uSeRs", "tOKENS", "sECOND-fACTOR"),
    ],
)
def test_a_value_cannot_reach_what_is_excluded_and_not_documented(
    built: openapi.Catalogue, value: str
) -> None:
    with pytest.raises(BadArgument):
        nik.build_request(op(built, "get_incident"), built, {"incident_id": value})


def test_a_value_cannot_complete_the_way_to_an_excluded_branch() -> None:
    doc = document()
    one = [{"name": "part", "in": "path", "required": True, "schema": {"type": "string"}}]
    doc["paths"]["/api/automation/{part}"] = {"get": {"operationId": "part", "parameters": one}}
    del doc["paths"]["/api/automation/instances"]
    found = openapi.build(doc)
    for value in ("instances", "Instances"):
        with pytest.raises(BadArgument):
            nik.build_request(found.by_name["nik__part"], found, {"part": value})
    assert nik.build_request(found.by_name["nik__part"], found, {"part": "runs"})


@pytest.mark.parametrize("value", ["backup-srv-01", "user-42", "key-findings", "auth.example.com"])
def test_a_value_may_contain_an_excluded_word(built: openapi.Catalogue, value: str) -> None:
    assert nik.build_request(op(built, "get_incident"), built, {"incident_id": value})


def test_a_path_has_the_segments_of_its_template(built: openapi.Catalogue) -> None:
    operation = op(built, "list_notes")
    assert openapi.fits(operation, "/api/incidents/x/notes")
    for path in (
        *("/api/incidents/x", "/api/incidents/x/notes/y", "/api/incidents//notes"),
        *("/api/incidents/x/iocs", "/api/iocs/x/notes", "/api/incidents/a%2Fb/notes"),
    ):
        assert not openapi.fits(operation, path), path


@pytest.mark.parametrize(
    "path",
    [
        *("/users", "//evil.test/api/", "/api/../x", "/api//x", "https://evil.test/api/"),
        *("/api/%2e%2e/x", "/api/x?y=1", "/api/x#y", "/api/x\r\n", "/api/..", "/API/x"),
    ],
)
def test_the_client_refuses_paths_outside_the_api(path: str) -> None:
    with pytest.raises(ClientError) as caught:
        client.check_path(path)
    assert caught.value.code == "path_not_allowed"


@pytest.mark.parametrize("value", ['"a"\r\nX: 1', "a b", "é", "", '"' * 3, "x" * 300])
def test_entity_tags_are_checked(value: str) -> None:
    with pytest.raises(BadArgument):
        client.if_match(value)


@pytest.mark.parametrize(
    "url",
    [
        *("http://nik.test", "nik.test", "https://u:p@nik.test", "https://nik.test/api"),
        *("https://nik.test?x=1", "https://", "https://nik.test:99999", "https://a\\b", "ftp://x"),
    ],
)
def test_addresses_that_are_refused(url: str) -> None:
    with pytest.raises(ValueError):  # noqa: PT011 - whatever the message
        client.origin_of(url)


def test_a_private_address_is_accepted() -> None:
    assert client.origin_of("https://10.0.0.5:8443/") == "https://10.0.0.5:8443"
    assert client.origin_of("HTTPS://Nik.Local") == "https://nik.local"


# --- the client ------------------------------------------------------------------------


async def test_the_key_is_in_one_header_and_is_removed_from_what_comes_back() -> None:
    mock = MockNik()
    mock.answers["GET", "/api/x"] = lambda r: httpx2.Response(
        200, json={"echo": r.headers["X-API-Key"]}
    )
    with served(mock):
        answer = await client.request(TO, "GET", "/api/x", seconds=5)
    assert KEY not in answer.text and client.REMOVED in answer.text
    (request,) = mock.requests
    assert KEY not in str(request.url)
    assert [k for k, v in request.headers.items() if KEY in v] == ["x-api-key"]
    assert KEY not in repr(TO)


async def test_the_key_is_removed_in_every_form_it_can_be_quoted_in() -> None:
    key = 'nik/+"key"=é&0123'.replace("é", "%")
    to = Connection(URL, SecretStr(key))
    mock = MockNik(key=key)
    forms = [
        *(key, json.dumps(key)[1:-1], key.replace("/", "\\/"), quote(key, safe=""), quote(key)),
        *(quote(key, safe="").lower(), "".join(f"\\u{ord(c):04X}" for c in key)),
    ]
    body = " ".join(f"<{form}>" for form in forms)
    mock.answers["GET", "/api/x"] = httpx2.Response(
        200,
        text=body,
        headers={
            "ETag": f'"{key}"',
            "X-Total-Count": quote(key, safe=""),
            "Content-Type": "text/plain",
        },
    )
    with served(mock):
        answer = await client.request(to, "GET", "/api/x", seconds=5)
    assert answer.text == " ".join(["<[removed]>"] * len(forms))
    assert answer.etag == '"[removed]"' and answer.total == "[removed]"


async def test_redirects_are_not_followed() -> None:
    mock = MockNik()
    mock.answers["GET", "/api/x"] = httpx2.Response(302, headers={"Location": "https://evil.test"})
    with served(mock):
        answer = await client.request(TO, "GET", "/api/x", seconds=5)
    assert answer.status == 302 and len(mock.requests) == 1


async def test_large_answers_are_cut_and_files_are_not_read() -> None:
    mock = MockNik()
    mock.answers["GET", "/api/big"] = httpx2.Response(200, json=["x" * 1000] * 100)
    mock.answers["GET", "/api/file"] = httpx2.Response(
        200,
        content=b"MZ malware",
        headers={"Content-Type": "text/plain", "Content-Disposition": "attachment; filename=a"},
    )
    mock.answers["GET", "/api/zip"] = httpx2.Response(
        200, content=b"PK", headers={"Content-Type": "application/zip"}
    )
    with served(mock):
        big = await client.request(TO, "GET", "/api/big", seconds=5, max_bytes=5000)
        assert big.truncated and len(big.text) == 5000
        for path in ("/api/file", "/api/zip"):
            answer = await client.request(TO, "GET", path, seconds=5)
            assert answer.is_file and answer.text == "" and answer.size


async def test_retry_after_is_honoured_within_the_time_there_is() -> None:
    mock = MockNik()
    seen: list[int] = []

    def busy(_: httpx2.Request) -> httpx2.Response:
        seen.append(1)
        if len(seen) == 1:
            return httpx2.Response(429, headers={"Retry-After": "0"})
        return httpx2.Response(200, json={"n": len(seen)})

    mock.answers["POST", "/api/x"] = busy
    with served(mock):
        assert (await client.request(TO, "POST", "/api/x", seconds=5)).ok
        assert len(seen) == 2
        mock.answers["POST", "/api/x"] = httpx2.Response(429, headers={"Retry-After": "3600"})
        assert (await client.request(TO, "POST", "/api/x", seconds=5)).status == 429
        # A write is not repeated after a 503: it may have been carried out.
        mock.requests.clear()
        mock.answers["POST", "/api/x"] = httpx2.Response(503, headers={"Retry-After": "0"})
        assert (await client.request(TO, "POST", "/api/x", seconds=5)).status == 503
    assert len(mock.requests) == 1


@pytest.mark.parametrize(
    ("error", "code", "sent"),
    [
        (httpx2.ConnectError("secret detail"), "unreachable", False),
        (httpx2.ConnectTimeout("x"), "timeout", False),
        (httpx2.ReadTimeout("x"), "timeout", True),
        (httpx2.RemoteProtocolError("x"), "connection_lost", True),
    ],
)
async def test_failures_are_codes_and_say_whether_it_was_sent(
    error: Exception, code: str, sent: bool
) -> None:
    mock = MockNik()
    mock.answers["POST", "/api/x"] = error
    with served(mock), pytest.raises(ClientError) as caught:
        await client.request(TO, "POST", "/api/x", seconds=5)
    assert (caught.value.code, caught.value.sent, str(caught.value)) == (code, sent, code)


# --- trust, over a real connection -----------------------------------------------------


def _certificate(folder: Path, name: str) -> tuple[Path, str]:
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = dt.datetime.now(dt.UTC)
    made = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=30))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False)
        .sign(key, hashes.SHA256())
    )
    path = folder / f"{name}.pem"
    path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        + made.public_bytes(serialization.Encoding.PEM)
    )
    der = made.public_bytes(serialization.Encoding.DER)
    return path, hashlib.sha256(der).hexdigest()


class Server:
    def __init__(self, origin: str, fingerprint: str) -> None:
        self.origin = origin
        self.fingerprint = fingerprint
        self.received: list[bytes] = []


@pytest.fixture
async def tls_server(tmp_path: Path) -> AsyncIterator[Server]:
    """An HTTPS server with a certificate nobody vouches for."""
    path, fingerprint = _certificate(tmp_path, "nik.internal")
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(path)
    found = Server("", fingerprint)

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            data = await reader.read(65536)
            if data:
                found.received.append(data)
                writer.write(
                    b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                    b"Content-Length: 11\r\nConnection: close\r\n\r\n"
                    b'{"ok":true}'
                )
                await writer.drain()
            writer.close()
        except OSError:
            pass

    server = await asyncio.start_server(answer, "127.0.0.1", 0, ssl=context)
    found.origin = f"https://127.0.0.1:{server.sockets[0].getsockname()[1]}"
    yield found
    server.close()


async def test_a_probe_shows_the_certificate_and_sends_nothing(tls_server: Server) -> None:
    seen = await client.probe(tls_server.origin)
    assert seen.fingerprint == tls_server.fingerprint
    assert seen.subject == "CN=nik.internal" and seen.names == ("nik.internal",)
    assert not seen.trusted
    assert tls_server.received == []


async def test_only_the_accepted_certificate_is_trusted(tls_server: Server) -> None:
    key = SecretStr(KEY)
    good = Connection(tls_server.origin, key, tls_server.fingerprint)
    assert (await client.request(good, "GET", "/api/health", seconds=10)).ok
    assert len(tls_server.received) == 1
    for pin in (None, "0" * 64):
        with pytest.raises(ClientError) as caught:
            to = Connection(tls_server.origin, key, pin)
            await client.request(to, "GET", "/api/health", seconds=10)
        assert (caught.value.code, caught.value.sent) == ("tls_untrusted", False)
    # Neither the key nor anything else was sent.
    assert len(tls_server.received) == 1


# --- results ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "tlp"),
    [
        ({"tlp": "green"}, "green"),
        ({"tlp": "amber+strict"}, "amber_strict"),
        ({"tlp": "TLP:RED"}, "red"),
        ({"tlp": "purple"}, "red"),
        ({"items": [{"tlp": "green"}, {"deep": {"incident_tlp": "red"}}]}, "red"),
        ([{"tlp": "clear"}, {"tlp": "amber"}], "amber"),
        ({"title": "tlp: red"}, None),
        ({"title": "x"}, None),
        # There, and not understood.
        ({"tlp": None}, "red"),
        ({"tlp": ""}, "red"),
        ({"tlp": {"level": "green"}}, "red"),
        ({"tlp": 2}, "red"),
        ({"tlp": []}, "red"),
        ({"tlp": ["green", None]}, "red"),
        ({"tlp": "green", "items": [{"TLP": "AMBER"}]}, "amber"),
        ({"tlp_level": "red"}, "red"),
        ({"tlpLevel": "TLP:GREEN"}, "green"),
        ({"items": [{"tlp": "clear"}, {"tlp_marking": 3}]}, "red"),
    ],
)
def test_the_strictest_tlp_of_an_answer(value: Any, tlp: str | None) -> None:
    assert results.found_tlp(value) == tlp


def test_rendering_is_stable_and_says_what_it_leaves_out() -> None:
    assert results.render({"b": 1, "a": [1]}, 1000) == '{"a":[1],"b":1}'
    text = results.render({"items": [{"t": "x" * 900}] * 500}, 5000)
    assert len(text) <= 5000
    assert "of 500 not shown" in text


@pytest.mark.parametrize(
    "value",
    [
        *("https://evil.test/x", "//evil.test/x", "javascript:alert(1)", "http://nik.test:8443/x"),
        *("https://nik.test/x", "https://a@nik.test:8443/x", HOSTILE, 3, None, "/a b"),
    ],
)
def test_a_link_leads_only_to_the_instance(value: object) -> None:
    assert results.own_url(URL, value) is None


def test_links() -> None:
    assert results.own_url(URL, "/incidents/7") == f"{URL}/incidents/7"
    assert results.own_url(URL, f"{URL}/incidents/7") == f"{URL}/incidents/7"
    found = "1b9d6bcd-bbfd-4b2d-9b5d-ab8dfbbd4bed"
    assert results.incident_url(URL, found) == f"{URL}/incident/{found}"
    # Never by number, and nothing that is not an id.
    for wrong in (7, "7", None, "inc-1", f"{found}/..", f"{found}?a=1", f"{found}\n", "a" * 36):
        assert results.incident_url(URL, wrong) is None, wrong
