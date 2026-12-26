"""Integration verification against the 4 isolated Docker PostgreSQL + pgvector instances."""

from __future__ import annotations

import os
import socket
import uuid
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text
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
            "learner_context_projections",
            "ai_generation_jobs",
            "outbox_events",
            "inbox_events",
            "alembic_version_ai",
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
        # Verify ai_0004 non-owner DML privileges on learner_context_projections
        proj_uid = str(uuid.uuid4())
        await conn.execute(
            text(
                "INSERT INTO learner_context_projections "
                "(user_id, context_version, education_mode, board, class_grade, subject, preferred_language, account_status, updated_at) "
                "VALUES (:uid, 1, 'school', 'CBSE', '10', 'Science', 'en', 'active', NOW())"
            ),
            {"uid": proj_uid},
        )
        got_ver = (
            await conn.execute(
                text("SELECT context_version FROM learner_context_projections WHERE user_id = :uid"),
                {"uid": proj_uid},
            )
        ).scalar()
        assert got_ver == 1
        await conn.execute(
            text("UPDATE learner_context_projections SET context_version = 2 WHERE user_id = :uid"),
            {"uid": proj_uid},
        )
        await conn.execute(
            text("DELETE FROM learner_context_projections WHERE user_id = :uid"),
            {"uid": proj_uid},
        )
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

        # 6. Phase 2: Split-DB Auth -> Learning HTTP + outbox/inbox provisioning across separate PostgreSQL instances
        from app.core.database import get_domain_session_factory
        from app.core.rate_limit import limiter

        auth_factory = get_domain_session_factory("auth")
        learning_factory = get_domain_session_factory("learning")
        probe_email = f"phase2_split_{uuid.uuid4().hex[:8]}@example.com"
        probe_user_id = None
        internal_token = settings.get_internal_service_token()
        assert internal_token is not None

        prev_limiter = limiter.enabled
        limiter.enabled = False
        try:
            with patch.object(settings, "outbox_inline_dispatch", False):
                async with AsyncClient(
                    transport=ASGITransport(app=core_app), base_url="http://test"
                ) as core_c:
                    reg_resp = await core_c.post(
                        "/api/v1/auth/register",
                        json={
                            "fullName": "Split PG Learner",
                            "email": probe_email,
                            "password": "Password123!",
                        },
                    )
                    assert reg_resp.status_code == 201, reg_resp.text
                    probe_user_id = reg_resp.json()["user"]["id"]
                    token = reg_resp.json()["accessToken"]

                    # Identity-only /api/v1/auth/me succeeds from Auth DB
                    me_resp = await core_c.get(
                        "/api/v1/auth/me",
                        headers={"Authorization": f"Bearer {token}"},
                    )
                    assert me_resp.status_code == 200
                    assert me_resp.json()["fullName"] == "Split PG Learner"

                    # Before outbox sweep, GET /api/v1/profile against Learning DB returns 202
                    p_pending = await core_c.get(
                        "/api/v1/profile",
                        headers={"Authorization": f"Bearer {token}"},
                    )
                    assert p_pending.status_code == 202
                    assert p_pending.json()["code"] == "PROFILE_PROVISIONING"

                    # Sweep Auth outbox via HTTP -> delivers IDENTITY_USER_CREATED to Learning PostgreSQL DB
                    sweep_resp = await core_c.post(
                        "/internal/v1/outbox/sweep",
                        json={"domain": "auth", "limit": 20},
                        headers={"X-Internal-Service-Token": internal_token},
                    )
                    assert sweep_resp.status_code == 200
                    assert sweep_resp.json()["domain"] == "auth"
                    assert sweep_resp.json()["published"] >= 1

                    # GET /api/v1/profile now returns 200 from Learning DB
                    p_ready = await core_c.get(
                        "/api/v1/profile",
                        headers={"Authorization": f"Bearer {token}"},
                    )
                    assert p_ready.status_code == 200
                    assert p_ready.json()["fullName"] == "Split PG Learner"

                    # 7. Phase 3: Core API -> AI API cross-DB HTTP outbox sync + fail-closed checks
                    import httpx as _httpx
                    from app.core import outbox as _outbox_mod

                    # Simulate isolated processes: Core sweep only sees learning handler locally,
                    # so delivery to AI must use HTTP -> ai_app /internal/v1/events/deliver.
                    saved_ai_handler = _outbox_mod._DOMAIN_HANDLERS.get("ai")
                    real_async_client = _httpx.AsyncClient

                    class _SplitServiceHttpClient:
                        def __init__(self, *args, **kwargs):
                            self._timeout = kwargs.get("timeout", 5.0)

                        async def __aenter__(self):
                            return self

                        async def __aexit__(self, exc_type, exc, tb):
                            return False

                        async def _dispatch(self, method: str, url: str, **kwargs):
                            if url.startswith("http://ai-internal.local"):
                                path = url[len("http://ai-internal.local") :]
                                async with real_async_client(
                                    transport=ASGITransport(app=ai_app),
                                    base_url="http://ai-internal.local",
                                    timeout=self._timeout,
                                ) as c:
                                    return await c.request(method, path, **kwargs)
                            if url.startswith("http://learning-internal.local"):
                                path = url[len("http://learning-internal.local") :]
                                async with real_async_client(
                                    transport=ASGITransport(app=core_app),
                                    base_url="http://learning-internal.local",
                                    timeout=self._timeout,
                                ) as c:
                                    return await c.request(method, path, **kwargs)
                            raise AssertionError(f"Unexpected HTTP call: {method} {url}")

                        async def post(self, url: str, **kwargs):
                            return await self._dispatch("POST", url, **kwargs)

                        async def get(self, url: str, **kwargs):
                            return await self._dispatch("GET", url, **kwargs)

                    # Fail closed with 503 before Learning URL is reachable and before projection exists
                    async with AsyncClient(transport=ASGITransport(app=ai_app), base_url="http://test") as ai_c:
                        r_unavail = await ai_c.get(
                            "/api/v1/syllabus/packs",
                            headers={"Authorization": f"Bearer {token}"},
                        )
                        assert r_unavail.status_code == 503
                        assert r_unavail.json()["code"] == "LEARNER_CONTEXT_UNAVAILABLE"

                    # Fail closed with 409 when Learning HTTP returns 202 for an unprovisioned user
                    unprov_uid = str(uuid.uuid4())
                    unprov_token = reg_resp.json()["accessToken"]
                    from app.core.security import create_access_token
                    unprov_jwt = create_access_token(user_id=unprov_uid, email=f"{unprov_uid}@example.com")
                    with (
                        patch.object(settings, "learning_service_internal_url", "http://learning-internal.local"),
                        patch("app.services.learner_context_resolver.httpx.AsyncClient", _SplitServiceHttpClient),
                    ):
                        async with AsyncClient(transport=ASGITransport(app=ai_app), base_url="http://test") as ai_c:
                            r_pending = await ai_c.get(
                                "/api/v1/syllabus/packs",
                                headers={"Authorization": f"Bearer {unprov_jwt}"},
                            )
                            assert r_pending.status_code == 409
                            assert r_pending.json()["code"] == "PROFILE_CONTEXT_PENDING"

                    # Seed CBSE Class 10 Science and Class 12 Physics chunks in AI Postgres DB
                    ai_factory = get_domain_session_factory("ai")
                    doc10_id = str(uuid.uuid4())
                    doc12_id = str(uuid.uuid4())
                    chunk10_id = str(uuid.uuid4())
                    chunk12_id = str(uuid.uuid4())
                    async with ai_factory() as ai_sess:
                        await ai_sess.execute(
                            text(
                                "INSERT INTO syllabus_documents (id, title, board, class_grade, subject, source_url, ingestion_status, chunk_count) "
                                "VALUES (:d10, 'CBSE Class 10 Science Curriculum 2026-27', 'CBSE', '10', 'Science', 'https://cbseacademic.nic.in/curriculum_2026/sec_science.pdf', 'completed', 1), "
                                "(:d12, 'CBSE Class 12 Physics Curriculum 2026-27', 'CBSE', '12', 'Physics', 'https://cbseacademic.nic.in/curriculum_2026/sr_physics.pdf', 'completed', 1)"
                            ),
                            {"d10": doc10_id, "d12": doc12_id},
                        )
                        await ai_sess.execute(
                            text(
                                "INSERT INTO syllabus_chunks (id, document_id, content, chunk_index, board, class_grade, subject, content_hash, corpus_version) "
                                "VALUES (:c10, :d10, 'CBSE Class 10 Science passage.', 0, 'CBSE', '10', 'Science', 'h10', '1.0'), "
                                "(:c12, :d12, 'CBSE Class 12 Physics passage.', 0, 'CBSE', '12', 'Physics', 'h12', '1.0')"
                            ),
                            {"c10": chunk10_id, "d10": doc10_id, "c12": chunk12_id, "d12": doc12_id},
                        )
                        await ai_sess.commit()

                    try:
                        # Update profile on core_api and deliver LEARNER_PROFILE_UPDATED over HTTP to ai_api
                        with (
                            patch.object(settings, "outbox_dispatch_mode", "http"),
                            patch.object(settings, "ai_service_internal_url", "http://ai-internal.local"),
                            patch.object(settings, "outbox_inline_dispatch", False),
                            patch("app.core.outbox.httpx.AsyncClient", _SplitServiceHttpClient),
                        ):
                            put_resp = await core_c.put(
                                "/api/v1/profile",
                                headers={"Authorization": f"Bearer {token}"},
                                json={
                                    "full_name": "Split PG Learner",
                                    "email": probe_email,
                                    "interests": "Science",
                                    "level": "Class 10",
                                    "education_mode": "school",
                                    "board": "CBSE",
                                    "class_grade": "10",
                                    "subject": "Science",
                                    "preferred_language": "en",
                                },
                            )
                            assert put_resp.status_code == 200

                            # Remove local AI handler during Core sweep so HTTP delivery path runs
                            _outbox_mod._DOMAIN_HANDLERS.pop("ai", None)
                            http_deliveries = []
                            try:
                                # Restore AI handler only while ai_app handles the incoming HTTP POST
                                class _AiHttpClient(_SplitServiceHttpClient):
                                    async def _dispatch(self, method: str, url: str, **kwargs):
                                        http_deliveries.append((method, url))
                                        if saved_ai_handler is not None:
                                            _outbox_mod._DOMAIN_HANDLERS["ai"] = saved_ai_handler
                                        try:
                                            return await super()._dispatch(method, url, **kwargs)
                                        finally:
                                            _outbox_mod._DOMAIN_HANDLERS.pop("ai", None)

                                with patch("app.core.outbox.httpx.AsyncClient", _AiHttpClient):
                                    learn_sweep = await core_c.post(
                                        "/internal/v1/outbox/sweep",
                                        json={"domain": "learning", "limit": 20},
                                        headers={"X-Internal-Service-Token": internal_token},
                                    )
                                    assert learn_sweep.status_code == 200
                                    assert learn_sweep.json()["published"] >= 1
                                    assert any(
                                        u.endswith("/internal/v1/events/deliver")
                                        for _, u in http_deliveries
                                    )
                            finally:
                                if saved_ai_handler is not None:
                                    _outbox_mod._DOMAIN_HANDLERS["ai"] = saved_ai_handler

                        # ai_api now enforces school CBSE Class 10 projection from AI DB
                        async with AsyncClient(transport=ASGITransport(app=ai_app), base_url="http://test") as ai_c:
                            r_packs = await ai_c.get(
                                "/api/v1/syllabus/packs",
                                headers={"Authorization": f"Bearer {token}"},
                            )
                            assert r_packs.status_code == 200
                            pack_ids = [p["pack_id"] for p in r_packs.json()["packs"]]
                            assert "cbse-10-science" in pack_ids
                            assert "cbse-12-physics" not in pack_ids

                            r_forbid = await ai_c.get(
                                "/api/v1/syllabus/packs/cbse-12-physics/manifest",
                                headers={"Authorization": f"Bearer {token}"},
                            )
                            assert r_forbid.status_code == 403
                    finally:
                        async with ai_factory() as ai_sess:
                            await ai_sess.execute(
                                text("DELETE FROM syllabus_chunks WHERE id IN (:c10, :c12)"),
                                {"c10": chunk10_id, "c12": chunk12_id},
                            )
                            await ai_sess.execute(
                                text("DELETE FROM syllabus_documents WHERE id IN (:d10, :d12)"),
                                {"d10": doc10_id, "d12": doc12_id},
                            )
                            await ai_sess.execute(
                                text("DELETE FROM learner_context_projections WHERE user_id = :uid"),
                                {"uid": probe_user_id},
                            )
                            await ai_sess.execute(
                                text("DELETE FROM inbox_events WHERE aggregate_id = :uid"),
                                {"uid": probe_user_id},
                            )
                            await ai_sess.commit()
        finally:
            limiter.enabled = prev_limiter

        if probe_user_id:
            async with learning_factory() as learn_sess:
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


