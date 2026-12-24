"""Integration verification against the 4 isolated Docker PostgreSQL + pgvector instances."""

from __future__ import annotations

import os
import socket
import uuid
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.database import dispose_all_domain_engines
from app.services_entrypoints.ai_api import app as ai_app
from app.services_entrypoints.core_api import app as core_app
from scripts.run_domain_migrations import DEFAULT_DOCKER_DIRECT_URLS, run_for_domains
from scripts.verify_neon_rls_and_pooling import (
    DEFAULT_AI_RUNTIME_URL,
    DEFAULT_PROBE_URL,
    verify_ai_runtime_rls_and_pooling,
)

DOCKER_RUNTIME_URLS = {
    "auth": "postgresql+asyncpg://edunova_auth_runtime:edunova_auth_runtime_dev@localhost:5433/edunova_auth",
    "learning": "postgresql+asyncpg://edunova_learning_runtime:edunova_learning_runtime_dev@localhost:5434/edunova_learning",
    "ai": "postgresql+asyncpg://edunova_ai_runtime:edunova_ai_runtime_dev@localhost:5435/edunova_ai",
    "roadmap": "postgresql+asyncpg://edunova_roadmap_runtime:edunova_roadmap_runtime_dev@localhost:5436/edunova_roadmap",
}


def _docker_postgres_available() -> bool:
    for port in (5433, 5434, 5435, 5436):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1.0):
                pass
        except OSError:
            return False
    return True


pytestmark = pytest.mark.skipif(
    not _docker_postgres_available(),
    reason="Docker 4-DB PostgreSQL stack (ports 5433-5436) is not running.",
)


