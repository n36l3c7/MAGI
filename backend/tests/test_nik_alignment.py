"""What MAGI takes from a Nik 7.5 (reads, permissions, headers, accounts)."""

from typing import Any
from urllib.parse import unquote

import pytest
from httpx import AsyncClient

from magi.integrations import client, openapi
from magi.orchestrator.models import ToolKind
from tests.conftest import ClientFor, MakeUser
from tests.mock_nik import MockNik, served, with_lookup
from tests.mock_nik import openapi as document
from tests.nik_helpers import NIK, ok, set_up


def built(method: str, path: str, hint: dict[str, Any] | None) -> openapi.Operation:
    found: dict[str, Any] = {"operationId": "it", "responses": {"200": {}}}
    if hint is not None:
        found["x-nik-tool"] = hint
    paths = {path: {method: found}}
    (operation,) = openapi.build({"openapi": "3.1.0", "paths": paths}).operations
    return operation


@pytest.fixture
async def boss(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    return await client_for(await make_user("boss", role="admin"))


LISTED = sorted(path.replace("{}", "{incident_id}") for path in openapi.DECLARED_READ_POSTS)


@pytest.mark.parametrize("path", LISTED)
def test_a_listed_post_is_a_read_only_while_nik_declares_it_one(path: str) -> None:
    read = built("post", path, {"kind": "read"})
    assert (read.kind, read.destructive) == (ToolKind.READ, False)
    # The list alone is not enough.
    for hint in (
        None,
        {},
        {"kind": "write"},
        {"kind": "read", "changes_outside": True},
        {"kind": "read", "destructive": True},
    ):
        assert built("post", path, hint).kind is ToolKind.WRITE, hint


@pytest.mark.parametrize(
    "path",
    [
        *("/api/audit/chain/verify", "/api/packs/bulk/plan", "/api/enrichment/check"),
        # They run code or reach another system.
        *("/api/automation/connectors/check", "/api/sigma/rules/try", "/api/x/check"),
    ],
)
def test_the_declaration_alone_does_not_make_a_post_a_read(path: str) -> None:
    assert built("post", path, {"kind": "read"}).kind is ToolKind.WRITE


def test_the_permission_nik_states_is_kept_and_decides_nothing() -> None:
    stated = built("get", "/api/x", {"permission": ["read", "audit.read", 7, "a\nb"]})
    assert stated.nik_permission == ("read", "audit.read", "a b")
    assert built("get", "/api/x", {"permission": "write"}).nik_permission == ("write",)
    for hint in (None, {}, {"permission": {"a": 1}}):
        assert built("get", "/api/x", hint).nik_permission == ()
    assert built("post", "/api/x", {"permission": ["signed-in"]}).kind is ToolKind.WRITE


@pytest.mark.parametrize(
    ("name", "sent"),
    [
        ("ann", "ann"),
        ('a "b" \\c ~', 'a "b" \\c ~'),
        ("Niccolò Più", "Niccol%C3%B2 Pi%C3%B9"),
        ("100%", "100%25"),
        ("a\r\nX-API-Key: b\x00\x7f", "a%0D%0AX-API-Key: b%00%7F"),
        (" ann ", "%20ann%20"),
    ],
)
def test_a_header_value_is_percent_encoded_where_it_has_to_be(name: str, sent: str) -> None:
    assert client.header_text(name) == sent
    assert unquote(sent) == name


def test_a_long_header_value_is_cut_between_characters() -> None:
    assert client.header_text("a" * 1000) == "a" * 256
    # 6 bytes each: 42 fit, and no escape nor character is cut.
    assert client.header_text("é" * 100) == "%C3%A9" * 42
    assert client.header_text("a" * 254 + "%") == "a" * 254
    assert client.header_text("a" * 255 + " b") == "a" * 255


async def test_the_list_of_operations_shows_the_permission_of_nik(boss: AsyncClient) -> None:
    with served(MockNik()) as mock:
        mock.document["paths"]["/api/search"]["get"]["x-nik-tool"] = {"permission": ["read"]}
        await set_up(boss)
        out = await ok(await boss.get(f"{NIK}/operations?q=/api/search"))
        assert [o["nik_permission"] for o in out["items"]] == [["read"]]


async def test_who_is_not_mapped_is_looked_up_by_the_magi_username_first(
    boss: AsyncClient, make_user: MakeUser
) -> None:
    carla = await make_user("carla")
    await make_user("dora")
    await make_user("elio")
    url = f"{NIK}/accounts"
    users = {"c.rossi": True, "carla": True, "dora": False, "other": True}
    mock = MockNik(users=users, magi_names={"carla": "c.rossi"})

    def asked() -> list[tuple[str, str]]:
        return [next(iter(r.url.params.items())) for r in mock.of("GET", "/api/users/lookup")]

    async def one(user_id: object) -> tuple[str, str, bool]:
        mock.requests.clear()
        (item,) = (await ok(await boss.get(f"{url}?user_id={user_id}")))["items"]
        return item["external_username"], item["state"], item["mapped"]

    with served(mock):
        mock.document = with_lookup(document())
        await set_up(boss)
        ids = {i["username"]: i["user_id"] for i in (await ok(await boss.get(url)))["items"]}
        # The account that states the username in MAGI.
        assert await one(carla.id) == ("c.rossi", "exists", False)
        assert asked() == [("magi_username", "carla")]
        # No account states it: the same username, as before; disabled and missing too.
        assert await one(ids["dora"]) == ("dora", "disabled", False)
        assert asked() == [("magi_username", "dora"), ("username", "dora")]
        assert await one(ids["elio"]) == ("elio", "missing", False)
        # A mapping set in MAGI wins, and is looked up by username only.
        mock.requests.clear()
        got = await ok(await boss.put(f"{url}/{carla.id}", json={"external_username": "other"}))
        assert (got["external_username"], got["state"]) == ("other", "exists")
        assert asked() == [("username", "other")]
