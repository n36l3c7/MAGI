"""Client address resolution behind reverse proxies."""

import ipaddress
from collections.abc import Iterator
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.client_address import resolve_client_address
from magi.casper.models import AuditEvent, LoginSession
from magi.config import ConfigurationError, Settings, get_settings
from tests.conftest import DEFAULT_PASSWORD, MakeUser

TRUSTED = (ipaddress.ip_network("10.0.0.0/24"), ipaddress.ip_network("fd00::/8"))


@pytest.mark.parametrize(
    ("peer", "forwarded", "expected"),
    [
        # no peer
        (None, ["1.2.3.4"], None),
        # untrusted peer: the header is ignored entirely
        ("203.0.113.5", ["6.6.6.6"], "203.0.113.5"),
        ("not-an-ip", ["6.6.6.6"], "not-an-ip"),
        # trusted peer, single hop
        ("10.0.0.5", ["203.0.113.9"], "203.0.113.9"),
        # trusted peer without header
        ("10.0.0.5", [], "10.0.0.5"),
        ("10.0.0.5", [""], "10.0.0.5"),
        # two trusted hops
        ("10.0.0.5", ["203.0.113.9, 10.0.0.7"], "203.0.113.9"),
        ("10.0.0.5", ["203.0.113.9", "10.0.0.7"], "203.0.113.9"),
        # spoofed leftmost entries are ignored
        ("10.0.0.5", ["6.6.6.6, 203.0.113.9"], "203.0.113.9"),
        ("10.0.0.5", ["6.6.6.6", "203.0.113.9"], "203.0.113.9"),
        # everything trusted
        ("10.0.0.5", ["10.0.0.7, 10.0.0.8"], "10.0.0.5"),
        # garbage entry stops the walk at the closest trusted hop
        ("10.0.0.5", ["6.6.6.6, garbage"], "10.0.0.5"),
        ("10.0.0.5", ["6.6.6.6, garbage, 10.0.0.7"], "10.0.0.7"),
        ("10.0.0.5", ["garbage, 203.0.113.9"], "203.0.113.9"),
        # IPv6
        ("fd00::1", ["2001:db8::9"], "2001:db8::9"),
        ("fd00::1", ["[2001:db8::9]:443"], "2001:db8::9"),
        ("2001:db8::1", ["fd00::5"], "2001:db8::1"),
        # ports on IPv4
        ("10.0.0.5", ["203.0.113.9:5555"], "203.0.113.9"),
        ("10.0.0.5", ["203.0.113.9:port"], "10.0.0.5"),
        # IPv4-mapped IPv6
        ("::ffff:10.0.0.5", ["::ffff:203.0.113.9"], "203.0.113.9"),
        ("10.0.0.5", ["::ffff:10.0.0.7, ::ffff:203.0.113.9"], "203.0.113.9"),
        ("::ffff:203.0.113.5", ["6.6.6.6"], "::ffff:203.0.113.5"),
        # whitespace
        ("10.0.0.5", ["  203.0.113.9  "], "203.0.113.9"),
    ],
)
def test_resolve_client_address(
    peer: str | None, forwarded: list[str], expected: str | None
) -> None:
    assert resolve_client_address(peer, forwarded, TRUSTED) == expected


def test_no_trusted_proxies_never_reads_the_header() -> None:
    assert resolve_client_address("10.0.0.5", ["6.6.6.6"], ()) == "10.0.0.5"


# --- settings -------------------------------------------------------------------------


def make(value: str | None) -> Settings:
    values: dict[str, Any] = {
        "database_url": "postgresql://u:p@h/d",
        "MAGI_SECRET_KEY": "k" * 48,
    }
    if value is not None:
        values["MAGI_TRUSTED_PROXIES"] = value
    return Settings(_env_file=None, **values)  # type: ignore[call-arg]


def test_trusted_proxies_parsing() -> None:
    parsed = make("172.31.250.10, 10.0.0.0/8 ,fd00::/8,192.168.1.7/24").trusted_proxies
    assert parsed == (
        ipaddress.ip_network("172.31.250.10/32"),
        ipaddress.ip_network("10.0.0.0/8"),
        ipaddress.ip_network("fd00::/8"),
        ipaddress.ip_network("192.168.1.0/24"),
    )


@pytest.mark.parametrize("value", [None, "", "   ", " , "])
def test_trusted_proxies_blank_is_empty(value: str | None) -> None:
    assert make(value).trusted_proxies == ()


@pytest.mark.parametrize(
    "value", ["10.0.0.1; evil", "proxy.example", "10.0.0.1,300.1.1.1", "1.2.3.4/40"]
)
def test_trusted_proxies_invalid(value: str) -> None:
    with pytest.raises(ValueError, match="MAGI_TRUSTED_PROXIES"):
        make(value)


def test_get_settings_reports_invalid_proxies(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MAGI_TRUSTED_PROXIES", "10.0.0.1, nope")
    get_settings.cache_clear()
    try:
        with pytest.raises(ConfigurationError, match="MAGI_TRUSTED_PROXIES"):
            get_settings()
    finally:
        get_settings.cache_clear()


# --- API ------------------------------------------------------------------------------


@pytest.fixture
def trusted_peer(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("MAGI_TRUSTED_PROXIES", "10.0.0.0/24")
    get_settings.cache_clear()
    yield
    monkeypatch.undo()
    get_settings.cache_clear()


async def _login_ip(
    app: object, db_session: AsyncSession, username: str, peer: str, forwarded: str
) -> tuple[str | None, str | None]:
    transport = ASGITransport(app=app, client=(peer, 40000))  # type: ignore[arg-type]
    async with AsyncClient(transport=transport, base_url="http://test") as c:
        response = await c.post(
            "/api/v1/auth/login",
            json={"username": username, "password": DEFAULT_PASSWORD},
            headers={"X-Forwarded-For": forwarded},
        )
    assert response.status_code == 200, response.text
    db_session.expire_all()
    session_ip = (await db_session.execute(select(LoginSession.ip))).scalars().one()
    events = (await db_session.execute(select(AuditEvent))).scalars().all()
    audit_ips = {e.details.get("ip") for e in events if e.details and "ip" in e.details}
    assert len(audit_ips) == 1
    return session_ip, audit_ips.pop()


@pytest.mark.integration
async def test_login_records_forwarded_address_from_trusted_peer(
    app: object, db_session: AsyncSession, make_user: MakeUser, trusted_peer: None
) -> None:
    user = await make_user()
    ips = await _login_ip(app, db_session, user.username, "10.0.0.5", "6.6.6.6, 203.0.113.9")
    assert ips == ("203.0.113.9", "203.0.113.9")


@pytest.mark.integration
async def test_login_ignores_forwarded_address_from_untrusted_peer(
    app: object, db_session: AsyncSession, make_user: MakeUser, trusted_peer: None
) -> None:
    user = await make_user()
    ips = await _login_ip(app, db_session, user.username, "198.51.100.7", "203.0.113.9")
    assert ips == ("198.51.100.7", "198.51.100.7")