@pytest.mark.asyncio
async def test_phase4_postgres_ai_roadmap_async_generation_and_deletion(monkeypatch):
    """Verify ai_0005 runtime grants, split core_api<->ai_api WAITING_FOR_AI resume, and IDENTITY_USER_DELETED cleanup on Docker Postgres."""
    from datetime import datetime, timezone
    from unittest.mock import AsyncMock
    import httpx as _httpx

    from app.contracts.events import DomainEventEnvelope, EventType, IdentityUserDeletedPayload
    from app.core import outbox as _outbox_mod
    from app.core.config import settings
    from app.core.database import dispose_all_domain_engines, get_domain_session_factory
    from app.core.rate_limit import limiter
    from app.core.security import create_access_token
    from app.domains.roadmap.models import RoadmapAssessmentSession, RoadmapGenerationJob
    from app.services.ai_curriculum_service import drain_ai_generation_tasks
    from app.services.roadmap_job_worker import RoadmapJobWorker
    from tests.test_ai_roadmap_contract_boundary import _sample_canonical_blueprint

    run_for_domains(("auth", "learning", "ai", "roadmap"), "upgrade", "head", use_docker_defaults=True)

    await dispose_all_domain_engines()
    monkeypatch.setenv("AUTH_DATABASE_URL", DOCKER_RUNTIME_URLS["auth"])
    monkeypatch.setenv("LEARNING_DATABASE_URL", DOCKER_RUNTIME_URLS["learning"])
    monkeypatch.setenv("AI_DATABASE_URL", DOCKER_RUNTIME_URLS["ai"])
    monkeypatch.setenv("ROADMAP_DATABASE_URL", DOCKER_RUNTIME_URLS["roadmap"])
    monkeypatch.setattr(settings, "auth_database_url", DOCKER_RUNTIME_URLS["auth"])
    monkeypatch.setattr(settings, "learning_database_url", DOCKER_RUNTIME_URLS["learning"])
    monkeypatch.setattr(settings, "ai_database_url", DOCKER_RUNTIME_URLS["ai"])
    monkeypatch.setattr(settings, "roadmap_database_url", DOCKER_RUNTIME_URLS["roadmap"])

    # 1. Verify non-owner edunova_ai_runtime DML on ai_generation_jobs (ai_0005)
    ai_rt_eng = create_async_engine(DOCKER_RUNTIME_URLS["ai"], connect_args={"statement_cache_size": 0})
    probe_gen_id = str(uuid.uuid4())
    probe_uid = str(uuid.uuid4())
    async with ai_rt_eng.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO ai_generation_jobs (id, requester_service, requester_user_id, capability_id, idempotency_key, input_schema_version, request_payload, usage_metadata, status, timeout_seconds, created_at, updated_at) "
                "VALUES (:gid, 'roadmap', :uid, 'curriculum_full_compose', :idem, 1, CAST(:req AS jsonb), CAST('{}' AS jsonb), 'QUEUED', 45.0, NOW(), NOW())"
            ),
            {"gid": probe_gen_id, "uid": probe_uid, "idem": f"idem-{probe_gen_id}", "req": '{"domain": "Python"}'},
        )
        cnt = await conn.scalar(text("SELECT COUNT(*) FROM ai_generation_jobs WHERE id = :gid"), {"gid": probe_gen_id})
        assert cnt == 1
        await conn.execute(text("UPDATE ai_generation_jobs SET status = 'COMPLETED' WHERE id = :gid"), {"gid": probe_gen_id})
        await conn.execute(text("DELETE FROM ai_generation_jobs WHERE id = :gid"), {"gid": probe_gen_id})
    await ai_rt_eng.dispose()

    # 2. Split core_api (Roadmap+Learning+Auth) <-> ai_api async generation & deletion on Postgres
    pg_uid = str(uuid.uuid4())
    pg_email = f"phase4_{uuid.uuid4().hex[:8]}@example.com"
    internal_token = settings.get_internal_service_token() or "phase4-pg-internal-secret"
    monkeypatch.setattr(settings, "internal_service_token", internal_token)
    jwt_token = create_access_token(user_id=pg_uid, email=pg_email)

    auth_factory = get_domain_session_factory("auth")
    learning_factory = get_domain_session_factory("learning")
    ai_factory = get_domain_session_factory("ai")
    roadmap_factory = get_domain_session_factory("roadmap")

    async with auth_factory() as a_sess:
        await a_sess.execute(
            text(
                "INSERT INTO users (id, email, display_name, hashed_password, is_active, is_verified, created_at, updated_at) "
                "VALUES (:uid, :email, 'Phase4 Learner', 'hash', TRUE, TRUE, NOW(), NOW())"
            ),
            {"uid": pg_uid, "email": pg_email},
        )
        await a_sess.commit()

    async with learning_factory() as l_sess:
        await l_sess.execute(
            text(
                "INSERT INTO user_profiles (id, user_id, full_name, email, interests, level, education_mode, preferred_language, account_status, context_version, created_at, updated_at) "
                "VALUES (:pid, :uid, 'Phase4 Learner', :email, 'Python', 'Beginner', 'general', 'en', 'active', 1, NOW(), NOW())"
            ),
            {"pid": str(uuid.uuid4()), "uid": pg_uid, "email": pg_email},
        )
        await l_sess.commit()

    real_client = _httpx.AsyncClient
    saved_roadmap_handler = _outbox_mod._DOMAIN_HANDLERS.get("roadmap")

    class _PgSplitHttpClient:
        def __init__(self, *args, **kwargs):
            self._timeout = kwargs.get("timeout", 10.0)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def _dispatch(self, method: str, url: str, **kwargs):
            if url.startswith("http://ai-internal.local"):
                async with real_client(transport=ASGITransport(app=ai_app), base_url="http://ai-internal.local", timeout=self._timeout) as c:
                    return await c.request(method, url[len("http://ai-internal.local"):], **kwargs)
            if url.startswith("http://core-internal.local") or url.startswith("http://roadmap-internal.local"):
                prefix = "http://core-internal.local" if url.startswith("http://core-internal.local") else "http://roadmap-internal.local"
                if "/internal/v1/events/deliver" in url and saved_roadmap_handler is not None:
                    _outbox_mod._DOMAIN_HANDLERS["roadmap"] = saved_roadmap_handler
                try:
                    async with real_client(transport=ASGITransport(app=core_app), base_url=prefix, timeout=self._timeout) as c:
                        return await c.request(method, url[len(prefix):], **kwargs)
                finally:
                    if "/internal/v1/events/deliver" in url:
                        _outbox_mod._DOMAIN_HANDLERS.pop("roadmap", None)
            raise AssertionError(f"Unexpected HTTP call: {method} {url}")

        async def post(self, url: str, **kwargs):
            return await self._dispatch("POST", url, **kwargs)

        async def get(self, url: str, **kwargs):
            return await self._dispatch("GET", url, **kwargs)

    prev_limiter = limiter.enabled
    limiter.enabled = False
    blueprint = _sample_canonical_blueprint()
    try:
        # Remove local roadmap handler so AI outbox exercises HTTP -> core_app /internal/v1/events/deliver
        _outbox_mod._DOMAIN_HANDLERS.pop("roadmap", None)
        with (
            monkeypatch.context() as mp,
        ):
            mp.setattr(settings, "learning_service_internal_url", "http://core-internal.local")
            mp.setattr(settings, "ai_service_internal_url", "http://ai-internal.local")
            mp.setattr(settings, "roadmap_service_internal_url", "http://roadmap-internal.local")
            mp.setattr(settings, "outbox_dispatch_mode", "http")
            mp.setattr("app.services.roadmap_internal_clients.httpx.AsyncClient", _PgSplitHttpClient)
            mp.setattr("app.core.outbox.httpx.AsyncClient", _PgSplitHttpClient)
            mp.setattr(
                "app.services.ai_curriculum_service.AICurriculumService.compose_full_curriculum",
                AsyncMock(return_value={"blueprint": blueprint, "enriched": True}),
            )

            async with real_client(transport=ASGITransport(app=core_app), base_url="http://test") as core_c:
                start_resp = await core_c.post(
                    "/api/v1/roadmaps/personalized/start",
                    headers={"Authorization": f"Bearer {jwt_token}"},
                    json={"domain": "Python", "goal": "Master FastAPI", "level": "Beginner", "weekly_hours": 6.0},
                )
                assert start_resp.status_code in (200, 201), start_resp.text
                sess_id = start_resp.json()["id"]

                async with roadmap_factory() as rm_sess:
                    s_row = await rm_sess.get(RoadmapAssessmentSession, sess_id)
                    assert s_row is not None
                    s_row.state = "READY_FOR_GENERATION"
                    await rm_sess.commit()

                gen_resp = await core_c.post(
                    f"/api/v1/roadmaps/personalized/session/{sess_id}/generate",
                    headers={"Authorization": f"Bearer {jwt_token}"},
                    json={"idempotencyKey": f"pg4-{sess_id}"},
                )
                assert gen_resp.status_code == 202
                job_id = gen_resp.json()["jobId"]

            worker = RoadmapJobWorker(session_factory=roadmap_factory)
            claimed = await worker.process_next_available_job(use_ai=True)
            assert claimed == job_id

            async with roadmap_factory() as rm_sess:
                j_wait = await rm_sess.get(RoadmapGenerationJob, job_id)
                assert j_wait is not None and j_wait.status == "WAITING_FOR_AI"

            await drain_ai_generation_tasks()

            async with roadmap_factory() as rm_sess:
                j_ready = await rm_sess.get(RoadmapGenerationJob, job_id)
                assert j_ready is not None and j_ready.status == "QUEUED"
                assert j_ready.stage == "AI_READY"

            resumed = await worker.process_next_available_job(use_ai=True)
            assert resumed == job_id

            async with roadmap_factory() as rm_sess:
                j_done = await rm_sess.get(RoadmapGenerationJob, job_id)
                assert j_done is not None and j_done.status == "COMPLETED"
                assert j_done.roadmap_id is not None

            # Verify IDENTITY_USER_DELETED cascade across both AI & Roadmap Postgres DBs
            if saved_roadmap_handler is not None:
                _outbox_mod._DOMAIN_HANDLERS["roadmap"] = saved_roadmap_handler
            del_env = DomainEventEnvelope(
                event_id=str(uuid.uuid4()),
                event_type=EventType.IDENTITY_USER_DELETED,
                aggregate_id=pg_uid,
                payload=IdentityUserDeletedPayload(user_id=pg_uid, deleted_at=datetime.now(timezone.utc)),
            ).model_dump(mode="json")

            async with real_client(transport=ASGITransport(app=ai_app), base_url="http://test") as ai_c:
                r_del_ai = await ai_c.post(
                    "/internal/v1/events/deliver",
                    json={"target_domain": "ai", "envelope": del_env},
                    headers={"X-Internal-Service-Token": internal_token},
                )
                assert r_del_ai.status_code == 200

            async with real_client(transport=ASGITransport(app=core_app), base_url="http://test") as core_c:
                r_del_rm = await core_c.post(
                    "/internal/v1/events/deliver",
                    json={"target_domain": "roadmap", "envelope": del_env},
                    headers={"X-Internal-Service-Token": internal_token},
                )
                assert r_del_rm.status_code == 200

            async with ai_factory() as ai_sess:
                ai_rem = await ai_sess.scalar(
                    text("SELECT COUNT(*) FROM ai_generation_jobs WHERE requester_user_id = :uid"),
                    {"uid": pg_uid},
                )
                assert ai_rem == 0
            async with roadmap_factory() as rm_sess:
                rm_rem = await rm_sess.scalar(
                    text("SELECT COUNT(*) FROM roadmaps WHERE user_id = :uid AND is_system = FALSE"),
                    {"uid": pg_uid},
                )
                job_rem = await rm_sess.scalar(
                    text("SELECT COUNT(*) FROM roadmap_generation_jobs WHERE user_id = :uid"),
                    {"uid": pg_uid},
                )
                assert rm_rem == 0 and job_rem == 0
    finally:
        if saved_roadmap_handler is not None:
            _outbox_mod._DOMAIN_HANDLERS["roadmap"] = saved_roadmap_handler
        limiter.enabled = prev_limiter
        for factory, cleanup_sql in (
            (ai_factory, ("DELETE FROM outbox_events WHERE aggregate_id = :id", "DELETE FROM inbox_events WHERE aggregate_id = :id")),
            (roadmap_factory, ("DELETE FROM inbox_events WHERE aggregate_id = :id",)),
            (learning_factory, ("DELETE FROM user_profiles WHERE user_id = :id",)),
            (auth_factory, ("DELETE FROM users WHERE id = :id",)),
        ):
            async with factory() as s:
                for sql in cleanup_sql:
                    await s.execute(text(sql), {"id": pg_uid})
                await s.commit()
        await dispose_all_domain_engines()


