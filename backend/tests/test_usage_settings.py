"""Wave 13, T2: usage and costs, prices, budgets, instance settings, export meta and the
TLP verdict shown on documents."""

import json
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from httpx import AsyncClient
from pydantic import SecretStr
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper import instance_settings
from magi.casper.clock import FakeClock
from magi.casper.models import Message, User
from magi.config import Settings, get_settings
from magi.orchestrator.models import MessageContextItem
from tests.conftest import ClientFor, MakeUser
from tests.fake_provider import FakeProvider
from tests.helpers import (
    audit_events,
    record_usage,
    set_locality,
    settings_patch,
)
from tests.test_disclosure_rules import pin, share
from tests.test_documents_api import upload
from tests.test_export import export
from tests.test_orchestrator_api import KERBEROS, ask, new_session, shared_doc

pytestmark = pytest.mark.integration

API = "/api/v1"
USAGE_KEYS = {
    "key",
    "label",
    "deleted",
    "answers",
    "calls",
    "input_tokens",
    "output_tokens",
    "cost",
}
TOTAL_KEYS = {"answers", "calls", "input_tokens", "output_tokens", "cost"}


def at(day: int, hour: int = 12) -> datetime:
    return datetime(2026, 11, day, hour, tzinfo=UTC)


async def _session(db: AsyncSession, owner: User, title: str = "SECRET-TITLE") -> uuid.UUID:
    sid = uuid.uuid4()
    await db.execute(
        text(
            "INSERT INTO sessions (id, owner_id, title, provider, model) "
            "VALUES (:id, :o, :t, 'claude', 'm1')"
        ),
        {"id": sid, "o": owner.id, "t": title},
    )
    await db.commit()
    return sid


async def _turn(
    db: AsyncSession,
    sid: uuid.UUID,
    asker: User,
    when: datetime,
    tokens: tuple[int | None, int | None] = (1000, 500),
    *,
    provider: str = "claude",
    model: str = "m1",
) -> None:
    """A question by ``asker`` and the saved answer to it."""
    seq = int(
        (
            await db.execute(
                text("SELECT coalesce(max(seq), 0) + 1 FROM messages WHERE session_id = :s"),
                {"s": sid},
            )
        ).scalar_one()
    )
    insert = (
        "INSERT INTO messages (id, session_id, seq, role, author_id, content, status, provider, "
        "model, input_tokens, output_tokens, created_at, updated_at) VALUES (:id, :s, :q, :r, "
        ":a, 'SECRET-TEXT', 'complete', :p, :m, :i, :o, :t, :t)"
    )
    base = {"s": sid, "t": when}
    await db.execute(
        text(insert),
        {**base, "id": uuid.uuid4(), "q": seq, "r": "user", "a": asker.id, "p": None, "m": None}
        | {"i": None, "o": None},
    )
    answer = uuid.uuid4()
    await db.execute(
        text(insert),
        {**base, "id": answer, "q": seq + 1, "r": "assistant", "a": None}
        | {"p": provider, "m": model, "i": tokens[0], "o": tokens[1]},
    )
    await db.commit()
    if tokens != (None, None):
        await record_usage(db, answer)


async def _price(
    db: AsyncSession, provider: str, model: str, inp: str, out: str, valid_from: datetime
) -> None:
    await db.execute(
        text(
            "INSERT INTO model_prices (provider_id, model, input_per_million, "
            "output_per_million, valid_from) VALUES (:p, :m, :i, :o, :v)"
        ),
        {"p": provider, "m": model, "i": inp, "o": out, "v": valid_from},
    )
    await db.commit()


@pytest.fixture
async def corpus(make_user: MakeUser, db_session: AsyncSession) -> dict[str, User]:
    alice = await make_user("alice", role="editor")
    bob = await make_user("bob", role="editor")
    await db_session.execute(
        text("UPDATE users SET display_name = username WHERE username IN ('alice', 'bob')")
    )
    await db_session.commit()
    s_alice = await _session(db_session, alice)
    s_bob = await _session(db_session, bob)
    await _price(db_session, "claude", "m1", "2", "10", at(1, 0))
    await _price(db_session, "claude", "m2", "1", "1", at(1, 0))
    await _turn(db_session, s_alice, alice, at(10), (1000, 500))  # 0.007
    await _turn(db_session, s_alice, alice, at(11), (2000, 0))  # 0.004
    await _turn(db_session, s_alice, alice, at(11, 13), (100, 100), provider="local", model="l1")
    await _turn(db_session, s_bob, bob, at(10), (1000, 1000), model="m2")  # 0.002
    # A participant (bob) asks in alice's session: the answer is bob's usage.
    await _turn(db_session, s_alice, bob, at(12), (500, 0), model="m2")  # 0.0005
    # No tokens reported: not counted at all.
    await _turn(db_session, s_bob, bob, at(12), (None, None))
    return {"alice": alice, "bob": bob}


WINDOW = {"from": "2026-11-01", "to": "2026-11-30"}


async def _usage(c: AsyncClient, group: str, path: str = "/usage", **extra: str) -> Any:
    r = await c.get(f"{API}{path}", params={"group": group, **WINDOW, **extra})
    assert r.status_code == 200, r.text
    return r.json()


def _by_key(report: Any) -> dict[str, Any]:
    return {i["key"]: i for i in report["items"]}


# --- usage ---------------------------------------------------------------------------


