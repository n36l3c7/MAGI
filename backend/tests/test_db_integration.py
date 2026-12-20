import pytest
from sqlalchemy import text

from magi import db

pytestmark = [pytest.mark.integration, pytest.mark.usefixtures("require_db")]


async def test_ping() -> None:
    await db.ping()


async def test_vector_extension_installed() -> None:
    async with db.get_engine().connect() as conn:
        result = await conn.execute(text("SELECT 1 FROM pg_extension WHERE extname = 'vector'"))
        assert result.scalar_one_or_none() == 1
