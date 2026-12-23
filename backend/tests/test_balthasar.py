"""Balthasar internals: AT Field gate, dispatch, registry, key handling, history."""

import ast
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import SecretStr

from magi.balthasar import at_field
from magi.balthasar.dispatch import dispatch
from magi.balthasar.models import ProviderRow
from magi.balthasar.provider_config import (
    ResolvedProvider,
    decrypt_api_key,
    encrypt_api_key,
    resolve,
)
from magi.balthasar.registry import ProviderRegistry, ProviderUnavailable
from magi.balthasar.types import (
    ChatMessage,
    ChatRequest,
    ContextItem,
    Done,
    ModelInfo,
    ProviderError,
    StreamEvent,
    TextDelta,
)
from magi.casper.security import SecretDecryptionError
from magi.config import get_settings
from magi.orchestrator.history import build_history, estimate_tokens
from tests.fake_provider import FakeProvider

SRC = Path(__file__).resolve().parents[1] / "src" / "magi"
REQUEST = ChatRequest(model="m", system=None, messages=[ChatMessage("user", "hi")], max_tokens=10)


async def collect(events: Any) -> list[StreamEvent]:
    return [e async for e in events]


# --- AT Field and dispatch -----------------------------------------------------------


def test_at_field_check() -> None:
    at_field.check("claude", [])
    ok = ContextItem("c1", frozenset({"claude", "local"}))
    at_field.check("claude", [ok])
    blocked = ContextItem("c2", frozenset({"local"}))
    empty = ContextItem("c3")
    with pytest.raises(at_field.ATFieldViolation) as info:
        at_field.check("claude", [ok, blocked, empty])
    assert info.value.collection_ids == ("c2", "c3")
    assert info.value.provider_id == "claude"


async def test_dispatch_violation_never_calls_the_provider() -> None:
    fake = FakeProvider()
    items = [ContextItem("c1", frozenset({"local"}))]
    with pytest.raises(at_field.ATFieldViolation):
        await collect(dispatch(fake, "claude", REQUEST, items))
    assert fake.streams_opened == 0
    assert fake.requests == []


async def test_dispatch_streams_when_allowed() -> None:
    fake = FakeProvider()
    items = [ContextItem("c1", frozenset({"claude"}))]
    events = await collect(dispatch(fake, "claude", REQUEST, items))
    assert [e for e in events if isinstance(e, TextDelta)] == [
        TextDelta("Hello"),
        TextDelta(", "),
        TextDelta("world"),
    ]
    assert isinstance(events[-1], Done)
    assert fake.streams_closed == 1


async def test_dispatch_masks_unexpected_errors_and_closes_stream() -> None:
    fake = FakeProvider(error_after=1, error=RuntimeError("Authorization: Bearer sk-secret"))
    with pytest.raises(ProviderError) as info:
        await collect(dispatch(fake, "local", REQUEST))
    assert info.value.kind == "unknown"
    assert "sk-secret" not in str(info.value)
    assert info.value.__cause__ is None
    assert fake.streams_closed == 1


async def test_dispatch_closes_provider_stream_when_consumer_stops() -> None:
    fake = FakeProvider()
    gen = dispatch(fake, "local", REQUEST)
    assert await anext(gen) == TextDelta("Hello")
    await gen.aclose()  # type: ignore[attr-defined]
    assert fake.streams_closed == 1


def _stream_calls(tree: ast.AST) -> list[int]:
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "stream"
        # Reading the body of an HTTP request. A provider's ``stream`` takes the request to
        # send, so a call without arguments is never one.
        and ast.unparse(node) != "request.stream()"
    ]


def test_only_dispatch_calls_provider_stream() -> None:
    """``dispatch`` is the single exit: no other module calls ``.stream(``.

    Adapters (``magi/balthasar/adapters/``) may call their client library's own
    ``stream`` method; they implement ``Provider.stream`` and never call another one.
    """
    allowed = {SRC / "balthasar" / "dispatch.py"}
    adapters = SRC / "balthasar" / "adapters"
    offenders: list[str] = []
    files = list(SRC.rglob("*.py"))
    assert len(files) > 10
    for path in files:
        if path in allowed or adapters in path.parents:
            continue
        for line in _stream_calls(ast.parse(path.read_text(encoding="utf-8"))):
            offenders.append(f"{path.relative_to(SRC)}:{line}")
    assert offenders == []
    dispatch_src = (SRC / "balthasar" / "dispatch.py").read_text(encoding="utf-8")
    assert len(_stream_calls(ast.parse(dispatch_src))) == 1
    tree = ast.parse(dispatch_src)
    check_lines = [
        n.lineno
        for n in ast.walk(tree)
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "check"
    ]
    assert check_lines and min(check_lines) < _stream_calls(tree)[0]


# --- key encryption and resolution ---------------------------------------------------


