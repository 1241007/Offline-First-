"""Phase 4 contract boundary tests: Async AI Generations, Bounded Sync Tutor/Resources, Fail-Closed Context & Tombstone Cleanup."""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.contracts.events import (
    AIGenerationFailedPayload,
    DomainEventEnvelope,
    EventType,
    IdentityUserDeletedPayload,
    IdentityUserDisabledPayload,
    LearningProgressUpdatedPayload,
)
from app.contracts.internal_ai import AIGenerationStatus
from app.core.config import settings
from app.core.database import (
    get_ai_db,
    get_roadmap_db,
)
import app.core.outbox as _outbox_mod
from app.domains.ai.models import AIBase, AIGenerationJob, AIInboxEvent, AIOutboxEvent, LearnerContextProjection, UserMemory
from app.domains.roadmap.models import (
    Roadmap,
    RoadmapAssessmentSession,
    RoadmapBase,
    RoadmapGenerationJob,
    RoadmapInboxEvent,
    RoadmapItem,
    UserSavedRoadmap,
)
from app.services.adaptive_assessment_engine import AdaptiveAssessmentEngine
from app.services.ai_curriculum_service import (
    AICurriculumService,
    drain_ai_generation_tasks,
)
from app.services.ai_event_consumer import handle_ai_event
from app.services.personalized_roadmap_service import PersonalizedRoadmapService
from app.services.roadmap_event_consumer import handle_roadmap_event
from app.services.roadmap_job_worker import RoadmapJobWorker
from app.services_entrypoints.ai_api import app as ai_app
from app.services_entrypoints.roadmap_api import app as roadmap_app


def _sample_canonical_blueprint() -> Dict[str, Any]:
    from app.services.curriculum_composer import _build_focused_skill_blueprint

    bp = _build_focused_skill_blueprint("Python", "Build FastAPI backend services")
    assert bp is not None
    return {
        "title": "AI-Personalized Python Mastery Roadmap",
        "category": "Backend Engineering",
        "learningOutcomes": ["Build async FastAPI services"],
        "phases": bp["phases"],
        "nodes": bp["nodes"],
        "edges": bp["edges"],
        "capstoneProject": "Production Async FastAPI Microservice",
        "nextAction": f"Start {bp['phases'][0]['title']}",
    }


async def _make_domain_factory(tmp_path, name: str, base_cls):
    db_file = tmp_path / f"{name}.db"
    eng = create_async_engine(
        f"sqlite+aiosqlite:///{db_file.as_posix()}",
        connect_args={"check_same_thread": False},
    )
    async with eng.begin() as conn:
        await conn.run_sync(base_cls.metadata.create_all)
    factory = async_sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)
    return eng, factory


@pytest.mark.asyncio
async def test_internal_ai_requires_service_auth_and_generation_idempotency(tmp_path):
    ai_eng, ai_factory = await _make_domain_factory(tmp_path, "ai", AIBase)

    async def _override_ai_db():
        async with ai_factory() as s:
            yield s

    ai_app.dependency_overrides[get_ai_db] = _override_ai_db
    try:
        with (
            patch.object(settings, "internal_service_token", "phase4-internal-secret"),
            patch(
                "app.api.routes.internal_ai.schedule_ai_generation_job"
            ) as mock_sched,
        ):
            async with AsyncClient(transport=ASGITransport(app=ai_app), base_url="http://ai") as c:
                # 1. Reject unauthenticated callers
                unauth = await c.post(
                    "/internal/v1/generations",
                    json={
                        "requester_user_id": "u1",
                        "capability_id": "curriculum_full_compose",
                        "payload": {"domain": "Python"},
                    },
                )
                assert unauth.status_code in (401, 403)

                wrong = await c.get(
                    "/internal/v1/memories/u1/summary",
                    headers={"X-Internal-Service-Token": "wrong-token"},
                )
                assert wrong.status_code in (401, 403)

                # 2. Idempotent POST /internal/v1/generations -> 202 Accepted
                headers = {
                    "X-Internal-Service-Token": "phase4-internal-secret",
                    "Idempotency-Key": "roadmap-job:job-123:v1",
                }
                req_body = {
                    "requester_service": "roadmap",
                    "requester_user_id": "u1",
                    "roadmap_job_id": "job-123",
                    "capability_id": "curriculum_full_compose",
                    "payload": {"domain": "Python"},
                }
                r1 = await c.post("/internal/v1/generations", json=req_body, headers=headers)
                r2 = await c.post("/internal/v1/generations", json=req_body, headers=headers)
                assert r1.status_code == 202
                assert r2.status_code == 202
                assert r1.json()["generation_id"] == r2.json()["generation_id"]
                assert r1.json()["status"] == "QUEUED"
                assert mock_sched.call_count == 1
    finally:
        ai_app.dependency_overrides.clear()
        await ai_eng.dispose()


