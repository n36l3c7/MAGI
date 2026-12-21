"""Hardening of the provider layer: model ids, credential changes, outbound call limits,
recorded health races, role listing for user managers."""

import asyncio
from typing import Any

import httpx2
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar import health as health_service
from magi.balthasar import model_ids
from magi.balthasar.adapters import gemini
from magi.balthasar.dispatch import dispatch
from magi.balthasar.models import ProviderRow
from magi.balthasar.provider_config import resolve
from magi.balthasar.registry import registry
from magi.balthasar.types import ChatMessage, ChatRequest, ProviderError, ProviderHealth
from magi.casper.models import User
from magi.casper.routes import providers as provider_routes
from magi.db import get_sessionmaker
from magi.melchior.service import validate_provider_ids
from tests.conftest import ClientFor, MakeUser
from tests.helpers import assert_no_secrets, audit_events
from tests.sdk_mock import json_response, mock_transport
from tests.service_account import SECRET_MARKER, service_account_json
from tests.test_adapter_gemini import FakeCredentials
from tests.test_providers_new_kinds import (
    SA_EMAIL,
    URL,
    allow,
    configure_gemini,
    gemini_ok_handler,
    row,
)

pytestmark = pytest.mark.integration

SESSIONS = "/api/v1/sessions"
HOSTILE_IDS = [
    "projects/x/locations/y/endpoints/1",
    "../gemini-x",
    "gemini%2Fx",
    "gemini%2fx",
    "gemini-x/../../y",
    "publishers/google/models/gemini-x",
    "gemini x",
]


def gemini_factory(handler: Any) -> Any:
    return gemini.factory(mock_transport(handler), FakeCredentials())


def broken_list(request: httpx2.Request) -> httpx2.Response:
    return json_response({"error": {"code": 500, "message": "down", "status": "X"}}, 500)


# --- model ids ----------------------------------------------------------------------------------


COMMON_BAD = ["", "a" * 300, "a\nb", "a\x00b", "a b", "../x", "a/../b", "a//b", "a/", "%2e%2e/x"]


@pytest.mark.parametrize("model", COMMON_BAD)
@pytest.mark.parametrize("kind", ["gemini", "claude", "openai", "openai_compatible"])
def test_no_kind_accepts_traversal_or_control_characters(kind: str, model: str) -> None:
    assert not model_ids.is_valid(kind, model)


@pytest.mark.parametrize("model", HOSTILE_IDS)
@pytest.mark.parametrize("kind", ["gemini", "claude", "openai"])
def test_kinds_with_a_url_or_fixed_vocabulary_accept_no_path(kind: str, model: str) -> None:
    assert not model_ids.is_valid(kind, model)


@pytest.mark.parametrize(
    ("kind", "model"),
    [
        ("openai_compatible", "huihui_ai/qwen3:14b"),
        ("openai_compatible", "llama3.1:8b"),
        ("claude", "claude-sonnet-4-5"),
        ("openai", "gpt-4.1-mini"),
        ("gemini", "gemini-2.5-pro"),
    ],
)
def test_legitimate_ids_are_accepted(kind: str, model: str) -> None:
    assert model_ids.is_valid(kind, model)


async def test_gemini_session_with_a_hostile_id_is_refused_even_when_the_list_fails(
    admin_user: User, client_for: ClientFor
) -> None:
    async with registry.override_kind("gemini", gemini_factory(broken_list), requires_key=True):
        c = await client_for(admin_user)
        assert (await configure_gemini(c)).status_code == 200
        for model in HOSTILE_IDS:
            r = await c.post(SESSIONS, json={"title": "t", "provider": "gemini", "model": model})
            assert r.status_code == 422, model
            assert r.json()["detail"]["code"] == "invalid_model", model
        # A clean id with a list that cannot be read: refused, not accepted unchecked.
        r = await c.post(SESSIONS, json={"title": "t", "provider": "gemini", "model": "gemini-x"})
        assert r.status_code == 422 and r.json()["detail"]["code"] == "provider_unavailable"