@pytest.mark.asyncio
async def test_phase7_five_services_e2e_postgres(monkeypatch):
    """Run all 5 extracted services (without core_api) end-to-end against 4 live Docker Postgres DBs."""
    from datetime import datetime, timedelta, timezone
    import json as _json
    from unittest.mock import AsyncMock

    import httpx as _httpx
    import jwt as _jwt

    from app.core.config import settings
    from app.core.database import get_domain_session_factory
    from app.core.rate_limit import limiter
    from app.core.security import clear_jwt_caches, create_access_token
    from app.domains.roadmap.models import RoadmapAssessmentSession, RoadmapGenerationJob
    from app.services.ai_curriculum_service import drain_ai_generation_tasks
    from app.services.auth_service import AuthService
    from app.services_entrypoints.auth_api import app as auth_app
    from app.services_entrypoints.learning_api import app as learning_app
    from app.services_entrypoints.roadmap_api import app as roadmap_app
    from app.services_entrypoints.roadmap_worker_api import app as roadmap_worker_app
    from tests.test_ai_roadmap_contract_boundary import _sample_canonical_blueprint
    from tests.test_phase7_five_service_extraction import (
        _gen_rsa_pem_pair,
        _start_jwks_http_server,
    )

    run_for_domains(("auth", "learning", "ai", "roadmap"), "upgrade", "head", use_docker_defaults=True)
    await dispose_all_domain_engines()

    monkeypatch.setenv("AUTH_DATABASE_URL", DOCKER_RUNTIME_URLS["auth"])
    monkeypatch.setenv("LEARNING_DATABASE_URL", DOCKER_RUNTIME_URLS["learning"])
    monkeypatch.setenv("AI_DATABASE_URL", DOCKER_RUNTIME_URLS["ai"])
    monkeypatch.setenv("ROADMAP_DATABASE_URL", DOCKER_RUNTIME_URLS["roadmap"])
    monkeypatch.setattr(settings, "auth_database_url", DOCKER_RUNTIME_URLS["auth"])
    monkeypatch.setattr(settings, "learning_database_url", DOCKER_RUNTIME_URLS["learning"])
    monkeypatch.setattr(settings, "ai_database_url", DOCKER_RUNTIME_URLS["ai"])
    monkeypatch.setattr(settings, "roadmap_database_url", DOCKER_RUNTIME_URLS["roadmap"])

    priv1, pub1 = _gen_rsa_pem_pair()
    priv2, _ = _gen_rsa_pem_pair()
    jwks_doc = {"keys": []}
    jwks_server, jwks_url = _start_jwks_http_server(lambda: jwks_doc)

    real_client = _httpx.AsyncClient
    app_router_map = {
        "http://auth-pg.local": auth_app,
        "http://learning-pg.local": learning_app,
        "http://ai-pg.local": ai_app,
        "http://roadmap-pg.local": roadmap_app,
        "http://worker-pg.local": roadmap_worker_app,
    }

    class _PgFiveServiceHttpClient:
        def __init__(self, *args, **kwargs):
            self._timeout = kwargs.get("timeout", 10.0)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def request(self, method: str, url: str, **kwargs):
            for base, target_app in app_router_map.items():
                if url.startswith(base):
                    path = url[len(base) :]
                    async with real_client(
                        transport=ASGITransport(app=target_app),
                        base_url=base,
                        timeout=self._timeout,
                    ) as c:
                        return await c.request(method, path, **kwargs)
            raise AssertionError(f"Unrouted Postgres 5-service URL: {method} {url}")

        async def get(self, url: str, **kwargs):
            return await self.request("GET", url, **kwargs)

        async def post(self, url: str, **kwargs):
            return await self.request("POST", url, **kwargs)

    pg_email = f"phase7_{uuid.uuid4().hex[:8]}@example.com"
    doc10_id = f"p7-pg-doc10-{uuid.uuid4().hex[:8]}"
    doc12_id = f"p7-pg-doc12-{uuid.uuid4().hex[:8]}"
    user_id: str | None = None
    blueprint = _sample_canonical_blueprint()
    prev_limiter = limiter.enabled
    limiter.enabled = False
    ai_rt_eng = create_async_engine(DOCKER_RUNTIME_URLS["ai"], connect_args={"statement_cache_size": 0})
    try:
        clear_jwt_caches()
        internal_token = settings.get_internal_service_token() or "phase7-pg-internal-secret"
        internal_headers = {"X-Internal-Service-Token": internal_token}

        monkeypatch.setattr(settings, "internal_service_token", internal_token)
        monkeypatch.setattr(settings, "jwt_signing_algorithm", "RS256")
        monkeypatch.setattr(settings, "jwt_key_id", "pg-k1")
        monkeypatch.setattr(settings, "jwt_private_key_pem", priv1)
        monkeypatch.setattr(settings, "jwt_public_key_pem", None)
        monkeypatch.setattr(settings, "jwt_additional_public_keys_json", None)
        monkeypatch.setattr(settings, "jwt_jwks_url", None)
        monkeypatch.setattr(settings, "jwt_jwks_cooldown_seconds", 0.0)
        monkeypatch.setattr(settings, "jwt_accept_legacy_hs256", False)
        monkeypatch.setattr(settings, "learning_service_internal_url", "http://learning-pg.local")
        monkeypatch.setattr(settings, "ai_service_internal_url", "http://ai-pg.local")
        monkeypatch.setattr(settings, "roadmap_service_internal_url", "http://roadmap-pg.local")
        monkeypatch.setattr(settings, "roadmap_worker_internal_url", "http://worker-pg.local")
        monkeypatch.setattr(settings, "outbox_dispatch_mode", "http")
        monkeypatch.setattr(settings, "outbox_inline_dispatch", False)

        monkeypatch.setattr("app.core.outbox.httpx.AsyncClient", _PgFiveServiceHttpClient)
        monkeypatch.setattr("app.services.learner_context_resolver.httpx.AsyncClient", _PgFiveServiceHttpClient)
        monkeypatch.setattr("app.services.roadmap_internal_clients.httpx.AsyncClient", _PgFiveServiceHttpClient)
        monkeypatch.setattr("app.services.roadmap_worker_dispatcher.httpx.AsyncClient", _PgFiveServiceHttpClient)

        async with real_client(transport=ASGITransport(app=auth_app), base_url="http://auth") as ac:
            reg = await ac.post(
                "/api/v1/auth/register",
                json={
                    "full_name": "Phase7 PG Learner",
                    "email": pg_email,
                    "password": "StrongPassword!123",
                },
            )
            assert reg.status_code == 201, reg.text
            tok1 = reg.json()["accessToken"]
            jwks_doc["keys"] = (await ac.get("/.well-known/jwks.json")).json()["keys"]
            me = await ac.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok1}"})
            assert me.status_code == 200
            user_id = me.json()["id"]
            assert "education_mode" not in me.json()

        monkeypatch.setattr(settings, "jwt_private_key_pem", None)
        monkeypatch.setattr(settings, "jwt_jwks_url", jwks_url)
        clear_jwt_caches()

        async with real_client(transport=ASGITransport(app=learning_app), base_url="http://learning") as lc:
            assert (await lc.get("/api/v1/profile", headers={"Authorization": f"Bearer {tok1}"})).status_code == 202

        async with real_client(transport=ASGITransport(app=auth_app), base_url="http://auth") as ac:
            sw = await ac.post("/internal/v1/outbox/sweep", json={"domain": "auth"}, headers=internal_headers)
            assert sw.status_code == 200 and sw.json()["published"] == 1

        async with real_client(transport=ASGITransport(app=learning_app), base_url="http://learning") as lc:
            assert (await lc.get("/api/v1/profile", headers={"Authorization": f"Bearer {tok1}"})).status_code == 200
            await lc.post("/internal/v1/outbox/sweep", json={"domain": "learning"}, headers=internal_headers)

        # Rotate key -> key-v2 verified over live JWKS on learning/ai/roadmap
        monkeypatch.setattr(settings, "jwt_private_key_pem", priv2)
        monkeypatch.setattr(settings, "jwt_key_id", "pg-k2")
        async with real_client(transport=ASGITransport(app=auth_app), base_url="http://auth") as ac:
            monkeypatch.setattr(
                settings,
                "jwt_additional_public_keys_json",
                _json.dumps([{"kid": "pg-k1", "public_key_pem": pub1, "alg": "RS256"}]),
            )
            jwks_doc["keys"] = (await ac.get("/.well-known/jwks.json")).json()["keys"]
        tok2 = create_access_token(user_id, pg_email, key_id="pg-k2")
        monkeypatch.setattr(settings, "jwt_private_key_pem", None)
        monkeypatch.setattr(settings, "jwt_additional_public_keys_json", None)

        hs_bad = _jwt.encode(
            {"sub": user_id, "type": "access", "exp": int((datetime.now(timezone.utc) + timedelta(minutes=5)).timestamp())},
            settings.jwt_secret_key,
            algorithm="HS256",
        )
        async with real_client(transport=ASGITransport(app=learning_app), base_url="http://learning") as lc:
            assert (await lc.get("/api/v1/profile", headers={"Authorization": f"Bearer {hs_bad}"})).status_code == 401
            upd = await lc.put(
                "/api/v1/profile",
                headers={"Authorization": f"Bearer {tok2}"},
                json={
                    "full_name": "Phase7 PG Learner",
                    "email": pg_email,
                    "level": "Beginner",
                    "education_mode": "school",
                    "board": "CBSE",
                    "class_grade": "10",
                    "subject": "Science",
                    "preferred_language": "en",
                },
            )
            assert upd.status_code == 200
            await lc.post("/internal/v1/outbox/sweep", json={"domain": "learning"}, headers=internal_headers)

        # Seed authorized CBSE Class 10 & 12 packs in AI DB (under non-owner runtime role + RLS)
        async with ai_rt_eng.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO syllabus_documents (id, title, board, class_grade, subject, language, source_url, corpus_version, ingestion_status, chunk_count, created_at, updated_at) "
                    "VALUES (:id1, 'CBSE Class 10 Science Curriculum 2026-27', 'CBSE', '10', 'Science', 'en', 'https://cbseacademic.nic.in/curriculum_2026/sec_science.pdf', '1.0', 'completed', 1, NOW(), NOW()), "
                    "(:id2, 'CBSE Class 12 Physics Curriculum 2026-27', 'CBSE', '12', 'Physics', 'en', 'https://cbseacademic.nic.in/curriculum_2026/sr_physics.pdf', '1.0', 'completed', 1, NOW(), NOW())"
                ),
                {"id1": doc10_id, "id2": doc12_id},
            )
            await conn.execute(
                text(
                    "INSERT INTO syllabus_chunks (id, document_id, content, chunk_index, board, class_grade, subject, chapter, language, corpus_version, content_hash, embedding_model, embedding_version, created_at, updated_at) "
                    "VALUES (:cid1, :id1, 'CBSE Class 10 Science content', 0, 'CBSE', '10', 'Science', 'Ch1', 'en', '1.0', 'h10', 'intfloat/multilingual-e5-small', '1.0', NOW(), NOW()), "
                    "(:cid2, :id2, 'CBSE Class 12 Physics content', 0, 'CBSE', '12', 'Physics', 'Ch1', 'en', '1.0', 'h12', 'intfloat/multilingual-e5-small', '1.0', NOW(), NOW())"
                ),
                {"cid1": str(uuid.uuid4()), "id1": doc10_id, "cid2": str(uuid.uuid4()), "id2": doc12_id},
            )

        async with real_client(transport=ASGITransport(app=ai_app), base_url="http://ai") as aic:
            assert (await aic.get("/api/v1/syllabus/packs/cbse-10-science/manifest", headers={"Authorization": f"Bearer {tok2}"})).status_code == 200
            assert (await aic.get("/api/v1/syllabus/packs/cbse-12-physics/manifest", headers={"Authorization": f"Bearer {tok2}"})).status_code == 403

        # Extracted roadmap_api <-> roadmap_worker_api <-> ai_api generation
        async with real_client(transport=ASGITransport(app=roadmap_app), base_url="http://roadmap") as rc:
            st = await rc.post(
                "/api/v1/roadmaps/personalized/start",
                headers={"Authorization": f"Bearer {tok2}"},
                json={"domain": "Python", "goal": "Master FastAPI", "level": "Beginner", "weekly_hours": 6.0},
            )
            assert st.status_code in (200, 201)
            sess_id = st.json()["id"]

        rm_factory = get_domain_session_factory("roadmap")
        async with rm_factory() as rm_sess:
            s_row = await rm_sess.get(RoadmapAssessmentSession, sess_id)
            assert s_row is not None
            s_row.state = "READY_FOR_GENERATION"
            await rm_sess.commit()

        monkeypatch.setattr(settings, "outbox_inline_dispatch", True)
        with patch(
            "app.services.ai_curriculum_service.AICurriculumService.compose_full_curriculum",
            AsyncMock(return_value={"blueprint": blueprint, "enriched": True}),
        ):
            async with real_client(transport=ASGITransport(app=roadmap_app), base_url="http://roadmap") as rc:
                gen = await rc.post(
                    f"/api/v1/roadmaps/personalized/session/{sess_id}/generate",
                    headers={"Authorization": f"Bearer {tok2}"},
                    json={"idempotencyKey": f"pg7-{sess_id}"},
                )
                assert gen.status_code == 202
                job_id = gen.json()["jobId"]

            await drain_ai_generation_tasks()

            async with real_client(transport=ASGITransport(app=roadmap_app), base_url="http://roadmap") as rc:
                status_resp = await rc.get(
                    f"/api/v1/roadmaps/personalized/jobs/{job_id}",
                    headers={"Authorization": f"Bearer {tok2}"},
                )
                assert status_resp.status_code == 200
                assert status_resp.json()["status"] == "COMPLETED"
                assert status_resp.json()["roadmapId"] is not None

        # Disable & Delete user on auth_app -> propagates cleanly across learning, ai, roadmap
        auth_factory = get_domain_session_factory("auth")
        async with auth_factory() as a_sess:
            await AuthService(a_sess).disable_user(user_id, reason="phase7_pg_e2e")
            await AuthService(a_sess).delete_user(user_id)

        async with real_client(transport=ASGITransport(app=ai_app), base_url="http://ai") as aic:
            assert (await aic.get("/api/v1/syllabus/packs", headers={"Authorization": f"Bearer {tok2}"})).status_code == 403
        async with real_client(transport=ASGITransport(app=learning_app), base_url="http://learning") as lc:
            assert (await lc.get("/api/v1/profile", headers={"Authorization": f"Bearer {tok2}"})).status_code in (403, 404)
        async with rm_factory() as rm_sess:
            rem_jobs = await rm_sess.scalar(
                select(func.count()).select_from(RoadmapGenerationJob).where(RoadmapGenerationJob.user_id == user_id)
            )
            assert rem_jobs == 0
    finally:
        clear_jwt_caches()
        jwks_server.shutdown()
        jwks_server.server_close()
        limiter.enabled = prev_limiter
        try:
            async with ai_rt_eng.begin() as conn:
                await conn.execute(
                    text("DELETE FROM syllabus_chunks WHERE document_id IN (:d1, :d2)"),
                    {"d1": doc10_id, "d2": doc12_id},
                )
                await conn.execute(
                    text("DELETE FROM syllabus_documents WHERE id IN (:d1, :d2)"),
                    {"d1": doc10_id, "d2": doc12_id},
                )
        finally:
            await ai_rt_eng.dispose()
        if user_id:
            for dom, sql in (
                ("auth", "DELETE FROM outbox_events WHERE aggregate_id = :uid"),
                ("learning", "DELETE FROM outbox_events WHERE aggregate_id = :uid"),
                ("learning", "DELETE FROM inbox_events WHERE aggregate_id = :uid"),
                ("ai", "DELETE FROM outbox_events WHERE aggregate_id = :uid"),
                ("ai", "DELETE FROM inbox_events WHERE aggregate_id = :uid"),
                ("roadmap", "DELETE FROM inbox_events WHERE aggregate_id = :uid"),
            ):
                async with get_domain_session_factory(dom)() as s:
                    await s.execute(text(sql), {"uid": user_id})
                    await s.commit()
        await dispose_all_domain_engines()