@pytest.mark.asyncio
async def test_async_generation_waiting_for_ai_and_completed_event_resume(tmp_path):
    ai_eng, ai_factory = await _make_domain_factory(tmp_path, "ai", AIBase)
    rm_eng, rm_factory = await _make_domain_factory(tmp_path, "rm", RoadmapBase)
    user_id = f"user-{uuid.uuid4().hex[:8]}"
    sess_id = str(uuid.uuid4())
    job_id = str(uuid.uuid4())

    # Seed Roadmap DB with assessment session & QUEUED generation job
    async with rm_factory() as rm_db:
        rm_db.add(
            RoadmapAssessmentSession(
                id=sess_id,
                user_id=user_id,
                domain="Python",
                state="READY_FOR_GENERATION",
                goal="Build FastAPI backend services",
                target_level="Beginner",
                weekly_hours=6.0,
                collected_profile={"app_mode": "student", "education_mode": "school", "board": "CBSE", "class_grade": "10", "subject": "Science"},
                messages=[],
            )
        )
        rm_db.add(
            RoadmapGenerationJob(
                id=job_id,
                user_id=user_id,
                session_id=sess_id,
                idempotency_key=f"idem-{job_id}",
                status="QUEUED",
                stage="QUEUED",
                stage_label="Queued",
                progress_pct=0,
                context_snapshot={
                    "schema_version": 1,
                    "user_id": user_id,
                    "session_id": sess_id,
                    "domain": "Python",
                    "goal": "Build FastAPI backend services",
                    "target_level": "Beginner",
                    "weekly_hours": 6.0,
                    "education_context": {
                        "app_mode": "student",
                        "education_mode": "school",
                        "board": "CBSE",
                        "class_grade": "10",
                        "subject": "Science",
                    },
                    "collected_profile": {},
                    "learner_context": {"education_mode": "school", "board": "CBSE", "class_grade": "10", "subject": "Science"},
                },
            )
        )
        await rm_db.commit()

    async def _override_ai_db():
        async with ai_factory() as s:
            yield s

    async def _override_rm_db():
        async with rm_factory() as s:
            yield s

    ai_app.dependency_overrides[get_ai_db] = _override_ai_db
    roadmap_app.dependency_overrides[get_roadmap_db] = _override_rm_db

    real_client = httpx.AsyncClient

    class _SplitHttpTransport:
        def __init__(self, timeout: float = 10.0):
            self.timeout = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def _dispatch(self, method: str, url: str, **kwargs):
            if url.startswith("http://ai-service.local"):
                async with real_client(transport=ASGITransport(app=ai_app), base_url="http://ai-service.local", timeout=self.timeout) as c:
                    return await c.request(method, url[len("http://ai-service.local"):], **kwargs)
            if url.startswith("http://roadmap-service.local"):
                async with real_client(transport=ASGITransport(app=roadmap_app), base_url="http://roadmap-service.local", timeout=self.timeout) as c:
                    return await c.request(method, url[len("http://roadmap-service.local"):], **kwargs)
            raise AssertionError(f"Unexpected HTTP URL: {method} {url}")

        async def post(self, url: str, **kwargs):
            return await self._dispatch("POST", url, **kwargs)

        async def get(self, url: str, **kwargs):
            return await self._dispatch("GET", url, **kwargs)

    saved_roadmap_handler = _outbox_mod._DOMAIN_HANDLERS.get("roadmap")
    saved_ai_factory = None
    blueprint = _sample_canonical_blueprint()

    try:
        # Force outbox HTTP dispatch to use roadmap_service_internal_url instead of monolith handler lookup
        _outbox_mod._DOMAIN_HANDLERS.pop("roadmap", None)

        async def _roadmap_delivery_http(method: str, url: str, **kwargs):
            if saved_roadmap_handler is not None:
                _outbox_mod._DOMAIN_HANDLERS["roadmap"] = saved_roadmap_handler
            try:
                async with _SplitHttpTransport() as c:
                    return await c.post(url, **kwargs)
            finally:
                _outbox_mod._DOMAIN_HANDLERS.pop("roadmap", None)

        class _OutboxSplitClient(_SplitHttpTransport):
            async def post(self, url: str, **kwargs):
                if url.startswith("http://roadmap-service.local/internal/v1/events/deliver"):
                    return await _roadmap_delivery_http("POST", url, **kwargs)
                return await self._dispatch("POST", url, **kwargs)

        with (
            patch.object(settings, "internal_service_token", "phase4-internal-secret"),
            patch.object(settings, "ai_service_internal_url", "http://ai-service.local"),
            patch.object(settings, "roadmap_service_internal_url", "http://roadmap-service.local"),
            patch.object(settings, "outbox_dispatch_mode", "http"),
            patch("app.services.roadmap_internal_clients.httpx.AsyncClient", _SplitHttpTransport),
            patch("app.core.outbox.httpx.AsyncClient", _OutboxSplitClient),
            patch(
                "app.services.ai_curriculum_service.AICurriculumService.compose_full_curriculum",
                new=AsyncMock(return_value={"blueprint": blueprint, "enriched": True}),
            ),
        ):
            worker = RoadmapJobWorker(session_factory=rm_factory)
            # Step 1: Claim & submit async AI generation -> WAITING_FOR_AI + release lease
            claimed = await worker.process_next_available_job(use_ai=True)
            assert claimed == job_id

            async with rm_factory() as rm_db:
                row = await rm_db.get(RoadmapGenerationJob, job_id)
                assert row is not None
                assert row.status == "WAITING_FOR_AI"
                assert row.worker_id is None
                assert row.lease_expires_at is None
                gen_id = (row.checkpoint_data or {}).get("ai_generation_id")
                assert gen_id

            # Worker does not prematurely re-claim a WAITING_FOR_AI job
            assert await worker.process_next_available_job(use_ai=True) is None

            # Step 2: Drain AI background task -> AI_GENERATION_COMPLETED HTTP event -> Roadmap QUEUED
            await drain_ai_generation_tasks()

            async with ai_factory() as ai_db:
                ai_row = await ai_db.get(AIGenerationJob, gen_id)
                assert ai_row is not None
                assert ai_row.status == "COMPLETED", f"{ai_row.error_code}: {ai_row.error_message}"
                out_row = await ai_db.scalar(
                    select(AIOutboxEvent).where(AIOutboxEvent.aggregate_id == job_id)
                )
                assert out_row is not None
                assert out_row.event_type == EventType.AI_GENERATION_COMPLETED.value

            async with rm_factory() as rm_db:
                row = await rm_db.get(RoadmapGenerationJob, job_id)
                assert row is not None
                assert row.status == "QUEUED"
                assert row.stage == "AI_READY"
                assert (row.checkpoint_data or {}).get("ai_candidate") is not None

            # Step 3: Worker resumes QUEUED job -> finalizes validated Roadmap + Items + Session
            resumed = await worker.process_next_available_job(use_ai=True)
            assert resumed == job_id

            async with rm_factory() as rm_db:
                final_job = await rm_db.get(RoadmapGenerationJob, job_id)
                assert final_job is not None
                assert final_job.status == "COMPLETED"
                assert final_job.roadmap_id is not None
                rm = await rm_db.get(Roadmap, final_job.roadmap_id)
                assert rm is not None
                assert rm.structure["generationMode"] == "ai_personalized"
                assert rm.structure["isFallback"] is False
                sess = await rm_db.get(RoadmapAssessmentSession, sess_id)
                assert sess.state == "COMPLETED"
                assert sess.roadmap_id == rm.id
    finally:
        if saved_roadmap_handler is not None:
            _outbox_mod._DOMAIN_HANDLERS["roadmap"] = saved_roadmap_handler
        ai_app.dependency_overrides.clear()
        roadmap_app.dependency_overrides.clear()
        await ai_eng.dispose()
        await rm_eng.dispose()


