"""Alembic environment (async)."""

import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy.engine import Connection

import magi.casper.live_models  # noqa: F401  (registers tables on the metadata)
import magi.casper.models  # noqa: F401
import magi.integrations.models  # noqa: F401
import magi.melchior.eval_models  # noqa: F401
import magi.melchior.models  # noqa: F401
import magi.orchestrator.models  # noqa: F401
from magi.backup import guard
from magi.config import get_settings
from magi.db import Base, make_engine

# With Compose this runs before the API. A database migrated past its archive could not be
# restored again, which is what an unfinished restore needs.
guard.refuse_unfinished()

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=get_settings().async_database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = make_engine()
    async with engine.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
