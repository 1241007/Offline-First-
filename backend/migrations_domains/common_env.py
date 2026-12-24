"""Shared Alembic env runner for isolated EduNova domain databases."""

from __future__ import annotations

import asyncio
import concurrent.futures
from logging.config import fileConfig
import os

from alembic import context
from sqlalchemy import MetaData, pool
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.ext.compiler import compiles


@compiles(JSONB, "sqlite")
def compile_jsonb_sqlite(type_, compiler, **kw):
    return "JSON"


def _resolve_domain_url(config, domain: str) -> str:
    url = config.get_main_option("sqlalchemy.url")
    if not url or not url.strip():
        prefix = domain.upper()
        url = (
            os.environ.get(f"{prefix}_DIRECT_DATABASE_URL")
            or os.environ.get(f"{prefix}_DATABASE_URL")
            or os.environ.get("DIRECT_DATABASE_URL")
            or os.environ.get("DATABASE_URL")
            or ""
        )
    if not url.strip():
        from app.core.config import settings

        url = settings.get_domain_database_url(domain, direct=True)
    if url.startswith("sqlite://") and "+aiosqlite" not in url:
        url = url.replace("sqlite://", "sqlite+aiosqlite://", 1)
    elif url.startswith("postgresql://") and "+asyncpg" not in url:
        url = url.replace("postgresql://", "postgresql+asyncpg://", 1)
    return url


def run_domain_env(domain: str, target_metadata: MetaData) -> None:
    """Configure and execute Alembic offline/online migrations for one domain."""
    config = context.config
    if config.config_file_name is not None:
        fileConfig(config.config_file_name)

    version_table = f"alembic_version_{domain}"

    def do_run_migrations(connection: Connection) -> None:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            version_table=version_table,
            render_as_batch=True,
        )
        with context.begin_transaction():
            context.run_migrations()

    async def run_async_migrations() -> None:
        url = _resolve_domain_url(config, domain)
        connect_args = {"statement_cache_size": 0} if "asyncpg" in url else {}
        connectable = create_async_engine(
            url,
            poolclass=pool.NullPool,
            connect_args=connect_args,
        )
        async with connectable.connect() as connection:
            await connection.run_sync(do_run_migrations)
        await connectable.dispose()

    if context.is_offline_mode():
        context.configure(
            url=_resolve_domain_url(config, domain),
            target_metadata=target_metadata,
            version_table=version_table,
            literal_binds=True,
            dialect_opts={"paramstyle": "named"},
            render_as_batch=True,
        )
        with context.begin_transaction():
            context.run_migrations()
    else:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            asyncio.run(run_async_migrations())
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool_exec:
                pool_exec.submit(asyncio.run, run_async_migrations()).result()
