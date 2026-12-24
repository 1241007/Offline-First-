import logging
import time

from sqlalchemy import event
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from typing import AsyncGenerator
from .config import settings
import logging

logger = logging.getLogger(__name__)
_QUERY_STARTED_ATTRIBUTE = "_edunova_query_started_at"

# Allow SQLite to compile PostgreSQL JSONB columns during local development and testing
@compiles(JSONB, "sqlite")
def compile_jsonb_sqlite(type_, compiler, **kw):
    return "JSON"

class Base(DeclarativeBase):
    pass

_engine = None
_AsyncSessionLocal = None
_domain_engines: dict[str, object] = {}
_domain_session_factories: dict[str, async_sessionmaker] = {}


def _before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
    context.__dict__[_QUERY_STARTED_ATTRIBUTE] = time.perf_counter()


def _observe_query_duration(context) -> None:
    started = context.__dict__.pop(_QUERY_STARTED_ATTRIBUTE, None)
    if not isinstance(started, (int, float)):
        return
    from app.observability.metrics import DB_QUERY_DURATION_SECONDS

    DB_QUERY_DURATION_SECONDS.observe(max(0.0, time.perf_counter() - started))


def _after_cursor_execute(conn, cursor, statement, parameters, context, executemany):
    _observe_query_duration(context)


def _handle_query_error(exception_context):
    context = exception_context.execution_context
    if context is not None:
        _observe_query_duration(context)


def instrument_database_engine(engine) -> None:
    sync_engine = getattr(engine, "sync_engine", engine)
    if getattr(sync_engine, "_edunova_metrics_listeners", False):
        return
    event.listen(sync_engine, "before_cursor_execute", _before_cursor_execute)
    event.listen(sync_engine, "after_cursor_execute", _after_cursor_execute)
    event.listen(sync_engine, "handle_error", _handle_query_error)
    sync_engine._edunova_metrics_listeners = True


def update_database_pool_metrics() -> None:
    if _engine is None:
        return
    pool = _engine.sync_engine.pool
    checkedout = getattr(pool, "checkedout", None)
    size = getattr(pool, "size", None)
    if not callable(checkedout) or not callable(size):
        logger.debug("Database pool does not expose utilization metrics")
        return
    try:
        from app.observability.metrics import record_database_pool_metrics

        record_database_pool_metrics(
            checked_out=int(checkedout()),
            capacity=int(size()) + settings.db_max_overflow,
        )
    except (AttributeError, NotImplementedError, TypeError, ValueError):
        logger.debug("Database pool utilization metrics are unsupported", exc_info=True)


def build_async_engine(url: str):
    """Create an AsyncEngine configured for SQLite or PgBouncer/Neon transaction pooling."""
    if "sqlite" in url:
        engine = create_async_engine(
            url,
            connect_args={"check_same_thread": False},
        )
    else:
        connect_args = {}
        if settings.db_statement_cache_size >= 0:
            connect_args["statement_cache_size"] = settings.db_statement_cache_size
        engine = create_async_engine(
            url,
            pool_pre_ping=True,
            pool_size=settings.db_pool_size,
            max_overflow=settings.db_max_overflow,
            connect_args=connect_args,
        )
    instrument_database_engine(engine)
    return engine


def get_engine():
    global _engine
    if _engine is None:
        _engine = build_async_engine(settings.async_database_url)
    return _engine


def get_session_factory():
    global _AsyncSessionLocal
    if _AsyncSessionLocal is None:
        _AsyncSessionLocal = async_sessionmaker(get_engine(), expire_on_commit=False)
    return _AsyncSessionLocal


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with get_session_factory()() as session:
        yield session


def get_domain_engine(domain: str):
    norm_domain = (domain or "").strip().lower()
    if norm_domain not in _domain_engines:
        url = settings.get_domain_database_url(norm_domain)
        _domain_engines[norm_domain] = build_async_engine(url)
    return _domain_engines[norm_domain]


def get_domain_session_factory(domain: str):
    norm_domain = (domain or "").strip().lower()
    if norm_domain not in _domain_session_factories:
        _domain_session_factories[norm_domain] = async_sessionmaker(
            get_domain_engine(norm_domain),
            expire_on_commit=False,
        )
    return _domain_session_factories[norm_domain]


async def get_domain_db(domain: str) -> AsyncGenerator[AsyncSession, None]:
    async with get_domain_session_factory(domain)() as session:
        yield session


async def dispose_all_domain_engines() -> None:
    global _engine, _AsyncSessionLocal
    for engine in list(_domain_engines.values()):
        await engine.dispose()
    _domain_engines.clear()
    _domain_session_factories.clear()
    if _engine is not None:
        await _engine.dispose()
        _engine = None
        _AsyncSessionLocal = None