@pytest.mark.asyncio
async def test_waiting_for_ai_failed_event_fallback_and_polling_recovery(tmp_path):
    ai_eng, ai_factory = await _make_domain_factory(tmp_path, "ai", AIBase)
    rm_eng, rm_factory = await _make_domain_factory(tmp_path, "rm", RoadmapBase)
    user_id = f"user-{uuid.uuid4().hex[:8]}"
    sess_id = str(uuid.uuid4())
    job_id = str(uuid.uuid4())
    gen_id = str(uuid.uuid4())

    try:
        async with rm_factory() as rm_db:
            rm_db.add(
                RoadmapAssessmentSession(
                    id=sess_id,
                    user_id=user_id,
                    domain="Python",
                    state="READY_FOR_GENERATION",
                    goal="Build FastAPI backend",
                    target_level="Beginner",
                    weekly_hours=6.0,
                    collected_profile={},
                    messages=[],
                )
            )
            rm_db.add(
                RoadmapGenerationJob(
                    id=job_id,
                    user_id=user_id,
                    session_id=sess_id,
                    idempotency_key=f"rec-{job_id}",
                    status="WAITING_FOR_AI",
                    stage="WAITING_FOR_AI",
                    stage_label="Waiting",
                    progress_pct=30,
                    checkpoint_data={"ai_generation_id": gen_id, "ai_status": "QUEUED"},
                    context_snapshot={
                        "schema_version": 1,
                        "user_id": user_id,
                        "session_id": sess_id,
                        "domain": "Python",
                        "goal": "Build FastAPI backend",
                        "target_level": "Beginner",
                        "weekly_hours": 6.0,
                        "education_context": {"app_mode": "general", "education_mode": "general"},
                        "collected_profile": {},
                        "learner_context": {"education_mode": "general"},
                    },
                    updated_at=datetime.now(timezone.utc) - timedelta(minutes=2),
                )
            )
            await rm_db.commit()

        # Seed completed AI job to verify GET /internal/v1/generations/{id} polling recovery
        async with ai_factory() as ai_db:
            ai_db.add(
                AIGenerationJob(
                    id=gen_id,
                    requester_service="roadmap",
                    requester_user_id=user_id,
                    roadmap_job_id=job_id,
                    capability_id="curriculum_full_compose",
                    idempotency_key=f"ai-{gen_id}",
                    request_payload={"domain": "Python"},
                    result_payload={"blueprint": _sample_canonical_blueprint(), "enriched": True},
                    usage_metadata={},
                    status="COMPLETED",
                )
            )
            await ai_db.commit()

        async def _override_ai_db():
            async with ai_factory() as s:
                yield s

        ai_app.dependency_overrides[get_ai_db] = _override_ai_db
        real_client = httpx.AsyncClient

        class _AiGetClient:
            def __init__(self, timeout: float = 5.0):
                self.timeout = timeout

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url: str, **kwargs):
                async with real_client(transport=ASGITransport(app=ai_app), base_url="http://ai-service.local", timeout=self.timeout) as c:
                    return await c.get(url[len("http://ai-service.local"):], **kwargs)

        with (
            patch.object(settings, "internal_service_token", "phase4-internal-secret"),
            patch.object(settings, "ai_service_internal_url", "http://ai-service.local"),
            patch("app.services.roadmap_internal_clients.httpx.AsyncClient", _AiGetClient),
        ):
            worker = RoadmapJobWorker(session_factory=rm_factory)
            async with rm_factory() as rm_db:
                recovered_count = await worker.recover_stale_waiting_jobs(rm_db, stale_seconds=30.0)
                assert recovered_count == 1
                row = await rm_db.get(RoadmapGenerationJob, job_id)
                assert row.status == "QUEUED"
                assert row.stage == "AI_READY"

        # Also test AI_GENERATION_FAILED inbox delivery triggers clean offline fallback
        job2_id = str(uuid.uuid4())
        sess2_id = str(uuid.uuid4())
        async with rm_factory() as rm_db:
            rm_db.add(
                RoadmapAssessmentSession(
                    id=sess2_id,
                    user_id=user_id,
                    domain="Python",
                    state="READY_FOR_GENERATION",
                    goal="Build FastAPI backend",
                    target_level="Beginner",
                    weekly_hours=6.0,
                    collected_profile={},
                    messages=[],
                )
            )
            rm_db.add(
                RoadmapGenerationJob(
                    id=job2_id,
                    user_id=user_id,
                    session_id=sess2_id,
                    idempotency_key=f"fail-{job2_id}",
                    status="WAITING_FOR_AI",
                    stage="WAITING_FOR_AI",
                    stage_label="Waiting",
                    progress_pct=30,
                    checkpoint_data={"ai_generation_id": "gen-fail-1"},
                    context_snapshot={
                        "schema_version": 1,
                        "user_id": user_id,
                        "session_id": sess2_id,
                        "domain": "Python",
                        "goal": "Build FastAPI backend",
                        "target_level": "Beginner",
                        "weekly_hours": 6.0,
                        "education_context": {"app_mode": "general", "education_mode": "general"},
                        "collected_profile": {},
                        "learner_context": {"education_mode": "general"},
                    },
                )
            )
            await rm_db.commit()

            fail_env = DomainEventEnvelope(
                event_id=str(uuid.uuid4()),
                event_type=EventType.AI_GENERATION_FAILED,
                aggregate_id=job2_id,
                payload=AIGenerationFailedPayload(
                    generation_id="gen-fail-1",
                    roadmap_job_id=job2_id,
                    capability_id="curriculum_full_compose",
                    error_code="AI_TIMEOUT",
                    error_message="Upstream timeout",
                    is_retryable=True,
                ),
            ).model_dump(mode="json")
            assert await handle_roadmap_event(rm_db, fail_env) is True

        worker2 = RoadmapJobWorker(session_factory=rm_factory)
        with patch("app.services.roadmap_internal_clients.settings.ai_service_internal_url", None):
            claimed2 = await worker2.process_next_available_job(use_ai=True)
            # First process job1 or job2 cleanly to completion
            while claimed2 is not None:
                claimed2 = await worker2.process_next_available_job(use_ai=True)

        async with rm_factory() as rm_db:
            j2 = await rm_db.get(RoadmapGenerationJob, job2_id)
            assert j2.status == "COMPLETED"
            rm2 = await rm_db.get(Roadmap, j2.roadmap_id)
            assert rm2.structure["isFallback"] is True
    finally:
        ai_app.dependency_overrides.clear()
        await ai_eng.dispose()
        await rm_eng.dispose()


