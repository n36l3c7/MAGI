"""OpenAI and Gemini providers through the API: seeding, settings, credentials at rest,
destination changes, health recording, and no secret in any response, audit row or log."""

import json
import logging
from collections.abc import Iterator
from typing import Any

import httpx2
import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar.adapters import gemini, openai_api
from magi.balthasar.models import ProviderRow
from magi.balthasar.provider_config import decrypt_api_key
from magi.balthasar.registry import registry
from magi.casper.models import User
from magi.config import get_settings
from tests.conftest import ClientFor, MakeUser
from tests.helpers import assert_no_secrets, audit_events
from tests.sdk_mock import (
    gemini_chunk,
    gemini_models,
    gemini_stream,
    json_response,
    mock_transport,
    openai_models,
    openai_stream,
)
from tests.service_account import SECRET_MARKER, service_account_json
from tests.sse_driver import parse_sse
from tests.test_adapter_gemini import FakeCredentials

pytestmark = pytest.mark.integration

URL = "/api/v1/providers"
OPENAI_KEY = "sk-openai-THIS-MUST-NOT-LEAK"
SA_EMAIL = "magi@my-project.iam.gserviceaccount.com"


@pytest.fixture(autouse=True)
def fast_gemini_retries(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(gemini, "RETRY_INITIAL_DELAY", 0.001)
    monkeypatch.setattr(gemini, "RETRY_MAX_DELAY", 0.002)
    yield


@pytest.fixture
async def admin(make_user: MakeUser) -> User:
    return await make_user("root", role="admin")


async def row(db: AsyncSession, provider_id: str) -> ProviderRow:
    stmt = (
        select(ProviderRow)
        .where(ProviderRow.id == provider_id)
        .execution_options(populate_existing=True)
    )
    result = (await db.execute(stmt)).scalar_one()
    await db.commit()
    return result


def by_id(payload: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {p["id"]: p for p in payload}


def gemini_ok_handler(request: httpx2.Request) -> httpx2.Response:
    if request.method == "GET":
        return json_response(gemini_models(("gemini-x", "Gemini X", None)))
    return gemini_stream(gemini_chunk("Ciao", finish="STOP", usage={"promptTokenCount": 3}))


# --- seeding -------------------------------------------------------------------------------


async def test_new_providers_are_seeded_disabled_unconfigured_and_in_no_allowed_list(
    admin: User, client_for: ClientFor, db_session: AsyncSession
) -> None:
    c = await client_for(admin)
    providers = by_id((await c.get(URL)).json()["items"])
    for pid in ("openai", "gemini"):
        p = providers[pid]
        assert (p["enabled"], p["configured"], p["key_source"]) == (False, False, None)
        assert p["health"] == {"status": "unknown", "detail": "Disabled", "checked_at": None}
    allowed = (await db_session.execute(text("SELECT allowed_providers FROM collections"))).all()
    assert allowed and all(
        "openai" not in r.allowed_providers and "gemini" not in r.allowed_providers for r in allowed
    )
    # A collection lists its providers explicitly: nothing is added on its behalf.
    created = await c.post(
        "/api/v1/collections", json={"name": "Fresh", "allowed_providers": ["claude"]}
    )
    assert created.status_code == 201
    assert created.json()["allowed_providers"] == ["claude"]


# --- OpenAI ----------------------------------------------------------------------------------


async def test_openai_key_models_test_and_chat(
    admin: User, client_for: ClientFor, db_session: AsyncSession
) -> None:
    seen: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        if request.url.path.endswith("/models"):
            return json_response(openai_models("gpt-4o", "text-embedding-3-small", "whisper-1"))
        return openai_stream(["Ciao", " mondo"])

    async with registry.override_kind(
        "openai", openai_api.factory(mock_transport(handle)), requires_key=True
    ):
        c = await client_for(admin)
        r = await c.patch(f"{URL}/openai", json={"enabled": True, "api_key": OPENAI_KEY})
        assert r.status_code == 200, r.text
        body = r.json()
        assert (body["configured"], body["key_source"], body["credential"]) == (
            True,
            "database",
            "api_key",
        )
        assert body["health"]["status"] == "ok" and body["health"]["checked_at"]
        assert_no_secrets(body, OPENAI_KEY)

        models = await c.get(f"{URL}/openai/models")
        assert [m["id"] for m in models.json()["items"]] == ["gpt-4o"]

        r = await c.patch(f"{URL}/openai", json={"base_url": "https://evil.test/v1"})
        assert r.status_code == 422 and r.json()["detail"]["code"] == "base_url_not_allowed"

        created = await c.post(
            "/api/v1/sessions", json={"title": "t", "provider": "openai", "model": "gpt-4o"}
        )
        assert created.status_code == 201, created.text
        sid = created.json()["id"]
        r = await c.post(f"/api/v1/sessions/{sid}/messages", json={"content": "Hello"})
        events = parse_sse(r.content)
        assert "".join(d["text"] for e, d in events if e == "delta") == "Ciao mondo"
        assert OPENAI_KEY not in r.text
    assert {req.url.host for req in seen} == {"api.openai.com"}
    stored = (await row(db_session, "openai")).api_key_encrypted
    assert stored is not None and OPENAI_KEY not in stored
    assert decrypt_api_key("openai", stored) == OPENAI_KEY
    assert_no_secrets([e.details for e in await audit_events(db_session)], OPENAI_KEY)


async def test_openai_key_from_the_environment(
    admin: User, client_for: ClientFor, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-from-env")
    get_settings.cache_clear()
    try:
        c = await client_for(admin)
        state = by_id((await c.get(URL)).json()["items"])["openai"]
        assert (state["configured"], state["key_source"]) == (True, "environment")
        assert_no_secrets(state, "sk-from-env")
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


# --- Gemini: settings, credentials, destination -----------------------------------------------


async def configure_gemini(c: AsyncClient, **extra: Any) -> Any:
    body = {
        "enabled": True,
        "settings": {"project": "my-project", "location": "europe-west4"},
        "api_key": service_account_json(),
    }
    return await c.patch(f"{URL}/gemini", json=body | extra)


async def test_gemini_service_account_is_validated_encrypted_and_never_returned(
    admin: User, client_for: ClientFor, db_session: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    async with registry.override_kind(
        "gemini",
        gemini.factory(mock_transport(gemini_ok_handler), FakeCredentials()),
        requires_key=True,
    ):
        c = await client_for(admin)
        r = await configure_gemini(c)
        assert r.status_code == 200, r.text
        body = r.json()
        assert (body["configured"], body["key_source"], body["credential"]) == (
            True,
            "database",
            "service_account",
        )
        assert body["settings"] == {"project": "my-project", "location": "europe-west4"}
        assert body["setting_keys"] == ["location", "project", "use_adc"]
        assert body["health"]["status"] == "ok"
        assert_no_secrets(r.json(), SECRET_MARKER, SA_EMAIL, "abc123def456")
        listed = (await c.get(URL)).text
        assert_no_secrets(json.loads(listed), SECRET_MARKER, SA_EMAIL, "abc123def456")

    stored = (await row(db_session, "gemini")).api_key_encrypted
    assert stored is not None
    for fragment in (SECRET_MARKER, SA_EMAIL, "abc123def456", "private_key"):
        assert fragment not in stored  # ciphertext only
    plain = json.loads(decrypt_api_key("gemini", stored))
    assert plain["client_email"] == SA_EMAIL and "client_id" not in plain  # reduced
    events = await audit_events(db_session)
    assert_no_secrets([e.details for e in events], SECRET_MARKER, SA_EMAIL, "abc123def456")
    assert SECRET_MARKER not in caplog.text and SA_EMAIL not in caplog.text
    # No other row holds the secret (grep the whole database dump of text columns).
    dump = (
        await db_session.execute(text("SELECT string_agg(t::text, ' ') FROM providers t"))
    ).scalar_one()
    assert SECRET_MARKER not in dump and SA_EMAIL not in dump


@pytest.mark.parametrize(
    "secret",
    [
        "sk-not-a-service-account",
        json.dumps({"type": "authorized_user", "client_secret": "x"}),
        service_account_json(token_uri="https://evil.test/token"),
        service_account_json(private_key="garbage"),
        service_account_json(padding="x" * 9000),
    ],
)
async def test_invalid_gemini_credentials_are_rejected_without_echo(
    admin: User, client_for: ClientFor, db_session: AsyncSession, secret: str
) -> None:
    r = await (await client_for(admin)).patch(f"{URL}/gemini", json={"api_key": secret})
    assert r.status_code == 422
    assert "evil.test" not in r.text and "garbage" not in r.text and SECRET_MARKER not in r.text
    assert (await row(db_session, "gemini")).api_key_encrypted is None
    assert await audit_events(db_session, "provider.updated") == []


@pytest.mark.parametrize(
    "settings",
    [
        {"base_url": "https://evil.test"},
        {"project": "Not A Project"},
        {"location": "evil.test/x"},
        {"use_adc": "yes"},
        {"strip_reasoning": True},
    ],
)
async def test_gemini_settings_are_a_closed_schema(
    admin: User, client_for: ClientFor, db_session: AsyncSession, settings: dict[str, Any]
) -> None:
    r = await (await client_for(admin)).patch(f"{URL}/gemini", json={"settings": settings})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "invalid_settings"
    assert (await row(db_session, "gemini")).settings == {}


async def test_gemini_needs_project_location_and_credentials_or_adc(
    admin: User, client_for: ClientFor
) -> None:
    c = await client_for(admin)

    async def configured() -> bool:
        return bool(by_id((await c.get(URL)).json()["items"])["gemini"]["configured"])

    await c.patch(f"{URL}/gemini", json={"enabled": True, "api_key": service_account_json()})
    assert not await configured()  # no project or location
    await c.patch(f"{URL}/gemini", json={"settings": {"project": "my-project"}})
    assert not await configured()
    await c.patch(
        f"{URL}/gemini", json={"settings": {"project": "my-project", "location": "us-central1"}}
    )
    assert await configured()
    await c.patch(f"{URL}/gemini", json={"api_key": ""})  # key removed
    assert not await configured()  # ADC is an explicit opt-in
    await c.patch(
        f"{URL}/gemini",
        json={"settings": {"project": "my-project", "location": "us-central1", "use_adc": True}},
    )
    state = by_id((await c.get(URL)).json()["items"])["gemini"]
    assert state["configured"] is True and state["key_source"] is None
    assert state["settings"]["use_adc"] is True


async def test_gemini_project_and_location_may_come_from_the_environment(
    admin: User, client_for: ClientFor, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "env-project")
    monkeypatch.setenv("GOOGLE_CLOUD_LOCATION", "us-central1")
    get_settings.cache_clear()
    try:
        c = await client_for(admin)
        await c.patch(f"{URL}/gemini", json={"settings": {"use_adc": True}})
        assert by_id((await c.get(URL)).json()["items"])["gemini"]["configured"] is True
        # An invalid value from the environment is treated as unset.
        monkeypatch.setenv("GOOGLE_CLOUD_LOCATION", "not valid!")
        get_settings.cache_clear()
        assert by_id((await c.get(URL)).json()["items"])["gemini"]["configured"] is False
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


async def test_gemini_chat_end_to_end(admin: User, client_for: ClientFor) -> None:
    seen: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return gemini_ok_handler(request)

    async with registry.override_kind(
        "gemini",
        gemini.factory(mock_transport(handle), FakeCredentials()),
        requires_key=True,
    ):
        c = await client_for(admin)
        assert (await configure_gemini(c)).status_code == 200
        models = await c.get(f"{URL}/gemini/models")
        assert [m["id"] for m in models.json()["items"]] == ["gemini-x"]
        created = await c.post(
            "/api/v1/sessions", json={"title": "t", "provider": "gemini", "model": "gemini-x"}
        )
        assert created.status_code == 201, created.text
        r = await c.post(
            f"/api/v1/sessions/{created.json()['id']}/messages", json={"content": "Hello"}
        )
        events = parse_sse(r.content)
        assert "".join(d["text"] for e, d in events if e == "delta") == "Ciao"
        assert events[-1][1]["stop_reason"] == "end_turn"
    assert {req.url.host for req in seen} == {"europe-west4-aiplatform.googleapis.com"}


# --- destination changes need collections.manage ------------------------------------------------


async def allow(db: AsyncSession, provider_id: str) -> None:
    await db.execute(
        text("UPDATE collections SET allowed_providers = allowed_providers || :p"),
        {"p": [provider_id]},
    )
    await db.commit()


@pytest.mark.parametrize(
    "moved",
    [{"project": "other-project"}, {"location": "us-central1"}],
)
async def test_moving_project_or_location_of_an_allowed_provider_needs_collections_manage(
    make_user: MakeUser,
    client_for: ClientFor,
    admin: User,
    db_session: AsyncSession,
    moved: dict[str, str],
) -> None:
    keeper = await client_for(await make_user("keeper", permissions=["providers.manage"]))
    boss = await client_for(admin)
    base = {"project": "my-project", "location": "europe-west4"}
    await keeper.patch(f"{URL}/gemini", json={"settings": base})  # not allowed anywhere: free
    await allow(db_session, "gemini")

    r = await keeper.patch(f"{URL}/gemini", json={"settings": base | moved})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "permission_denied"
    assert (await row(db_session, "gemini")).settings == base
    # Other credentials send the documents out as another identity: same permission.
    r = await keeper.patch(f"{URL}/gemini", json={"settings": base | {"use_adc": True}})
    assert r.status_code == 403
    r = await keeper.patch(f"{URL}/gemini", json={"api_key": service_account_json()})
    assert r.status_code == 403
    # What does not move the data stays with providers.manage.
    r = await keeper.patch(f"{URL}/gemini", json={"display_name": "Gemini (EU)"})
    assert r.status_code == 200
    r = await boss.patch(f"{URL}/gemini", json={"settings": base | moved})
    assert r.status_code == 200
    # Project and location are not secret: before and after are recorded.
    (key,) = moved
    events = await audit_events(db_session, "provider.updated")
    assert any(e.details.get(key) == {"before": base[key], "after": moved[key]} for e in events)


# --- health recording and the test endpoint -------------------------------------------------------


async def test_test_endpoint_records_the_result_without_secrets(
    admin: User, client_for: ClientFor, db_session: AsyncSession
) -> None:
    def denied(request: httpx2.Request) -> httpx2.Response:
        return json_response({"error": {"code": 403, "message": "internal-hostname"}}, 403)

    async with registry.override_kind(
        "gemini", gemini.factory(mock_transport(denied), FakeCredentials()), requires_key=True
    ):
        c = await client_for(admin)
        assert (await configure_gemini(c)).status_code == 200
        r = await c.post(f"{URL}/gemini/test")
        assert r.status_code == 200
        out = r.json()
        assert out["status"] == "down" and out["checked_at"]
        assert "internal-hostname" not in r.text and SECRET_MARKER not in r.text
        listed = by_id((await c.get(URL)).json()["items"])["gemini"]["health"]
        assert listed == out | {} and listed["status"] == "down"
    stored = await row(db_session, "gemini")
    assert (stored.health_status, stored.health_checked_at is not None) == ("down", True)
    assert "internal-hostname" not in (stored.health_detail or "")
    events = await audit_events(db_session, "provider.tested")
    assert [e.details for e in events] == [{"status": "down"}]


async def test_a_health_result_does_not_count_as_a_configuration_change(
    admin: User, client_for: ClientFor, db_session: AsyncSession
) -> None:
    async with registry.override_kind(
        "gemini",
        gemini.factory(mock_transport(gemini_ok_handler), FakeCredentials()),
        requires_key=True,
    ):
        c = await client_for(admin)
        await configure_gemini(c)
        before = (await row(db_session, "gemini")).updated_at
        await c.post(f"{URL}/gemini/test")
        assert (await row(db_session, "gemini")).updated_at == before


async def test_reconfiguring_checks_the_new_setup_and_unconfiguring_forgets_the_old_result(
    admin: User, client_for: ClientFor, db_session: AsyncSession
) -> None:
    async with registry.override_kind(
        "gemini",
        gemini.factory(mock_transport(gemini_ok_handler), FakeCredentials()),
        requires_key=True,
    ):
        c = await client_for(admin)
        assert (await configure_gemini(c)).json()["health"]["status"] == "ok"
        r = await c.patch(f"{URL}/gemini", json={"api_key": ""})
        assert r.json()["health"] == {
            "status": "unknown",
            "detail": "Not configured",
            "checked_at": None,
        }
        assert (await row(db_session, "gemini")).health_status is None