@pytest.mark.asyncio
async def test_four_postgres_domains_migrations_isolation_rls_and_pooling():
    # 1. Run upgrade -> downgrade -> upgrade across all 4 isolated PostgreSQL databases
    run_for_domains(("auth", "learning", "ai", "roadmap"), "upgrade", "head", use_docker_defaults=True)
    run_for_domains(("auth", "learning", "ai", "roadmap"), "downgrade", "base", use_docker_defaults=True)
    run_for_domains(("auth", "learning", "ai", "roadmap"), "upgrade", "head", use_docker_defaults=True)

    # 2. Verify zero cross-domain foreign keys and strict table isolation
    expected_tables = {
        "auth": {"users", "refresh_tokens", "password_reset_tokens", "outbox_events", "inbox_events", "alembic_version_auth"},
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
            "alembic_version_learning",
        },
        "ai": {
            "conversations",
            "messages",
            "user_memories",
            "chat_generation_requests",
            "syllabus_documents",
            "syllabus_chunks",
            "syllabus_chunks_class_9",
            "syllabus_chunks_class_10",
            "syllabus_chunks_class_11",
            "syllabus_chunks_class_12",
            "syllabus_chunk_id_registry",
            "outbox_events",
            "inbox_events",
            "alembic_version_ai",
        },
        "roadmap": {
            "roadmaps",
            "roadmap_items",
            "user_saved_roadmaps",
            "roadmap_assessment_sessions",
            "roadmap_generation_jobs",
            "outbox_events",
            "inbox_events",
            "alembic_version_roadmap",
        },
    }

    shared_infra_tables = {"outbox_events", "inbox_events"}
    for domain, direct_url in DEFAULT_DOCKER_DIRECT_URLS.items():
        eng = create_async_engine(direct_url, connect_args={"statement_cache_size": 0})
        async with eng.connect() as conn:
            tbl_rows = await conn.execute(
                text("SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'")
            )
            actual_tables = {r[0] for r in tbl_rows.fetchall()}
            assert expected_tables[domain].issubset(actual_tables)
            # Confirm no foreign business table from other domains leaked into this DB
            other_tables = set().union(*(v - shared_infra_tables for k, v in expected_tables.items() if k != domain))
            assert actual_tables.isdisjoint(other_tables)
        await eng.dispose()

    # 3. Verify AI non-owner runtime RLS, partitioned routing, trigger sync, FTS, and statement_cache_size=0
    rls_report = await verify_ai_runtime_rls_and_pooling(DEFAULT_AI_RUNTIME_URL, DEFAULT_PROBE_URL)
    assert rls_report["passed"] is True
    assert rls_report["runtime_role"]["rolsuper"] is False
    assert rls_report["runtime_role"]["rolbypassrls"] is False
    assert rls_report["runtime_partition_and_registry"]["registry_synced"] is True
    assert rls_report["runtime_partition_and_registry"]["partition_routed"] is True
    assert rls_report["fts_repeat_ok"] is True
    assert all(entry["denied"] for entry in rls_report["restricted_probe_denied"].values())

    # 4. Verify vector cosine query works on partitioned AI DB under runtime role
    ai_rt_eng = create_async_engine(
        DOCKER_RUNTIME_URLS["ai"],
        pool_size=2,
        max_overflow=1,
        connect_args={"statement_cache_size": 0},
    )
    doc_id = str(uuid.uuid4())
    chunk_id = str(uuid.uuid4())
    vec = "[" + ",".join(["0.05"] * 384) + "]"
    async with ai_rt_eng.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO syllabus_documents (id, title, board, class_grade, subject, source_url, ingestion_status) "
                "VALUES (:id, 'Vec Doc', 'CBSE', '12', 'Physics', 'https://cbseacademic.nic.in/p12.pdf', 'completed')"
            ),
            {"id": doc_id},
        )
        await conn.execute(
            text(
                "INSERT INTO syllabus_chunks (id, document_id, content, chunk_index, board, class_grade, subject, embedding) "
                "VALUES (:id, :doc_id, 'Gauss law electric flux.', 0, 'CBSE', '12', 'Physics', CAST(:emb AS vector))"
            ),
            {"id": chunk_id, "doc_id": doc_id, "emb": vec},
        )
        dist = (
            await conn.execute(
                text(
                    "SELECT embedding <=> CAST(:emb AS vector) AS dist "
                    "FROM syllabus_chunks WHERE id = :id AND class_grade = '12'"
                ),
                {"id": chunk_id, "emb": vec},
            )
        ).scalar()
        assert dist is not None and float(dist) < 1e-5
        await conn.execute(text("DELETE FROM syllabus_chunks WHERE id = :id"), {"id": chunk_id})
        await conn.execute(text("DELETE FROM syllabus_documents WHERE id = :id"), {"id": doc_id})
    await ai_rt_eng.dispose()

    # 5. Verify core_api and ai_api /health/ready against live Docker runtime DBs
    await dispose_all_domain_engines()
    from app.core.config import settings

    with (
        patch.object(settings, "auth_database_url", DOCKER_RUNTIME_URLS["auth"]),
        patch.object(settings, "learning_database_url", DOCKER_RUNTIME_URLS["learning"]),
        patch.object(settings, "ai_database_url", DOCKER_RUNTIME_URLS["ai"]),
        patch.object(settings, "roadmap_database_url", DOCKER_RUNTIME_URLS["roadmap"]),
    ):
        async with AsyncClient(transport=ASGITransport(app=core_app), base_url="http://test") as core_c:
            r_core = await core_c.get("/api/v1/health/ready")
            assert r_core.status_code == 200
            assert r_core.json()["status"] == "ready"
        async with AsyncClient(transport=ASGITransport(app=ai_app), base_url="http://test") as ai_c:
            r_ai = await ai_c.get("/api/v1/health/ready")
            assert r_ai.status_code == 200
            assert r_ai.json()["checks"]["db:ai"]["ok"] is True

        # 6. Phase 2: Split-DB Auth -> Learning outbox/inbox provisioning across separate PostgreSQL instances
        from app.core.outbox import sweep_pending_outbox_events
        from app.core.database import get_domain_session_factory
        from app.services.auth_service import AuthService
        from app.services.profile_service import ProfileService
        from app.schemas.auth import RegisterRequest
        import app.api.routes.profile  # noqa: F401 - ensures learning inbox handler is registered

        auth_factory = get_domain_session_factory("auth")
        learning_factory = get_domain_session_factory("learning")
        probe_email = f"phase2_split_{uuid.uuid4().hex[:8]}@example.com"
        probe_user_id = None
        with patch.object(settings, "outbox_inline_dispatch", False):
            async with auth_factory() as auth_sess:
                reg = await AuthService(auth_sess).register(
                    RegisterRequest(
                        fullName="Split PG Learner",
                        email=probe_email,
                        password="Password123!",
                    )
                )
                probe_user_id = reg.user.id

            # Before outbox sweep, Learning DB has no profile -> get_profile returns None (202 pending)
            async with learning_factory() as learn_sess:
                assert await ProfileService(learn_sess).get_profile(probe_user_id) is None

            # Sweep Auth outbox -> delivers IDENTITY_USER_CREATED to Learning PostgreSQL DB
            async with auth_factory() as auth_sess:
                sweep = await sweep_pending_outbox_events(auth_sess, domain="auth", limit=20)
                assert sweep.published >= 1

            async with learning_factory() as learn_sess:
                prof = await ProfileService(learn_sess).get_profile(probe_user_id)
                assert prof is not None
                assert prof.full_name == "Split PG Learner"
                # Cleanup test rows across both isolated Postgres DBs
                await learn_sess.execute(
                    text("DELETE FROM user_profiles WHERE user_id = :uid"),
                    {"uid": probe_user_id},
                )
                await learn_sess.execute(
                    text("DELETE FROM outbox_events WHERE aggregate_id = :uid"),
                    {"uid": probe_user_id},
                )
                await learn_sess.execute(
                    text("DELETE FROM inbox_events WHERE aggregate_id = :uid"),
                    {"uid": probe_user_id},
                )
                await learn_sess.commit()

            async with auth_factory() as auth_sess:
                await auth_sess.execute(
                    text("DELETE FROM outbox_events WHERE aggregate_id = :uid"),
                    {"uid": probe_user_id},
                )
                await auth_sess.execute(
                    text("DELETE FROM users WHERE id = :uid"),
                    {"uid": probe_user_id},
                )
                await auth_sess.commit()

    await dispose_all_domain_engines()
