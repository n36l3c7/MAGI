import pytest
from httpx import AsyncClient

from magi import __version__, db


async def test_health_ok(client: AsyncClient) -> None:
    response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": __version__}


async def test_ready_ok(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_ping() -> None:
        return None

    monkeypatch.setattr(db, "ping", fake_ping)
    response = await client.get("/health/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ready"}


async def test_ready_unavailable(client: AsyncClient, monkeypatch: pytest.MonkeyPatch) -> None:
    async def failing_ping() -> None:
        raise ConnectionError("secret-host:5432 refused")

    monkeypatch.setattr(db, "ping", failing_ping)
    response = await client.get("/health/ready")
    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}
    assert "secret-host" not in response.text
