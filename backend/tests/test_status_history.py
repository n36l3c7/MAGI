"""Status history: transitions only, uptime from them, retention, and who may see it."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from alembic import command
from httpx import AsyncClient
from sqlalchemy import insert, select, text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncSession

from magi import status as system_status
from magi import status_history
from magi.balthasar.health import HealthMonitor
from magi.casper import live
from magi.casper.clock import FakeClock
from magi.casper.models import StatusEvent
from magi.config import get_settings
from magi.status_history import Change, Recorder, window_uptime
from tests.conftest import ClientFor, MakeUser, alembic_config
from tests.test_migration_0009 import run, tables

pytestmark = pytest.mark.integration

API = "/api/v1"
HISTORY = f"{API}/status/history"
T0 = datetime(2026, 12, 1, tzinfo=UTC)
HOUR = timedelta(hours=1)


def snapshot(
    melchior: system_status.Level = "operational",
    casper: system_status.Level = "operational",
    providers: dict[str, str] | None = None,
) -> system_status.SystemStatus:
    rows = [
        {"id": k, "configured": v != "unconfigured", "status": v, "detail": f"{v} detail"}
        for k, v in (providers or {}).items()
    ]
    module = system_status.ModuleResult
    return system_status.SystemStatus(
        module(casper, "casper label"),
        module(melchior, f"melchior {melchior}"),
        module("operational", "balthasar label", {"providers": rows}),
        False,
        T0,
    )


@pytest.fixture
def show(monkeypatch: pytest.MonkeyPatch) -> Callable[[system_status.SystemStatus], None]:
    def _show(value: system_status.SystemStatus) -> None:
        async def compute(_db: AsyncSession) -> system_status.SystemStatus:
            return value

        monkeypatch.setattr(system_status, "compute", compute)

    return _show


async def stored(db: AsyncSession) -> list[tuple[str, str, str | None, str]]:
    rows = (await db.execute(select(StatusEvent).order_by(StatusEvent.id))).scalars().all()
    out = [(r.module, r.check_name, r.from_state, r.to_state) for r in rows]
    await db.commit()
    return out


# --- recording ------------------------------------------------------------------------


async def test_only_changes_are_stored(
    db_session: AsyncSession, show: Callable[[system_status.SystemStatus], None]
) -> None:
    recorder = Recorder()
    show(snapshot(providers={"local": "ok", "openai": "unconfigured"}))
    await recorder.observe(T0)
    first = await stored(db_session)
    assert sorted(first) == [
        ("balthasar", "module", None, "operational"),
        ("balthasar", "provider:local", None, "operational"),
        ("casper", "module", None, "operational"),
        ("melchior", "module", None, "operational"),
    ]
    await recorder.observe(T0 + HOUR)
    assert await stored(db_session) == first
    show(snapshot("degraded", providers={"local": "down"}))
    await recorder.observe(T0 + 2 * HOUR)
    assert (await stored(db_session))[4:] == [
        ("melchior", "module", "operational", "degraded"),
        ("balthasar", "provider:local", "operational", "down"),
    ]
    # A provider that is switched off is no longer checked; a clean stop ends knowledge.
    show(snapshot("degraded"))
    await recorder.observe(T0 + 3 * HOUR)
    assert (await stored(db_session))[6:] == [("balthasar", "provider:local", "down", "unknown")]
    await recorder.suspend("MAGI was stopped", T0 + 4 * HOUR)
    await recorder.suspend("MAGI was stopped", T0 + 5 * HOUR)
    assert sorted((await stored(db_session))[7:]) == [
        ("balthasar", "module", "operational", "unknown"),
        ("casper", "module", "operational", "unknown"),
        ("melchior", "module", "degraded", "unknown"),
    ]
    # After a restart: a first observation again.
    await Recorder().observe(T0 + 6 * HOUR)
    assert ("casper", "module", None, "operational") in (await stored(db_session))[10:]


async def test_changes_seen_while_the_database_is_down_are_written_later(
    db_session: AsyncSession,
    show: Callable[[system_status.SystemStatus], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorder = Recorder()
    show(snapshot(providers={"local": "ok"}))
    await recorder.observe(T0)
    show(snapshot("down", casper="down"))
    with monkeypatch.context() as broken:
        broken.setattr(status_history, "insert", lambda _t: text("SELECT * FROM not_there"))
        await recorder.observe(T0 + HOUR)
    assert len(await stored(db_session)) == 4
    show(snapshot(providers={"local": "ok"}))
    await recorder.observe(T0 + 2 * HOUR)
    late = (
        (await db_session.execute(select(StatusEvent).where(StatusEvent.at == T0 + HOUR)))
        .scalars()
        .all()
    )
    assert {(r.module, r.to_state) for r in late} == {("casper", "down"), ("melchior", "down")}


async def test_the_monitor_records_and_survives_a_failing_recorder(
    clean_db: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    class Broken:
        async def observe(self) -> None:
            calls.append("observe")
            raise RuntimeError

        async def suspend(self, detail: str) -> None:
            calls.append(detail)

    monitor = HealthMonitor(60, Broken())
    monitor.start()
    import anyio

    with anyio.fail_after(5):
        while not calls:  # noqa: ASYNC110
            await anyio.sleep(0.01)
    await monitor.stop()
    assert calls == ["observe", "MAGI was stopped"]


async def test_retention_keeps_the_state_the_period_began_with(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(get_settings(), "status_history_days", 10)
    for days, state in ((40, "down"), (30, "operational"), (5, "degraded")):
        await add(db_session, T0 - timedelta(days=days), "casper", state)
    await add(db_session, T0 - timedelta(days=50), "melchior", "operational")
    assert await status_history.prune(T0) == 1
    assert [(m, to) for m, _, _, to in await stored(db_session)] == [
        ("casper", "operational"),
        ("casper", "degraded"),
        ("melchior", "operational"),
    ]


# --- uptime ---------------------------------------------------------------------------


def test_uptime_is_the_known_time_not_down() -> None:
    now = T0 + 10 * HOUR
    changes = [
        Change(T0 + 2 * HOUR, "operational"),
        Change(T0 + 6 * HOUR, "down"),
        Change(T0 + 8 * HOUR, "degraded"),
    ]
    assert window_uptime(changes, T0, now) == {
        "percent": 75.0,
        "operational_seconds": 4 * 3600,
        "degraded_seconds": 2 * 3600,
        "down_seconds": 2 * 3600,
        "unknown_seconds": 2 * 3600,
    }
    # Only what the window covers; the state it began with counts.
    assert window_uptime(changes, T0 + 7 * HOUR, now)["down_seconds"] == 3600
    # Nothing known is unknown, not up; a change in the future is not counted.
    assert window_uptime([], T0, now)["percent"] is None
    assert window_uptime([Change(now + HOUR, "down")], T0, now)["percent"] is None
    # A short outage never rounds up to 100.
    long_ago = [
        Change(T0, "operational"),
        Change(now - timedelta(milliseconds=2), "down"),
    ]
    assert window_uptime(long_ago, T0, now)["percent"] == 99.999


# --- API ------------------------------------------------------------------------------


async def add(
    db: AsyncSession, at: datetime, module: str, state: str, check: str = "module"
) -> None:
    await db.execute(
        insert(StatusEvent).values(
            at=at, module=module, check_name=check, to_state=state, detail="label"
        )
    )
    await db.commit()


async def test_history_and_uptime_for_who_gets_the_details(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, clock: FakeClock
) -> None:
    now = clock.now()
    await add(db_session, now - 12 * HOUR, "casper", "operational")
    await add(db_session, now - 6 * HOUR, "casper", "down")
    await add(db_session, now - 3 * HOUR, "casper", "operational")
    await add(db_session, now - HOUR, "balthasar", "down", "provider:local")
    for permission in ("providers.manage", "settings.manage"):
        c = await client_for(await make_user(permissions=[permission]))
        body = (await c.get(HISTORY)).json()
        assert body["total"] == 4 and len(body["items"]) == 4
        assert {k: v for k, v in body["items"][0].items() if k not in ("id", "at")} == {
            "module": "balthasar",
            "check_name": "provider:local",
            "from_state": None,
            "to_state": "down",
            "detail": "label",
        }
        body = (await c.get(HISTORY, params={"module": "casper", "limit": 1})).json()
        assert body["total"] == 3 and [i["to_state"] for i in body["items"]] == ["operational"]
        since = (now - 4 * HOUR).isoformat()
        assert (await c.get(HISTORY, params={"since": since})).json()["total"] == 2
        for bad in ({"since": "x"}, {"module": "nik"}, {"limit": 0}, {"limit": 501}):
            assert (await c.get(HISTORY, params=bad)).status_code == 422

        detail = (await c.get(f"{API}/status")).json()
        day = detail["casper"]["details"]["uptime"]["24h"]
        assert day["percent"] == 75.0 and day["unknown_seconds"] == 12 * 3600
        assert set(detail["casper"]["details"]["uptime"]) == {"24h", "7d", "30d"}
        # The provider's outage is not the module's: nothing is known about the module.
        assert detail["balthasar"]["details"]["uptime"]["30d"]["percent"] is None
        assert detail["casper"]["details"]["answers_in_progress"] == 0
        disk = detail["casper"]["details"]["disk"]
        assert 0 <= disk["free_bytes"] <= disk["total_bytes"]


async def test_running_answers_are_counted(
    make_user: MakeUser, client_for: ClientFor, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = await client_for(await make_user("boss", role="admin"))
    monkeypatch.setattr(live.manager, "_running", {1: None, 2: None})
    try:
        body = (await c.get(f"{API}/status")).json()
    finally:
        monkeypatch.undo()
    assert body["casper"]["details"]["answers_in_progress"] == 2


async def test_history_and_uptime_are_hidden_from_everybody_else(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, clock: FakeClock
) -> None:
    await add(db_session, clock.now() - HOUR, "casper", "down")
    c: AsyncClient = await client_for(await make_user("ed", role="editor"))
    r = await c.get(HISTORY)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "permission_denied"
    r = await c.get(f"{API}/status")
    assert r.status_code == 200 and r.json()["casper"]["details"] is None
    for word in ("uptime", "answers_in_progress", "disk"):
        assert word not in r.text


# --- migration ------------------------------------------------------------------------


def test_0015_up_down_and_up_again(test_database: URL) -> None:
    cfg = alembic_config()
    switch: Any = (
        "INSERT INTO notification_preferences (user_id, kind, enabled) "
        "SELECT id, 'session.team_shared', true FROM users WHERE username = 'mig15-u'"
    )
    try:
        run(
            test_database,
            "INSERT INTO users (username, display_name, password_hash, role_id) "
            "SELECT 'mig15-u', 'U', 'x', id FROM roles WHERE name = 'editor'",
        )
        run(test_database, switch)
        with pytest.raises(Exception):  # noqa: B017 - not a kind of notification
            run(
                test_database,
                "INSERT INTO notifications (user_id, kind) "
                "SELECT id, 'session.team_shared' FROM users WHERE username = 'mig15-u'",
            )
        command.downgrade(cfg, "0014")
        assert "status_events" not in tables(test_database)
        assert run(test_database, "SELECT 1 FROM notification_preferences") == []
        with pytest.raises(Exception):  # noqa: B017 - unknown to 0014
            run(test_database, switch)
        command.upgrade(cfg, "head")
        assert "status_events" in tables(test_database)
        run(test_database, switch)
        with pytest.raises(Exception):  # noqa: B017 - not a state
            run(
                test_database,
                "INSERT INTO status_events (at, module, check_name, to_state) "
                "VALUES (now(), 'casper', 'module', 'fine')",
            )
    finally:
        command.upgrade(cfg, "head")
        run(test_database, "DELETE FROM users WHERE username = 'mig15-u'")
