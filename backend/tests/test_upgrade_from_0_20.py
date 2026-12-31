"""Upgrading from 0.20.0, the oldest version an upgrade is promised from.

A database of its own is migrated to 0024 (the head of 0.20.0), filled as 0.20.0 filled it
(``tests.old_instance``) and upgraded to the current head.
"""

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import pytest
from alembic import command
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy.engine import URL

from magi import db
from magi.balthasar.provider_config import decrypt_api_key
from magi.casper import instance_settings, live, permissions, run_recovery, security
from magi.casper.security import SecretDecryptionError
from magi.config import get_settings
from magi.main import create_app
from tests.conftest import alembic_config
from tests.old_instance import (
    API_KEY,
    HEAD_OF_0_20,
    LOGIN_TOKEN,
    ORIGINAL,
    PASSWORD,
    PROVIDER_KEY,
    REVOKED_KEY,
    SECRET_KEY,
    TOTP_SECRET,
    Row,
    fill,
    on_server,
    rows_of,
    write_files,
)

pytestmark = pytest.mark.integration

API = "/api/v1"
# What a migration changes on purpose; every other value of 0.20.0 must be found unchanged.
CONVERTED = {("sessions", "reasoning"), ("roles", "permissions")}

AUTONOMY = {"sessions.autonomy", "sessions.tools.approve"}
NIK = {
    "integrations.manage",
    "integrations.nik.use",
    "integrations.nik.write",
    "integrations.nik.sessions",
    "integrations.nik.sessions.follow",
}


@dataclass
class Upgraded:
    url: URL
    ids: dict[str, uuid.UUID] = field(default_factory=dict)
    before: dict[str, list[Row]] = field(default_factory=dict)
    after: dict[str, list[Row]] = field(default_factory=dict)

    def row(self, table: str, name: str) -> Row:
        found = [r for r in self.after[table] if r.get("id") == str(self.ids[name])]
        assert len(found) == 1
        return found[0]


