"""Phase 1 unit tests: split domain ORM metadata, SQLite migration lifecycles, pooling, and service entrypoints."""

from __future__ import annotations

import os
import sqlite3
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.config import Settings
from app.core.database import build_async_engine
from app.domains.ai.models import AIBase
from app.domains.auth.models import AuthBase
from app.domains.learning.models import LearningBase
from app.domains.roadmap.models import RoadmapBase
from app.services_entrypoints.ai_api import app as ai_app
from app.services_entrypoints.core_api import app as core_app
from scripts.run_domain_migrations import run_domain_command
from scripts.verify_cross_db_integrity import check_monolith_integrity


EXPECTED_DOMAIN_TABLES = {
    "auth": {"users", "refresh_tokens", "password_reset_tokens", "outbox_events", "inbox_events"},
    "learning": {
        "user_profiles",
        "course_categories",
        "courses",
        "course_modules",
        "lessons",
        "user_saved_courses",
        "user_course_progress",
        "user_lesson_progress",
        "user_revision_items",
        "outbox_events",
        "inbox_events",
    },
    "ai": {
        "conversations",
        "messages",
        "user_memories",
        "chat_generation_requests",
        "syllabus_documents",
        "syllabus_chunks",
        "learner_context_projections",
        "ai_generation_jobs",
        "outbox_events",
        "inbox_events",
    },
    "roadmap": {
        "roadmaps",
        "roadmap_items",
        "user_saved_roadmaps",
        "static_roadmap_catalog",
        "static_roadmap_tracks",
        "roadmap_assessment_sessions",
        "roadmap_generation_jobs",
        "outbox_events",
        "inbox_events",
    },
}


def test_domain_bases_are_disjoint_and_have_zero_cross_domain_fks():
    bases = {
        "auth": AuthBase,
        "learning": LearningBase,
        "ai": AIBase,
        "roadmap": RoadmapBase,
    }
    seen_business_tables: set[str] = set()
    shared_infra_tables = {"outbox_events", "inbox_events"}
    for domain, base in bases.items():
        tables = set(base.metadata.tables.keys())
        assert tables == EXPECTED_DOMAIN_TABLES[domain]
        business_tables = tables - shared_infra_tables
        assert seen_business_tables.isdisjoint(business_tables), (
            f"Overlapping business tables in {domain}: {seen_business_tables & business_tables}"
        )
        seen_business_tables |= business_tables

        for table in base.metadata.tables.values():
            for fk in table.foreign_keys:
                target_table = fk.column.table.name
                assert target_table in tables, (
                    f"Domain {domain!r} table {table.name!r} has cross-domain FK to {target_table!r}"
                )