@pytest.mark.asyncio
async def test_bounded_sync_tutor_turns_resources_and_memories(tmp_path):
    ai_eng, ai_factory = await _make_domain_factory(tmp_path, "ai", AIBase)

    async def _override_ai_db():
        async with ai_factory() as s:
            yield s

    ai_app.dependency_overrides[get_ai_db] = _override_ai_db
    try:
        async with ai_factory() as ai_db:
            ai_db.add(
                UserMemory(
                    id=str(uuid.uuid4()),
                    user_id="mem-user-1",
                    category="PREFERENCE",
                    content="Prefers Python examples",
                    importance=1.2,
                    confidence=0.9,
                    active=True,
                )
            )
            await ai_db.commit()

        async def _slow_tutor_graph(*args, **kwargs):
            await asyncio.sleep(2.0)
            return {"tutor_turn": {"mentor_message": "late"}, "used_fallback": False}

        with patch.object(settings, "internal_service_token", "phase4-internal-secret"):
            async with AsyncClient(transport=ASGITransport(app=ai_app), base_url="http://ai") as c:
                headers = {"X-Internal-Service-Token": "phase4-internal-secret"}

                # Memory summary
                mem_resp = await c.get("/internal/v1/memories/mem-user-1/summary", headers=headers)
                assert mem_resp.status_code == 200
                assert "Prefers Python examples" in mem_resp.json()["memories"]

                # SSRF-safe resource discovery
                res_resp = await c.post(
                    "/internal/v1/resources/discover",
                    headers=headers,
                    json={"topic_title": "Asyncio & FastAPI", "domain": "Python", "verify_live": False, "max_results": 2},
                )
                assert res_resp.status_code == 200
                assert len(res_resp.json()["resources"]) >= 1
                assert res_resp.json()["resources"][0]["url"].startswith("https://")

                # Bounded synchronous tutor timeout fallback
                with patch("app.services.ai_curriculum_service.run_tutor_graph", side_effect=_slow_tutor_graph):
                    tutor_resp = await c.post(
                        "/internal/v1/tutor/turns",
                        headers=headers,
                        json={
                            "user_id": "mem-user-1",
                            "session_id": "sess-1",
                            "domain": "Python",
                            "timeout_seconds": 1.0,
                            "use_ai": True,
                        },
                    )
                    assert tutor_resp.status_code == 200
                    assert tutor_resp.json()["used_fallback"] is True

        # Engine-side fallback when internal tutor call times out / degrades
        engine = AdaptiveAssessmentEngine()
        with (
            patch("app.services.adaptive_assessment_engine.call_internal_tutor_turn", new=AsyncMock(return_value=None)),
        ):
            turn = await engine.generate_next_dynamic_turn(
                domain="Python",
                collected_profile={},
                messages=[],
                readiness={"missing_dimensions": ["availability"], "covered_dimensions": ["goal"], "needs_diagnostic_probe": False},
                learner_context={},
                goal="Learn Python",
                target_level="Beginner",
                weekly_hours=None,
                target_timeline=None,
                use_ai=True,
            )
            assert turn["dimension"] == "availability"
            assert "hours" in turn["mentor_message"].lower()
    finally:
        ai_app.dependency_overrides.clear()
        await ai_eng.dispose()


