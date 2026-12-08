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


def get_engine():
    global _engine
    if _engine is None:
        url = settings.async_database_url
        if "sqlite" in url:
            _engine = create_async_engine(
                url,
                connect_args={"check_same_thread": False}
            )
        else:
            _engine = create_async_engine(
                url,
                pool_pre_ping=True,
                pool_size=settings.db_pool_size,
                max_overflow=settings.db_max_overflow,
            )
        instrument_database_engine(_engine)
    return _engine

def get_session_factory():
    global _AsyncSessionLocal
    if _AsyncSessionLocal is None:
        _AsyncSessionLocal = async_sessionmaker(get_engine(), expire_on_commit=False)
    return _AsyncSessionLocal

async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with get_session_factory()() as session:
        yield session