@pytest.mark.asyncio
async def test_domain_bases_compile_on_sqlite_independently():
    for base in (AuthBase, LearningBase, AIBase, RoadmapBase):
        eng = create_async_engine(
            "sqlite+aiosqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        async with eng.begin() as conn:
            await conn.run_sync(base.metadata.create_all)
        await eng.dispose()


@pytest.mark.parametrize("domain", ("auth", "learning", "ai", "roadmap"))
def test_split_alembic_upgrade_downgrade_lifecycle_sqlite(tmp_path, domain):
    db_file = tmp_path / f"{domain}.db"
    db_url = f"sqlite:///{db_file.as_posix()}"

    run_domain_command(domain, "upgrade", "head", url=db_url)
    conn = sqlite3.connect(str(db_file))
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    conn.close()
    assert EXPECTED_DOMAIN_TABLES[domain].issubset(tables)
    assert f"alembic_version_{domain}" in tables

    run_domain_command(domain, "downgrade", "base", url=db_url)
    conn = sqlite3.connect(str(db_file))
    tables_after_down = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    conn.close()
    assert EXPECTED_DOMAIN_TABLES[domain].isdisjoint(tables_after_down)

    run_domain_command(domain, "upgrade", "head", url=db_url)
    conn = sqlite3.connect(str(db_file))
    tables_reup = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    conn.close()
    assert EXPECTED_DOMAIN_TABLES[domain].issubset(tables_reup)


def test_config_domain_urls_and_neon_pool_defaults():
    cfg = Settings(
        database_url="postgresql://fallback:pw@host:5432/monolith",
        jwt_secret_key="test-secret-key-at-least-32-bytes-long-value",
        auth_database_url="postgresql://auth:pw@localhost:5433/edunova_auth",
        auth_direct_database_url="postgresql://migrator:pw@localhost:5433/edunova_auth",
    )
    assert cfg.db_pool_size == 2
    assert cfg.db_max_overflow == 1
    assert cfg.db_statement_cache_size == 0
    assert cfg.get_domain_database_url("auth") == "postgresql+asyncpg://auth:pw@localhost:5433/edunova_auth"
    assert cfg.get_domain_database_url("auth", direct=True) == "postgresql+asyncpg://migrator:pw@localhost:5433/edunova_auth"
    assert cfg.get_domain_database_url("learning") == "postgresql+asyncpg://fallback:pw@host:5432/monolith"


def test_build_async_engine_applies_statement_cache_size_zero():
    with patch("app.core.database.create_async_engine") as mock_create:
        mock_engine = type("Dummy", (), {"sync_engine": type("Sync", (), {})()})()
        mock_create.return_value = mock_engine
        with patch("app.core.database.instrument_database_engine"):
            build_async_engine("postgresql+asyncpg://u:p@localhost:5435/edunova_ai")
    kwargs = mock_create.call_args.kwargs
    assert kwargs["connect_args"]["statement_cache_size"] == 0
    assert kwargs["pool_size"] == 2
    assert kwargs["max_overflow"] == 1


def test_service_entrypoint_route_isolation():
    core_paths = {route.path for route in core_app.routes}
    ai_paths = {route.path for route in ai_app.routes}

    assert "/api/v1/auth/login" in core_paths
    assert "/.well-known/jwks.json" in core_paths
    assert "/internal/v1/learners/{user_id}/curriculum-context" in core_paths
    assert "/api/v1/profile" in core_paths
    assert "/api/v1/courses" in core_paths
    assert "/api/v1/roadmaps" in core_paths
    assert not any(p.startswith(("/api/v1/chat", "/api/v1/retrieve", "/api/v1/memory", "/api/v1/syllabus")) for p in core_paths)

    assert "/api/v1/chat/conversations" in ai_paths
    assert "/.well-known/jwks.json" not in ai_paths
    assert "/api/v1/retrieve" in ai_paths
    assert "/api/v1/memory" in ai_paths
    assert "/api/v1/syllabus/packs" in ai_paths
    assert not any(p.startswith(("/api/v1/auth", "/api/v1/profile", "/api/v1/courses", "/api/v1/learning", "/api/v1/roadmaps")) for p in ai_paths)


@pytest.mark.asyncio
async def test_service_entrypoints_health_live_and_ready():
    eng = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    factory = async_sessionmaker(eng, expire_on_commit=False)

    with patch("app.runtime.service_app.get_domain_session_factory", return_value=factory):
        async with AsyncClient(transport=ASGITransport(app=core_app), base_url="http://test") as client:
            live = await client.get("/api/v1/health/live")
            assert live.status_code == 200
            assert live.json()["status"] == "ok"

            ready = await client.get("/api/v1/health/ready")
            assert ready.status_code == 200
            assert ready.json()["status"] == "ready"
            assert set(ready.json()["checks"].keys()) == {"db:auth", "db:learning", "db:roadmap"}

    await eng.dispose()


@pytest.mark.asyncio
async def test_verify_cross_db_integrity_detects_orphans(tmp_path):
    db_file = tmp_path / "integrity.db"
    db_url = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    eng = create_async_engine(db_url)
    from app.core.database import Base
    import app.models  # noqa: F401
    from sqlalchemy import text

    async with eng.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.execute(
            text(
                "INSERT INTO user_profiles (id, user_id, full_name, email, level, education_mode, created_at, updated_at) "
                "VALUES ('p1', 'missing-user', 'Orphan', 'orphan@example.com', 'Beginner', 'general', '2026-12-24T00:00:00Z', '2026-12-24T00:00:00Z')"
            )
        )
    await eng.dispose()

    res = await check_monolith_integrity(db_url)
    assert res["passed"] is False
    assert res["checks"]["orphan_user_profiles"]["orphan_count"] == 1
