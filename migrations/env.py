"""How Alembic reaches the database: Alembic's async template (`alembic init -t async`), with the models' metadata.

`alembic upgrade head` in this folder reads alembic.ini; main.alembic_config gives the same settings from code.
"""

import asyncio
import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from main import Base

config = context.config

# On the command line, alembic.ini sets up logging, and ACME_DATABASE_URL, when it is set, names the database, as it
# does for the service (step 6.3), so the two never work on different files. A Config made in code, as main.migrate
# makes, has no file: it names its own database and leaves logging alone.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)
    if os.environ.get("ACME_DATABASE_URL"):
        config.set_main_option("sqlalchemy.url", os.environ["ACME_DATABASE_URL"].replace("%", "%%"))

# What the tables should look like: autogenerate and main.drift compare the database with it.
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """`alembic upgrade head --sql`: write the SQL out instead of running it, for a team that applies it by hand."""
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    # render_as_batch: SQLite can change little of a table in place, so Alembic's batch mode copies the table to a
    # new one when a migration needs it. It is how migrations that change a column work on SQLite.
    context.configure(connection=connection, target_metadata=target_metadata, render_as_batch=True)
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
