"""``GET /status``: verdict logic, disclosure by permission, no personal-document leak,
caching, and no provider call while serving a request."""

import re
from collections.abc import Iterator
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi import status as system_status
from magi.balthasar import health as health_service
from magi.balthasar.types import ProviderHealth
from magi.casper.models import LoginState
from magi.config import get_settings
from tests.conftest import AuthHeaders, ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.helpers import assert_no_secrets
from tests.test_search import make_doc

pytestmark = pytest.mark.integration

URL = "/api/v1/status"
API = "/api/v1"


@pytest.fixture(autouse=True)
def fresh_cache() -> Iterator[None]:
    system_status.reset_cache()
    yield
    system_status.reset_cache()


@pytest.fixture
async def boss(make_user: MakeUser, client_for: ClientFor, fake_embedder: Any) -> AsyncClient:
    return await client_for(await make_user("boss", role="admin"))


@pytest.fixture
async def alice(make_user: MakeUser, client_for: ClientFor, fake_embedder: Any) -> AsyncClient:
    return await client_for(await make_user("alice", role="editor"))


@pytest.fixture
async def reader(make_user: MakeUser, client_for: ClientFor) -> AsyncClient:
    return await client_for(await make_user("reader1"))


async def get(c: AsyncClient) -> dict[str, Any]:
    r = await c.get(URL)
    assert r.status_code == 200, r.text
    return dict(r.json())


async def usable(
    db: AsyncSession, provider_id: str = "local", *, status: str | None = "ok"
) -> None:
    """Make a provider enabled and configured, with a recorded health result."""
    await db.execute(
        text(
            "UPDATE providers SET enabled = true, base_url = 'http://x:1', health_status = :s, "
            "health_detail = '', health_checked_at = now() WHERE id = :id"
        ),
        {"s": status, "id": provider_id},
    )
    await db.commit()


# --- access ----------------------------------------------------------------


async def test_anonymous_is_rejected(api_client: AsyncClient) -> None:
    assert (await api_client.get(URL)).status_code == 401


async def test_a_session_still_in_mfa_or_restricted_is_refused(
    make_user: MakeUser, app: Any, auth_headers: AuthHeaders
) -> None:
    from httpx import ASGITransport

    user = await make_user("pending")
    headers = await auth_headers(user, LoginState.MFA_PENDING)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        assert (await c.get(URL, headers=headers)).status_code == 403


async def test_everybody_gets_modules_and_labels_but_no_details(
    reader: AsyncClient, db_session: AsyncSession
) -> None:
    await usable(db_session)
    body = await get(reader)
    assert set(body) == {
        "verdict", "critical", "checked_at", "detailed", "casper", "melchior", "balthasar",
        "instance_id", "processes", "live_connections",
    }  # fmt: skip
    assert body["instance_id"] is body["processes"] is body["live_connections"] is None
    assert body["detailed"] is False
    for name in ("casper", "melchior", "balthasar"):
        module = body[name]
        assert set(module) == {"status", "label", "details"}
        assert module["details"] is None and module["label"]
        assert not re.search(r"\d", module["label"]), "labels carry no counts"
    assert body["verdict"] == "operational" and body["critical"] is False
    assert_no_secrets(body, "claude", "local", "http://x:1", "alembic", "0012")


@pytest.mark.parametrize("permission", ["providers.manage", "settings.manage"])
async def test_either_permission_unlocks_the_details(
    make_user: MakeUser, client_for: ClientFor, permission: str, db_session: AsyncSession
) -> None:
    await usable(db_session)
    c = await client_for(await make_user(permissions=["sessions.use", permission]))
    body = await get(c)
    assert body["detailed"] is True
    assert body["casper"]["details"]["database"] == "ok"
    assert [p["id"] for p in body["balthasar"]["details"]["providers"]] == ["claude", "local"]


async def test_other_permissions_do_not(make_user: MakeUser, client_for: ClientFor) -> None:
    c = await client_for(
        await make_user(permissions=["sessions.use", "users.manage", "audit.read", "roles.manage"])
    )
    assert (await get(c))["detailed"] is False


async def test_any_member_with_at_least_one_permission_may_read_it(
    make_user: MakeUser, client_for: ClientFor
) -> None:
    only_reading = await client_for(await make_user(permissions=["documents.read_shared"]))
    assert (await only_reading.get(URL)).status_code == 200
    nothing = await client_for(await make_user(permissions=[]))
    assert (await nothing.get(URL)).status_code == 403


# --- the three modules ----------------------------------------------------------------