async def test_usage_groups_and_totals_on_a_fixed_corpus(
    make_user: MakeUser, client_for: ClientFor, corpus: dict[str, User], db_session: AsyncSession
) -> None:
    auditor = await client_for(await make_user(permissions=["usage.read"]))
    by_day = await _usage(auditor, "day")
    days = _by_key(by_day)
    assert [i["key"] for i in by_day["items"]] == ["2026-11-10", "2026-11-11", "2026-11-12"]
    ten = days["2026-11-10"]
    assert (ten["answers"], ten["input_tokens"], ten["output_tokens"]) == (2, 2000, 1500)
    assert ten["label"] == "2026-11-10"
    assert float(days["2026-11-10"]["cost"]) == pytest.approx(0.009)
    assert days["2026-11-11"]["answers"] == 2 and days["2026-11-11"]["cost"] is None  # no price
    assert float(days["2026-11-12"]["cost"]) == pytest.approx(0.0005)
    assert by_day["currency"] == "EUR"
    totals = by_day["totals"]
    assert totals["answers"] == 5 and totals["input_tokens"] == 4600
    assert totals["output_tokens"] == 1600 and totals["cost"] is None  # one answer unpriced
    assert set(totals) == TOTAL_KEYS
    for item in by_day["items"]:
        assert set(item) == USAGE_KEYS

    by_provider = _by_key(await _usage(auditor, "provider"))
    assert by_provider["claude"]["answers"] == 4
    assert float(by_provider["claude"]["cost"]) == pytest.approx(0.0135)
    label = (
        await db_session.execute(text("SELECT display_name FROM providers WHERE id = 'claude'"))
    ).scalar_one()
    assert by_provider["claude"]["label"] == label
    assert by_provider["local"]["cost"] is None

    by_model = _by_key(await _usage(auditor, "model"))
    assert set(by_model) == {"m1", "m2", "l1"}
    assert float(by_model["m2"]["cost"]) == pytest.approx(0.0025)
    assert by_model["l1"]["cost"] is None

    by_user = await _usage(auditor, "user")
    users = {i["label"]: i for i in by_user["items"]}
    assert users["alice"]["answers"] == 3 and users["alice"]["cost"] is None
    assert users["bob"]["answers"] == 2 and float(users["bob"]["cost"]) == pytest.approx(0.0025)
    assert {i["key"] for i in by_user["items"]} == {
        str(corpus["alice"].id),
        str(corpus["bob"].id),
    }

    # Bounds: a single day, and the default (the current UTC month: empty here).
    one = await _usage(auditor, "day", **{"from": "2026-11-10", "to": "2026-11-10"})
    assert [i["key"] for i in one["items"]] == ["2026-11-10"]
    default = await auditor.get(f"{API}/usage")
    assert default.status_code == 200
    assert (await auditor.get(f"{API}/usage", params={"from": "nope"})).status_code == 422
    assert (await auditor.get(f"{API}/usage", params={"group": "title"})).status_code == 422


async def test_priced_group_has_a_cost_and_it_is_the_price_at_the_time(
    make_user: MakeUser, client_for: ClientFor, corpus: dict[str, User], db_session: AsyncSession
) -> None:
    auditor = await client_for(await make_user(permissions=["usage.read"]))
    before = _by_key(await _usage(auditor, "model"))["m1"]["cost"]
    assert float(before) == pytest.approx(0.011)
    # A new price from the 11th at noon on: earlier answers keep theirs, later ones follow.
    await _price(db_session, "claude", "m1", "4", "20", at(11, 12) + timedelta(minutes=1))
    assert _by_key(await _usage(auditor, "model"))["m1"]["cost"] == before
    await _price(db_session, "claude", "m1", "4", "20", at(10, 18))
    after = _by_key(await _usage(auditor, "day"))
    assert float(after["2026-11-10"]["cost"]) == pytest.approx(0.009)  # 10th at noon: old price
    # The 11th answer is after the new price: 2000 x 4 per million.
    only_m1 = await _usage(auditor, "day", **{"from": "2026-11-11", "to": "2026-11-11"})
    assert only_m1["items"][0]["answers"] == 2  # (still holds the unpriced local answer)
    assert float(_by_key(await _usage(auditor, "model"))["m1"]["cost"]) == pytest.approx(0.015)


async def test_a_missing_price_makes_cost_null_and_a_complete_group_is_summed(
    make_user: MakeUser, client_for: ClientFor, corpus: dict[str, User]
) -> None:
    auditor = await client_for(await make_user(permissions=["usage.read"]))
    complete = await _usage(auditor, "model", **{"from": "2026-11-10", "to": "2026-11-10"})
    assert float(complete["totals"]["cost"]) == pytest.approx(0.009)
    mixed = await _usage(auditor, "model")
    assert mixed["totals"]["cost"] is None
    assert _by_key(mixed)["l1"]["cost"] is None
    empty = await _usage(auditor, "day", **{"from": "2025-01-01", "to": "2025-01-31"})
    assert empty["items"] == [] and empty["totals"]["answers"] == 0


async def test_own_usage_counts_only_the_questions_the_caller_asked(
    client_for: ClientFor, corpus: dict[str, User], make_user: MakeUser
) -> None:
    alice = await client_for(corpus["alice"])
    bob = await client_for(corpus["bob"])
    mine = await _usage(alice, "model", "/usage/me")
    assert mine["totals"]["answers"] == 3 and set(_by_key(mine)) == {"m1", "l1"}
    # Bob's answer in Alice's session is Bob's usage, not Alice's.
    his = await _usage(bob, "day", "/usage/me")
    assert his["totals"]["answers"] == 2
    assert {i["key"] for i in his["items"]} == {"2026-11-10", "2026-11-12"}
    nobody = await client_for(await make_user(role="reader"))
    assert (await _usage(nobody, "day", "/usage/me"))["totals"]["answers"] == 0
    # Only day and model exist for the own view.
    for group in ("provider", "user"):
        r = await alice.get(f"{API}/usage/me", params={"group": group})
        assert r.status_code == 422


async def test_a_deleted_users_usage_stays_in_the_totals_with_a_neutral_label(
    make_user: MakeUser, client_for: ClientFor, corpus: dict[str, User], db_session: AsyncSession
) -> None:
    auditor = await client_for(await make_user(permissions=["usage.read"]))
    before = {g: await _usage(auditor, g) for g in ("day", "model", "provider", "user")}
    bob = corpus["bob"]
    bob_usage = _by_key(before["user"])[str(bob.id)]
    # Bob's own session goes: the ledger keeps its answers.
    await db_session.execute(text("DELETE FROM sessions WHERE owner_id = :u"), {"u": bob.id})
    # Users are only deactivated by the API, never deleted (messages keep their author).
    # A user removed from the database leaves ledger rows without a user (foreign key
    # ``ON DELETE SET NULL``): do exactly that to Bob's rows.
    await db_session.execute(
        text("UPDATE usage_events SET user_id = NULL WHERE user_id = :u"), {"u": bob.id}
    )
    await db_session.commit()
    rule = await db_session.execute(
        text(
            "SELECT confdeltype::text FROM pg_constraint WHERE conrelid = 'usage_events'::regclass "
            "AND contype = 'f'"
        )
    )
    assert [r[0] for r in rule.all()] == ["n"]  # SET NULL
    await db_session.commit()
    after = {g: await _usage(auditor, g) for g in before}
    for group in ("day", "model", "provider"):
        assert after[group] == before[group], group
    assert after["user"]["totals"] == before["user"]["totals"]
    users = _by_key(after["user"])
    assert str(bob.id) not in users
    unknown = users["unknown"]
    assert unknown["label"] == "unknown"
    assert {k: unknown[k] for k in ("answers", "input_tokens", "output_tokens", "cost")} == {
        k: bob_usage[k] for k in ("answers", "input_tokens", "output_tokens", "cost")
    }
    assert "bob" not in json.dumps(after["user"])