async def test_gemini_session_patch_checks_the_model_id(
    admin_user: User, client_for: ClientFor
) -> None:
    async with registry.override_kind(
        "gemini", gemini_factory(gemini_ok_handler), requires_key=True
    ):
        c = await client_for(admin_user)
        assert (await configure_gemini(c)).status_code == 200
        r = await c.post(SESSIONS, json={"title": "t", "provider": "gemini", "model": "gemini-x"})
        assert r.status_code == 201, r.text
        sid = r.json()["id"]
        for model in HOSTILE_IDS:
            r = await c.patch(f"{SESSIONS}/{sid}", json={"model": model})
            assert r.status_code == 422, model
        r = await c.patch(f"{SESSIONS}/{sid}", json={"model": "gemini-other"})
        assert r.status_code == 422 and r.json()["detail"]["code"] == "unknown_model"


async def test_local_models_stay_lenient_when_the_list_fails(
    make_user: MakeUser, client_for: ClientFor, fake_provider: Any
) -> None:
    fake_provider.models = None
    c = await client_for(await make_user("owner"))
    body = {"title": "t", "provider": "local"}
    ok = await c.post(SESSIONS, json=body | {"model": "huihui_ai/q:14b"})
    assert ok.status_code == 201
    bad = await c.post(SESSIONS, json=body | {"model": "../x"})
    assert bad.status_code == 422 and bad.json()["detail"]["code"] == "invalid_model"


async def test_dispatch_refuses_a_bad_id_for_every_kind() -> None:
    class Never:
        kind = "gemini"

        def stream(self, request: ChatRequest) -> Any:  # pragma: no cover
            raise AssertionError("must not be reached")

    for kind, model in [("gemini", "projects/a/b"), ("claude", "a/b"), ("openai", "../x")]:
        p = Never()
        p.kind = kind
        request = ChatRequest(model, None, [ChatMessage("user", "q")], 5)
        with pytest.raises(ProviderError) as info:
            async for _ in dispatch(p, kind, request):  # type: ignore[arg-type]
                pass
        assert info.value.kind == "bad_request"


# --- credentials --------------------------------------------------------------------------------


@pytest.fixture
async def admin_user(make_user: MakeUser) -> User:
    return await make_user("root2", role="admin")


async def test_replacing_or_clearing_credentials_of_an_allowed_provider_needs_collections_manage(
    make_user: MakeUser, client_for: ClientFor, admin_user: User, db_session: AsyncSession
) -> None:
    keeper = await client_for(await make_user("keeper2", permissions=["providers.manage"]))
    boss = await client_for(admin_user)
    async with registry.override_kind(
        "gemini", gemini_factory(gemini_ok_handler), requires_key=True
    ):
        # Nobody allows the provider yet: providers.manage alone sets the first key.
        assert (await configure_gemini(keeper)).status_code == 200
        await allow(db_session, "gemini")
        for body in (
            {"api_key": service_account_json()},
            {"api_key": None},
            {"settings": {"project": "my-project", "location": "europe-west4", "use_adc": True}},
        ):
            r = await keeper.patch(f"{URL}/gemini", json=body)
            assert r.status_code == 403, body
            assert r.json()["detail"]["code"] == "permission_denied"
        stored = (await row(db_session, "gemini")).api_key_encrypted
        assert stored is not None
        assert (
            await boss.patch(f"{URL}/gemini", json={"api_key": service_account_json()})
        ).status_code == 200


async def test_switching_to_adc_leaks_nothing_and_clears_the_key(
    admin_user: User, client_for: ClientFor, db_session: AsyncSession
) -> None:
    async with registry.override_kind(
        "gemini", gemini_factory(gemini_ok_handler), requires_key=True
    ):
        c = await client_for(admin_user)
        assert (await configure_gemini(c)).status_code == 200
        r = await c.patch(
            f"{URL}/gemini",
            json={
                "api_key": None,
                "settings": {"project": "my-project", "location": "europe-west4", "use_adc": True},
            },
        )
        assert r.status_code == 200, r.text
        assert_no_secrets(r.json(), SECRET_MARKER, SA_EMAIL, "abc123def456")
        assert r.json()["key_source"] != "database"
    assert (await row(db_session, "gemini")).api_key_encrypted is None
    events = await audit_events(db_session, "provider.updated")
    assert_no_secrets([e.details for e in events], SECRET_MARKER, SA_EMAIL, "abc123def456")
    assert any(e.details.get("use_adc") == {"before": None, "after": True} for e in events)


