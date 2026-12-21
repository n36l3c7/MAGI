"""Migration 0005: schema, seed, downgrade and upgrade again."""

import asyncio

import pytest
from alembic import command
from sqlalchemy import inspect, text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from tests.conftest import alembic_config

pytestmark = pytest.mark.integration

MELCHIOR_TABLES = {
    "collections",
    "documents",
    "document_versions",
    "chunks",
    "version_chunks",
    "entities",
    "chunk_entities",
    "document_entity_overrides",
}


async def _inspect(url: URL) -> tuple[set[str], set[str], list[str]]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            tables = set(await conn.run_sync(lambda c: inspect(c).get_table_names()))
            extensions = set(
                (await conn.execute(text("SELECT extname FROM pg_extension"))).scalars()
            )
            indexes = (
                (
                    await conn.execute(
                        text("SELECT indexname FROM pg_indexes WHERE tablename = 'chunks'")
                    )
                )
                .scalars()
                .all()
            )
            return tables, extensions, sorted(indexes)
    finally:
        await engine.dispose()


async def _general(url: URL) -> list[str]:
    engine = create_async_engine(url, poolclass=NullPool)
    try:
        async with engine.connect() as conn:
            row = (
                await conn.execute(text("SELECT name, allowed_providers FROM collections"))
            ).all()
            providers = set((await conn.execute(text("SELECT id FROM providers"))).scalars())
            assert [r[0] for r in row] == ["General"]
            # Providers seeded later (openai, gemini) are never added to it.
            assert set(row[0][1]) == {"claude", "local"} <= providers
            return sorted(row[0][1])
    finally:
        await engine.dispose()


def test_0005_schema_and_roundtrip(test_database: URL) -> None:
    cfg = alembic_config()
    tables, extensions, indexes = asyncio.run(_inspect(test_database))
    assert MELCHIOR_TABLES <= tables and {"pg_trgm", "vector"} <= extensions
    assert {"ix_chunks_embedding_hnsw", "ix_chunks_tsv", "ix_chunks_content_trgm"} <= set(indexes)
    asyncio.run(_general(test_database))

    command.downgrade(cfg, "0004")
    tables, extensions, _ = asyncio.run(_inspect(test_database))
    assert not MELCHIOR_TABLES & tables and "pg_trgm" not in extensions
    assert "providers" in tables

    command.upgrade(cfg, "head")
    tables, extensions, _ = asyncio.run(_inspect(test_database))
    assert MELCHIOR_TABLES <= tables and "pg_trgm" in extensions
    asyncio.run(_general(test_database))
