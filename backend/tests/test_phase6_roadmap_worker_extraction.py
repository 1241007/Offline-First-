"""Phase 6 verification tests: Extracted Roadmap Worker, Cloud Task / HTTP triggers, fencing & recovery."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import math
from typing import Any, Dict
from unittest.mock import AsyncMock, patch
import uuid

from fastapi import APIRouter
import httpx
from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.contracts.events import AIGenerationCompletedPayload, DomainEventEnvelope, EventType
from app.core.config import settings
from app.core.database import get_roadmap_db
from app.core.internal_bridges import get_roadmap_job_notifier, register_roadmap_job_notifier
from app.domains.roadmap.models import (
    Roadmap,
    RoadmapAssessmentSession,
    RoadmapBase,
    RoadmapGenerationJob,
    RoadmapItem,
)
from app.observability import metrics
from app.observability.metrics import (
    ROADMAP_WORKER_UP,
    get_roadmap_worker_status_provider,
    refresh_infrastructure_metrics,
    register_roadmap_worker_status_provider,
)
from app.runtime.service_app import create_service_app
from app.services.personalized_roadmap_service import PersonalizedRoadmapService
from app.services.roadmap_job_worker import RoadmapJobWorker, roadmap_job_worker
from app.services_entrypoints.core_api import app as core_app
from app.services_entrypoints.roadmap_api import app as roadmap_app
from app.services_entrypoints.roadmap_worker_api import app as roadmap_worker_app
from tests.test_ai_roadmap_contract_boundary import _sample_canonical_blueprint


async def _make_roadmap_only_factory(tmp_path, name: str = "roadmap"):
    db_file = tmp_path / f"{name}.db"
    eng = create_async_engine(
        f"sqlite+aiosqlite:///{db_file.as_posix()}",
        connect_args={"check_same_thread": False},
    )
    async with eng.begin() as conn:
        await conn.run_sync(RoadmapBase.metadata.create_all)
    factory = async_sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)
    return eng, factory


def _build_valid_snapshot(user_id: str, domain: str = "Python") -> Dict[str, Any]:
    return {
        "schema_version": 1,
        "user_id": user_id,
        "domain": domain,
        "goal": f"Master {domain} APIs",
        "target_level": "Beginner",
        "weekly_hours": 6.0,
        "education_context": {
            "app_mode": "general",
            "education_mode": "general",
            "preferred_language": "en",
        },
        "collected_profile": {},
        "learner_context": {"stated_level": "Beginner"},
    }


@pytest.mark.asyncio
async def test_roadmap_worker_entrypoint_isolation_auth_and_health_ready(tmp_path, monkeypatch):
    worker_paths = {r.path for r in roadmap_worker_app.routes}
    assert "/api/v1/health" in worker_paths
    assert "/api/v1/health/live" in worker_paths
    assert "/api/v1/health/ready" in worker_paths
    assert "/internal/v1/worker/roadmap-jobs/execute" in worker_paths
    assert "/internal/v1/worker/roadmap-jobs/sweep" in worker_paths
    assert "/internal/v1/events/deliver" in worker_paths
    assert "/internal/v1/outbox/sweep" in worker_paths
    assert not any(
        p.startswith(
            (
                "/api/v1/roadmaps",
                "/api/v1/auth",
                "/api/v1/profile",
                "/api/v1/courses",
                "/api/v1/learning",
                "/api/v1/chat",
                "/api/v1/retrieve",
                "/api/v1/memory",
                "/api/v1/syllabus",
            )
        )
        for p in worker_paths
    )

    core_paths = {r.path for r in core_app.routes}
    roadmap_paths = {r.path for r in roadmap_app.routes}
    assert "/internal/v1/worker/roadmap-jobs/execute" not in core_paths
    assert "/internal/v1/worker/roadmap-jobs/execute" not in roadmap_paths

    # Extracted core_api and roadmap_api must NOT start continuous roadmap_job_worker polling
    rm_eng, rm_factory = await _make_roadmap_only_factory(tmp_path, "isolated_ready")
    try:
        with (
            patch("app.runtime.service_app.get_domain_session_factory", return_value=rm_factory),
            patch("app.runtime.service_app.configure_otel"),
            patch("app.runtime.service_app.start_redis_health_monitor"),
            patch("app.runtime.service_app.stop_redis_health_monitor", AsyncMock()),
            patch("app.runtime.service_app.dispose_all_domain_engines", AsyncMock()),
        ):
            async with roadmap_app.router.lifespan_context(roadmap_app):
                assert roadmap_job_worker._task is None

            monkeypatch.setattr(settings, "internal_service_token", "phase6-worker-secret")
            async with roadmap_worker_app.router.lifespan_context(roadmap_worker_app):
                async with AsyncClient(
                    transport=ASGITransport(app=roadmap_worker_app),
                    base_url="http://worker",
                ) as wc:
                    h = await wc.get("/api/v1/health")
                    assert h.status_code == 200
                    assert h.json()["worker_mode"] == "finite_http"

                    live = await wc.get("/api/v1/health/live")
                    assert live.status_code == 200

                    ready = await wc.get("/api/v1/health/ready")
                    assert ready.status_code == 200
                    assert set(ready.json()["checks"].keys()) == {"db:roadmap"}

                    # Internal worker endpoints fail closed without internal service token
                    unauth_exec = await wc.post(
                        "/internal/v1/worker/roadmap-jobs/execute",
                        json={"job_id": "job-1"},
                    )
                    assert unauth_exec.status_code in (401, 403)

                    bad_sweep = await wc.post(
                        "/internal/v1/worker/roadmap-jobs/sweep",
                        json={"limit": 5},
                        headers={"X-Internal-Service-Token": "wrong-token"},
                    )
                    assert bad_sweep.status_code in (401, 403)
    finally:
        await rm_eng.dispose()


@pytest.mark.asyncio
async def test_metrics_non_worker_api_omits_worker_gauge_and_no_false_down(monkeypatch):
    def _gauge_val() -> float:
        return next(
            s.value
            for s in ROADMAP_WORKER_UP.collect()[0].samples
            if s.name == "edunova_roadmap_job_worker_up"
        )

    prev_provider = get_roadmap_worker_status_provider()
    try:
        # 1. Non-worker service_domain must never report 0 (false-down) or touch provider
        calls = 0

        def _fail_if_called() -> bool:
            nonlocal calls
            calls += 1
            return False

        register_roadmap_worker_status_provider(_fail_if_called)
        monkeypatch.setattr(settings, "service_domain", "roadmap")
        refresh_infrastructure_metrics()
        assert calls == 0
        assert math.isnan(_gauge_val())

        # 2. Non-worker FastAPI /metrics exposition omits edunova_roadmap_job_worker_up completely
        monkeypatch.setattr(settings, "prometheus_metrics_enabled", True)
        monkeypatch.setattr(settings, "metrics_auth_token", "metrics-phase6-token")
        api_app = create_service_app(
            service_name="NonWorkerAPI",
            title="NonWorkerAPI",
            description="Non-worker API metrics check",
            routers=[APIRouter()],
            db_domains=(),
            include_roadmap_worker_metrics=False,
        )
        async with AsyncClient(transport=ASGITransport(app=api_app), base_url="http://api") as ac:
            r = await ac.get("/metrics", headers={"Authorization": "Bearer metrics-phase6-token"})
            assert r.status_code == 200
            assert "edunova_roadmap_job_worker_up" not in r.text

        # 3. Worker service_app includes edunova_roadmap_job_worker_up = 1 when active
        monkeypatch.setattr(settings, "service_domain", "roadmap-worker")
        register_roadmap_worker_status_provider(lambda: True)
        worker_metrics_app = create_service_app(
            service_name="WorkerMetricsAPI",
            title="WorkerMetricsAPI",
            description="Worker metrics check",
            routers=[APIRouter()],
            db_domains=(),
            include_roadmap_worker_metrics=True,
            require_jwt_verification=False,
        )
        async with AsyncClient(transport=ASGITransport(app=worker_metrics_app), base_url="http://worker") as wc:
            wr = await wc.get("/metrics", headers={"Authorization": "Bearer metrics-phase6-token"})
            assert wr.status_code == 200
            assert "edunova_roadmap_job_worker_up 1.0" in wr.text
    finally:
        register_roadmap_worker_status_provider(prev_provider)


@pytest.mark.asyncio
async def test_extracted_worker_execute_duplicate_and_delayed_delivery_idempotency(
    tmp_path, monkeypatch
):
    rm_eng, rm_factory = await _make_roadmap_only_factory(tmp_path, "exec_idem")

    async def _override_rm_db():
        async with rm_factory() as s:
            yield s

    roadmap_worker_app.dependency_overrides[get_roadmap_db] = _override_rm_db
    real_client = httpx.AsyncClient
    dispatched_urls: list[str] = []

    class _WorkerRoutingClient:
        def __init__(self, *args, **kwargs):
            self._timeout = kwargs.get("timeout", 5.0)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url: str, **kwargs):
            dispatched_urls.append(url)
            if url.startswith("http://worker-internal.local"):
                async with real_client(
                    transport=ASGITransport(app=roadmap_worker_app),
                    base_url="http://worker-internal.local",
                    timeout=self._timeout,
                ) as c:
                    return await c.post(url[len("http://worker-internal.local") :], **kwargs)
            raise AssertionError(f"Unexpected HTTP call: {url}")

    blueprint = _sample_canonical_blueprint()
    notify_calls = 0

    def _forbid_notify():
        nonlocal notify_calls
        notify_calls += 1
        raise AssertionError("notify() must not be called in extracted mode")

    prev_notifier = get_roadmap_job_notifier()
    try:
        register_roadmap_job_notifier(_forbid_notify)
        monkeypatch.setattr(settings, "internal_service_token", "phase6-worker-secret")
        monkeypatch.setattr(settings, "roadmap_worker_internal_url", "http://worker-internal.local")
        monkeypatch.setattr(settings, "outbox_dispatch_mode", "http")
        monkeypatch.setattr(settings, "cloud_tasks_enabled", False)
        monkeypatch.setattr(settings, "ai_service_internal_url", None)
        monkeypatch.setattr(settings, "roadmap_database_url", None)
        monkeypatch.setattr(settings, "service_domain", "core")
        monkeypatch.setattr("app.services.roadmap_worker_dispatcher.httpx.AsyncClient", _WorkerRoutingClient)

        user_id = "phase6-user-1"
        sess_id = str(uuid.uuid4())
        async with rm_factory() as s:
            s.add(
                RoadmapAssessmentSession(
                    id=sess_id,
                    user_id=user_id,
                    domain="Python",
                    goal="Master Python APIs",
                    target_level="Beginner",
                    weekly_hours=6.0,
                    state="READY_FOR_GENERATION",
                    collected_profile={},
                    messages=[],
                )
            )
            await s.commit()

        # Enqueue through PersonalizedRoadmapService -> triggers worker /execute via HTTP (no notify)
        with (
            patch(
                "app.services.personalized_roadmap_service.fetch_learning_context",
                AsyncMock(return_value={"user_id": user_id, "target_domain": "Python", "stated_level": "Beginner"}),
            ),
            patch(
                "app.services.personalized_roadmap_service.fetch_ai_memories_summary",
                AsyncMock(return_value=None),
            ),
        ):
            async with rm_factory() as s:
                svc = PersonalizedRoadmapService(s)
                job_resp = await svc.enqueue_generation_job(
                    user_id=user_id,
                    session_id=sess_id,
                    idempotency_key="phase6-exec-1",
                )

            assert notify_calls == 0
            assert dispatched_urls == ["http://worker-internal.local/internal/v1/worker/roadmap-jobs/execute"]

            # Inspect completed job + persisted roadmap
            async with rm_factory() as check_db:
                completed_job = await check_db.get(RoadmapGenerationJob, job_resp.job_id)
                assert completed_job is not None
                assert completed_job.status == "COMPLETED"
                assert completed_job.roadmap_id is not None
                first_roadmap_id = completed_job.roadmap_id
                rm_count = await check_db.scalar(select(func.count()).select_from(Roadmap))
                assert rm_count == 1

            # 1. Delayed Cloud Task duplicate delivery AFTER COMPLETED -> 200 OK noop, zero duplicate roadmaps
            async with real_client(
                transport=ASGITransport(app=roadmap_worker_app),
                base_url="http://worker",
            ) as wc:
                dup_done = await wc.post(
                    "/internal/v1/worker/roadmap-jobs/execute",
                    json={"job_id": job_resp.job_id},
                    headers={"X-Internal-Service-Token": "phase6-worker-secret"},
                )
                assert dup_done.status_code == 200
                dup_body = dup_done.json()
                assert dup_body["claimed"] is False
                assert dup_body["status"] == "COMPLETED"
                assert dup_body["roadmap_id"] == first_roadmap_id

                # Nonexistent job -> 200 OK NOT_FOUND (never retries dead task forever)
                missing_resp = await wc.post(
                    "/internal/v1/worker/roadmap-jobs/execute",
                    json={"job_id": "nonexistent-job-id"},
                    headers={"X-Internal-Service-Token": "phase6-worker-secret"},
                )
                assert missing_resp.status_code == 200
                assert missing_resp.json()["claimed"] is False
                assert missing_resp.json()["status"] == "NOT_FOUND"

                # 2. Duplicate delivery while another worker holds active lease -> zero clobbering
                active_job_id = str(uuid.uuid4())
                now = datetime.now(timezone.utc)
                async with rm_factory() as seed_db:
                    seed_db.add(
                        RoadmapGenerationJob(
                            id=active_job_id,
                            user_id=user_id,
                            session_id=sess_id,
                            idempotency_key="phase6-active-lease",
                            status="RUNNING",
                            stage="COMPOSING_GRAPH",
                            stage_label="Composing...",
                            progress_pct=40,
                            attempt_count=1,
                            max_attempts=3,
                            worker_id="worker-owner-alpha",
                            lease_expires_at=now + timedelta(seconds=60),
                            heartbeat_at=now,
                            context_snapshot=_build_valid_snapshot(user_id),
                        )
                    )
                    await seed_db.commit()

                clobber_resp = await wc.post(
                    "/internal/v1/worker/roadmap-jobs/execute",
                    json={"job_id": active_job_id},
                    headers={"X-Internal-Service-Token": "phase6-worker-secret"},
                )
                assert clobber_resp.status_code == 200
                assert clobber_resp.json()["claimed"] is False
                assert clobber_resp.json()["status"] == "ALREADY_RUNNING"

                async with rm_factory() as verify_db:
                    active_row = await verify_db.get(RoadmapGenerationJob, active_job_id)
                    assert active_row is not None
                    assert active_row.worker_id == "worker-owner-alpha"
                    assert active_row.attempt_count == 1
                    rm_count_after = await verify_db.scalar(select(func.count()).select_from(Roadmap))
                    assert rm_count_after == 1
    finally:
        register_roadmap_job_notifier(prev_notifier)
        roadmap_worker_app.dependency_overrides.clear()
        await rm_eng.dispose()


@pytest.mark.asyncio
async def test_worker_crash_recovery_sweep_transient_dispatch_failure_and_snapshot_gate(
    tmp_path, monkeypatch
):
    rm_eng, rm_factory = await _make_roadmap_only_factory(tmp_path, "sweep_recover")

    async def _override_rm_db():
        async with rm_factory() as s:
            yield s

    roadmap_worker_app.dependency_overrides[get_roadmap_db] = _override_rm_db
    blueprint = _sample_canonical_blueprint()
    try:
        monkeypatch.setattr(settings, "internal_service_token", "phase6-worker-secret")
        monkeypatch.setattr(settings, "roadmap_worker_internal_url", "http://worker-internal.local")
        monkeypatch.setattr(settings, "ai_service_internal_url", None)
        monkeypatch.setattr(settings, "service_domain", "core")

        # Simulate transient HTTP 503 during enqueue -> committed QUEUED job must still succeed!
        class _FailingTriggerClient:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, url: str, **kwargs):
                raise httpx.ConnectError("transient worker unreachable")

        user_id = "phase6-user-recover"
        sess_missed = str(uuid.uuid4())
        sess_crashed = str(uuid.uuid4())
        sess_bad_snap = str(uuid.uuid4())
        sess_exhausted = str(uuid.uuid4())
        crashed_job_id = str(uuid.uuid4())
        exhausted_job_id = str(uuid.uuid4())
        bad_snap_job_id = str(uuid.uuid4())

        now = datetime.now(timezone.utc)
        async with rm_factory() as s:
            for sid in (sess_missed, sess_crashed, sess_bad_snap, sess_exhausted):
                s.add(
                    RoadmapAssessmentSession(
                        id=sid,
                        user_id=user_id,
                        domain="Python",
                        goal="Master Python APIs",
                        target_level="Beginner",
                        weekly_hours=6.0,
                        state="READY_FOR_GENERATION",
                        collected_profile={},
                        messages=[],
                    )
                )
            s.add(
                RoadmapGenerationJob(
                    id=bad_snap_job_id,
                    user_id=user_id,
                    session_id=sess_bad_snap,
                    idempotency_key="bad-snap",
                    status="QUEUED",
                    context_snapshot={"schema_version": 99},
                )
            )
            await s.commit()

        with (
            patch(
                "app.services.roadmap_worker_dispatcher.httpx.AsyncClient",
                _FailingTriggerClient,
            ),
            patch(
                "app.services.personalized_roadmap_service.fetch_learning_context",
                AsyncMock(return_value={"user_id": user_id, "target_domain": "Python", "stated_level": "Beginner"}),
            ),
            patch(
                "app.services.personalized_roadmap_service.fetch_ai_memories_summary",
                AsyncMock(return_value=None),
            ),
        ):
            async with rm_factory() as s:
                svc = PersonalizedRoadmapService(s)
                missed_resp = await svc.enqueue_generation_job(
                    user_id=user_id,
                    session_id=sess_missed,
                    idempotency_key="missed-trigger-1",
                )
            assert missed_resp.status == "QUEUED"

        async with rm_factory() as s:
            s.add(
                RoadmapGenerationJob(
                    id=crashed_job_id,
                    user_id=user_id,
                    session_id=sess_crashed,
                    idempotency_key="crashed-worker-1",
                    status="RUNNING",
                    stage="COMPOSING_GRAPH",
                    stage_label="Crashed before finalizing...",
                    progress_pct=45,
                    attempt_count=1,
                    max_attempts=3,
                    worker_id="dead-pod-1",
                    lease_expires_at=now - timedelta(seconds=30),
                    heartbeat_at=now - timedelta(seconds=60),
                    context_snapshot=_build_valid_snapshot(user_id),
                )
            )
            s.add(
                RoadmapGenerationJob(
                    id=exhausted_job_id,
                    user_id=user_id,
                    session_id=sess_exhausted,
                    idempotency_key="exhausted-worker-1",
                    status="RUNNING",
                    attempt_count=3,
                    max_attempts=3,
                    worker_id="dead-pod-2",
                    lease_expires_at=now - timedelta(seconds=30),
                    context_snapshot=_build_valid_snapshot(user_id),
                )
            )
            await s.commit()

        async with httpx.AsyncClient(
            transport=ASGITransport(app=roadmap_worker_app),
            base_url="http://worker",
        ) as wc:
            sweep_resp = await wc.post(
                "/internal/v1/worker/roadmap-jobs/sweep",
                json={"limit": 10},
                headers={"X-Internal-Service-Token": "phase6-worker-secret"},
            )
            assert sweep_resp.status_code == 200
            body = sweep_resp.json()
            assert body["failed_exhausted"] == 1
            assert set(body["triggered_job_ids"]) == {
                bad_snap_job_id,
                missed_resp.job_id,
                crashed_job_id,
            }

        async with rm_factory() as verify_db:
            bad_row = await verify_db.get(RoadmapGenerationJob, bad_snap_job_id)
            assert bad_row is not None and bad_row.status == "FAILED"
            assert bad_row.error_code == "INVALID_CONTEXT_SNAPSHOT"

            missed_row = await verify_db.get(RoadmapGenerationJob, missed_resp.job_id)
            assert missed_row is not None and missed_row.status == "COMPLETED"
            assert missed_row.roadmap_id is not None

            crashed_row = await verify_db.get(RoadmapGenerationJob, crashed_job_id)
            assert crashed_row is not None and crashed_row.status == "COMPLETED"
            assert crashed_row.attempt_count == 2
            assert crashed_row.roadmap_id is not None

            exhausted_row = await verify_db.get(RoadmapGenerationJob, exhausted_job_id)
            assert exhausted_row is not None and exhausted_row.status == "FAILED"
            assert exhausted_row.error_code == "WORKER_LEASE_EXPIRED"

        # Manual retry transitions FAILED -> QUEUED and triggers worker /execute
        retry_calls: list[str] = []
        real_client = httpx.AsyncClient

        class _RetryRoutingClient:
            def __init__(self, *args, **kwargs):
                self._timeout = kwargs.get("timeout", 5.0)

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def post(self, url: str, **kwargs):
                retry_calls.append(url)
                if url.startswith("http://worker-internal.local"):
                    async with real_client(
                        transport=ASGITransport(app=roadmap_worker_app),
                        base_url="http://worker-internal.local",
                        timeout=self._timeout,
                    ) as wc:
                        return await wc.post(url[len("http://worker-internal.local") :], **kwargs)
                raise AssertionError(f"Unexpected HTTP call: {url}")

        with patch(
            "app.services.roadmap_worker_dispatcher.httpx.AsyncClient",
            _RetryRoutingClient,
        ):
            async with rm_factory() as retry_db:
                svc = PersonalizedRoadmapService(retry_db)
                retried = await svc.retry_generation_job(user_id, exhausted_job_id)
        assert retried.status in ("QUEUED", "COMPLETED")
        assert retry_calls == ["http://worker-internal.local/internal/v1/worker/roadmap-jobs/execute"]
        async with rm_factory() as verify_retry_db:
            exhausted_after = await verify_retry_db.get(RoadmapGenerationJob, exhausted_job_id)
            assert exhausted_after is not None and exhausted_after.status == "COMPLETED"
            assert exhausted_after.roadmap_id is not None
    finally:
        roadmap_worker_app.dependency_overrides.clear()
        await rm_eng.dispose()


@pytest.mark.asyncio
async def test_waiting_for_ai_resume_via_worker_trigger_without_notify(tmp_path, monkeypatch):
    rm_eng, rm_factory = await _make_roadmap_only_factory(tmp_path, "wait_resume")

    async def _override_rm_db():
        async with rm_factory() as s:
            yield s

    roadmap_worker_app.dependency_overrides[get_roadmap_db] = _override_rm_db
    real_client = httpx.AsyncClient
    worker_exec_calls: list[str] = []

    class _SplitWorkerAndAIClient:
        def __init__(self, *args, **kwargs):
            self._timeout = kwargs.get("timeout", 5.0)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url: str, **kwargs):
            if url == "http://ai-internal.local/internal/v1/generations":
                resp = httpx.Response(
                    202,
                    json={
                        "generation_id": "ai-gen-phase6-1",
                        "status": "QUEUED",
                        "capability_id": "curriculum_full_compose",
                        "idempotent_replay": False,
                    },
                )
                resp._request = httpx.Request("POST", url)
                return resp
            if url == "http://ai-internal.local/internal/v1/resources/discover":
                resp = httpx.Response(200, json={"resources": []})
                resp._request = httpx.Request("POST", url)
                return resp
            if url.startswith("http://worker-internal.local"):
                worker_exec_calls.append((kwargs.get("json") or {}).get("job_id", ""))
                async with real_client(
                    transport=ASGITransport(app=roadmap_worker_app),
                    base_url="http://worker-internal.local",
                    timeout=self._timeout,
                ) as wc:
                    return await wc.post(url[len("http://worker-internal.local") :], **kwargs)
            raise AssertionError(f"Unexpected POST url={url}")

    blueprint = _sample_canonical_blueprint()
    try:
        monkeypatch.setattr(roadmap_job_worker, "notify", lambda: (_ for _ in ()).throw(AssertionError("notify() forbid")))
        monkeypatch.setattr(settings, "internal_service_token", "phase6-worker-secret")
        monkeypatch.setattr(settings, "ai_service_internal_url", "http://ai-internal.local")
        monkeypatch.setattr(settings, "roadmap_worker_internal_url", "http://worker-internal.local")
        monkeypatch.setattr(settings, "outbox_dispatch_mode", "http")
        monkeypatch.setattr(settings, "service_domain", "roadmap-worker")
        monkeypatch.setattr("app.services.roadmap_internal_clients.httpx.AsyncClient", _SplitWorkerAndAIClient)
        monkeypatch.setattr("app.services.roadmap_worker_dispatcher.httpx.AsyncClient", _SplitWorkerAndAIClient)

        user_id = "phase6-wait-user"
        sess_id = str(uuid.uuid4())
        job_id = str(uuid.uuid4())
        async with rm_factory() as s:
            s.add(
                RoadmapAssessmentSession(
                    id=sess_id,
                    user_id=user_id,
                    domain="Python",
                    goal="Master Python APIs",
                    target_level="Beginner",
                    weekly_hours=6.0,
                    state="READY_FOR_GENERATION",
                    collected_profile={},
                    messages=[],
                )
            )
            s.add(
                RoadmapGenerationJob(
                    id=job_id,
                    user_id=user_id,
                    session_id=sess_id,
                    idempotency_key="wait-resume-1",
                    status="QUEUED",
                    context_snapshot=_build_valid_snapshot(user_id),
                )
            )
            await s.commit()

        async with real_client(
            transport=ASGITransport(app=roadmap_worker_app),
            base_url="http://worker",
        ) as wc:
            # 1. Worker /execute submits AI generation -> parks in WAITING_FOR_AI & releases lease
            r1 = await wc.post(
                "/internal/v1/worker/roadmap-jobs/execute",
                json={"job_id": job_id},
                headers={"X-Internal-Service-Token": "phase6-worker-secret"},
            )
            assert r1.status_code == 200
            assert r1.json()["status"] == "WAITING_FOR_AI"

            # 2. Deliver AI_GENERATION_COMPLETED -> inbox consumer dispatches /execute trigger without notify()
            envelope = DomainEventEnvelope(
                event_id="evt-ai-done-phase6",
                event_type=EventType.AI_GENERATION_COMPLETED,
                schema_version=1,
                aggregate_id="ai-gen-phase6-1",
                correlation_id="cid-phase6-resume",
                payload=AIGenerationCompletedPayload(
                    generation_id="ai-gen-phase6-1",
                    roadmap_job_id=job_id,
                    capability_id="curriculum_full_compose",
                    result={"blueprint": blueprint, "enriched": True},
                    usage_metadata={"model_used": "fake-llm"},
                ),
            ).model_dump(mode="json")

            ev_resp = await wc.post(
                "/internal/v1/events/deliver",
                json={"target_domain": "roadmap", "envelope": envelope},
                headers={"X-Internal-Service-Token": "phase6-worker-secret"},
            )
            assert ev_resp.status_code == 200
            assert ev_resp.json()["processed"] is True

        assert worker_exec_calls == [job_id]
        async with rm_factory() as verify_db:
            final_job = await verify_db.get(RoadmapGenerationJob, job_id)
            assert final_job is not None
            assert final_job.status == "COMPLETED"
            assert final_job.roadmap_id is not None
            assert (final_job.checkpoint_data or {}).get("ai_status") == "COMPLETED"
    finally:
        roadmap_worker_app.dependency_overrides.clear()
        await rm_eng.dispose()