@pytest.mark.asyncio
async def test_fail_closed_learning_context_in_split_mode_and_tombstones(tmp_path):
    ai_eng, ai_factory = await _make_domain_factory(tmp_path, "ai", AIBase)
    rm_eng, rm_factory = await _make_domain_factory(tmp_path, "rm", RoadmapBase)
    user_disabled = f"dis-{uuid.uuid4().hex[:8]}"
    user_deleted = f"del-{uuid.uuid4().hex[:8]}"

    try:
        # 1. Fail-closed 503 when split mode is active and Learning internal URL is missing
        async with rm_factory() as rm_db:
            svc = PersonalizedRoadmapService(rm_db)
            with (
                patch.object(settings, "roadmap_database_url", "sqlite+aiosqlite:///:memory:"),
                patch.object(settings, "learning_service_internal_url", None),
            ):
                with pytest.raises(Exception) as exc_info:
                    await svc.start_assessment_session(user_id="split-user-1", domain="Python")
                assert getattr(exc_info.value, "status_code", None) == 503
                assert getattr(exc_info.value, "code", None) == "LEARNER_CONTEXT_UNAVAILABLE"

        # 2. Seed AI and Roadmap records for deleted & disabled users + system roadmap
        async with ai_factory() as ai_db:
            ai_db.add(
                AIGenerationJob(
                    id="ai-del-1",
                    requester_service="roadmap",
                    requester_user_id=user_deleted,
                    capability_id="curriculum_full_compose",
                    idempotency_key="k-del-1",
                    request_payload={},
                    usage_metadata={},
                    status="QUEUED",
                )
            )
            await ai_db.commit()

            # Deliver IDENTITY_USER_DELETED to AI -> deletes AIGenerationJob
            del_env = DomainEventEnvelope(
                event_id=str(uuid.uuid4()),
                event_type=EventType.IDENTITY_USER_DELETED,
                aggregate_id=user_deleted,
                payload=IdentityUserDeletedPayload(user_id=user_deleted, deleted_at=datetime.now(timezone.utc)),
            ).model_dump(mode="json")
            assert await handle_ai_event(ai_db, del_env) is True
            assert await ai_db.get(AIGenerationJob, "ai-del-1") is None

            # Acknowledge LEARNING_PROGRESS_UPDATED idempotently on AI
            lp_env = DomainEventEnvelope(
                event_id=str(uuid.uuid4()),
                event_type=EventType.LEARNING_PROGRESS_UPDATED,
                aggregate_id=user_disabled,
                payload=LearningProgressUpdatedPayload(
                    user_id=user_disabled,
                    course_id="c1",
                    completion_percentage=50.0,
                    status="in_progress",
                ),
            ).model_dump(mode="json")
            assert await handle_ai_event(ai_db, lp_env) is True
            assert await handle_ai_event(ai_db, lp_env) is False

        async with rm_factory() as rm_db:
            # System catalog roadmap (must survive IDENTITY_USER_DELETED!)
            sys_rm = Roadmap(
                id="sys-rm-1",
                user_id=None,
                is_system=True,
                title="System Python",
                slug="sys-python",
                category="Python",
                description="System track",
                level="Beginner",
                duration="8 weeks",
                icon="code",
                accent_theme="primary",
            )
            usr_rm = Roadmap(
                id="usr-rm-del",
                user_id=user_deleted,
                is_system=False,
                title="User Track",
                slug="usr-track",
                category="Python",
                description="Owned by deleted user",
                level="Beginner",
                duration="4 weeks",
                icon="school",
                accent_theme="primary",
            )
            rm_db.add_all([
                sys_rm,
                usr_rm,
                RoadmapItem(id="item-del-1", roadmap_id="usr-rm-del", title="Item 1", skills=[], display_order=1),
                UserSavedRoadmap(id="sav-del-1", user_id=user_deleted, roadmap_id="sys-rm-1", roadmap_type="system"),
                RoadmapAssessmentSession(id="sess-del-1", user_id=user_deleted, domain="Python", state="ACTIVE"),
                RoadmapGenerationJob(id="job-del-1", user_id=user_deleted, session_id="sess-del-1", idempotency_key="jk-1", status="QUEUED"),
            ])
            await rm_db.commit()

            # Deliver IDENTITY_USER_DISABLED to Roadmap -> rejects 403 ACCOUNT_DISABLED
            dis_env = DomainEventEnvelope(
                event_id=str(uuid.uuid4()),
                event_type=EventType.IDENTITY_USER_DISABLED,
                aggregate_id=user_disabled,
                payload=IdentityUserDisabledPayload(user_id=user_disabled, disabled_at=datetime.now(timezone.utc)),
            ).model_dump(mode="json")
            assert await handle_roadmap_event(rm_db, dis_env) is True

            svc = PersonalizedRoadmapService(rm_db)
            with pytest.raises(Exception) as exc_dis:
                await svc.get_user_personalized_roadmaps(user_disabled)
            assert getattr(exc_dis.value, "status_code", None) == 403
            assert getattr(exc_dis.value, "code", None) == "ACCOUNT_DISABLED"

            # Deliver IDENTITY_USER_DELETED to Roadmap -> deletes user-owned rows, preserves system catalog
            assert await handle_roadmap_event(rm_db, del_env) is True
            rm_db.expire_all()
            assert await rm_db.get(Roadmap, "sys-rm-1") is not None
            assert await rm_db.get(Roadmap, "usr-rm-del") is None
            assert await rm_db.get(RoadmapItem, "item-del-1") is None
            assert await rm_db.get(UserSavedRoadmap, "sav-del-1") is None
            assert await rm_db.get(RoadmapAssessmentSession, "sess-del-1") is None
            assert await rm_db.get(RoadmapGenerationJob, "job-del-1") is None

            # Deleted user also rejected with 403 ACCOUNT_DISABLED
            with pytest.raises(Exception) as exc_del:
                await svc.start_assessment_session(user_id=user_deleted, domain="Python")
            assert getattr(exc_del.value, "status_code", None) == 403
            assert getattr(exc_del.value, "code", None) == "ACCOUNT_DISABLED"

            # Acknowledge LEARNING_PROGRESS_UPDATED idempotently on Roadmap
            assert await handle_roadmap_event(rm_db, lp_env) is True
            assert await handle_roadmap_event(rm_db, lp_env) is False
    finally:
        await ai_eng.dispose()
        await rm_eng.dispose()