async def test_detail_shape(boss: AsyncClient, db_session: AsyncSession) -> None:
    await usable(db_session)
    body = await get(boss)
    casper = body["casper"]["details"]
    assert casper["migrations"]["up_to_date"] is True
    assert casper["migrations"]["current"] == casper["migrations"]["head"] == "0037"
    melchior = body["melchior"]["details"]
    assert melchior["embedding"]["state"] == "loaded"
    assert melchior["indexer"] == {"enabled": False, "alive": False}
    assert melchior["queue"] == {"pending": 0, "indexing": 0, "oldest_pending_age_seconds": None}
    assert melchior["documents"] == {"total": 0, "ready": 0, "error": 0}
    assert melchior["scope"] == "shared_and_own"
    # Seeded ``claude`` is enabled but has no key; ``openai`` and ``gemini`` are off.
    claude, provider = body["balthasar"]["details"]["providers"]
    assert (claude["id"], claude["status"]) == ("claude", "unconfigured")
    assert set(provider) == {
        "id", "display_name", "kind", "configured", "status", "detail", "checked_at",
    }  # fmt: skip
    assert provider["status"] == "ok"


async def test_schema_behind_the_code_is_degraded(
    boss: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await usable(db_session)
    monkeypatch.setattr(system_status, "_head_cache", ["9999"])
    body = await get(boss)
    assert body["casper"]["status"] == "degraded" and body["verdict"] == "degraded"
    assert body["casper"]["details"]["migrations"]["up_to_date"] is False


async def test_no_usable_provider_is_down_and_critical(
    reader: AsyncClient, db_session: AsyncSession
) -> None:
    body = await get(reader)  # nothing is configured in a fresh instance
    assert body["balthasar"]["status"] == "down" and body["critical"] is True
    assert body["verdict"] == "down"
    assert body["casper"]["status"] == "operational"


async def test_provider_health_drives_balthasar(
    boss: AsyncClient, db_session: AsyncSession
) -> None:
    await usable(db_session, "local", status="ok")
    assert (await get(boss))["balthasar"]["status"] == "operational"

    await usable(db_session, "claude", status="down")  # enabled, configured, not answering
    await db_session.execute(
        text(
            "UPDATE providers SET api_key_encrypted = NULL, base_url = 'http://y:1' "
            "WHERE id = 'claude'"
        )
    )  # claude cannot take a base url; keep it configured through the registry instead
    await db_session.commit()
    # Claude needs a key: store one through the API so it counts as configured.
    r = await boss.patch(f"{API}/providers/claude", json={"api_key": "sk-ant-x"})
    assert r.status_code == 200
    await db_session.execute(
        text(
            "UPDATE providers SET health_status = 'down', health_checked_at = now() "
            "WHERE id = 'claude'"
        )
    )
    await db_session.commit()
    body = await get(boss)
    assert body["balthasar"]["status"] == "degraded" and body["critical"] is False
    assert "Some" in body["balthasar"]["label"]

    await usable(db_session, "local", status="down")
    body = await get(boss)
    assert body["balthasar"]["status"] == "down" and body["critical"] is True
    states = {p["id"]: p["status"] for p in body["balthasar"]["details"]["providers"]}
    assert states == {"claude": "down", "local": "down"}


async def test_disabled_and_unconfigured_providers_do_not_degrade(
    boss: AsyncClient, db_session: AsyncSession
) -> None:
    await usable(db_session, "local")
    await db_session.execute(text("UPDATE providers SET enabled = true WHERE id = 'openai'"))
    await db_session.commit()  # enabled but no key
    body = await get(boss)
    assert body["balthasar"]["status"] == "operational"
    states = {p["id"]: p["status"] for p in body["balthasar"]["details"]["providers"]}
    assert states == {"claude": "unconfigured", "local": "ok", "openai": "unconfigured"}


async def test_a_provider_never_checked_is_not_counted_as_failing(
    boss: AsyncClient, db_session: AsyncSession
) -> None:
    await usable(db_session, "local", status=None)
    body = await get(boss)
    assert body["balthasar"]["status"] == "operational"
    states = {p["id"]: p["status"] for p in body["balthasar"]["details"]["providers"]}
    assert states["local"] == "unknown"


async def test_the_embedding_model_must_match_the_index(
    reader: AsyncClient, boss: AsyncClient, db_session: AsyncSession
) -> None:
    await usable(db_session)
    await db_session.execute(
        text(
            "INSERT INTO instance_settings (key, value) VALUES "
            '(\'embedding_model\', \'{"name": "other/model", "dimension": 768}\')'
        )
    )
    await db_session.commit()
    body = await get(reader)
    assert body["melchior"]["status"] == "down" and body["critical"] is True
    assert "index was built with" in body["melchior"]["label"]
    assert body["verdict"] == "down"
    detail = (await get(boss))["melchior"]["details"]["embedding"]
    assert detail["state"] == "mismatch" and detail["recorded_model"] == "other/model"


async def test_failed_and_waiting_shared_documents_degrade_melchior(
    alice: AsyncClient, reader: AsyncClient, db_session: AsyncSession
) -> None:
    await usable(db_session)
    general = (await db_session.execute(text("SELECT id FROM collections LIMIT 1"))).scalar_one()
    did = await make_doc(alice, str(general), "x", index=False, visibility="shared")
    # Created documents wait to be indexed, and nobody indexes in this process.
    body = await get(reader)
    assert body["melchior"]["status"] == "degraded"
    assert "switched off" in body["melchior"]["label"]

    await db_session.execute(
        text("UPDATE documents SET index_status = 'error' WHERE id = :id"), {"id": did}
    )
    await db_session.commit()
    body = await get(reader)
    assert body["melchior"]["status"] == "degraded"
    assert "could not be indexed" in body["melchior"]["label"]
    assert not re.search(r"\d", body["melchior"]["label"])


async def test_old_pending_documents_mean_indexing_is_falling_behind(
    alice: AsyncClient,
    reader: AsyncClient,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from magi.melchior import indexer

    class Alive:
        def is_alive(self) -> bool:
            return True

        def heartbeat_age(self) -> float:
            return 1.0

    monkeypatch.setattr(indexer, "current_worker", lambda: Alive())
    monkeypatch.setenv("MAGI_INDEXER_ENABLED", "true")
    get_settings.cache_clear()
    try:
        await usable(db_session)
        general = (
            await db_session.execute(text("SELECT id FROM collections LIMIT 1"))
        ).scalar_one()
        did = await make_doc(alice, str(general), "x", index=False, visibility="shared")
        assert (await get(reader))["melchior"]["status"] == "operational"
        await db_session.execute(
            text("UPDATE documents SET updated_at = now() - interval '2 hours' WHERE id = :id"),
            {"id": did},
        )
        await db_session.commit()
        body = await get(reader)
        assert body["melchior"]["status"] == "degraded"
        assert "falling behind" in body["melchior"]["label"]
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


async def test_a_dead_indexer_is_reported(
    reader: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await usable(db_session)
    monkeypatch.setenv("MAGI_INDEXER_ENABLED", "true")
    get_settings.cache_clear()
    try:
        body = await get(reader)  # enabled, but no worker runs in this process
        assert body["melchior"]["status"] == "degraded"
        assert body["melchior"]["label"] == "The indexer is not running"
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


async def test_worker_liveness_follows_its_heartbeat() -> None:
    import asyncio

    from magi.melchior.indexer import IndexerWorker

    worker = IndexerWorker(poll_seconds=0.05)
    assert worker.is_alive() is False and worker.heartbeat_age() is None
    worker.start()
    try:
        await asyncio.sleep(0.01)
        assert worker.is_alive() is True and worker.heartbeat_age() is not None
        worker._last_beat = worker._last_beat - 10_000 if worker._last_beat else 0
        assert worker.is_alive() is False  # no sign of life for far too long
        worker._busy = True
        assert worker.is_alive() is True  # a long job is alive by definition
    finally:
        worker._busy = False
        await worker.stop()
    assert worker.is_alive() is False


# --- personal documents ----------------------------------------------------------------


async def test_personal_documents_of_others_are_neither_counted_nor_felt(
    alice: AsyncClient, boss: AsyncClient, db_session: AsyncSession, make_user: MakeUser
) -> None:
    await usable(db_session)
    general = str(
        (await db_session.execute(text("SELECT id FROM collections LIMIT 1"))).scalar_one()
    )
    shared = await make_doc(alice, general, "shared text", visibility="shared")
    personal = await make_doc(alice, general, "private text", visibility="personal")
    base = await get(boss)
    assert base["melchior"]["details"]["documents"] == {"total": 1, "ready": 1, "error": 0}

    # Alice's personal document fails and waits: the admin sees no trace of it.
    await db_session.execute(
        text("UPDATE documents SET index_status = 'error' WHERE id = :id"), {"id": personal}
    )
    await db_session.commit()
    after = await get(boss)
    assert after["melchior"]["status"] == "operational"
    assert after["melchior"]["details"]["documents"] == {"total": 1, "ready": 1, "error": 0}
    assert after["melchior"]["label"] == base["melchior"]["label"]
    assert personal not in str(after) and "private text" not in str(after)

    # Her shared one failing is instance-wide news.
    await db_session.execute(
        text("UPDATE documents SET index_status = 'error' WHERE id = :id"), {"id": shared}
    )
    await db_session.commit()
    assert (await get(boss))["melchior"]["status"] == "degraded"
    assert (await get(boss))["melchior"]["details"]["documents"]["error"] == 1


async def test_a_privileged_author_counts_their_own_personal_documents(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, fake_embedder: Any
) -> None:
    await usable(db_session)
    c = await client_for(
        await make_user(
            permissions=["sessions.use", "providers.manage", "documents.write_own",
                         "documents.read_shared"]
        )
    )  # fmt: skip
    general = str(
        (await db_session.execute(text("SELECT id FROM collections LIMIT 1"))).scalar_one()
    )
    await make_doc(c, general, "mine", visibility="personal")
    assert (await get(c))["melchior"]["details"]["documents"]["total"] == 1


# --- caching and no provider calls ----------------------------------------------------------------


async def test_the_answer_is_cached_for_a_few_seconds(
    boss: AsyncClient, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MAGI_STATUS_CACHE_SECONDS", "60")
    get_settings.cache_clear()

    # The free space of the disk is measured for every request, and moves on a busy machine.
    async def disk() -> dict[str, int]:
        return {"total_bytes": 100, "free_bytes": 50}

    monkeypatch.setattr(system_status, "data_disk", disk)
    try:
        await usable(db_session, status="ok")
        first = await get(boss)
        await db_session.execute(text("UPDATE providers SET health_status = 'down'"))
        await db_session.commit()
        assert await get(boss) == first  # same snapshot, same timestamp
        system_status.reset_cache()
        assert (await get(boss))["balthasar"]["status"] == "down"
    finally:
        monkeypatch.undo()
        get_settings.cache_clear()


async def test_serving_the_status_never_calls_a_provider(
    boss: AsyncClient, reader: AsyncClient, db_session: AsyncSession, fake_provider: FakeProvider
) -> None:
    calls = 0
    original = fake_provider.health

    async def counting() -> Any:
        nonlocal calls
        calls += 1
        return await original()

    fake_provider.health = counting  # type: ignore[method-assign]
    await usable(db_session)
    for c in (boss, reader, boss):
        await get(c)
    assert calls == 0


# --- the background refresh ----------------------------------------------------------------


async def test_refresh_all_checks_only_usable_providers_and_records(
    db_session: AsyncSession, fake_provider: FakeProvider
) -> None:
    await db_session.execute(
        text("UPDATE providers SET base_url = 'http://x:1' WHERE id = 'local'")
    )
    await db_session.commit()
    fake_provider.models = []
    # The fake provider needs no key, so claude and local count; openai and gemini are off.
    assert await health_service.refresh_all() == 2
    row = (
        await db_session.execute(
            text("SELECT id, health_status, health_checked_at FROM providers ORDER BY id")
        )
    ).all()
    recorded = {r.id: (r.health_status, r.health_checked_at is not None) for r in row}
    assert recorded["local"] == ("ok", True)
    assert recorded["claude"] == ("ok", True)
    assert recorded["openai"] == (None, False) and recorded["gemini"] == (None, False)


async def test_a_failing_provider_is_recorded_as_down(
    db_session: AsyncSession, fake_provider: FakeProvider
) -> None:
    async def failing() -> ProviderHealth:
        return ProviderHealth("down", "The provider rejected the credentials")

    fake_provider.health = failing  # type: ignore[method-assign]
    await db_session.execute(text("UPDATE providers SET base_url = 'http://x:1' WHERE id='local'"))
    await db_session.commit()
    await health_service.refresh_all()
    row = (
        await db_session.execute(
            text("SELECT health_status, health_detail FROM providers WHERE id = 'local'")
        )
    ).one()
    assert tuple(row) == ("down", "The provider rejected the credentials")


async def test_the_monitor_runs_and_stops(
    db_session: AsyncSession, fake_provider: FakeProvider
) -> None:
    import asyncio

    await db_session.execute(text("UPDATE providers SET base_url = 'http://x:1' WHERE id='local'"))
    await db_session.commit()
    monitor = health_service.HealthMonitor(interval=0.05)
    monitor.start()
    try:
        for _ in range(100):
            await asyncio.sleep(0.05)
            status = (
                await db_session.execute(
                    text("SELECT health_status FROM providers WHERE id='local'")
                )
            ).scalar_one()
            await db_session.rollback()
            if status == "ok":
                break
        assert status == "ok"
    finally:
        await monitor.stop()
    disabled = health_service.HealthMonitor(interval=0)
    disabled.start()
    assert disabled._task is None  # interval 0: no task


async def test_a_user_who_is_not_you_is_not_in_the_numbers(
    boss: AsyncClient, make_user: MakeUser, db_session: AsyncSession
) -> None:
    """The status never lists users, names or ids of any kind."""
    await make_user("secretive-name")
    assert "secretive-name" not in str(await get(boss))