async def test_instance_usage_needs_usage_read_and_returns_numbers_only(
    make_user: MakeUser, client_for: ClientFor, corpus: dict[str, User], api_client: AsyncClient
) -> None:
    for permissions in (["sessions.use"], ["providers.manage", "settings.manage", "audit.read"]):
        c = await client_for(await make_user(permissions=permissions))
        r = await c.get(f"{API}/usage")
        assert r.status_code == 403
        assert (await c.get(f"{API}/usage/me")).status_code == 200
    assert (await api_client.get(f"{API}/usage")).status_code == 401
    assert (await api_client.get(f"{API}/usage/me")).status_code == 401
    auditor = await client_for(await make_user(permissions=["usage.read"]))
    for group in ("day", "provider", "model", "user"):
        r = await auditor.get(f"{API}/usage", params={"group": group, **WINDOW})
        report = r.json()
        assert set(report) == {"items", "totals", "currency"}
        assert all(set(i) == USAGE_KEYS for i in report["items"])
        # Sessions Alice and Bob never shared still count, but nothing identifies them.
        assert "SECRET" not in r.text and "title" not in r.text and "session" not in r.text


# --- prices --------------------------------------------------------------------------


def _price_item(model: str = "m1", inp: Any = 2, out: Any = 10, provider: str = "claude") -> Any:
    return {
        "provider_id": provider,
        "model": model,
        "input_per_million": inp,
        "output_per_million": out,
    }


async def _price_rows(db: AsyncSession, model: str = "m1") -> list[Any]:
    rows = (
        await db.execute(
            text(
                "SELECT input_per_million, output_per_million, valid_from FROM model_prices "
                "WHERE provider_id = 'claude' AND model = :m ORDER BY valid_from"
            ),
            {"m": model},
        )
    ).all()
    await db.commit()
    return list(rows)


async def test_prices_put_versions_the_list_and_ends_missing_pairs(
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    clock: FakeClock,
) -> None:
    manager_user = await make_user(permissions=["providers.manage"])
    manager = await client_for(manager_user)
    assert (await manager.get(f"{API}/usage/prices")).json() == {"items": [], "currency": "EUR"}

    r = await manager.put(f"{API}/usage/prices", json=[_price_item(), _price_item("m2", 1, 1)])
    assert r.status_code == 200, r.text
    items = {i["model"]: i for i in r.json()["items"]}
    assert set(items) == {"m1", "m2"} and r.json()["currency"] == "EUR"
    # Money is a decimal string, never a binary float.
    assert items["m1"]["input_per_million"] == "2.0000"
    assert items["m1"]["output_per_million"] == "10.0000"
    assert set(items["m1"]) == {
        "provider_id",
        "model",
        "input_per_million",
        "output_per_million",
        "valid_from",
    }
    (first,) = (e for e in await audit_events(db_session, "usage.prices_updated"))
    assert first.actor_id == manager_user.id
    assert {c["model"] for c in first.details["changes"]} == {"m1", "m2"}
    assert first.details["changes"][0]["before"] is None

    # The same list: nothing written, nothing audited.
    clock.advance(timedelta(hours=1))
    await manager.put(f"{API}/usage/prices", json=[_price_item(), _price_item("m2", 1, 1)])
    assert len(await _price_rows(db_session)) == 1
    assert len(await audit_events(db_session, "usage.prices_updated")) == 1

    # A changed price is a new row valid from now; the old row is untouched.
    changed = [_price_item(inp=3, out=12), _price_item("m2", 1, 1)]
    r = await manager.put(f"{API}/usage/prices", json=changed)
    rows = await _price_rows(db_session)
    assert len(rows) == 2 and float(rows[0][0]) == 2 and float(rows[1][0]) == 3
    assert rows[1][2] == clock.now()
    assert len(await _price_rows(db_session, "m2")) == 1
    event = (await audit_events(db_session, "usage.prices_updated"))[-1]
    (change,) = event.details["changes"]
    assert change["before"]["input_per_million"] == "2.0000"
    assert change["after"]["input_per_million"] == "3.0000"

    # A pair left out ends its price: GET no longer shows it, the history stays, and an
    # answer after the end has no cost while one before keeps it.
    clock.advance(timedelta(hours=1))
    r = await manager.put(f"{API}/usage/prices", json=[_price_item(inp=3, out=12)])
    assert [i["model"] for i in r.json()["items"]] == ["m1"]
    rows = await _price_rows(db_session, "m2")
    assert len(rows) == 2 and rows[1][0] is None and rows[1][1] is None
    ended = (await audit_events(db_session, "usage.prices_updated"))[-1].details["changes"]
    assert ended[0]["after"] is None and ended[0]["before"]["input_per_million"] == "1.0000"
    reader = await client_for(await make_user(permissions=["usage.read"]))
    assert [i["model"] for i in (await reader.get(f"{API}/usage/prices")).json()["items"]] == ["m1"]


async def test_an_ended_price_gives_unknown_cost_only_to_later_answers(
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    clock: FakeClock,
) -> None:
    owner = await make_user("owner", role="editor")
    # Noon: both answers fall on the same UTC day whenever the test runs (set before
    # signing in, so the session is issued at the clock's time).
    clock.set(clock.now().astimezone(UTC).replace(hour=12, minute=0, second=0, microsecond=0))
    manager = await client_for(await make_user(permissions=["providers.manage", "usage.read"]))
    start = clock.now()
    await manager.put(f"{API}/usage/prices", json=[_price_item()])
    sid = await _session(db_session, owner)
    clock.advance(timedelta(minutes=5))
    await _turn(db_session, sid, owner, clock.now())
    clock.advance(timedelta(minutes=5))
    await manager.put(f"{API}/usage/prices", json=[])
    clock.advance(timedelta(minutes=5))
    await _turn(db_session, sid, owner, clock.now())
    day = start.strftime("%Y-%m-%d")
    first = await manager.get(f"{API}/usage", params={"group": "day", "from": day, "to": day})
    assert first.status_code == 200, first.text
    # Both answers are in the same day: one priced, one not -> the group is unknown.
    assert first.json()["items"][0]["answers"] == 2 and first.json()["items"][0]["cost"] is None


