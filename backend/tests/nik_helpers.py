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


async def definition(boss: AsyncClient, name: str) -> Any:
    """What an operation is shown as now."""
    listed = await ok(await boss.get(f"{NIK}/operations", params={"q": name, "limit": 200}))
    return next(o["definition"] for o in listed["items"] if o["name"] == name)


async def switch_on(boss: AsyncClient, name: str) -> Any:
    body = {"enabled": True, "definition": await definition(boss, name)}
    return await ok(await boss.patch(f"{NIK}/operations/{name}", json=body))


async def loosen(boss: AsyncClient, name: str, **marks: bool) -> Any:
    body = {**marks, "definition": await definition(boss, name)}
    return await ok(await boss.patch(f"{API}/tools/{name}", json=body))


async def switch_reads_on(boss: AsyncClient, **more: Any) -> Any:
    shown = (await ok(await boss.get(f"{NIK}/operations?limit=1")))["definition"]
    body = {"enabled": True, "kind": "read", "definition": shown, **more}
    return await ok(await boss.post(f"{NIK}/operations/bulk", json=body))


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
        await switch_reads_on(boss)
    for name in operations:
        await switch_on(boss, f"nik__{name}")
    return dict(out)


@asynccontextmanager
async def nik_ready(boss: AsyncClient, **values: Any) -> AsyncIterator[MockNik]:
    with served(MockNik()) as mock:
        await set_up(boss, **values)
        mock.requests.clear()
        yield mock