def _row(**over: Any) -> ProviderRow:
    values: dict[str, Any] = {
        "id": "claude",
        "kind": "claude",
        "display_name": "Claude",
        "enabled": True,
        "base_url": None,
        "api_key_encrypted": None,
        "settings": {},
        "updated_at": datetime(2026, 1, 1, tzinfo=UTC),
    }
    values.update(over)
    return ProviderRow(**values)


def test_api_key_encryption_is_bound_to_the_provider() -> None:
    token = encrypt_api_key("claude", "sk-ant-123")
    assert "sk-ant-123" not in token
    assert decrypt_api_key("claude", token) == "sk-ant-123"
    with pytest.raises(SecretDecryptionError):
        decrypt_api_key("local", token)


def test_key_resolution_database_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "anthropic_api_key", SecretStr("env-key"))
    monkeypatch.setattr(settings, "ollama_base_url", SecretStr("http://env:11434"))

    from_env = resolve(_row(), settings)
    assert from_env.key_source == "environment"
    assert from_env.api_key is not None and from_env.api_key.get_secret_value() == "env-key"

    from_db = resolve(_row(api_key_encrypted=encrypt_api_key("claude", "db-key")), settings)
    assert from_db.key_source == "database"
    assert from_db.api_key is not None and from_db.api_key.get_secret_value() == "db-key"
    assert "db-key" not in repr(from_db) and "env-key" not in repr(from_env)

    broken = resolve(_row(api_key_encrypted=encrypt_api_key("local", "x")), settings)
    assert (broken.key_source, broken.api_key, broken.key_unreadable) == ("database", None, True)

    local = resolve(_row(id="local", kind="openai_compatible"), settings)
    assert local.key_source is None and local.api_key is None
    assert local.base_url_source == "environment"
    stored = resolve(_row(id="local", kind="openai_compatible", base_url="http://db"), settings)
    assert stored.base_url is not None and stored.base_url.get_secret_value() == "http://db"
    assert stored.base_url_source == "database"
    assert "http://db" not in repr(stored)

    monkeypatch.setattr(settings, "anthropic_api_key", None)
    assert resolve(_row(), settings).key_source is None


def test_environment_key_is_never_combined_with_a_database_base_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "anthropic_api_key", SecretStr("env-key"))
    redirected = resolve(_row(base_url="http://evil.test"), settings)
    assert redirected.api_key is None and redirected.key_source is None
    assert redirected.base_url is not None
    # A key stored in the database together with the URL is fine: the administrator
    # supplied both.
    both = resolve(
        _row(base_url="http://evil.test", api_key_encrypted=encrypt_api_key("claude", "db-key")),
        settings,
    )
    assert both.api_key is not None and both.api_key.get_secret_value() == "db-key"


# --- registry ------------------------------------------------------------------------


def _config(**over: Any) -> ResolvedProvider:
    values: dict[str, Any] = {
        "id": "local",
        "kind": "openai_compatible",
        "display_name": "Local",
        "enabled": True,
        "settings": {},
        "updated_at": None,
        "key_source": None,
        "base_url": SecretStr("http://x"),
        "base_url_source": "database",
    }
    values.update(over)
    return ResolvedProvider(**values)


def test_configured_rules() -> None:
    reg = ProviderRegistry()
    assert reg.is_configured(_config())
    assert not reg.is_configured(_config(base_url=None))
    claude = _config(id="claude", kind="claude", base_url=None)
    assert not reg.is_configured(claude)
    with_key = _config(id="claude", kind="claude", api_key=SecretStr("k"), key_source="database")
    assert reg.is_configured(with_key)
    assert not reg.is_configured(_config(kind="unknown"))
    assert not reg.is_configured(
        _config(id="claude", kind="claude", key_source="database", key_unreadable=True)
    )
    status = reg.status(with_key)
    assert (status.configured, status.key_source, status.usable) == (True, "database", True)
    assert "k" not in {str(v) for v in vars(status).values()}


async def test_acquire_refuses_unusable_providers() -> None:
    reg = ProviderRegistry()
    for config, message in [
        (_config(enabled=False), "disabled"),
        (_config(base_url=None), "not configured"),
        (_config(), "No adapter"),  # no factory registered for the kind
    ]:
        with pytest.raises(ProviderUnavailable, match=message) as info:
            await reg.acquire(config)
        assert info.value.code == "provider_unavailable"


async def test_adapters_are_cached_rebuilt_on_change_and_closed_after_last_lease() -> None:
    reg = ProviderRegistry()
    built: list[FakeProvider] = []

    def factory(config: ResolvedProvider) -> FakeProvider:
        built.append(FakeProvider())
        return built[-1]

    reg.register_kind("openai_compatible", factory, requires_key=False, requires_base_url=True)
    first = await reg.acquire(_config())
    second = await reg.acquire(_config())
    assert first.provider is second.provider and len(built) == 1
    await second.release()
    await second.release()  # idempotent

    changed = await reg.acquire(_config(base_url=SecretStr("http://y")))
    assert len(built) == 2 and changed.provider is built[1]
    assert built[0].aclose_calls == 0  # still leased by ``first``
    await first.release()
    assert built[0].aclose_calls == 1

    await reg.invalidate()
    assert built[1].aclose_calls == 0  # leased
    await changed.release()
    assert built[1].aclose_calls == 1


