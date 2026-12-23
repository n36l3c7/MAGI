"""Lists that used to come whole: at most 500 at a time, 200 when nothing is asked, and
``total`` says how many there are."""

from datetime import timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from magi.casper.clock import FakeClock
from tests.conftest import ClientFor, MakeUser

pytestmark = pytest.mark.integration

API = "/api/v1"
MANY = 203


async def check(c: AsyncClient, path: str) -> dict[str, Any]:
    """The first page of ``path``, after trying its limits."""
    first = (await c.get(path)).json()
    assert (len(first["items"]), first["total"]) == (200, MANY)
    whole = (await c.get(path, params={"limit": 500})).json()
    assert (len(whole["items"]), whole["total"]) == (MANY, MANY)
    rest = (await c.get(path, params={"offset": 200})).json()
    assert first["items"] + rest["items"] == whole["items"] and rest["total"] == MANY
    for wrong in ({"limit": 501}, {"limit": 0}, {"offset": -1}):
        assert (await c.get(path, params=wrong)).status_code == 422, wrong
    assert isinstance(first, dict)
    return first


async def test_api_keys(
    make_user: MakeUser, client_for: ClientFor, clock: FakeClock, db_session: AsyncSession
) -> None:
    user = await make_user("ann", role="admin")
    c = await client_for(user)
    await db_session.execute(
        text(
            "INSERT INTO api_keys (user_id, name, public_id, secret_hash, created_at, expires_at) "
            "SELECT :u, 'k' || n, lpad(n::text, 8, 'a'), md5(n::text), now(), :e "
            "FROM generate_series(1, :n) n"
        ),
        {"u": user.id, "e": clock.now() + timedelta(days=1), "n": MANY},
    )
    await db_session.commit()
    own = await check(c, f"{API}/api-keys")
    assert own["max_keys"] == 10  # what was there stays
    await check(c, f"{API}/users/{user.id}/api-keys")
    empty = await client_for(await make_user())
    none = (await empty.get(f"{API}/api-keys")).json()
    assert (none["items"], none["total"]) == ([], 0)


async def test_evaluation_cases(
    make_user: MakeUser, client_for: ClientFor, db_session: AsyncSession
) -> None:
    c = await client_for(await make_user(role="admin"))
    await db_session.execute(
        text(
            "INSERT INTO eval_cases (question, kind) SELECT 'q' || n, 'exact' "
            "FROM generate_series(1, :n) n"
        ),
        {"n": MANY},
    )
    await db_session.commit()
    await check(c, f"{API}/evaluation/cases")