@pytest.mark.parametrize(
    "bad",
    [
        [_price_item(inp=-1)],
        [_price_item(out=-0.5)],
        [_price_item(model="")],
        [_price_item(model="   ")],
        [_price_item(model="m" * 201)],
        [_price_item(provider="nowhere")],
        [_price_item(), _price_item()],
        [_price_item(inp="free")],
        [_price_item(inp=0.00001)],
        [{**_price_item(), "extra": 1}],
        {"items": []},
    ],
)
async def test_price_validation(
    bad: Any, make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    manager = await client_for(await make_user(permissions=["providers.manage"]))
    await manager.put(f"{API}/usage/prices", json=[_price_item("keep")])
    r = await manager.put(f"{API}/usage/prices", json=bad)
    assert r.status_code == 422, r.text
    assert [i["model"] for i in (await manager.get(f"{API}/usage/prices")).json()["items"]] == [
        "keep"
    ]
    assert len(await audit_events(db_session, "usage.prices_updated")) == 1


async def test_unknown_provider_has_a_code(make_user: MakeUser, client_for: ClientFor) -> None:
    manager = await client_for(await make_user(permissions=["providers.manage"]))
    r = await manager.put(f"{API}/usage/prices", json=[_price_item(provider="nowhere")])
    assert r.status_code == 422 and r.json()["detail"]["code"] == "unknown_provider"


async def test_price_and_budget_permissions(
    make_user: MakeUser, client_for: ClientFor, api_client: AsyncClient
) -> None:
    item_p, item_b = [_price_item()], [{"provider_id": "claude", "monthly_limit": 5}]
    for path, body in (("prices", item_p), ("budgets", item_b)):
        for permissions in (["usage.read"], ["sessions.use", "settings.manage"]):
            c = await client_for(await make_user(permissions=permissions))
            assert (await c.put(f"{API}/usage/{path}", json=body)).status_code == 403
        reader = await client_for(await make_user(role="reader"))
        assert (await reader.get(f"{API}/usage/{path}")).status_code == 403
        assert (await reader.put(f"{API}/usage/{path}", json=body)).status_code == 403
        assert (await api_client.get(f"{API}/usage/{path}")).status_code == 401
        for permission in ("usage.read", "providers.manage"):
            c = await client_for(await make_user(permissions=[permission]))
            assert (await c.get(f"{API}/usage/{path}")).status_code == 200


# --- budgets -------------------------------------------------------------------------


async def test_budgets_put_replaces_the_list_with_month_to_date(
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    clock: FakeClock,
) -> None:
    owner = await make_user("owner", role="editor")
    user = await make_user(permissions=["providers.manage"])
    manager = await client_for(user)
    assert (await manager.get(f"{API}/usage/budgets")).json() == {"items": [], "currency": "EUR"}
    await _price(db_session, "claude", "m1", "2", "10", clock.now() - timedelta(days=40))
    sid = await _session(db_session, owner)
    await _turn(db_session, sid, owner, clock.now() - timedelta(minutes=1))  # 0.007 this month

    # Numbers or decimal strings are accepted.
    body = [{"provider_id": "claude", "monthly_limit": "100.5", "warn_at_percent": 70}]
    r = await manager.put(f"{API}/usage/budgets", json=body)
    assert r.status_code == 200, r.text
    (item,) = r.json()["items"]
    assert item == {
        "provider_id": "claude",
        "monthly_limit": "100.50",
        "warn_at_percent": 70,
        "hard_stop": False,
        "month_to_date": item["month_to_date"],
    }
    assert isinstance(item["month_to_date"], str)
    assert Decimal(item["month_to_date"]) == Decimal("0.007")
    (event,) = await audit_events(db_session, "usage.budgets_updated")
    assert event.actor_id == user.id
    (change,) = event.details["changes"]
    assert change["before"] is None and change["after"]["warn_at_percent"] == 70

    # The default warning is 80 %; unchanged entries write nothing.
    again = [{"provider_id": "claude", "monthly_limit": 100.5, "warn_at_percent": 70}]
    await manager.put(f"{API}/usage/budgets", json=again)
    assert len(await audit_events(db_session, "usage.budgets_updated")) == 1
    clock.advance(timedelta(minutes=1))
    r = await manager.put(
        f"{API}/usage/budgets",
        json=[{"provider_id": "claude", "monthly_limit": 50, "hard_stop": True}],
    )
    (item,) = r.json()["items"]
    assert (item["monthly_limit"], item["warn_at_percent"], item["hard_stop"]) == (
        "50.00",
        80,
        True,
    )
    (_, second) = await audit_events(db_session, "usage.budgets_updated")
    (change,) = second.details["changes"]
    assert change["before"]["hard_stop"] is False and change["after"]["hard_stop"] is True

    # A provider left out loses its budget.
    clock.advance(timedelta(minutes=1))
    r = await manager.put(f"{API}/usage/budgets", json=[])
    assert r.json()["items"] == []
    assert (await db_session.execute(text("SELECT count(*) FROM provider_budgets"))).scalar() == 0
    (_, _, last) = await audit_events(db_session, "usage.budgets_updated")
    assert last.details["changes"][0]["after"] is None


@pytest.mark.parametrize(
    "bad",
    [
        [{"provider_id": "claude", "monthly_limit": -1}],
        [{"provider_id": "claude", "monthly_limit": 10, "warn_at_percent": 0}],
        [{"provider_id": "claude", "monthly_limit": 10, "warn_at_percent": 101}],
        [{"provider_id": "nowhere", "monthly_limit": 10}],
        [{"provider_id": "claude", "monthly_limit": 10}] * 2,
        [{"provider_id": "claude", "monthly_limit": 10, "hard_stop": "yes please"}],
        [{"provider_id": "claude", "monthly_limit": 1.234}],
        [{"provider_id": "claude"}],
    ],
)
async def test_budget_validation(bad: Any, make_user: MakeUser, client_for: ClientFor) -> None:
    manager = await client_for(await make_user(permissions=["providers.manage"]))
    assert (await manager.put(f"{API}/usage/budgets", json=bad)).status_code == 422


# --- instance settings ---------------------------------------------------------------


async def _settings_admin(make_user: MakeUser, client_for: ClientFor) -> tuple[User, AsyncClient]:
    user = await make_user(permissions=["settings.manage"])
    return user, await client_for(user)


def _editable(body: Any) -> dict[str, Any]:
    return {e["key"]: e for e in body["editable"]}


EXPECTED_EDITABLE = {
    "context": {
        "context_token_budget": "int",
        "context_safety_margin": "int",
        "context_retrieved_limit": "int",
        "context_pinned_chunks": "int",
        "context_followup_words": "int",
        "session_max_pinned": "int",
        "chat_history_token_budget": "int",
    },
    "search": {
        "search_rrf_k": "int",
        "search_weight_exact": "float",
        "search_weight_semantic": "float",
        "search_weight_entity": "float",
        "search_branch_limit": "int",
        "search_semantic_min_similarity": "float",
        "rerank_enabled": "bool",
        "rerank_model": "string",
        "rerank_top_n": "int",
    },
    "uploads": {
        "max_attachment_mb": "int",
        "max_unsent_attachment_gb": "int",
        "max_upload_mb": "int",
        "ocr_enabled": "bool",
        "ocr_max_pages": "int",
        "ocr_timeout_seconds": "float",
        "ocr_memory_mb": "int",
    },
    "live": {
        "floor_idle_seconds": "float",
        "draft_min_interval_ms": "int",
        "draft_max_chars": "int",
    },
    "system": {
        "provider_health_interval_seconds": "float",
        "status_cache_seconds": "float",
        "status_history_days": "int",
        "mail_max_per_hour": "int",
    },
    "chat": {
        "model_knowledge_default": "bool",
        "chat_max_tokens": "int",
        "suggestions_enabled": "bool",
        "history_summary_enabled": "bool",
        "answer_language": "string",
        "tool_steps_manual": "int",
        "tool_steps_default": "int",
        "tool_steps_investigation": "int",
        "verdict_confidence_floor": "int",
        "run_max_minutes": "int",
        "run_context_token_budget": "int",
        "run_token_budget": "int",
        "tool_calls_per_step": "int",
        "tool_result_max_chars": "int",
        "tool_timeout_seconds": "float",
        "tool_confirmation_hours": "int",
        "run_max_wait_hours": "int",
        "run_auto_resume_max": "int",
        "run_parked_days": "int",
    },
    "evaluation": {"eval_judge_provider": "string", "eval_judge_model": "string"},
    "governance": {
        "currency": "string",
        "api_key_max_days": "int",
        "sharing_review_required": "bool",
        "user_restore_second_approver": "bool",
    },
}


async def test_settings_list_shape_bounds_and_defaults(
    make_user: MakeUser, client_for: ClientFor
) -> None:
    _, c = await _settings_admin(make_user, client_for)
    body = (await c.get(f"{API}/settings")).json()
    assert set(body) == {"editable", "readonly"}
    found = _editable(body)
    expected = {k: (g, t) for g, keys in EXPECTED_EDITABLE.items() for k, t in keys.items()}
    assert {k: (e["group"], e["type"]) for k, e in found.items()} == expected
    assert all(
        set(e)
        == {
            "key",
            "group",
            "type",
            "value",
            "default",
            "min",
            "max",
            "choices",
            "off_value",
            "source",
        }
        for e in found.values()
    )
    assert found["draft_min_interval_ms"]["min"] == 50  # the web app may not switch it off
    limit = found["context_retrieved_limit"]
    assert (limit["min"], limit["max"], limit["default"], limit["value"]) == (1, 200, 20, 20)
    assert limit["source"] == "environment"
    assert found["currency"]["default"] == "EUR" and found["api_key_max_days"]["max"] == 365
    assert found["search_semantic_min_similarity"]["min"] == -1
    assert found["ocr_enabled"]["min"] is None and found["ocr_enabled"]["type"] == "bool"
    # The bounds are those of the environment fields.
    for key, entry in found.items():
        meta = Settings.model_fields[key].metadata
        for item in meta:
            for attr, name in (("ge", "min"), ("gt", "min"), ("le", "max"), ("lt", "max")):
                if name == "min" and (
                    key in instance_settings.EDITABLE_MIN or entry["off_value"] == 0
                ):
                    continue
                if hasattr(item, attr):
                    assert entry[name] == getattr(item, attr)


async def test_readonly_settings_say_only_whether_they_are_set(
    make_user: MakeUser, client_for: ClientFor, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = get_settings()
    secrets = {
        "anthropic_api_key": SecretStr("sk-ant-test-0123456789-needle"),
        "openai_api_key": SecretStr("sk-openai-test-needle-9876543210"),
        "ollama_base_url": SecretStr("http://user:pa55w0rd-needle@ollama.internal:11434"),
    }
    for name, value in secrets.items():
        monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr(settings, "google_cloud_project", "project-needle-123")
    _, c = await _settings_admin(make_user, client_for)
    r = await c.get(f"{API}/settings")
    body = r.json()
    readonly = {e["key"]: e for e in body["readonly"]}
    assert all(set(e) == {"key", "group", "set"} for e in readonly.values())
    assert not set(readonly) & set(_editable(body))
    assert set(readonly) | set(_editable(body)) == set(Settings.model_fields)
    assert readonly["anthropic_api_key"]["set"] is True
    assert readonly["google_cloud_project"]["set"] is True
    assert readonly["secret_key"]["set"] is True and readonly["database_url"]["set"] is True
    assert readonly["openai_api_key"]["set"] is True
    # Nothing secret anywhere in the response: not the key, the database URL or a proxy.
    forbidden = [
        settings.secret_key.get_secret_value(),
        settings.database_url,
        settings.async_database_url,
        "needle",
        "pa55w0rd",
        "ollama.internal",
        str(settings.data_dir),
    ]
    assert not [f for f in forbidden if f and f in r.text]
    password = settings.async_database_url.split("@")[0].split(":")[-1]
    assert password not in r.text.replace("password", "")


async def test_put_changes_the_effective_value_and_delete_restores_it(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    user, c = await _settings_admin(make_user, client_for)
    r = await c.patch(
        f"{API}/settings",
        json=settings_patch(
            {"context_retrieved_limit": 7, "search_weight_exact": 2, "currency": "USD"}
        ),
    )
    assert r.status_code == 200, r.text
    found = _editable(r.json())
    assert found["context_retrieved_limit"]["value"] == 7
    assert found["context_retrieved_limit"]["source"] == "database"
    assert found["context_retrieved_limit"]["default"] == 20
    assert found["search_weight_exact"]["value"] == 2.0
    assert found["max_upload_mb"]["source"] == "environment"
    assert instance_settings.effective().context_retrieved_limit == 7
    assert get_settings().context_retrieved_limit == 20  # the environment view is intact
    (event,) = await audit_events(db_session, "settings.updated")
    assert event.actor_id == user.id
    changes = {x["key"]: x for x in event.details["changes"]}
    assert changes["context_retrieved_limit"] == {
        "key": "context_retrieved_limit",
        "before": 20,
        "after": 7,
    }
    assert changes["currency"]["before"] == "EUR" and changes["currency"]["after"] == "USD"

    # Saving the same value again writes nothing new.
    await c.patch(f"{API}/settings", json=settings_patch({"context_retrieved_limit": 7}))
    assert len(await audit_events(db_session, "settings.updated")) == 1

    r = await c.post(f"{API}/settings/context_retrieved_limit/reset")
    assert r.status_code == 204
    again = _editable((await c.get(f"{API}/settings")).json())["context_retrieved_limit"]
    assert (again["value"], again["source"]) == (20, "environment")
    assert instance_settings.effective().context_retrieved_limit == 20
    (reset,) = await audit_events(db_session, "settings.reset")
    assert reset.details["changes"] == [
        {"key": "context_retrieved_limit", "before": 7, "after": 20}
    ]
    # Resetting what has no override is harmless and not audited.
    assert (await c.post(f"{API}/settings/context_retrieved_limit/reset")).status_code == 204
    assert len(await audit_events(db_session, "settings.reset")) == 1
    assert (
        await db_session.execute(text("SELECT value FROM instance_settings WHERE key = 'currency'"))
    ).scalar() == "USD"


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("context_retrieved_limit", 0),
        ("context_retrieved_limit", 201),
        ("context_retrieved_limit", 1.5),
        ("context_retrieved_limit", "20"),
        ("context_retrieved_limit", True),
        ("context_retrieved_limit", None),
        ("max_upload_mb", 1025),
        ("search_weight_exact", -0.1),
        ("search_semantic_min_similarity", 1.5),
        ("ocr_enabled", "yes"),
        ("ocr_enabled", 1),
        ("ocr_timeout_seconds", 0),
        ("floor_idle_seconds", 0),
        ("currency", "eur"),
        ("currency", "EURO"),
        ("currency", 5),
        ("api_key_max_days", 366),
        ("api_key_max_days", 0),
        ("chat_max_tokens", 0),
        ("context_token_budget", 255),
        # Upper bounds: settings.manage cannot stall the instance.
        ("chat_max_tokens", 32001),
        ("context_token_budget", 400_001),
        ("chat_history_token_budget", 200_001),
        ("context_safety_margin", 50_001),
        ("context_pinned_chunks", 201),
        ("session_max_pinned", 101),
        ("context_followup_words", 201),
        ("search_branch_limit", 501),
        ("search_rrf_k", 1001),
        ("search_weight_exact", 10.5),
        ("search_weight_semantic", 11),
        ("search_weight_entity", 100),
        ("floor_idle_seconds", 3601),
        ("ocr_timeout_seconds", 1801),
        ("ocr_memory_mb", 1),
        ("ocr_memory_mb", 255),
        ("status_cache_seconds", 301),
        ("status_cache_seconds", -1),
        ("draft_min_interval_ms", 0),
        ("draft_min_interval_ms", 49),
        ("draft_min_interval_ms", 10_001),
        ("draft_max_chars", 100_001),
        ("provider_health_interval_seconds", 1),
        ("provider_health_interval_seconds", 4.9),
        ("provider_health_interval_seconds", 3601),
        ("provider_health_interval_seconds", -1),
        ("run_auto_resume_max", -1),
        ("run_auto_resume_max", 6),
        ("run_parked_days", 0),
        ("run_parked_days", 91),
    ],
)
async def test_bounds_are_enforced_like_the_environment(
    key: str, value: Any, make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    _, c = await _settings_admin(make_user, client_for)
    r = await c.patch(f"{API}/settings", json=settings_patch({key: value}))
    assert r.status_code == 422, r.text
    (error,) = r.json()["detail"]
    assert error["loc"] == ["body", "settings", key]
    assert "input" not in error
    assert await audit_events(db_session, "settings.updated") == []
    assert (await db_session.execute(text("SELECT count(*) FROM instance_settings"))).scalar() == 0


async def test_valid_edge_values_are_accepted(make_user: MakeUser, client_for: ClientFor) -> None:
    _, c = await _settings_admin(make_user, client_for)
    edge = {
        "context_retrieved_limit": 50,
        "search_semantic_min_similarity": -1,
        "search_weight_exact": 0,
        "ocr_enabled": False,
        "api_key_max_days": 365,
        "currency": "CHF",
        "status_cache_seconds": 0,
        "chat_max_tokens": 32000,
        "context_token_budget": 400_000,
        "search_weight_entity": 10,
        "draft_min_interval_ms": 50,
        "provider_health_interval_seconds": 0,
    }
    r = await c.patch(f"{API}/settings", json=settings_patch(edge))
    assert r.status_code == 200, r.text
    found = _editable(r.json())
    assert {k: found[k]["value"] for k in edge} == edge | {
        "search_semantic_min_similarity": -1.0,
        "search_weight_exact": 0.0,
        "status_cache_seconds": 0.0,
        "search_weight_entity": 10.0,
        "provider_health_interval_seconds": 0.0,
    }
    for key, value in (("provider_health_interval_seconds", 5), ("draft_min_interval_ms", 10_000)):
        r = await c.patch(f"{API}/settings", json=settings_patch({key: value}))
        assert r.status_code == 200, (key, r.text)


async def test_api_key_max_days_is_editable_and_audited(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    user, c = await _settings_admin(make_user, client_for)
    r = await c.patch(f"{API}/settings", json=settings_patch({"api_key_max_days": 30}))
    assert r.status_code == 200, r.text
    assert instance_settings.effective().api_key_max_days == 30
    (event,) = await audit_events(db_session, "settings.updated")
    assert event.actor_id == user.id
    assert event.details["changes"] == [{"key": "api_key_max_days", "before": 90, "after": 30}]
    assert (await c.post(f"{API}/settings/api_key_max_days/reset")).status_code == 204
    (reset,) = await audit_events(db_session, "settings.reset")
    assert reset.details["changes"] == [{"key": "api_key_max_days", "before": 30, "after": 90}]


async def test_a_put_with_one_bad_value_stores_nothing(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    _, c = await _settings_admin(make_user, client_for)
    r = await c.patch(
        f"{API}/settings", json=settings_patch({"context_retrieved_limit": 5, "max_upload_mb": 0})
    )
    assert r.status_code == 422
    assert [e["loc"] for e in r.json()["detail"]] == [["body", "settings", "max_upload_mb"]]
    assert (await db_session.execute(text("SELECT count(*) FROM instance_settings"))).scalar() == 0
    assert (
        _editable((await c.get(f"{API}/settings")).json())["context_retrieved_limit"]["value"] == 20
    )
    # An unknown key next to valid ones refuses everything too.
    r = await c.patch(
        f"{API}/settings", json=settings_patch({"context_retrieved_limit": 5, "nope": 1})
    )
    assert r.status_code == 422 and r.json()["detail"]["code"] == "unknown_setting"
    assert (await db_session.execute(text("SELECT count(*) FROM instance_settings"))).scalar() == 0


@pytest.mark.parametrize(
    "key",
    ["database_url", "secret_key", "anthropic_api_key", "trusted_proxies", "data_dir", "nope"],
)
async def test_read_only_and_unknown_keys_are_refused(
    key: str, make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    _, c = await _settings_admin(make_user, client_for)
    r = await c.patch(f"{API}/settings", json=settings_patch({key: "x"}))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "unknown_setting"
    assert (await c.post(f"{API}/settings/{key}/reset")).status_code == 422
    assert (await db_session.execute(text("SELECT count(*) FROM instance_settings"))).scalar() == 0
    # The keys that existed before this feature are not editable through it either.
    for stored in ("mfa_required_for_all", "embedding_model", "security"):
        r = await c.patch(f"{API}/settings", json=settings_patch({stored: True}))
        assert r.status_code == 422 and r.json()["detail"]["code"] == "unknown_setting"


async def test_settings_need_settings_manage(
    make_user: MakeUser, client_for: ClientFor, api_client: AsyncClient, db_session: AsyncSession
) -> None:
    for permissions in (["providers.manage", "usage.read", "audit.read"], ["sessions.use"]):
        c = await client_for(await make_user(permissions=permissions))
        assert (await c.get(f"{API}/settings")).status_code == 403
        assert (
            await c.patch(f"{API}/settings", json=settings_patch({"currency": "USD"}))
        ).status_code == 403
        assert (await c.post(f"{API}/settings/currency/reset")).status_code == 403
    editor = await client_for(await make_user(role="editor"))
    assert (await editor.get(f"{API}/settings")).status_code == 403
    assert (await api_client.get(f"{API}/settings")).status_code == 401
    assert (await api_client.patch(f"{API}/settings", json=settings_patch({}))).status_code == 401
    assert (await db_session.execute(text("SELECT count(*) FROM instance_settings"))).scalar() == 0


# --- the settings are read by their consumers ----------------------------------------


async def test_max_upload_mb_governs_imports(
    make_user: MakeUser, client_for: ClientFor, general_id: str
) -> None:
    _, admin = await _settings_admin(make_user, client_for)
    editor = await client_for(await make_user(role="editor"))
    big = b"# Notes\n" + b"x" * (1024 * 1024 + 1)
    r = await upload(editor, general_id, "big.md", big)
    assert r.status_code == 201, r.text
    assert (
        await admin.patch(f"{API}/settings", json=settings_patch({"max_upload_mb": 1}))
    ).status_code == 200
    r = await upload(editor, general_id, "big2.md", big)
    assert r.status_code == 413
    assert (await admin.post(f"{API}/settings/max_upload_mb/reset")).status_code == 204
    assert (await upload(editor, general_id, "big3.md", big)).status_code == 201


async def test_draft_max_chars_governs_drafts(
    make_user: MakeUser, client_for: ClientFor, fake_provider: FakeProvider
) -> None:
    _, admin = await _settings_admin(make_user, client_for)
    owner = await client_for(await make_user(role="editor"))
    sid = await new_session(owner)
    text_ = "x" * 30
    assert (await owner.put(f"{API}/sessions/{sid}/draft", json={"text": text_})).status_code == 204
    await admin.patch(f"{API}/settings", json=settings_patch({"draft_max_chars": 10}))
    r = await owner.put(f"{API}/sessions/{sid}/draft", json={"text": text_})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "draft_too_long"
    assert "10 characters" in r.json()["detail"]["message"]


async def test_model_knowledge_default_governs_new_sessions(
    make_user: MakeUser, client_for: ClientFor, fake_provider: FakeProvider
) -> None:
    _, admin = await _settings_admin(make_user, client_for)
    owner = await client_for(await make_user(role="editor"))

    async def created() -> bool:
        r = await owner.post(
            f"{API}/sessions", json={"title": "t", "provider": "local", "model": "llama3"}
        )
        assert r.status_code == 201, r.text
        return bool(r.json()["model_knowledge"])

    assert await created() is True
    await admin.patch(f"{API}/settings", json=settings_patch({"model_knowledge_default": False}))
    assert await created() is False
    me = (await owner.get(f"{API}/auth/me")).json()
    assert me["model_knowledge_default"] is False
    await admin.post(f"{API}/settings/model_knowledge_default/reset")
    assert await created() is True


async def test_context_retrieved_limit_governs_the_search_of_a_turn(
    make_user: MakeUser,
    client_for: ClientFor,
    general_id: str,
    fake_provider: FakeProvider,
    fake_embedder: Any,
    db_session: AsyncSession,
) -> None:
    _, admin = await _settings_admin(make_user, client_for)
    owner = await client_for(await make_user(role="editor"))
    for i in range(4):
        await shared_doc(owner, general_id, f"{KERBEROS} variant {i}", title=f"Doc {i}")
    sid = await new_session(owner)

    async def items_of_last_answer() -> int:
        count = (
            await db_session.execute(
                select(func.count())
                .select_from(MessageContextItem)
                .join(Message, Message.id == MessageContextItem.message_id)
                .where(Message.session_id == uuid.UUID(sid))
                .where(
                    Message.seq
                    == select(func.max(Message.seq))
                    .where(Message.session_id == uuid.UUID(sid))
                    .scalar_subquery()
                )
            )
        ).scalar_one()
        await db_session.commit()
        return int(count)

    fake_provider.deltas = ["ok"]
    await ask(owner, sid, "kerberoasting request burst")
    unlimited = await items_of_last_answer()
    assert unlimited >= 2
    await admin.patch(f"{API}/settings", json=settings_patch({"context_retrieved_limit": 1}))
    await ask(owner, sid, "kerberoasting request burst again")
    assert await items_of_last_answer() == 1


async def test_overrides_written_elsewhere_reach_this_process_within_the_cache_time(
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, admin = await _settings_admin(make_user, client_for)
    await admin.get(f"{API}/settings")
    await db_session.execute(
        text("INSERT INTO instance_settings (key, value) VALUES ('currency', '\"JPY\"')")
    )
    await db_session.commit()
    assert instance_settings.effective().currency == "EUR"  # cached
    monkeypatch.setattr(instance_settings, "CACHE_SECONDS", 0.0)
    await admin.get(f"{API}/usage/prices")  # any request renews a stale cache
    assert instance_settings.effective().currency == "JPY"
    # A stored value that no longer validates is ignored rather than breaking the server.
    await db_session.execute(
        text("UPDATE instance_settings SET value = '\"nope\"' WHERE key = 'currency'")
    )
    await db_session.commit()
    await admin.get(f"{API}/usage/prices")
    assert instance_settings.effective().currency == "EUR"


# --- export meta ---------------------------------------------------------------------


async def test_export_meta_equals_the_markdown_header_and_follows_the_reader(
    make_user: MakeUser,
    client_for: ClientFor,
    general_id: str,
    fake_provider: FakeProvider,
    fake_embedder: Any,
    api_client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    alice = await client_for(await make_user("alice", role="editor"))
    bob = await client_for(await make_user("bob", role="editor"))
    green = await shared_doc(alice, general_id, KERBEROS + " GREEN", title="G", tlp="green")
    from tests.test_search import make_doc

    mine = await make_doc(
        alice, general_id, KERBEROS + " MINE", title="M", visibility="personal", tlp="red"
    )
    empty = await new_session(alice)
    r = await alice.get(f"{API}/sessions/{empty}/export/meta")
    assert r.status_code == 200 and r.json() == {"tlp": None, "withheld": False}
    assert "- TLP: none" in (await export(alice, empty)).text

    sid = await new_session(alice)
    await pin(alice, sid, green)
    await pin(alice, sid, mine)
    fake_provider.deltas = ["No citation here."]
    await ask(alice, sid, "question kerberoasting")
    await share(alice, sid)

    async def meta(c: AsyncClient) -> str | None:
        r = await c.get(f"{API}/sessions/{sid}/export/meta")
        assert r.status_code == 200, r.text
        assert set(r.json()) == {"tlp", "withheld"}
        value = r.json()["tlp"]
        return str(value) if value is not None else None

    # Alice sees RED (her personal document); Bob does not. No answer is withheld from him:
    # with one, the header would be RED (test_attachment_removal.py).
    assert await meta(alice) == "red" and "- TLP: RED" in (await export(alice, sid)).text
    assert await meta(bob) == "green" and "- TLP: GREEN" in (await export(bob, sid)).text
    exports_before = len(await audit_events(db_session, "session.exported"))
    # Access is the export's: a private session of someone else is a 404; no login, 401.
    private = await new_session(alice)
    assert (await bob.get(f"{API}/sessions/{private}/export/meta")).status_code == 404
    assert (await api_client.get(f"{API}/sessions/{sid}/export/meta")).status_code == 401
    assert (await alice.get(f"{API}/sessions/{uuid.uuid4()}/export/meta")).status_code == 404
    # Reading the meta is not an export: nothing is audited for it.
    assert len(await audit_events(db_session, "session.exported")) == exports_before


# --- the TLP verdict on documents ----------------------------------------------------


async def test_documents_show_which_allowed_providers_the_tlp_policy_excludes(
    make_user: MakeUser, client_for: ClientFor, general_id: str, db_session: AsyncSession
) -> None:
    editor = await client_for(await make_user(role="editor"))
    allowed = (
        await db_session.execute(
            text("SELECT allowed_providers FROM collections WHERE id = :c"), {"c": general_id}
        )
    ).scalar_one()
    red = await editor.post(
        f"{API}/documents",
        json={"title": "Red", "collection_id": general_id, "content": "x", "tlp": "red"},
    )
    assert red.status_code == 201, red.text
    providers = {p["provider_id"]: p["tlp_excluded"] for p in red.json()["providers"]}
    assert set(providers) == set(allowed)
    assert providers["local"] is False
    assert all(excluded for p, excluded in providers.items() if p != "local")
    clear = await editor.post(
        f"{API}/documents",
        json={"title": "Clear", "collection_id": general_id, "content": "x", "tlp": "clear"},
    )
    assert all(not p["tlp_excluded"] for p in clear.json()["providers"])
    # The document's own list narrows the providers shown.
    narrow = await editor.post(
        f"{API}/documents",
        json={
            "title": "Narrow",
            "collection_id": general_id,
            "content": "x",
            "tlp": "red",
            "allowed_providers": ["local"],
        },
    )
    assert [p["provider_id"] for p in narrow.json()["providers"]] == ["local"]
    # Reclassifying a provider changes the verdict at once (the policy decides, not a flag).
    await set_locality(db_session, "claude", "local")
    detail = (await editor.get(f"{API}/documents/{red.json()['id']}")).json()
    assert {p["provider_id"]: p["tlp_excluded"] for p in detail["providers"]}["claude"] is False
    listed = (await editor.get(f"{API}/documents")).json()["items"]
    assert all("providers" in d for d in listed)


async def test_nothing_in_the_governance_responses_names_a_secret_key_or_text(
    make_user: MakeUser, client_for: ClientFor, corpus: dict[str, User]
) -> None:
    admin = await client_for(await make_user(permissions=["usage.read", "settings.manage"]))
    for path in ("/usage/me", "/usage", "/settings"):
        r = await admin.get(f"{API}{path}")
        assert "SECRET" not in r.text