# --- /test: permissions, cooldown ---------------------------------------------------------------


@pytest.mark.parametrize("permission", ["collections.manage", "audit.read", None])
async def test_only_provider_managers_can_run_the_test_endpoint(
    make_user: MakeUser, client_for: ClientFor, permission: str | None
) -> None:
    user = await make_user("peer2", permissions=[permission]) if permission else None
    c = await client_for(user or await make_user("reader2", role="reader"))
    r = await c.post(f"{URL}/gemini/test")
    assert r.status_code == 403


async def test_testing_the_same_provider_again_too_soon_is_refused_with_the_last_result(
    admin_user: User, client_for: ClientFor, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(provider_routes, "TEST_COOLDOWN_SECONDS", 60.0)
    calls: list[str] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        calls.append(request.url.path)
        return gemini_ok_handler(request)

    async with registry.override_kind("gemini", gemini_factory(handle), requires_key=True):
        c = await client_for(admin_user)
        assert (await configure_gemini(c)).status_code == 200  # runs a check by itself
        first = await c.post(f"{URL}/gemini/test")
        assert first.status_code == 200
        seen = len(calls)
        again = await c.post(f"{URL}/gemini/test")
        assert again.status_code == 429
        detail = again.json()["detail"]
        assert detail["code"] == "too_many_requests"
        assert detail["last"]["status"] == "ok" and detail["last"]["checked_at"]
        assert len(calls) == seen  # nothing was sent to the provider
        # Another provider is not affected.
        other = await c.post(f"{URL}/claude/test")
        assert other.status_code != 429


# --- outbound calls: one at a time, failures remembered -----------------------------------------


async def test_checks_of_one_provider_never_overlap(
    admin_user: User, client_for: ClientFor, db_session: AsyncSession
) -> None:
    running = 0
    peak = 0

    async def slow_health() -> ProviderHealth:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.05)
        running -= 1
        return ProviderHealth("ok", "fine")

    class Slow:
        kind = "gemini"

        async def health(self) -> ProviderHealth:
            return await slow_health()

        async def list_models(self) -> list[Any]:
            return []

        async def aclose(self) -> None:
            return None

    async with registry.override_kind("gemini", lambda _cfg: Slow(), requires_key=True):  # type: ignore[arg-type, return-value]
        c = await client_for(admin_user)
        assert (await configure_gemini(c)).status_code == 200
        config = resolve(await row(db_session, "gemini"))
        peak = 0
        results = await asyncio.gather(*(health_service.run_check(config) for _ in range(5)))
    assert peak == 1 and all(r.status == "ok" for r in results)


async def test_a_failed_model_list_is_remembered_briefly(
    admin_user: User, client_for: ClientFor, db_session: AsyncSession
) -> None:
    calls = 0

    def handle(request: httpx2.Request) -> httpx2.Response:
        nonlocal calls
        calls += 1
        return json_response({"error": {"code": 403, "message": "no", "status": "X"}}, 403)

    async with registry.override_kind("gemini", gemini_factory(handle), requires_key=True):
        c = await client_for(admin_user)
        assert (await configure_gemini(c)).status_code == 200
        calls = 0
        for _ in range(3):
            r = await c.get(f"{URL}/gemini/models")
            assert r.status_code == 502
        assert calls == 1
        registry._failures.clear()
        assert (await c.get(f"{URL}/gemini/models")).status_code == 502
        assert calls == 2


# --- health result of an old configuration ------------------------------------------------------


