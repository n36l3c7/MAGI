"""Governance of wave 13: the TLP policy API, provider locality, costs and budgets, and
migration 0013."""

import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import anyio
import pytest
from alembic import command
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import AsyncSession

from magi.balthasar import costs, tlp_policy
from magi.balthasar.locality import host_is_local
from magi.balthasar.models import UsageEvent, UsagePurpose
from magi.balthasar.registry import registry
from magi.balthasar.types import ChatMessage, ChatRequest
from magi.casper import budget
from magi.casper.models import AuditEvent, Message, User
from magi.db import get_sessionmaker
from magi.orchestrator import calls
from tests.conftest import ClientFor, MakeUser, alembic_config
from tests.fake_provider import FakeProvider
from tests.helpers import record_usage, set_locality
from tests.test_migration_0009 import columns, run, tables
from tests.test_orchestrator_api import ask, new_session
from tests.test_search import make_doc

pytestmark = pytest.mark.integration

API = "/api/v1"
DEFAULT = tlp_policy.DEFAULT_POLICY.as_dict()


async def audit_events(db: AsyncSession, action: str) -> list[AuditEvent]:
    rows = (
        (
            await db.execute(
                select(AuditEvent)
                .where(AuditEvent.action == action)
                .order_by(AuditEvent.at)
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )
    await db.commit()
    return list(rows)


# --- TLP policy API ------------------------------------------------------------------


async def test_policy_is_readable_by_every_signed_in_user(
    make_user: MakeUser, client_for: ClientFor, api_client: AsyncClient
) -> None:
    reader = await client_for(await make_user(role="reader"))
    r = await reader.get(f"{API}/tlp-policy")
    assert r.status_code == 200 and r.json() == DEFAULT
    assert (await api_client.get(f"{API}/tlp-policy")).status_code == 401


async def test_policy_change_needs_collections_manage_and_is_audited(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    wanted = DEFAULT | {"green": "trusted", "red": "trusted"}
    for role_permissions in (
        ["sessions.use", "providers.manage", "settings.manage", "documents.read_shared"],
    ):
        c = await client_for(await make_user(permissions=role_permissions))
        r = await c.put(f"{API}/tlp-policy", json=wanted)
        assert r.status_code == 403
    editor = await client_for(await make_user(role="editor"))
    assert (await editor.put(f"{API}/tlp-policy", json=wanted)).status_code == 403
    assert await audit_events(db_session, "tlp_policy.updated") == []

    manager_user = await make_user(permissions=["collections.manage"])
    manager = await client_for(manager_user)
    # Validated: every level, known rules only, nothing else.
    for bad in (
        {k: v for k, v in DEFAULT.items() if k != "red"},
        DEFAULT | {"red": "nobody"},
        DEFAULT | {"purple": "any"},
        DEFAULT | {"amber+strict": "any"},
    ):
        assert (await manager.put(f"{API}/tlp-policy", json=bad)).status_code == 422
    r = await manager.put(f"{API}/tlp-policy", json=wanted)
    assert r.status_code == 200 and r.json() == wanted
    # Read right after the change (the cache was dropped), by anybody.
    assert (await editor.get(f"{API}/tlp-policy")).json() == wanted
    (event,) = await audit_events(db_session, "tlp_policy.updated")
    assert event.actor_id == manager_user.id and event.at is not None
    assert event.details["changed"] == ["green", "red"]
    assert event.details["red"] == {"before": "local", "after": "trusted"}
    assert event.details["green"] == {"before": "any", "after": "trusted"}
    # The same policy again changes nothing and records nothing.
    assert (await manager.put(f"{API}/tlp-policy", json=wanted)).status_code == 200
    assert len(await audit_events(db_session, "tlp_policy.updated")) == 1
    row = (await db_session.execute(text("SELECT red, green, updated_by FROM tlp_policy"))).one()
    assert (row[0], row[1], row[2]) == ("trusted", "trusted", manager_user.id)


async def test_cached_policy_follows_a_change_made_elsewhere_once_invalidated(
    db_session: AsyncSession,
) -> None:
    async with get_sessionmaker()() as db:
        assert (await tlp_policy.get_policy(db)).as_dict() == DEFAULT
    await db_session.execute(text("UPDATE tlp_policy SET clear = 'local'"))
    await db_session.commit()
    async with get_sessionmaker()() as db:
        assert (await tlp_policy.get_policy(db)).clear == "any"  # cached
        assert (await tlp_policy.get_policy(db, fresh=True)).clear == "local"
    tlp_policy.invalidate()
    async with get_sessionmaker()() as db:
        assert (await tlp_policy.get_policy(db)).clear == "local"


# --- provider locality ---------------------------------------------------------------


async def test_locality_is_shown_and_changed_with_providers_manage(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    reader = await client_for(await make_user(role="reader"))
    listed = {p["id"]: p["locality"] for p in (await reader.get(f"{API}/providers")).json()}
    assert listed["local"] == "local"
    assert listed["claude"] == listed["openai"] == listed["gemini"] == "external"

    editor = await client_for(await make_user(role="editor"))
    r = await editor.patch(f"{API}/providers/openai", json={"locality": "trusted"})
    assert r.status_code == 403
    admin_user = await make_user(role="admin")
    admin = await client_for(admin_user)
    assert (
        await admin.patch(f"{API}/providers/openai", json={"locality": "nearby"})
    ).status_code == 422
    r = await admin.patch(f"{API}/providers/openai", json={"locality": None})
    assert r.status_code == 422
    r = await admin.patch(f"{API}/providers/openai", json={"locality": "trusted"})
    assert r.status_code == 200 and r.json()["locality"] == "trusted"
    (event,) = await audit_events(db_session, "provider.updated")
    assert event.target_id == "openai" and event.actor_id == admin_user.id
    assert event.details["locality"] == {"before": "external", "after": "trusted"}
    assert "locality" in event.details["changed"]


@pytest.mark.parametrize(
    ("url", "local"),
    [
        ("http://localhost:11434", True),
        ("http://LOCALHOST.:11434/v1", True),
        ("http://ollama.localhost", True),
        ("http://127.0.0.1:11434", True),
        ("http://127.8.9.10", True),
        ("http://[::1]:8000/v1", True),
        ("http://10.0.0.5:11434", True),
        ("https://172.16.4.2/v1", True),
        ("http://192.168.1.20", True),
        ("http://169.254.10.1", True),
        ("http://[fe80::1]:11434", True),
        ("http://[fd00::12]", True),
        ("http://[::ffff:10.0.0.1]", True),
        ("http://ollama:11434", True),
        ("http://user:pw@ollama:11434", True),
        ("http://my-llm-box", True),
        ("http://host.docker.internal:11434", True),
        ("http://HOST.Docker.Internal.:11434/v1", True),
        ("http://gateway.docker.internal", True),
        ("https://host.containers.internal:8443", True),
        ("http://host.docker.internal.evil.example", False),
        ("http://evil.host.docker.internal", False),
        ("http://host.docker.internal.", True),
        ("http://host-docker-internal.example", False),
        ("http://docker.internal", False),
        ("http://containers.internal", False),
        ("http://ollama.internal:11434", False),
        ("https://api.openai.com/v1", False),
        ("https://llm.example.com", False),
        ("http://8.8.8.8:11434", False),
        ("http://172.32.0.1", False),
        ("http://100.64.0.1", False),
        ("http://[2001:4860::8888]", False),
        ("http://[::ffff:8.8.8.8]", False),
        ("http://0.0.0.0:11434", False),
        ("http://224.0.0.1", False),
        ("ftp://ollama", False),
        ("ollama:11434", False),
        ("//ollama", False),
        ("not a url", False),
        ("http://", False),
        ("http://[::1", False),
        ("http://-bad-", False),
        ("http://under_score", False),
        ("", False),
        ("   ", False),
        (None, False),
    ],
)
def test_host_is_local(url: str | None, local: bool) -> None:
    assert host_is_local(url) is local


async def _locality_changes(db: AsyncSession) -> list[Any]:
    events = await audit_events(db, "provider.updated")
    return [e.details for e in events if "locality" in e.details]


async def _locality(db: AsyncSession, provider: str) -> str:
    row = await db.execute(text("SELECT locality FROM providers WHERE id = :p"), {"p": provider})
    value = str(row.scalar_one())
    await db.commit()
    return value


async def _unlist(db: AsyncSession, provider: str) -> None:
    """No collection names ``provider`` (so the destination rights do not apply)."""
    await db.execute(
        text("UPDATE collections SET allowed_providers = array_remove(allowed_providers, :p)"),
        {"p": provider},
    )
    await db.commit()


async def test_moving_closer_to_local_always_needs_collections_manage(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, fake_provider: Any
) -> None:
    # ``claude`` is allowed by the seeded General collection.
    await set_locality(db_session, "claude", "external")
    operator = await client_for(await make_user(permissions=["providers.manage"]))
    r = await operator.patch(f"{API}/providers/claude", json={"locality": "trusted"})
    assert r.status_code == 403 and "collections.manage" in r.json()["detail"]["message"]
    # Moving away from local only narrows what goes out: providers.manage is enough.
    await set_locality(db_session, "claude", "trusted")
    r = await operator.patch(f"{API}/providers/claude", json={"locality": "external"})
    assert r.status_code == 200 and r.json()["locality"] == "external"
    # A provider no collection or document names: still refused.
    r = await operator.patch(f"{API}/providers/openai", json={"locality": "trusted"})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "permission_denied"
    assert await _locality(db_session, "openai") == "external"
    both = await client_for(await make_user(permissions=["providers.manage", "collections.manage"]))
    r = await both.patch(f"{API}/providers/openai", json={"locality": "trusted"})
    assert r.status_code == 200 and r.json()["locality"] == "trusted"


async def test_local_needs_a_local_address_for_everybody(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, fake_provider: Any
) -> None:
    admin = await client_for(await make_user(role="admin"))
    # openai has no base URL of its own (its public API): never local.
    r = await admin.patch(f"{API}/providers/openai", json={"locality": "local"})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "locality_not_local"
    # The tests run without OLLAMA_BASE_URL: ``local`` has no address until one is set.
    await set_locality(db_session, "local", "external")
    r = await admin.patch(f"{API}/providers/local", json={"locality": "local"})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "locality_not_local"
    # A public address in the same request: refused, nothing stored.
    r = await admin.patch(
        f"{API}/providers/local",
        json={"base_url": "https://llm.example.com/v1", "locality": "local"},
    )
    assert r.status_code == 422 and r.json()["detail"]["code"] == "locality_not_local"
    row = await db_session.execute(text("SELECT base_url FROM providers WHERE id = 'local'"))
    assert row.scalar_one() is None
    await db_session.commit()
    assert await _locality_changes(db_session) == []
    r = await admin.patch(
        f"{API}/providers/local", json={"base_url": "http://ollama:11434", "locality": "local"}
    )
    assert r.status_code == 200 and r.json()["locality"] == "local"
    # ``trusted`` is a human decision: allowed whatever the address.
    r = await admin.patch(f"{API}/providers/openai", json={"locality": "trusted"})
    assert r.status_code == 200 and r.json()["locality"] == "trusted"


async def test_a_new_destination_that_is_not_local_resets_the_locality(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, fake_provider: Any
) -> None:
    admin_user = await make_user(role="admin")
    admin = await client_for(admin_user)
    r = await admin.patch(f"{API}/providers/local", json={"base_url": "http://10.0.0.7:11434"})
    assert r.status_code == 200 and r.json()["locality"] == "local"  # still local
    assert await _locality_changes(db_session) == []
    r = await admin.patch(f"{API}/providers/local", json={"base_url": "https://llm.example.com"})
    assert r.status_code == 200 and r.json()["locality"] == "external"
    (details,) = await _locality_changes(db_session)
    assert details["locality"] == {
        "before": "local",
        "after": "external",
        "reset": "destination_changed",
    }
    assert {"base_url", "locality"} <= set(details["changed"])
    # A trusted decision does not follow a new destination either...
    await set_locality(db_session, "local", "trusted")
    r = await admin.patch(f"{API}/providers/local", json={"base_url": "https://other.example"})
    assert r.status_code == 200 and r.json()["locality"] == "external"
    # ...unless the same request makes it again.
    await set_locality(db_session, "local", "trusted")
    r = await admin.patch(
        f"{API}/providers/local", json={"base_url": "https://third.example", "locality": "trusted"}
    )
    assert r.status_code == 200 and r.json()["locality"] == "trusted"
    # Clearing the stored address: the environment default applies, none in the tests.
    r = await admin.patch(f"{API}/providers/local", json={"base_url": None})
    assert r.status_code == 200 and r.json()["locality"] == "external"


async def test_project_or_location_change_resets_the_locality(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, fake_provider: Any
) -> None:
    admin = await client_for(await make_user(role="admin"))
    await set_locality(db_session, "gemini", "trusted")
    r = await admin.patch(
        f"{API}/providers/gemini",
        json={"settings": {"project": "magi-test-2", "location": "europe-west4"}},
    )
    assert r.status_code == 200, r.text
    assert r.json()["locality"] == "external"
    (details,) = await _locality_changes(db_session)
    assert details["locality"]["reset"] == "destination_changed"


async def test_provider_named_only_by_a_document_needs_collections_manage(
    make_user: MakeUser,
    client_for: ClientFor,
    db_session: AsyncSession,
    fake_provider: Any,
    fake_embedder: Any,
    general_id: str,
) -> None:
    admin = await client_for(await make_user(role="admin"))
    doc = await make_doc(admin, general_id, "only local", visibility="shared")
    await _unlist(db_session, "local")
    await db_session.execute(
        text("UPDATE documents SET allowed_providers = ARRAY['local'] WHERE id = :d"), {"d": doc}
    )
    await db_session.commit()
    await set_locality(db_session, "local", "external")
    operator = await client_for(await make_user(permissions=["providers.manage"]))
    r = await operator.patch(f"{API}/providers/local", json={"locality": "trusted"})
    assert r.status_code == 403
    r = await operator.patch(f"{API}/providers/local", json={"base_url": "http://10.0.0.7"})
    assert r.status_code == 403 and "collections.manage" in r.json()["detail"]["message"]
    assert await _locality(db_session, "local") == "external"
    assert await audit_events(db_session, "provider.updated") == []


async def test_two_steps_with_providers_manage_alone_never_reach_local(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession, fake_provider: Any
) -> None:
    await _unlist(db_session, "local")
    await set_locality(db_session, "local", "external")
    operator = await client_for(await make_user(permissions=["providers.manage"]))
    # Step 1: a local address on a provider nothing names: allowed, locality untouched.
    r = await operator.patch(f"{API}/providers/local", json={"base_url": "http://10.0.0.7"})
    assert r.status_code == 200 and r.json()["locality"] == "external"
    # Step 2: claim it local (or trusted): refused, nothing changed, nothing audited.
    for target in ("local", "trusted"):
        r = await operator.patch(f"{API}/providers/local", json={"locality": target})
        assert r.status_code == 403, target
        assert r.json()["detail"]["code"] == "permission_denied"
    assert await _locality(db_session, "local") == "external"
    assert await _locality_changes(db_session) == []


# --- costs ---------------------------------------------------------------------------

T0 = datetime(2026, 11, 10, 12, 0, tzinfo=UTC)


async def _session_row(db: AsyncSession, owner: User, provider: str = "claude") -> uuid.UUID:
    sid = uuid.uuid4()
    await db.execute(
        text(
            "INSERT INTO sessions (id, owner_id, title, provider, model) "
            "VALUES (:id, :o, 'costs', :p, 'm1')"
        ),
        {"id": sid, "o": owner.id, "p": provider},
    )
    await db.commit()
    return sid


async def _answer(
    db: AsyncSession,
    sid: uuid.UUID,
    at: datetime,
    tokens: tuple[int | None, int | None] = (1000, 500),
    *,
    provider: str = "claude",
    model: str = "m1",
) -> uuid.UUID:
    seq = int(
        (
            await db.execute(
                text("SELECT coalesce(max(seq), 0) + 1 FROM messages WHERE session_id = :s"),
                {"s": sid},
            )
        ).scalar_one()
    )
    mid = uuid.uuid4()
    await db.execute(
        text(
            "INSERT INTO messages (id, session_id, seq, role, content, status, provider, model, "
            "input_tokens, output_tokens, created_at, updated_at) VALUES (:id, :s, :q, "
            "'assistant', 'x', 'complete', :p, :m, :i, :o, :t, :t)"
        ),
        {
            "id": mid,
            "s": sid,
            "q": seq,
            "p": provider,
            "m": model,
            "i": tokens[0],
            "o": tokens[1],
            "t": at,
        },
    )
    await db.commit()
    if tokens != (None, None):
        await record_usage(db, mid)
    return mid


async def _price(
    db: AsyncSession, valid_from: datetime, inp: str, out: str, model: str = "m1"
) -> None:
    await db.execute(
        text(
            "INSERT INTO model_prices (provider_id, model, input_per_million, "
            "output_per_million, valid_from) VALUES ('claude', :m, :i, :o, :v)"
        ),
        {"m": model, "i": Decimal(inp), "o": Decimal(out), "v": valid_from},
    )
    await db.commit()


async def _answer_costs(db: AsyncSession, ids: list[uuid.UUID]) -> dict[uuid.UUID, Any]:
    # The ledger has no link to messages: match on (provider, model, created_at) via the
    # message rows, enough for these tests (distinct per answer).
    rows = await db.execute(
        select(Message.id, costs.answer_cost())
        .select_from(UsageEvent)
        .join(
            Message,
            (Message.provider == UsageEvent.provider_id)
            & (Message.model == UsageEvent.model)
            & (Message.created_at == UsageEvent.created_at),
        )
        .where(Message.id.in_(ids))
    )
    result = {r[0]: r[1] for r in rows.all()}
    await db.commit()
    return result


async def test_cost_uses_the_price_valid_at_the_answer(
    make_user: MakeUser, db_session: AsyncSession
) -> None:
    owner = await make_user(role="editor")
    sid = await _session_row(db_session, owner)
    await _price(db_session, T0 - timedelta(days=30), "2", "10")
    first = await _answer(db_session, sid, T0)  # 1000 x 2 + 500 x 10 per million
    unknown = await _answer(db_session, sid, T0, model="no-price")
    assert await costs.month_to_date_cost(db_session, "claude", T0 + timedelta(hours=1)) == (
        Decimal("0.007")
    )
    # A new price does not rewrite the past; it applies from its valid_from on.
    await _price(db_session, T0 + timedelta(hours=2), "4", "20")
    assert await costs.month_to_date_cost(db_session, "claude", T0 + timedelta(hours=3)) == (
        Decimal("0.007")
    )
    later = await _answer(db_session, sid, T0 + timedelta(hours=4))
    found = await _answer_costs(db_session, [first, unknown, later])
    assert found[first] == Decimal("0.007") and found[later] == Decimal("0.014")
    assert found[unknown] is None  # unknown price: null per answer, 0 in totals
    assert await costs.month_to_date_cost(db_session, "claude", T0 + timedelta(hours=5)) == (
        Decimal("0.021")
    )
    # Another month, another total; answers after ``now`` are not counted.
    assert await costs.month_to_date_cost(db_session, "claude", T0 + timedelta(days=30)) == 0
    assert await costs.month_to_date_cost(db_session, "claude", T0 - timedelta(hours=1)) == 0
    assert costs.month_start(T0) == datetime(2026, 11, 1, tzinfo=UTC)


async def _budget(
    db: AsyncSession, limit: str, *, hard_stop: bool, warn: int = 80, provider: str = "claude"
) -> None:
    await db.execute(
        text(
            "INSERT INTO provider_budgets (provider_id, monthly_limit, warn_at_percent, hard_stop) "
            "VALUES (:p, :l, :w, :h) ON CONFLICT (provider_id) DO UPDATE SET "
            "monthly_limit = :l, warn_at_percent = :w, hard_stop = :h"
        ),
        {"p": provider, "l": Decimal(limit), "w": warn, "h": hard_stop},
    )
    await db.commit()


async def _warnings(db: AsyncSession) -> list[tuple[uuid.UUID, Any]]:
    rows = await db.execute(
        text("SELECT user_id, data FROM notifications WHERE kind = 'budget.warning'")
    )
    result = [(r[0], r[1]) for r in rows.all()]
    await db.commit()
    return result


async def test_budget_warning_once_per_month_to_provider_managers_only(
    make_user: MakeUser, db_session: AsyncSession
) -> None:
    manager = await make_user(role="admin")
    editor = await make_user(role="editor")
    sid = await _session_row(db_session, editor)
    await _price(db_session, T0 - timedelta(days=30), "2", "10")
    await _budget(db_session, "0.01", hard_stop=False, warn=50)
    await budget.enforce("claude", T0)  # nothing spent: no warning
    assert await _warnings(db_session) == []
    await _answer(db_session, sid, T0)  # 0.007 >= 50 % of 0.01
    await budget.enforce("claude", T0 + timedelta(minutes=1))
    await budget.enforce("claude", T0 + timedelta(minutes=2))
    warned = await _warnings(db_session)
    assert [u for u, _ in warned] == [manager.id]
    assert warned[0][1] == {"percent": 70, "month": "2026-11"}
    # Next month: below the threshold first, then once more.
    december = datetime(2026, 12, 3, tzinfo=UTC)
    await budget.enforce("claude", december)
    assert len(await _warnings(db_session)) == 1
    await _answer(db_session, sid, december)
    await budget.enforce("claude", december + timedelta(minutes=1))
    await budget.enforce("claude", december + timedelta(minutes=2))
    assert len(await _warnings(db_session)) == 2
    # A provider without a budget is never refused nor warned about.
    await budget.enforce("local", december)


async def test_hard_stop_refuses_only_at_the_limit(
    make_user: MakeUser, db_session: AsyncSession
) -> None:
    owner = await make_user(role="editor")
    sid = await _session_row(db_session, owner)
    await _price(db_session, T0 - timedelta(days=30), "2000", "10000")
    await _answer(db_session, sid, T0)  # 2 + 5
    await _budget(db_session, "7.01", hard_stop=True)
    await budget.enforce("claude", T0 + timedelta(minutes=1))  # below: passes
    await _budget(db_session, "7", hard_stop=True)
    with pytest.raises(budget.BudgetExceeded):
        await budget.enforce("claude", T0 + timedelta(minutes=1))
    await _budget(db_session, "6.5", hard_stop=True)  # beyond the limit too
    with pytest.raises(budget.BudgetExceeded):
        await budget.enforce("claude", T0 + timedelta(minutes=1))
    # Next month starts from zero.
    await budget.enforce("claude", datetime(2026, 12, 1, tzinfo=UTC))
    await _budget(db_session, "7", hard_stop=False)
    await budget.enforce("claude", T0 + timedelta(minutes=1))  # no hard stop: passes


async def _message_count(db: AsyncSession, sid: str) -> int:
    sql = text("SELECT count(*) FROM messages WHERE session_id = :s")
    n = int((await db.execute(sql, {"s": sid})).scalar_one())
    await db.commit()
    return n


async def test_a_turn_over_budget_is_refused_before_anything(
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    fake_embedder: Any,
    db_session: AsyncSession,
) -> None:
    alice = await client_for(await make_user(role="editor"))
    boss = await client_for(await make_user(role="admin"))
    sid = await new_session(alice, provider="claude")  # model llama3
    await db_session.execute(
        text(
            "INSERT INTO model_prices (provider_id, model, input_per_million, "
            "output_per_million, valid_from) VALUES ('claude', 'llama3', 1000000, 1000000, "
            "now() - interval '30 days')"
        )
    )
    await db_session.commit()
    await _budget(db_session, "100", hard_stop=True)
    events = await ask(alice, sid, "first question")  # usage 12 + 3 tokens: cost 15
    assert events[-1][0] == "done"
    assert len(fake_provider.requests) == 1
    await _budget(db_session, "15", hard_stop=True)
    before = await _message_count(db_session, sid)
    r = await alice.post(f"{API}/sessions/{sid}/messages", json={"content": "second"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "budget_exceeded"
    assert len(fake_provider.requests) == 1  # no provider call
    assert await _message_count(db_session, sid) == before  # no dangling question
    # The warning reached the provider managers, rendered for them; not the asker.
    assert (await alice.get(f"{API}/notifications")).json()["items"] == []
    (note,) = (await boss.get(f"{API}/notifications")).json()["items"]
    assert note["kind"] == "budget.warning"
    assert note["params"]["provider_name"] and note["params"]["percent"] == "100"
    assert note["link"] == {"type": "provider", "id": "claude"}
    # The session is free again: no stream, no floor held.
    await _budget(db_session, "15", hard_stop=False)
    events = await ask(alice, sid, "third question")  # still warned once this month
    assert events[-1][0] == "done" and len(fake_provider.requests) == 2
    assert len((await boss.get(f"{API}/notifications")).json()["items"]) == 1


async def test_deleting_the_session_never_lowers_the_month_to_date(
    make_user: MakeUser,
    client_for: ClientFor,
    fake_provider: FakeProvider,
    fake_embedder: Any,
    db_session: AsyncSession,
) -> None:
    alice = await client_for(await make_user(role="editor"))
    auditor = await client_for(await make_user(permissions=["usage.read"]))
    sid = await new_session(alice, provider="claude")  # model llama3
    await db_session.execute(
        text(
            "INSERT INTO model_prices (provider_id, model, input_per_million, "
            "output_per_million, valid_from) VALUES ('claude', 'llama3', 1000000, 1000000, "
            "now() - interval '30 days')"
        )
    )
    await db_session.commit()
    events = await ask(alice, sid, "first question")  # usage 12 + 3 tokens: cost 15
    assert events[-1][0] == "done"
    await _budget(db_session, "15", hard_stop=True)
    usage = (await auditor.get(f"{API}/usage", params={"group": "provider"})).json()
    mine = (await alice.get(f"{API}/usage/me")).json()
    assert usage["totals"]["answers"] == 1 and Decimal(usage["totals"]["cost"]) == 15

    assert (await alice.delete(f"{API}/sessions/{sid}")).status_code == 204
    other = await new_session(alice, provider="claude")
    r = await alice.post(f"{API}/sessions/{other}/messages", json={"content": "again"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "budget_exceeded"
    assert len(fake_provider.requests) == 1
    assert (await auditor.get(f"{API}/usage", params={"group": "provider"})).json() == usage
    assert (await alice.get(f"{API}/usage/me")).json() == mine
    budgets = (await auditor.get(f"{API}/usage/budgets")).json()["items"]
    assert Decimal(budgets[0]["month_to_date"]) == 15


async def _streaming(db: AsyncSession, owner: User, model: str = "m1") -> None:
    sid = await _session_row(db, owner)
    await db.execute(
        text(
            "INSERT INTO messages (session_id, seq, role, content, status, provider, model, "
            "created_at, updated_at) VALUES (:s, 1, 'assistant', '', 'streaming', 'claude', "
            ":m, :t, :t)"
        ),
        {"s": sid, "m": model, "t": T0},
    )
    await db.commit()


async def test_hard_stop_counts_the_worst_case_of_answers_in_flight(
    make_user: MakeUser, db_session: AsyncSession
) -> None:
    owner = await make_user(role="editor")
    # 1 per output token: one answer in flight may still cost chat_max_tokens (2048).
    await _price(db_session, T0 - timedelta(days=30), "0", "1000000")
    await _budget(db_session, "3000", hard_stop=True)
    now = T0 + timedelta(minutes=1)
    await budget.enforce("claude", now)  # nothing in flight
    await _streaming(db_session, owner)
    assert await costs.in_flight_worst_case(db_session, "claude", now, 2048) == 2048
    await budget.enforce("claude", now)  # 2048 < 3000
    await _streaming(db_session, owner)
    with pytest.raises(budget.BudgetExceeded):
        await budget.enforce("claude", now)  # 4096 >= 3000
    # A model without a price adds nothing; another provider's answers neither.
    await _budget(db_session, "4097", hard_stop=True)
    await _streaming(db_session, owner, model="no-price")
    await budget.enforce("claude", now)
    # Without the hard stop it only warns: never refused.
    await _budget(db_session, "1", hard_stop=False)
    await budget.enforce("claude", now)
    # The warning counts what was spent, not what is in flight.
    assert await _warnings(db_session) == []


async def test_hard_stop_counts_every_kind_of_call_in_flight(
    db_session: AsyncSession, fake_provider: FakeProvider
) -> None:
    """Judge, summary, suggestions, evaluation answers and model checks waiting for the
    provider count like the answers, until they end (well or badly) or expire."""
    await _price(db_session, T0 - timedelta(days=30), "0", "1000000")
    await _budget(db_session, "3000", hard_stop=True)
    now = T0 + timedelta(minutes=1)
    config = await registry.load(db_session, "claude")
    await db_session.commit()
    purposes = [p for p in UsagePurpose if p is not UsagePurpose.ANSWER]
    assert len(purposes) == 5

    async def nothing() -> list[Any]:
        return []

    async def call(purpose: UsagePurpose) -> None:
        lease = await registry.acquire(config)
        try:
            await calls.complete(
                lease,
                ChatRequest(
                    model="m1",
                    system="s",
                    messages=[ChatMessage(role="user", content="q")],
                    max_tokens=1000,
                ),
                nothing,
                purpose=purpose,
                user_id=None,
                now=now,
                timeout_seconds=30,
            )
        finally:
            await lease.release()

    async def waiting() -> int:
        found = await costs.in_flight_worst_case(db_session, "claude", now, 2048)
        await db_session.commit()
        return int(found)

    fake_provider.usage = None
    fake_provider.hang_after = 0
    for purpose in purposes:
        fake_provider.release, fake_provider.started = anyio.Event(), anyio.Event()
        async with anyio.create_task_group() as tg:
            tg.start_soon(call, purpose)
            with anyio.fail_after(5):
                await fake_provider.started.wait()
            assert await waiting() == 1000, purpose
            fake_provider.release.set()
        assert await waiting() == 0
    # Three at a time reach the limit: the next one, whatever it is for, is refused.
    fake_provider.release, fake_provider.started = anyio.Event(), anyio.Event()
    async with anyio.create_task_group() as tg:
        for number, purpose in enumerate(purposes[:3], start=1):
            tg.start_soon(call, purpose)
            await until_waiting(waiting, 1000 * number)
        with pytest.raises(budget.BudgetExceeded):
            await call(purposes[3])
        with pytest.raises(budget.BudgetExceeded):
            await budget.enforce("claude", now)
        tg.cancel_scope.cancel()
    # Cancelled calls leave nothing; a row left by a crash stops counting when it expires.
    assert await waiting() == 0
    for expires, counted in (("now() + interval '1 minute'", 500), ("now()", 500)):
        await db_session.execute(
            text(
                "INSERT INTO model_calls_in_flight (id, provider_id, model, purpose, max_tokens, "  # noqa: S608
                f"expires_at) VALUES (gen_random_uuid(), 'claude', 'm1', 'judge', 500, {expires})"
            )
        )
        await db_session.commit()
        assert await waiting() == counted


async def until_waiting(waiting: Any, expected: int) -> None:
    with anyio.fail_after(5):
        while await waiting() < expected:  # noqa: ASYNC110
            await anyio.sleep(0.01)


@pytest.mark.parametrize(
    "params",
    [
        {"to": "9999-12-31"},
        {"from": "9999-12-31T23:59:59.999999+00:00", "to": "9999-12-31T23:59:59.999999"},
        {"from": "0001-01-01", "to": "2026-01-01"},
        {"from": "2020-01-01", "to": "2026-12-31"},
        {"from": "2020-01-01"},
        {"from": "2026-13-01"},
    ],
)
async def test_usage_refuses_overflowing_and_too_long_windows(
    params: dict[str, str], make_user: MakeUser, client_for: ClientFor
) -> None:
    auditor = await client_for(await make_user(permissions=["usage.read"]))
    for path in ("/usage", "/usage/me"):
        r = await auditor.get(f"{API}{path}", params=params)
        assert r.status_code == 422, (path, r.text)
        assert r.json()["detail"]["code"] == "invalid_date"


async def test_usage_accepts_five_years_and_an_open_lower_bound(
    make_user: MakeUser, client_for: ClientFor
) -> None:
    auditor = await client_for(await make_user(permissions=["usage.read"]))
    for params in (
        {"from": "2022-01-01", "to": "2026-12-31"},
        {"to": "0001-01-01"},
        {"to": "2026-12-31"},
    ):
        r = await auditor.get(f"{API}/usage", params=params)
        assert r.status_code == 200, (params, r.text)


async def test_every_date_filter_refuses_an_overflowing_bound(
    make_user: MakeUser, client_for: ClientFor
) -> None:
    admin = await client_for(await make_user(role="admin"))
    for path, extra in (
        ("/feedback", {}),
        ("/feedback/summary", {}),
        ("/sessions/search", {"q": "kerberos"}),
    ):
        r = await admin.get(f"{API}{path}", params={**extra, "to": "9999-12-31"})
        assert r.status_code == 422, (path, r.text)
        assert r.json()["detail"]["code"] == "invalid_date"


# --- migration -----------------------------------------------------------------------

NEW_TABLES = {"tlp_policy", "model_prices", "provider_budgets", "usage_events"}


def test_0013_backfills_locality_seeds_the_policy_downgrade_and_up_again(
    test_database: URL,
) -> None:
    cfg = alembic_config()
    command.downgrade(cfg, "0012")
    try:
        assert not NEW_TABLES & tables(test_database)
        assert "locality" not in columns(test_database, "providers")
        assert "instance_settings" in tables(test_database)
        admin_perms = run(test_database, "SELECT permissions FROM roles WHERE name = 'admin'")
        assert "usage.read" not in admin_perms[0][0]
        run(
            test_database,
            "INSERT INTO providers (id, kind, display_name, base_url) VALUES "
            "('mig13-private', 'openai_compatible', 'P', 'http://10.1.2.3:11434/v1'), "
            "('mig13-compose', 'openai_compatible', 'S', 'http://ollama:11434'), "
            "('mig13-loop', 'openai_compatible', 'L', 'http://127.0.0.1:8000'), "
            "('mig13-hostgw', 'openai_compatible', 'H', 'http://host.docker.internal:11434'), "
            "('mig13-lookalike', 'openai_compatible', 'K', "
            "'http://host.docker.internal.evil.example'), "
            "('mig13-public', 'openai_compatible', 'U', 'https://llm.example.com/v1'), "
            "('mig13-publicip', 'openai_compatible', 'I', 'http://8.8.8.8:11434'), "
            "('mig13-bad', 'openai_compatible', 'B', 'not a url'), "
            "('mig13-nourl', 'openai_compatible', 'N', NULL), "
            "('mig13-cloud', 'claude', 'C', 'http://10.0.0.9')",
        )
        # A saved answer: the ledger is filled from it, owned by who asked.
        run(
            test_database,
            "INSERT INTO users (username, display_name, password_hash, role_id) "
            "SELECT 'mig13-u', 'U', 'x', id FROM roles WHERE name = 'admin'",
        )
        run(
            test_database,
            "INSERT INTO sessions (id, owner_id, title, provider, model) SELECT "
            "'00000000-0000-0000-0000-000000000013', id, 't', 'local', 'm' FROM users "
            "WHERE username = 'mig13-u'",
        )
        run(
            test_database,
            "INSERT INTO messages (session_id, seq, role, author_id, content, status, "
            "provider, model, input_tokens, output_tokens, created_at, updated_at) SELECT "
            "'00000000-0000-0000-0000-000000000013', s.seq, s.role, "
            "CASE WHEN s.role = 'user' THEN u.id END, 'x', 'complete', s.p, s.m, s.i, s.o, "
            "now(), now() FROM users u, (VALUES (1, 'user', NULL, NULL, NULL::int, NULL::int), "
            "(2, 'assistant', 'local', 'm', 40, 7), (3, 'user', NULL, NULL, NULL, NULL), "
            "(4, 'assistant', 'local', 'm', NULL, NULL)) AS s(seq, role, p, m, i, o) "
            "WHERE u.username = 'mig13-u'",
        )

        command.upgrade(cfg, "head")
        assert NEW_TABLES <= tables(test_database)
        localities = dict(run(test_database, "SELECT id, locality FROM providers"))
        # Fail closed: local only for an OpenAI-compatible provider on a local host.
        assert localities["mig13-private"] == localities["mig13-compose"] == "local"
        assert localities["mig13-loop"] == localities["mig13-hostgw"] == "local"
        for pid in (
            "mig13-public",
            "mig13-publicip",
            "mig13-bad",
            "mig13-nourl",
            "mig13-lookalike",
        ):
            assert localities[pid] == "external", pid
        assert localities["mig13-cloud"] == "external" and localities["claude"] == "external"
        assert localities["openai"] == localities["gemini"] == "external"
        # The tests run without OLLAMA_BASE_URL: ``local`` has no address, so external.
        assert localities["local"] == "external"
        ledger = run(
            test_database,
            "SELECT e.provider_id, e.model, e.input_tokens, e.output_tokens, u.username "
            "FROM usage_events e JOIN users u ON u.id = e.user_id WHERE u.username = 'mig13-u'",
        )
        assert [tuple(r) for r in ledger] == [("local", "m", 40, 7, "mig13-u")]
        policy = run(
            test_database, "SELECT id, red, amber_strict, amber, green, clear FROM tlp_policy"
        )
        assert [tuple(r) for r in policy] == [(1, "local", "trusted", "trusted", "any", "any")]
        admin_perms = run(test_database, "SELECT permissions FROM roles WHERE name = 'admin'")
        assert admin_perms[0][0].count("usage.read") == 1
        for name in ("reader", "editor"):
            perms = run(test_database, "SELECT permissions FROM roles WHERE name = :n", n=name)
            assert "usage.read" not in perms[0][0]
        # Constraints: one policy row, known values, bounded warning threshold.
        for sql in (
            "INSERT INTO tlp_policy (id, red, amber_strict, amber, green, clear) "
            "VALUES (2, 'any', 'any', 'any', 'any', 'any')",
            "UPDATE tlp_policy SET red = 'everyone'",
            "UPDATE providers SET locality = 'nearby' WHERE id = 'local'",
            "INSERT INTO provider_budgets (provider_id, monthly_limit, warn_at_percent) "
            "VALUES ('local', 1, 0)",
            "INSERT INTO model_prices (provider_id, model, input_per_million, "
            "output_per_million) VALUES ('local', 'm', -1, 0)",
        ):
            with pytest.raises(Exception):  # noqa: B017 - any integrity error
                run(test_database, sql)
        # A budget warning can be stored; downgrade removes it with the kind.
        run(
            test_database,
            "INSERT INTO notifications (user_id, kind, provider_id) "
            "SELECT id, 'budget.warning', 'local' FROM users WHERE username = 'mig13-u'",
        )
        run(
            test_database,
            "INSERT INTO provider_budgets (provider_id, monthly_limit) VALUES ('local', 5)",
        )
        command.downgrade(cfg, "0012")
        assert not NEW_TABLES & tables(test_database)
        assert run(test_database, "SELECT 1 FROM notifications WHERE kind = 'budget.warning'") == []
        admin_perms = run(test_database, "SELECT permissions FROM roles WHERE name = 'admin'")
        assert "usage.read" not in admin_perms[0][0]
    finally:
        command.upgrade(cfg, "head")
        run(
            test_database,
            "DELETE FROM sessions WHERE title = 't' AND id = "
            "'00000000-0000-0000-0000-000000000013'",
        )
        run(
            test_database,
            "DELETE FROM usage_events WHERE user_id IN "
            "(SELECT id FROM users WHERE username = 'mig13-u')",
        )
        run(test_database, "DELETE FROM providers WHERE id LIKE 'mig13-%'")
        run(test_database, "DELETE FROM users WHERE username = 'mig13-u'")
        run(test_database, "UPDATE providers SET locality = 'local' WHERE id = 'local'")
    policy = run(test_database, "SELECT red FROM tlp_policy")
    assert [r[0] for r in policy] == ["local"]
