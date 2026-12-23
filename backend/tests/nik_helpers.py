"""Setting up the integration with the Nik of ``mock_nik``, through the API as people do."""

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Any

from httpx import AsyncClient

from tests.mock_nik import KEY, URL, MockNik, served

API = "/api/v1"
NIK = f"{API}/integrations/nik"


async def ok(response: Any, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    return response.json() if response.content else None


async def set_up(
    boss: AsyncClient,
    *,
    tlp: str = "green",
    operations: Sequence[str] = (),
    reads: bool = True,
    **more: Any,
) -> dict[str, Any]:
    """Configured and on, with the read tools and ``operations`` switched on."""
    body = {"base_url": URL, "api_key": KEY, "enabled": True, "tlp": tlp, **more}
    out = await ok(await boss.patch(NIK, json=body))
    await ok(await boss.post(f"{NIK}/refresh"))
    if reads:
        await ok(await boss.post(f"{NIK}/operations/bulk", json={"enabled": True, "kind": "read"}))
    for name in operations:
        await ok(await boss.patch(f"{NIK}/operations/nik__{name}", json={"enabled": True}))
    return dict(out)


@asynccontextmanager
async def nik_ready(boss: AsyncClient, **values: Any) -> AsyncIterator[MockNik]:
    with served(MockNik()) as mock:
        await set_up(boss, **values)
        mock.requests.clear()
        yield mock
