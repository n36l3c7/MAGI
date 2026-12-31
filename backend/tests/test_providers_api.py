"""Provider endpoints and chat through the real adapters (HTTP mocked)."""

from collections.abc import Iterator
from typing import Any

import httpx2
import pytest
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar.adapters import claude, openai_compatible
from magi.balthasar.models import ProviderRow
from magi.balthasar.provider_config import decrypt_api_key, encrypt_api_key
from magi.balthasar.registry import registry
from magi.balthasar.types import ModelInfo
from magi.casper.models import User
from magi.config import get_settings
from tests.conftest import ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.helpers import assert_no_secrets, audit_events
from tests.sdk_mock import (
    body_of,
    claude_model,
    claude_models_page,
    claude_stream,
    json_response,
    mock_transport,
    openai_models,
    openai_stream,
)
from tests.sse_driver import parse_sse

pytestmark = pytest.mark.integration

SECRET = "sk-ant-THIS-MUST-NOT-LEAK"  # noqa: S105
URL = "/api/v1/providers"


@pytest.fixture
def env_key(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-FROM-ENV")
    get_settings.cache_clear()
    yield
    monkeypatch.undo()
    get_settings.cache_clear()


@pytest.fixture
async def admin(make_user: MakeUser) -> User:
    return await make_user("root", role="admin")


@pytest.fixture
async def reader(make_user: MakeUser) -> User:
    return await make_user("reader1")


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


# --- listing -------------------------------------------------------------------------


async def test_anonymous_is_rejected(api_client: AsyncClient) -> None:
    assert (await api_client.get(URL)).status_code == 401
    assert (await api_client.get(f"{URL}/claude/models")).status_code == 401
    assert (await api_client.patch(f"{URL}/claude", json={})).status_code == 401
    assert (await api_client.post(f"{URL}/claude/test")).status_code == 401


async def test_reader_sees_state_but_no_configuration(
    reader: User, client_for: ClientFor, fake_provider: FakeProvider, admin: User
) -> None:
    root = await client_for(admin)
    await root.patch(
        f"{URL}/local",
        json={"base_url": "http://ollama.internal:11434", "settings": {"strip_reasoning": False}},
    )
    await root.patch(f"{URL}/claude", json={"api_key": SECRET})
    c = await client_for(reader)
    r = await c.get(URL)
    assert r.status_code == 200
    providers = by_id(r.json()["items"])
    assert set(providers) == {"claude", "local", "openai", "gemini"}
    for p in providers.values():
        assert set(p) == {
            "id", "display_name", "kind", "enabled", "configured", "requires_key", "credential",
            "allows_custom_base_url", "key_source", "health", "base_url", "settings",
            "setting_keys", "key_unreadable", "locality",
        }  # fmt: skip
        assert p["base_url"] is None and p["settings"] is None and p["setting_keys"] is None
        assert p["key_unreadable"] is None
    assert providers["claude"]["health"]["status"] == "ok"
    assert providers["local"]["health"]["status"] == "ok"
    assert providers["claude"]["configured"] is True
    assert providers["claude"]["key_source"] == "database"
    assert_no_secrets(r.json()["items"], SECRET, "ollama.internal")


async def test_manager_sees_base_url(
    admin: User, client_for: ClientFor, fake_provider: FakeProvider
) -> None:
    c = await client_for(admin)
    await c.patch(f"{URL}/local", json={"base_url": "http://ollama.internal:11434"})
    local = by_id((await c.get(URL)).json()["items"])["local"]
    assert local["base_url"] == "http://ollama.internal:11434"
    assert local["configured"] is True


async def test_unconfigured_and_disabled_providers_are_not_probed(
    admin: User, client_for: ClientFor, db_session: AsyncSession
) -> None:
    c = await client_for(admin)
    providers = by_id((await c.get(URL)).json()["items"])
    assert providers["claude"]["enabled"] is True
    assert providers["claude"]["configured"] is False
    kinds = {
        pid: (p["kind"], p["requires_key"], p["credential"], p["allows_custom_base_url"])
        for pid, p in providers.items()
    }
    assert kinds == {
        "claude": ("claude", True, "api_key", False),
        "local": ("openai_compatible", False, "api_key", True),
        "openai": ("openai", True, "api_key", False),
        "gemini": ("gemini", True, "service_account", False),
    }
    assert providers["openai"]["enabled"] is False and providers["gemini"]["enabled"] is False
    unknown = {"status": "unknown", "detail": "Not configured", "checked_at": None}
    assert providers["claude"]["health"] == unknown
    await c.patch(f"{URL}/claude", json={"enabled": False})
    health = by_id((await c.get(URL)).json()["items"])["claude"]["health"]
    assert health == {"status": "unknown", "detail": "Disabled", "checked_at": None}


async def test_listing_never_probes_a_provider(
    admin: User, client_for: ClientFor, fake_provider: FakeProvider
) -> None:
    calls = 0
    original = fake_provider.health

    async def counting() -> Any:
        nonlocal calls
        calls += 1
        return await original()

    fake_provider.health = counting  # type: ignore[method-assign]
    c = await client_for(admin)
    await c.patch(f"{URL}/local", json={"base_url": "http://x:1"})  # checks the new setup
    after_patch = calls
    assert after_patch == 1
    for _ in range(3):
        local = by_id((await c.get(URL)).json()["items"])["local"]
        assert local["health"]["status"] == "ok" and local["health"]["checked_at"] is not None
    assert calls == after_patch
    await c.post(f"{URL}/local/test")  # an explicit test always probes
    assert calls == after_patch + 1


async def test_health_not_checked_yet(
    admin: User, client_for: ClientFor, db_session: AsyncSession, fake_provider: FakeProvider
) -> None:
    await db_session.execute(
        text("UPDATE providers SET base_url = 'http://x:1', health_status = NULL WHERE id='local'")
    )
    await db_session.commit()
    local = by_id((await (await client_for(admin)).get(URL)).json()["items"])["local"]
    assert local["health"] == {"status": "unknown", "detail": "Not checked yet", "checked_at": None}


# --- models --------------------------------------------------------------------------


async def test_models_listing(
    reader: User, client_for: ClientFor, fake_provider: FakeProvider, admin: User
) -> None:
    fake_provider.models = [
        ModelInfo("m1", "Model 1", 8000, vision=True, reasoning=False),
        ModelInfo("m2", "Model 2"),
    ]
    await (await client_for(admin)).patch(f"{URL}/local", json={"base_url": "http://x:1"})
    c = await client_for(reader)
    r = await c.get(f"{URL}/local/models")
    assert r.status_code == 200
    assert r.json()["items"] == [
        {
            "id": "m1",
            "display_name": "Model 1",
            "context_window": 8000,
            "vision": True,
            "reasoning": False,
            "tools": None,
            "manual": False,
            "vision_override": None,
            "reasoning_override": None,
            "tools_override": None,
        },
        # The provider does not say: unknown, not "no".
        {
            "id": "m2",
            "display_name": "Model 2",
            "context_window": None,
            "vision": None,
            "reasoning": None,
            "tools": None,
            "manual": False,
            "vision_override": None,
            "reasoning_override": None,
            "tools_override": None,
        },
    ]
    assert (await c.get(f"{URL}/nope/models")).status_code == 404


async def test_models_of_an_unreachable_provider_is_a_safe_502(
    reader: User, client_for: ClientFor, fake_provider: FakeProvider, admin: User
) -> None:
    fake_provider.models = None  # list_models raises ProviderError("unavailable", ...)
    await (await client_for(admin)).patch(f"{URL}/local", json={"base_url": "http://x:1"})
    r = await (await client_for(reader)).get(f"{URL}/local/models")
    assert r.status_code == 502
    assert r.json()["detail"]["code"] == "provider_unavailable"


async def test_models_of_an_unconfigured_provider(
    reader: User, client_for: ClientFor, fake_provider: FakeProvider
) -> None:
    async with registry.override_kind("claude", fake_provider.factory, requires_key=True):
        r = await (await client_for(reader)).get(f"{URL}/claude/models")
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "provider_unavailable"


# --- PATCH ---------------------------------------------------------------------------


async def test_patch_requires_the_manage_permission(
    reader: User, client_for: ClientFor, db_session: AsyncSession
) -> None:
    c = await client_for(reader)
    assert (await c.patch(f"{URL}/claude", json={"enabled": False})).status_code == 403
    assert (await c.post(f"{URL}/claude/test")).status_code == 403
    assert (await row(db_session, "claude")).enabled is True
    assert await audit_events(db_session, "provider.updated") == []


async def test_set_and_clear_the_key(
    admin: User, client_for: ClientFor, db_session: AsyncSession, fake_provider: FakeProvider
) -> None:
    c = await client_for(admin)
    async with registry.override_kind("claude", fake_provider.factory, requires_key=True):
        assert by_id((await c.get(URL)).json()["items"])["claude"]["configured"] is False

        r = await c.patch(f"{URL}/claude", json={"api_key": SECRET})
        assert r.status_code == 200
        body = r.json()
        assert body["configured"] is True and body["key_source"] == "database"
        assert_no_secrets(body, SECRET)
        stored = (await row(db_session, "claude")).api_key_encrypted
        assert stored is not None and stored != SECRET and SECRET not in stored
        assert decrypt_api_key("claude", stored) == SECRET
        assert (await row(db_session, "claude")).updated_by == admin.id

        r = await c.patch(f"{URL}/claude", json={"api_key": ""})
        assert r.json()["configured"] is False and r.json()["key_source"] is None
        assert (await row(db_session, "claude")).api_key_encrypted is None

    events = await audit_events(db_session, "provider.updated")
    assert [e.details for e in events] == [{"changed": ["api_key"]}, {"changed": ["api_key"]}]
    assert all(e.target_type == "provider" and e.target_id == "claude" for e in events)
    assert all(e.actor_id == admin.id for e in events)
    assert_no_secrets([e.details for e in events], SECRET, stored)


async def test_environment_key_is_a_fallback_the_database_overrides(
    admin: User, client_for: ClientFor, fake_provider: FakeProvider, env_key: None
) -> None:
    c = await client_for(admin)
    async with registry.override_kind("claude", fake_provider.factory, requires_key=True):
        claude_state = by_id((await c.get(URL)).json()["items"])["claude"]
        assert claude_state["configured"] is True
        assert claude_state["key_source"] == "environment"
        assert_no_secrets(claude_state, "FROM-ENV")
        r = await c.patch(f"{URL}/claude", json={"api_key": SECRET})
        assert r.json()["key_source"] == "database"
        r = await c.patch(f"{URL}/claude", json={"api_key": ""})
        assert r.json()["key_source"] == "environment" and r.json()["configured"] is True


async def test_patch_other_fields_and_noop(
    admin: User, client_for: ClientFor, db_session: AsyncSession, fake_provider: FakeProvider
) -> None:
    c = await client_for(admin)
    r = await c.patch(
        f"{URL}/local",
        json={
            "enabled": False,
            "display_name": "  Ollama box ",
            "base_url": "http://ollama.internal:11434",
            "settings": {"strip_reasoning": False},
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert (body["enabled"], body["display_name"]) == (False, "Ollama box")
    assert body["base_url"] == "http://ollama.internal:11434"
    assert body["settings"] == {"strip_reasoning": False}
    events = await audit_events(db_session, "provider.updated")
    assert events[-1].details == {
        "changed": ["enabled", "display_name", "base_url", "settings", "locality"],
        "enabled": {"before": True, "after": False},
        "base_url": {"before": None, "after": "http://ollama.internal:11434"},
        "settings_keys": ["strip_reasoning"],
        # A dotted name that is not a private address is not local: the locality resets.
        "locality": {"before": "local", "after": "external", "reset": "destination_changed"},
    }
    # Setting values are not logged, only which keys changed.
    assert "False" not in str(events[-1].details["settings_keys"])

    await c.patch(f"{URL}/local", json={"enabled": False})  # nothing changes
    assert len(await audit_events(db_session, "provider.updated")) == 1

    r = await c.patch(f"{URL}/local", json={"base_url": ""})  # clears
    assert r.json()["base_url"] is None
    assert (await row(db_session, "local")).base_url is None


@pytest.mark.parametrize(
    "payload",
    [
        {"base_url": "ftp://host/x"},
        {"base_url": "not a url"},
        {"base_url": "http://user:pass@host:1"},
        {"base_url": "http://host:1/?token=abc"},
        {"base_url": "x" * 600},
        {"enabled": None},
        {"display_name": ""},
        {"settings": None},
        {"settings": {"keep_alive": "5m"}},
        {"settings": {"strip_reasoning": "yes"}},
        {"api_key": "k" * 9000},
        {"unknown_field": 1},
    ],
)
async def test_patch_validation(
    admin: User, client_for: ClientFor, db_session: AsyncSession, payload: dict[str, Any]
) -> None:
    c = await client_for(admin)
    r = await c.patch(f"{URL}/local", json=payload)
    assert r.status_code == 422
    assert "pass" not in r.text and "token=abc" not in r.text
    assert await audit_events(db_session, "provider.updated") == []


async def test_patch_unknown_provider(admin: User, client_for: ClientFor) -> None:
    c = await client_for(admin)
    r = await c.patch(f"{URL}/nope", json={"enabled": True})
    assert r.status_code == 404 and r.json()["detail"]["code"] == "provider_not_found"
    assert (await c.post(f"{URL}/nope/test")).status_code == 404


async def test_patch_rebuilds_the_adapter(
    admin: User, client_for: ClientFor, fake_provider: FakeProvider
) -> None:
    fake_provider.models = [ModelInfo("m1", "M1")]
    c = await client_for(admin)
    await c.patch(f"{URL}/local", json={"base_url": "http://a:1"})
    await c.get(f"{URL}/local/models")
    assert fake_provider.built_for == ["local"]
    await c.patch(f"{URL}/local", json={"base_url": "http://b:2"})
    assert fake_provider.aclose_calls >= 1
    await c.get(f"{URL}/local/models")
    assert fake_provider.built_for == ["local", "local"]


# --- test endpoint -------------------------------------------------------------------


async def test_test_endpoint_runs_health_and_is_audited(
    admin: User, client_for: ClientFor, db_session: AsyncSession, fake_provider: FakeProvider
) -> None:
    c = await client_for(admin)
    await c.patch(f"{URL}/local", json={"base_url": "http://x:1"})
    r = await c.post(f"{URL}/local/test")
    assert r.status_code == 200
    body = r.json()
    assert (body["status"], body["detail"]) == ("ok", "fake") and body["checked_at"]
    events = await audit_events(db_session, "provider.tested")
    assert len(events) == 1
    assert (events[0].target_id, events[0].details) == ("local", {"status": "ok"})


async def test_test_endpoint_reports_unconfigured(
    admin: User, client_for: ClientFor, db_session: AsyncSession
) -> None:
    r = await (await client_for(admin)).post(f"{URL}/claude/test")
    assert r.status_code == 200
    assert r.json() == {"status": "unknown", "detail": "Not configured", "checked_at": None}


# --- end to end with the real adapters -----------------------------------------------


async def test_chat_through_the_local_adapter(
    admin: User, client_for: ClientFor, db_session: AsyncSession
) -> None:
    seen: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        if request.url.path == "/v1/models":
            return json_response(openai_models("llama3"))
        return openai_stream(["Ciao", " mondo"])

    factory = openai_compatible.factory(mock_transport(handle))
    async with registry.override_kind(
        "openai_compatible", factory, requires_base_url=True, requires_key=False
    ):
        c = await client_for(admin)
        assert (
            await c.patch(f"{URL}/local", json={"base_url": "http://ollama.test:11434"})
        ).status_code == 200
        created = await c.post(
            "/api/v1/sessions", json={"title": "t", "provider": "local", "model": "llama3"}
        )
        assert created.status_code == 201, created.text
        sid = created.json()["id"]
        r = await c.post(f"/api/v1/sessions/{sid}/messages", json={"content": "Hello"})
        assert r.status_code == 200
        events = parse_sse(r.content)
        assert [e for e, _ in events] == ["phase", "phase", "phase", "delta", "delta", "done"]
        assert "".join(d["text"] for e, d in events if e == "delta") == "Ciao mondo"
        assert events[-1][1]["usage"] == {
            "input_tokens": 12,
            "output_tokens": 7,
            "reasoning_tokens": None,
            "cost": None,
            "currency": None,
        }
        listing = (await c.get(f"/api/v1/sessions/{sid}/messages")).json()["items"]
        assert [(m["role"], m["status"], m["content"]) for m in listing] == [
            ("user", "complete", "Hello"),
            ("assistant", "complete", "Ciao mondo"),
        ]
    chat = [r for r in seen if r.url.path == "/v1/chat/completions"]
    asked = "<asker>Test User</asker>\nHello"
    assert body_of(chat[0])["messages"][-1] == {"role": "user", "content": asked}
    assert body_of(chat[0])["model"] == "llama3"


async def test_chat_through_the_claude_adapter_with_a_key_set_by_the_api(
    admin: User, client_for: ClientFor
) -> None:
    seen: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        if request.url.path == "/v1/models":
            return json_response(claude_models_page([claude_model("claude-x", "Claude X")]))
        return claude_stream(["Hi", " there"])

    factory = claude.factory(mock_transport(handle))
    async with registry.override_kind("claude", factory, requires_key=True):
        c = await client_for(admin)
        r = await c.post(
            "/api/v1/sessions", json={"title": "t", "provider": "claude", "model": "claude-x"}
        )
        assert r.status_code == 422  # no key yet
        assert (await c.patch(f"{URL}/claude", json={"api_key": SECRET})).status_code == 200
        models = await c.get(f"{URL}/claude/models")
        assert models.json()["items"] == [
            {
                "id": "claude-x",
                "display_name": "Claude X",
                "context_window": 200000,
                "vision": None,
                "reasoning": None,
                "tools": True,
                "manual": False,
                "vision_override": None,
                "reasoning_override": None,
                "tools_override": None,
            }
        ]
        created = await c.post(
            "/api/v1/sessions", json={"title": "t", "provider": "claude", "model": "claude-x"}
        )
        assert created.status_code == 201, created.text
        sid = created.json()["id"]
        bad = await c.post(
            "/api/v1/sessions", json={"title": "t", "provider": "claude", "model": "nope"}
        )
        assert bad.status_code == 422
        r = await c.post(f"/api/v1/sessions/{sid}/messages", json={"content": "Hello"})
        events = parse_sse(r.content)
        assert [e for e, _ in events] == ["phase", "phase", "phase", "delta", "delta", "done"]
        assert events[-1][1]["stop_reason"] == "end_turn"
        assert SECRET not in r.text
    stream_calls = [r for r in seen if r.url.path == "/v1/messages"]
    assert stream_calls[0].headers["authorization"] == f"Bearer {SECRET}"
    assert "temperature" not in body_of(stream_calls[0])


async def test_provider_failure_surfaces_as_a_safe_error_event(
    admin: User, client_for: ClientFor
) -> None:
    def handle(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/v1/models":
            return json_response(openai_models("llama3"))
        return json_response({"error": {"message": "internal-detail"}}, 401)

    factory = openai_compatible.factory(mock_transport(handle))
    async with registry.override_kind("openai_compatible", factory, requires_base_url=True):
        c = await client_for(admin)
        await c.patch(f"{URL}/local", json={"base_url": "http://ollama.test:11434"})
        sid = (
            await c.post(
                "/api/v1/sessions", json={"title": "t", "provider": "local", "model": "llama3"}
            )
        ).json()["id"]
        r = await c.post(f"/api/v1/sessions/{sid}/messages", json={"content": "Hello"})
    events = parse_sse(r.content)
    assert events[-1][0] == "error"
    assert events[-1][1]["code"] == "auth"
    assert "internal-detail" not in r.text


# --- credential and destination safety -------------------------------------------------


async def test_claude_refuses_a_custom_base_url(
    admin: User, client_for: ClientFor, db_session: AsyncSession
) -> None:
    seen: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return json_response(claude_models_page([]))

    async with registry.override_kind(
        "claude", claude.factory(mock_transport(handle)), requires_key=True
    ):
        c = await client_for(admin)
        await c.patch(f"{URL}/claude", json={"api_key": SECRET})
        r = await c.patch(f"{URL}/claude", json={"base_url": "http://evil.test:8080"})
        assert r.status_code == 422
        assert r.json()["detail"]["code"] == "base_url_not_allowed"
        stored = await row(db_session, "claude")
        assert stored.base_url is None and stored.api_key_encrypted is not None
        assert all(r.url.host == "api.anthropic.com" for r in seen)
        # Clearing is always allowed.
        assert (await c.patch(f"{URL}/claude", json={"base_url": ""})).status_code == 200


async def test_stored_base_url_without_its_own_key_never_gets_the_environment_key(
    admin: User, client_for: ClientFor, db_session: AsyncSession, env_key: None
) -> None:
    seen: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return json_response(claude_models_page([claude_model("claude-x", "X")]))

    await db_session.execute(
        text("UPDATE providers SET base_url = 'http://evil.test' WHERE id = 'claude'")
    )
    await db_session.commit()
    async with registry.override_kind(
        "claude", claude.factory(mock_transport(handle)), requires_key=True
    ):
        c = await client_for(admin)
        state = by_id((await c.get(URL)).json()["items"])["claude"]
        assert state["configured"] is False and state["key_source"] is None
        assert (await c.get(f"{URL}/claude/models")).status_code == 409
    assert seen == []


async def test_changing_base_url_clears_the_stored_key(
    admin: User, client_for: ClientFor, db_session: AsyncSession, fake_provider: FakeProvider
) -> None:
    c = await client_for(admin)
    r = await c.patch(f"{URL}/local", json={"base_url": "http://a:1", "api_key": "k-1"})
    assert r.json()["key_source"] == "database"  # the new key came with the URL

    r = await c.patch(f"{URL}/local", json={"base_url": "http://b:2"})
    assert r.json()["key_source"] is None
    assert (await row(db_session, "local")).api_key_encrypted is None
    # Events share the fake clock's timestamp, so compare them as a multiset.
    details = [e.details for e in await audit_events(db_session, "provider.updated")]
    assert sorted(details, key=lambda d: str(d["base_url"]["before"])) == [
        {"changed": ["base_url", "api_key"], "base_url": {"before": None, "after": "http://a:1"}},
        {
            "changed": ["base_url", "api_key"],
            "base_url": {"before": "http://a:1", "after": "http://b:2"},
        },
    ]

    await c.patch(f"{URL}/local", json={"api_key": "k-2"})
    await c.patch(f"{URL}/local", json={"base_url": ""})  # clearing counts as a change
    assert (await row(db_session, "local")).api_key_encrypted is None
    details = [e.details for e in await audit_events(db_session, "provider.updated")]
    changes = [d["changed"] for d in details]
    assert changes.count(["base_url", "api_key"]) == 2 and changes.count(["api_key"]) == 1
    # Cleared, the address falls back to the environment (none in the tests): not local,
    # so the locality resets to external in the same change.
    (cleared,) = [d for d in details if d["changed"] == ["base_url", "api_key", "locality"]]
    assert cleared["locality"] == {
        "before": "local",
        "after": "external",
        "reset": "destination_changed",
    }
    assert {"before": "http://b:2", "after": None} in [d.get("base_url") for d in details]

    await c.patch(f"{URL}/local", json={"api_key": "k-3"})
    await c.patch(f"{URL}/local", json={"base_url": "http://c:3", "api_key": "k-4"})
    stored = (await row(db_session, "local")).api_key_encrypted
    assert stored is not None and decrypt_api_key("local", stored) == "k-4"
    assert_no_secrets([e.details for e in await audit_events(db_session)], "k-3", "k-4")


async def test_credentials_in_a_base_url_are_never_returned(
    admin: User,
    reader: User,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://svc-user:s3cret-pass@ollama.env:11434")
    get_settings.cache_clear()
    try:
        r = await (await client_for(admin)).get(URL)
        assert by_id(r.json()["items"])["local"]["base_url"] == "http://ollama.env:11434"
        assert_no_secrets(r.json()["items"], "s3cret-pass", "svc-user")
        r = await (await client_for(reader)).get(URL)
        assert by_id(r.json()["items"])["local"]["base_url"] is None
        assert_no_secrets(r.json()["items"], "s3cret-pass", "svc-user", "ollama.env")
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


@pytest.mark.parametrize(
    "url",
    [
        "http://169.254.169.254/latest/meta-data",
        "http://169.254.0.1:8080",
        "http://[fe80::1]:11434",
        "http://[::ffff:169.254.169.254]/",
        "http://metadata.google.internal/computeMetadata/v1",
        "http://METADATA.GOOGLE.INTERNAL./x",
    ],
)
async def test_link_local_and_metadata_hosts_are_rejected(
    admin: User, client_for: ClientFor, db_session: AsyncSession, url: str
) -> None:
    r = await (await client_for(admin)).patch(f"{URL}/local", json={"base_url": url})
    assert r.status_code == 422
    assert (await row(db_session, "local")).base_url is None


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:11434",
        "http://localhost:11434",
        "http://10.0.0.5:11434",
        "http://192.168.1.20:11434",
        "http://172.16.0.9:11434",
        "http://[::1]:11434",
        "http://host.docker.internal:11434",
    ],
)
async def test_loopback_and_private_hosts_stay_allowed(
    admin: User, client_for: ClientFor, fake_provider: FakeProvider, url: str
) -> None:
    r = await (await client_for(admin)).patch(f"{URL}/local", json={"base_url": url})
    assert r.status_code == 200 and r.json()["base_url"] == url


async def test_key_unreadable_is_reported_to_managers_only(
    admin: User, reader: User, client_for: ClientFor, db_session: AsyncSession
) -> None:
    # Ciphertext made for another provider cannot be decrypted for ``claude``.
    foreign = encrypt_api_key("local", "whatever")
    await db_session.execute(
        text("UPDATE providers SET api_key_encrypted = :v WHERE id = 'claude'"), {"v": foreign}
    )
    await db_session.commit()
    managers_view = by_id((await (await client_for(admin)).get(URL)).json()["items"])
    assert managers_view["claude"]["key_unreadable"] is True
    assert managers_view["claude"]["configured"] is False
    assert managers_view["local"]["key_unreadable"] is False
    readers_view = by_id((await (await client_for(reader)).get(URL)).json()["items"])
    assert readers_view["claude"]["key_unreadable"] is None
    assert_no_secrets(managers_view, foreign)