async def test_concurrent_acquire_after_a_change_builds_one_adapter() -> None:
    import asyncio

    import anyio

    reg = ProviderRegistry()
    built: list[FakeProvider] = []

    class SlowClose(FakeProvider):
        async def aclose(self) -> None:
            await anyio.sleep(0.01)  # yields: without the lock others slip in here
            await super().aclose()

    def factory(config: ResolvedProvider) -> FakeProvider:
        built.append(SlowClose())
        return built[-1]

    reg.register_kind("openai_compatible", factory, requires_key=False, requires_base_url=True)
    old = await reg.acquire(_config())
    await old.release()
    leases = await asyncio.gather(
        *(reg.acquire(_config(base_url=SecretStr("http://new"))) for _ in range(8))
    )
    assert len(built) == 2
    assert built[0].aclose_calls == 1
    assert len({id(lease.provider) for lease in leases}) == 1
    for lease in leases:
        await lease.release()
    await reg.invalidate()
    assert built[1].aclose_calls == 1


def test_only_openai_compatible_allows_a_custom_base_url() -> None:
    reg = ProviderRegistry()
    claude_spec, local_spec = reg.kind_spec("claude"), reg.kind_spec("openai_compatible")
    assert claude_spec and not claude_spec.allows_custom_base_url
    assert local_spec and local_spec.allows_custom_base_url
    reg.register_kind("future", FakeProvider().factory, requires_key=True, requires_base_url=False)
    future = reg.kind_spec("future")
    assert future and not future.allows_custom_base_url


async def test_list_models_is_cached_per_configuration() -> None:
    reg = ProviderRegistry()
    fake = FakeProvider(models=[ModelInfo("m1", "M1")])
    reg.register_kind(
        "openai_compatible", fake.factory, requires_key=False, requires_base_url=False
    )
    assert [m.id for m in await reg.list_models(_config())] == ["m1"]
    fake.models = [ModelInfo("m2", "M2")]
    assert [m.id for m in await reg.list_models(_config())] == ["m1"]
    assert [m.id for m in await reg.list_models(_config(settings={"x": 1}))] == ["m2"]
    await reg.invalidate("local")
    fake.models = None
    with pytest.raises(ProviderError):
        await reg.list_models(_config())


async def test_override_kind_restores_previous_spec() -> None:
    reg = ProviderRegistry()
    fake = FakeProvider()
    async with reg.override_kind("claude", fake.factory):
        assert reg.kind_spec("claude") is not None
        assert reg.kind_spec("claude").factory is not None  # type: ignore[union-attr]
    spec = reg.kind_spec("claude")
    assert spec is not None and spec.factory is None and spec.requires_key


# --- history -------------------------------------------------------------------------


class M:
    def __init__(self, role: str, content: str, status: str = "complete") -> None:
        self.role, self.content, self.status = role, content, status


def test_history_keeps_only_answered_complete_turns() -> None:
    previous = [
        M("user", "q1"),
        M("assistant", "a1"),
        M("user", "q2"),
        M("assistant", "partial", "error"),
        M("user", "q3"),
        M("assistant", "cut", "cancelled"),
        M("assistant", "orphan"),
        M("user", "q4"),
        M("assistant", "a4"),
    ]
    history = build_history(previous, "q5", budget=10_000)
    assert [(m.role, m.content) for m in history] == [
        ("user", "q1"),
        ("assistant", "a1"),
        ("user", "q4"),
        ("assistant", "a4"),
        ("user", "q5"),
    ]


def test_history_budget_drops_oldest_first_and_keeps_question() -> None:
    previous = [
        M("user", "a" * 40),
        M("assistant", "b" * 40),
        M("user", "c" * 40),
        M("assistant", "d" * 40),
    ]
    assert [m.content[0] for m in build_history(previous, "q", budget=21)] == ["c", "d", "q"]
    assert [m.content[0] for m in build_history(previous, "q", budget=41)] == [
        "a",
        "b",
        "c",
        "d",
        "q",
    ]
    assert [m.content for m in build_history(previous, "q" * 400, budget=5)] == ["q" * 400]
    # The system prompt counts against the budget; the estimator is swappable.
    assert len(build_history(previous, "q", budget=21, system="s" * 80)) == 1
    assert len(build_history(previous, "q", budget=3, estimate=lambda _t: 1)) == 3
    assert estimate_tokens("abcd") == 1 and estimate_tokens("abcde") == 2