@pytest.fixture(scope="module")
def upgraded(test_database: URL, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Upgraded]:
    name = f"{test_database.database}_from_0_20_{uuid.uuid4().hex[:8]}"
    data = tmp_path_factory.mktemp("data-0-20")
    write_files(data)
    on_server(test_database, f'CREATE DATABASE "{name}"')
    try:
        with pytest.MonkeyPatch.context() as patch:
            settings = get_settings()
            done = Upgraded(test_database.set(database=name))
            patch.setattr(settings, "database_url", done.url.render_as_string(False))
            patch.setattr(settings, "secret_key", SecretStr(SECRET_KEY))
            patch.setattr(settings, "data_dir", data)
            command.upgrade(alembic_config(), HEAD_OF_0_20)
            asyncio.run(fill(done.url, done.ids))
            done.before = rows_of(done.url)
            command.upgrade(alembic_config(), "head")
            done.after = rows_of(done.url)
            yield done
    finally:
        on_server(test_database, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


# --- what the migrations leave ---------------------------------------------------------


def _comparable(table: str, rows: list[Row], columns: set[str]) -> list[str]:
    kept = {c for c in columns if (table, c) not in CONVERTED}
    return sorted(json.dumps({c: r[c] for c in kept}, sort_keys=True) for r in rows)


def test_every_row_is_still_there(upgraded: Upgraded) -> None:
    for table, rows in upgraded.before.items():
        assert rows, f"no row of {table}: the test would prove nothing about it"
        after = upgraded.after[table]
        columns = set(rows[0])
        assert len(after) == len(rows), table
        assert _comparable(table, after, columns) == _comparable(table, rows, columns), table


def test_the_reasoning_flag_becomes_a_level(upgraded: Upgraded) -> None:
    assert upgraded.row("sessions", "of ada")["reasoning"] == "high"
    assert upgraded.row("sessions", "of bob")["reasoning"] == "off"


def test_roles_get_the_new_permissions_they_should(upgraded: Upgraded) -> None:
    old = {r["name"]: set(r["permissions"]) for r in upgraded.before["roles"]}
    gained = {r["name"]: set(r["permissions"]) - old[r["name"]] for r in upgraded.after["roles"]}
    assert gained == {
        "admin": AUTONOMY | NIK,
        "editor": AUTONOMY | {"integrations.nik.use"},
        "reader": set(),
        "analyst": set(),
        "team lead": AUTONOMY | NIK,
    }
    for role in upgraded.after["roles"]:
        assert old[role["name"]] <= set(role["permissions"])
    # The administrator role still holds everything there is.
    admin = upgraded.row("roles", "admin")
    assert set(admin["permissions"]) == set(permissions.ALL_PERMISSIONS)


@pytest.mark.parametrize(
    ("table", "column", "value"),
    [
        ("documents", "folder_id", None),
        ("sessions", "autonomy", False),
        ("sessions", "step_limit", None),
        ("messages", "acknowledged_author_ids", None),
        ("messages", "tools", None),
        ("messages", "limit_reached", None),
        ("messages", "continues_id", None),
        ("messages", "resumed_at", None),
        ("message_contexts", "tools", []),
        ("message_context_items", "step", 1),
        ("notification_preferences", "email", False),
        ("model_settings", "tools", None),
        ("model_settings", "tools_refused", False),
    ],
)
def test_new_columns_of_old_rows(upgraded: Upgraded, table: str, column: str, value: Any) -> None:
    assert column not in upgraded.before[table][0]
    assert [r[column] for r in upgraded.after[table]] == [value] * len(upgraded.after[table])


def test_nothing_new_is_switched_on(upgraded: Upgraded) -> None:
    for table in (
        "folders",
        "integrations",
        "mail_outbox",
        "mail_settings",
        "message_runs",
        "password_recoveries",
        "tool_calls",
        "tool_settings",
        # A user deleted by 0.20.0 has nothing left to give back.
        "user_deletions",
    ):
        assert upgraded.after[table] == [], table


def test_stored_secrets_need_the_same_key(
    upgraded: Upgraded, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = next(r for r in upgraded.after["providers"] if r["id"] == "openai")
    totp = upgraded.row("users", "mia")["totp_secret_encrypted"]
    assert decrypt_api_key("openai", provider["api_key_encrypted"]) == PROVIDER_KEY
    assert security.decrypt_totp_secret(totp) == TOTP_SECRET
    monkeypatch.setattr(get_settings(), "secret_key", SecretStr("another-key-" + "x" * 32))
    with pytest.raises(SecretDecryptionError):
        decrypt_api_key("openai", provider["api_key_encrypted"])
    with pytest.raises(SecretDecryptionError):
        security.decrypt_totp_secret(totp)


# --- the application of today on it ----------------------------------------------------


@pytest.fixture
async def api(upgraded: Upgraded) -> AsyncIterator[AsyncClient]:
    await db.dispose_engine()
    instance_settings.reset()
    live.reset()
    async with AsyncClient(
        transport=ASGITransport(app=create_app()), base_url="http://test"
    ) as client:
        yield client
    await live.shutdown()
    live.reset()
    instance_settings.reset()
    await db.dispose_engine()


async def _login(api: AsyncClient, username: str, password: str = PASSWORD) -> dict[str, str]:
    r = await api.post(f"{API}/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    assert r.json()["state"] == "full"
    return _bearer(r.json()["token"])


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _get(api: AsyncClient, path: str, who: dict[str, str]) -> Any:
    r = await api.get(f"{API}{path}", headers=who)
    assert r.status_code == 200, r.text
    return r.json()


async def _found(api: AsyncClient, who: dict[str, str], query: str, **extra: Any) -> set[str]:
    r = await api.post(f"{API}/search", headers=who, json={"query": query, **extra})
    assert r.status_code == 200, r.text
    return {hit["document_id"] for hit in r.json()["items"]}


async def test_the_old_admin_signs_in_and_reads_a_session(
    api: AsyncClient, upgraded: Upgraded
) -> None:
    ids = upgraded.ids
    ada = await _login(api, "ada")
    listed = await _get(api, "/sessions", ada)
    assert [s["id"] for s in listed["items"]] == [str(ids["of ada"])]
    assert listed["items"][0]["reasoning"] == "high"

    path = f"/sessions/{ids['of ada']}/messages"
    question, answer = (await _get(api, path, ada))["items"]
    assert answer["content"] == "Isolate the host [1]."
    [cited] = answer["citations"]
    assert (cited["document_id"], cited["version"]) == (str(ids["runbook"]), 2)
    assert [a["filename"] for a in question["attachments"]] == ["log.txt"]
    context = await _get(api, f"{path}/{ids['of ada answer']}/context", ada)
    assert context["system_prompt"] == "You are MAGI."
    assert [i["content"] for i in context["items"]] == ["passage of runbook"]


async def test_old_documents_are_found_and_opened(api: AsyncClient, upgraded: Upgraded) -> None:
    ids = upgraded.ids
    ada = await _login(api, "ada")
    assert str(ids["runbook"]) in await _found(api, ada, "quokka containment")
    assert str(ids["runbook"]) in await _found(api, ada, "203.0.113.7")
    assert str(ids["trashed"]) not in await _found(api, ada, "dugong page")
    old = await _get(api, f"/documents/{ids['runbook']}/versions/1", ada)
    assert old["content"].startswith("Draft")
    r = await api.get(f"{API}/documents/{ids['report']}/original", headers=ada)
    assert r.status_code == 200 and r.content == ORIGINAL


async def test_a_personal_document_stays_personal(api: AsyncClient, upgraded: Upgraded) -> None:
    ids = upgraded.ids
    private = str(ids["private"])
    bob = await _login(api, "bob")
    assert private in await _found(api, bob, "axolotl notes")
    for other in ("ada", "cleo", "dan"):
        who = await _login(api, other)
        assert private not in await _found(api, who, "axolotl notes"), other
        r = await api.get(f"{API}/documents/{private}", headers=who)
        assert r.status_code == 404, other
        listed = await _get(api, "/documents?limit=100", who)
        assert private not in {d["id"] for d in listed["items"]}, other
    # Nor through the answer that cites it, in the session Bob shared with Cleo.
    cleo = await _login(api, "cleo")
    path = f"/sessions/{ids['of bob']}/messages"
    for who, seen in ((bob, ["runbook", "private"]), (cleo, ["runbook"])):
        answer = (await _get(api, path, who))["items"][1]
        assert [c["document_id"] for c in answer["citations"]] == [str(ids[d]) for d in seen]


async def test_an_old_private_session_stays_private(api: AsyncClient, upgraded: Upgraded) -> None:
    for other, session in (("ada", "of bob"), ("dan", "of bob"), ("bob", "of ada")):
        r = await api.get(
            f"{API}/sessions/{upgraded.ids[session]}/messages", headers=await _login(api, other)
        )
        assert r.status_code == 404, (other, session)


async def test_the_at_field_of_an_old_collection_holds(
    api: AsyncClient, upgraded: Upgraded
) -> None:
    ada, document = await _login(api, "ada"), str(upgraded.ids["restricted"])
    assert document in await _found(api, ada, "numbat procedure", provider_id="local")
    assert document not in await _found(api, ada, "numbat procedure", provider_id="claude")


async def test_who_could_not_sign_in_still_cannot(api: AsyncClient, upgraded: Upgraded) -> None:
    for username, password in (
        ("ada", "not the old passphrase"),
        ("off", PASSWORD),
        (f"deleted-{upgraded.ids['gone']}", PASSWORD),
    ):
        r = await api.post(f"{API}/auth/login", json={"username": username, "password": password})
        assert r.status_code == 401, username


async def test_the_old_second_factor_is_asked_and_works(api: AsyncClient) -> None:
    r = await api.post(f"{API}/auth/login", json={"username": "mia", "password": PASSWORD})
    assert r.json()["state"] == "mfa_pending"
    pending = _bearer(r.json()["token"])
    assert (await api.get(f"{API}/sessions", headers=pending)).status_code in (401, 403)
    code = security.totp_code_at_step(TOTP_SECRET, security.totp_step(datetime.now(UTC)))
    r = await api.post(f"{API}/auth/mfa/verify", headers=pending, json={"code": code})
    assert r.status_code == 200 and r.json()["state"] == "full"


async def test_old_logins_and_api_keys_go_on(api: AsyncClient, upgraded: Upgraded) -> None:
    for token in (LOGIN_TOKEN, API_KEY):
        listed = await _get(api, "/sessions", _bearer(token))
        assert [s["id"] for s in listed["items"]] == [str(upgraded.ids["of bob"])]
    r = await api.get(f"{API}/sessions", headers=_bearer(REVOKED_KEY))
    assert r.status_code == 401


async def test_settings_stored_by_0_20_apply(api: AsyncClient) -> None:
    await _login(api, "ada")  # any request loads them
    assert instance_settings.effective().max_upload_mb == 77
    assert instance_settings.effective().context_token_budget == 9000


async def test_an_answer_cut_off_by_the_upgrade_is_closed(
    api: AsyncClient, upgraded: Upgraded
) -> None:
    """It has nothing to be resumed from: it ends as interrupted, and is not made again."""
    assert await run_recovery.sweep() == 0
    path = f"/sessions/{upgraded.ids['cut off']}/messages"
    answer = (await _get(api, path, await _login(api, "dan")))["items"][1]
    assert (answer["status"], answer["error_kind"]) == ("error", "interrupted")
    assert answer["content"] == "Half"