async def test_a_result_for_an_old_configuration_is_not_recorded(
    admin_user: User, client_for: ClientFor, db_session: AsyncSession
) -> None:
    async with registry.override_kind(
        "gemini", gemini_factory(gemini_ok_handler), requires_key=True
    ):
        c = await client_for(admin_user)
        assert (await configure_gemini(c)).status_code == 200
        old = resolve(await row(db_session, "gemini"))
        # The configuration changes while a check (started on ``old``) is under way.
        assert (await c.patch(f"{URL}/gemini", json={"display_name": "Renamed"})).status_code == 200
        await health_service.clear(db_session, resolve(await row(db_session, "gemini")))
        await db_session.commit()
        await health_service.record(db_session, old, ProviderHealth("down", "stale"))
        await db_session.commit()
        stored = await row(db_session, "gemini")
        assert stored.health_status is None and stored.health_detail is None
        # A result for the current configuration is recorded.
        await health_service.record(db_session, resolve(stored), ProviderHealth("ok", "fresh"))
        await db_session.commit()
        assert (await row(db_session, "gemini")).health_status == "ok"


# --- provider ids in allowed lists serialize with destination changes ---------------------------


async def test_naming_a_provider_waits_for_a_concurrent_change_of_the_provider(
    db_session: AsyncSession,
) -> None:
    maker = get_sessionmaker()
    entered = asyncio.Event()
    release = asyncio.Event()
    order: list[str] = []

    async def mover() -> None:
        async with maker() as db:
            await db.execute(
                select(ProviderRow).where(ProviderRow.id == "gemini").with_for_update()
            )
            entered.set()
            await release.wait()
            order.append("mover commits")
            await db.commit()

    async def namer() -> None:
        await entered.wait()
        async with maker() as db:
            await validate_provider_ids(db, ["gemini"])
            order.append("namer done")
            await db.commit()

    t_mover = asyncio.create_task(mover())
    t_namer = asyncio.create_task(namer())
    await asyncio.sleep(0.3)
    assert order == []  # the namer is blocked behind the row lock
    release.set()
    await asyncio.gather(t_mover, t_namer)
    assert order == ["mover commits", "namer done"]


async def test_a_change_waits_for_a_concurrent_naming_of_the_provider(
    db_session: AsyncSession,
) -> None:
    maker = get_sessionmaker()
    entered = asyncio.Event()
    release = asyncio.Event()
    order: list[str] = []

    async def namer() -> None:
        async with maker() as db:
            await validate_provider_ids(db, ["gemini"])
            entered.set()
            await release.wait()
            order.append("namer commits")
            await db.commit()

    async def mover() -> None:
        await entered.wait()
        async with maker() as db:
            await db.execute(
                select(ProviderRow).where(ProviderRow.id == "gemini").with_for_update()
            )
            order.append("mover got the row")
            await db.commit()

    t_namer = asyncio.create_task(namer())
    t_mover = asyncio.create_task(mover())
    await asyncio.sleep(0.3)
    assert order == []
    release.set()
    await asyncio.gather(t_namer, t_mover)
    assert order == ["namer commits", "mover got the row"]


# --- roles listing for user managers ------------------------------------------------------------


async def test_user_managers_can_list_roles_without_seeing_permissions(
    make_user: MakeUser, client_for: ClientFor
) -> None:
    um = await client_for(await make_user("um", permissions=["users.manage"]))
    r = await um.get("/api/v1/roles")
    assert r.status_code == 200
    items = r.json()["items"]
    assert items and all(set(i) == {"id", "name", "description", "is_system"} for i in items)
    assert {"admin", "reader", "editor"} <= {i["name"] for i in items}
    # Everything else about roles stays with roles.manage.
    assert (
        await um.post("/api/v1/roles", json={"name": "x", "permissions": []})
    ).status_code == 403
    assert (await um.get("/api/v1/permissions")).status_code == 403
    rm = await client_for(await make_user("rm", permissions=["roles.manage"]))
    full = (await rm.get("/api/v1/roles")).json()["items"]
    assert all("permissions" in i and "user_count" in i for i in full)
    nobody = await client_for(await make_user("nb", permissions=["audit.read"]))
    assert (await nobody.get("/api/v1/roles")).status_code == 403
    reader = await client_for(await make_user("rd", role="reader"))
    assert (await reader.get("/api/v1/roles")).status_code == 403
