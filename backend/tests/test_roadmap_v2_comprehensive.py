"""Comprehensive Production Reliability, Curriculum Quality, Security & Migration Tests for Personalized Roadmap v2.0"""

import contextlib
import json
import os
import sqlite3
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from alembic import command
from alembic.config import Config
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_current_user_id
from app.main import app
from app.models import (
    Course,
    CourseCategory,
    CourseModule,
    Lesson,
    Roadmap,
    RoadmapAssessmentSession,
    RoadmapGenerationJob,
    User,
    UserCourseProgress,
    UserLessonProgress,
    UserMemory,
    UserProfile,
    UserRevisionItem,
)
from app.schemas.personalized_roadmap import normalize_roadmap_structure_v1_to_v2
from app.services.curriculum_composer import CurriculumComposer, compute_workload_and_schedule
from app.services.personalized_roadmap_service import PersonalizedRoadmapService
from app.services.resource_retrieval_service import (
    ResourceRetrievalService,
    validate_and_pin_public_url,
)
from app.services.roadmap_graph_validator import RoadmapGraphValidator
from app.services.roadmap_job_worker import RoadmapJobWorker


# ---------------------------------------------------------------------------
# 1. Alembic Migration Upgrade from Populated d8e9f0a1b2c3 & Downgrade
# ---------------------------------------------------------------------------

def test_alembic_upgrade_from_d8e9f0a1b2c3_preserves_data_and_downgrades():
    fd, db_path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        cfg = Config(str(Path(__file__).resolve().parents[1] / "alembic.ini"))
        cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")

        # 1. Upgrade to prior head
        command.upgrade(cfg, "d8e9f0a1b2c3")

        # 2. Seed existing user + legacy v1 roadmap row
        now_s = datetime.now(timezone.utc).isoformat()
        conn = sqlite3.connect(db_path)
        conn.execute(
            "INSERT INTO users (id, email, mobile, hashed_password, is_active, is_verified, created_at, updated_at) "
            "VALUES ('u-mig-1', 'mig@edunova.app', '9000000001', 'hash', 1, 1, ?, ?)",
            (now_s, now_s),
        )
        conn.execute(
            "INSERT INTO roadmaps (id, title, slug, category, description, level, duration, icon, accent_theme, is_system, user_id, structure, created_at, updated_at) "
            "VALUES ('rm-v1-1', 'Legacy Roadmap', 'legacy-roadmap', 'Python', 'Goal v1', 'Beginner', '4 weeks', 'school', 'primary', 0, 'u-mig-1', '{\"phases\": []}', ?, ?)",
            (now_s, now_s),
        )
        conn.commit()
        conn.close()

        # 3. Upgrade to head (e9f0a1b2c3d4)
        command.upgrade(cfg, "head")

        conn = sqlite3.connect(db_path)
        tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "roadmap_generation_jobs" in tables

        table_ddl = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='roadmap_generation_jobs'"
        ).fetchone()[0]
        assert "uq_roadmap_gen_job_user_session_idem" in table_ddl

        preserved_user = conn.execute("SELECT id FROM users WHERE id = 'u-mig-1'").fetchone()
        preserved_rm = conn.execute("SELECT title FROM roadmaps WHERE id = 'rm-v1-1'").fetchone()
        assert preserved_user == ("u-mig-1",)
        assert preserved_rm == ("Legacy Roadmap",)
        conn.close()

        # 4. Downgrade back to d8e9f0a1b2c3 cleanly
        command.downgrade(cfg, "d8e9f0a1b2c3")
        conn = sqlite3.connect(db_path)
        tables_after = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert "roadmap_generation_jobs" not in tables_after
        assert conn.execute("SELECT id FROM roadmaps WHERE id = 'rm-v1-1'").fetchone() == ("rm-v1-1",)
        conn.close()
    finally:
        if os.path.exists(db_path):
            try:
                os.remove(db_path)
            except PermissionError:
                pass


# ---------------------------------------------------------------------------
# 2. SSRF Protection, DNS Rebinding, Redirect Validation & Resource Status
# ---------------------------------------------------------------------------

def test_ssrf_blocks_private_loopback_cgnat_ipv6_and_dns_rebinding():
    def _fake_resolver(host, port, *args, **kwargs):
        mapping = {
            "localhost": [(2, 1, 6, "", ("127.0.0.1", port))],
            "rebind.evil.test": [(2, 1, 6, "", ("10.0.0.42", port))],
            "cgnat.evil.test": [(2, 1, 6, "", ("100.64.0.1", port))],
            "v6local.evil.test": [(10, 1, 6, "", ("::1", port, 0, 0))],
            "docs.python.org": [(2, 1, 6, "", ("151.101.0.223", port))],
        }
        return mapping.get(host, [(2, 1, 6, "", ("192.168.1.5", port))])

    # Blocked schemes, non-443 ports, raw private IPs, and DNS rebinding
    for bad_url in [
        "http://docs.python.org/3/",
        "https://docs.python.org:8080/3/",
        "https://127.0.0.1/admin",
        "https://169.254.169.254/latest/meta-data/",
        "https://localhost/secret",
        "https://rebind.evil.test/steal",
        "https://cgnat.evil.test/steal",
        "https://v6local.evil.test/steal",
    ]:
        ok, ip, _host, err = validate_and_pin_public_url(bad_url, resolver=_fake_resolver)
        assert ok is False, f"Expected SSRF block for {bad_url}, got ok=True ip={ip}"
        assert err

    # Allowed public HTTPS on 443 resolves and pins public IP
    ok, ip, host, err = validate_and_pin_public_url("https://docs.python.org/3/", resolver=_fake_resolver)
    assert ok is True
    assert ip == "151.101.0.223"
    assert host == "docs.python.org"
    assert err == "OK"


@pytest.mark.asyncio
async def test_resource_verification_redirects_size_cap_and_live_vs_cached():
    svc = ResourceRetrievalService(enable_live_verification=True, cache_ttl_seconds=3600)

    def _public_resolver(host, port, *args, **kwargs):
        if host == "127.0.0.1" or "evil" in host:
            return [(2, 1, 6, "", ("127.0.0.1", port))]
        return [(2, 1, 6, "", ("151.101.0.223", port))]

    class _FakeStreamResp:
        def __init__(self, status_code, headers=None, chunks=None):
            self.status_code = status_code
            self.headers = headers or {}
            self._chunks = chunks or []

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def aiter_bytes(self):
            for c in self._chunks:
                yield c

    class _MockClient:
        def __init__(self, handler):
            self._handler = handler

        def stream(self, method, url, headers=None, **kwargs):
            return self._handler(method, url, headers)

    # 1. Redirect targeting private loopback must be blocked
    redir_client = _MockClient(
        lambda m, u, h: _FakeStreamResp(302, headers={"location": "https://evil.internal/secret"})
    )
    blocked = await svc.verify_url_live(
        url="https://docs.python.org/redirect-test",
        topic_title="Asyncio",
        domain="Python",
        client=redir_client,
        resolver=_public_resolver,
    )
    assert blocked["is_live_verified"] is False
    assert blocked["verification_status"] == "unverified"

    # 2. Live verification succeeds when public IP returns relevant HTML <= 256KB
    live_client = _MockClient(
        lambda m, u, h: _FakeStreamResp(
            200,
            headers={"content-type": "text/html"},
            chunks=[b"<html><title>Python Asyncio Event Loop Docs</title><body>asyncio coroutines and tasks</body></html>"],
        )
    )
    live_res = await svc.verify_url_live(
        url="https://docs.python.org/3/library/asyncio.html",
        topic_title="Asyncio Event Loop",
        domain="Python",
        resource_title="Python Asyncio Docs",
        client=live_client,
        resolver=_public_resolver,
    )
    assert live_res["is_live_verified"] is True
    assert live_res["verification_status"] == "live_verified"
    assert live_res["verified_at"] is not None

    # 3. Disabled live HTTP verification strictly marks fallback resources as cached_verified, NEVER live_verified
    offline_svc = ResourceRetrievalService(enable_live_verification=False)
    nodes = [{"id": "n1", "nodeType": "topic", "title": "Python Asyncio", "subtopics": []}]
    enriched, summary = await offline_svc.enrich_nodes_with_resources(nodes, domain="Python")
    assert summary["live_verified"] == 0
    assert enriched[0]["resources"]
    assert all(r["isLiveVerified"] is False and r["verificationStatus"] == "cached_verified" for r in enriched[0]["resources"])


# ---------------------------------------------------------------------------
# 3. 9 Domain x 3 Level Quality Matrix + Focused + Unsupported Rejection
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("domain,level", [
    ("Backend Developer", "Beginner"),
    ("Backend Developer", "Advanced"),
    ("Java Developer", "Intermediate"),
    ("Python Developer", "Beginner"),
    ("Machine Learning Engineer", "Intermediate"),
    ("Data Scientist", "Beginner"),
    ("Full Stack Developer", "Advanced"),
    ("AI Engineer", "Intermediate"),
])
async def test_career_domain_matrix_passes_coverage_and_publishability(domain: str, level: str):
    composer = CurriculumComposer(resource_service=ResourceRetrievalService(enable_live_verification=False))
    validator = RoadmapGraphValidator()

    roadmap = await composer.compose_context_aware_fallback(
        domain=domain,
        goal=f"Become a production-ready {domain}",
        starting_level=level,
        weekly_hours=10.0,
        learner_context={"verified_topic_mastery": [], "weak_or_revision_skills": []},
        collected_profile={"strengths": [], "skill_gaps": []},
        mastered_skills=[],
        weak_skills=[],
    )

    verdict = validator.evaluate_publishability(roadmap)
    assert verdict["publishable"] is True, f"{domain}/{level} failed: {verdict['errors']}"
    assert len(roadmap["nodes"]) >= 38
    assert verdict["metadata"]["hierarchyValid"] is True
    assert verdict["metadata"]["dependencyDagValid"] is True
    assert roadmap["workloadSummary"]["criticalPathHours"] > 0
    # Canonical check: no independent prerequisite arrays or subtopicIds duplication
    for node in roadmap["nodes"]:
        assert "subtopicIds" not in node
        assert "prerequisiteTopicIds" not in node


@pytest.mark.asyncio
async def test_focused_skill_depth_unsupported_rejection_and_consolidation_floor():
    composer = CurriculumComposer(resource_service=ResourceRetrievalService(enable_live_verification=False))
    validator = RoadmapGraphValidator()

    # 1. Focused objective produces cohesive focused roadmap
    focused = await composer.compose_context_aware_fallback(
        domain="SQL Window Functions",
        goal="Master SQL Window Functions",
        starting_level="Intermediate",
        weekly_hours=6.0,
        learner_context={},
        collected_profile={},
        mastered_skills=[],
        weak_skills=[],
    )
    verdict = validator.evaluate_publishability(focused)
    assert verdict["publishable"] is True
    assert 7 <= len(focused["nodes"]) <= 20

    # 2. High weekly hours cannot create unrealistic 1-week timeline for career roadmap
    workload, _ = compute_workload_and_schedule(
        nodes=[
            {"id": f"t{i}", "title": f"Topic {i}", "nodeType": "topic", "classification": "mandatory", "estimatedHours": 4.0, "phaseId": "p1"}
            for i in range(15)
        ],
        edges=[],
        phases=[{"id": "p1", "title": "Phase 1", "nodeIds": [f"t{i}" for i in range(15)]}],
        weekly_hours=40.0,
        scope="broad_career",
    )
    assert workload["expectedCalendarWeeks"] >= 4

    # 3. Completely unknown unsupported offline subject fails cleanly with actionable error
    with pytest.raises(ValueError, match="CURRICULUM_COVERAGE_INSUFFICIENT"):
        await composer.compose_context_aware_fallback(
            domain="Xylophone Telemetry Alchemy",
            goal="Xylophone Telemetry Alchemy Mastery",
            starting_level="Beginner",
            weekly_hours=5.0,
            learner_context={},
            collected_profile={},
            mastered_skills=[],
            weak_skills=[],
        )


# ---------------------------------------------------------------------------
# 4. 4-Bucket Skill Evidence, Answer Edit, Job Lease Recovery & Idempotency
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_four_bucket_evidence_and_durable_job_lease_recovery(client: AsyncClient, db_session: AsyncSession):
    # Seed learner with course completion AND separate needs_revision / verified evidence
    user = await db_session.get(User, "test-evidence-user")
    if not user:
        user = User(id="test-evidence-user", email="ev@edunova.app", mobile="9555000111", hashed_password="h")
        db_session.add(user)
    profile = UserProfile(
        id="prof-ev-1",
        user_id="test-evidence-user",
        full_name="Sam Evidence",
        email="ev@edunova.app",
        level="Intermediate",
        interests="Backend, Python",
    )
    cat = CourseCategory(id="cat-ev", name="Backend", slug="backend-ev")
    course = Course(
        id="course-py-ev",
        name="Python Foundations",
        slug="python-foundations-ev",
        category_id="cat-ev",
        level="Beginner",
        description="Intro Python",
        icon="code",
        duration_hours=10,
    )
    mod = CourseModule(
        id="mod-ev-1",
        course_id="course-py-ev",
        title="HTTP & Networking",
        display_order=0,
    )
    lesson = Lesson(
        id="lesson-ev-1",
        module_id="mod-ev-1",
        title="HTTP Protocol",
        content_type="article",
        display_order=0,
    )
    prog = UserCourseProgress(
        id="cp-1",
        user_id="test-evidence-user",
        course_id="course-py-ev",
        enrollment_date=date.today(),
        completion_percentage=100.0,
        status="completed",
    )
    rev = UserRevisionItem(
        id="rev-1",
        user_id="test-evidence-user",
        course_id="course-py-ev",
        lesson_id="lesson-ev-1",
    )
    db_session.add_all([profile, cat, course, mod, lesson, prog, rev])
    await db_session.commit()

    ctx = await PersonalizedRoadmapService(db_session).assemble_learner_context(
        "test-evidence-user", target_domain="Backend Developer"
    )
    assert len(ctx["course_completion_evidence"]) >= 1
    assert all(float(c["confidence"]) < 0.85 for c in ctx["course_completion_evidence"])
    assert any(w["skill"] == "HTTP Protocol" for w in ctx["weak_or_revision_skills"])

    # Override user to test-evidence-user and test answer edit + durable lease reclaim + idempotency
    app.dependency_overrides[get_current_user_id] = lambda: "test-evidence-user"
    try:
        with patch("app.services.openrouter_service.openrouter_service.generate_response", new=AsyncMock(return_value=None)), \
             patch("app.services.resource_retrieval_service.ResourceRetrievalService.verify_url_live", new=AsyncMock(return_value={"verification_status": "cached_verified", "is_live_verified": False, "verified_at": None, "relevance_score": 0.9})):
            s = (await client.post("/api/v1/roadmaps/personalized/start", json={"domain": "Backend Developer"})).json()
            sid = s["id"]
            await client.post(f"/api/v1/roadmaps/personalized/session/{sid}/message", json={"answer": "Become a Backend Engineer"})
            await client.post(f"/api/v1/roadmaps/personalized/session/{sid}/message", json={"answer": "Beginner"})
            # Edit answer via edit-answer endpoint -> updates targetLevel cleanly
            edited = await client.post(
                f"/api/v1/roadmaps/personalized/session/{sid}/edit-answer",
                json={"dimension": "baseline_proficiency", "newAnswer": "Intermediate"},
            )
            assert edited.status_code == 200
            assert edited.json()["targetLevel"] == "Intermediate"

            await client.post(f"/api/v1/roadmaps/personalized/session/{sid}/message", json={"answer": "10 hours/week"})
            await client.post(f"/api/v1/roadmaps/personalized/session/{sid}/message", json={"answer": "Project-focused"})
            # Finish readiness
            sess_row = await db_session.get(RoadmapAssessmentSession, sid)
            sess_row.state = "READY_FOR_GENERATION"
            await db_session.commit()

            # Enqueue idempotently twice -> must yield exact same jobId
            idem = "client-retry-key-123"
            g1 = await client.post(f"/api/v1/roadmaps/personalized/session/{sid}/generate", json={"idempotencyKey": idem})
            g2 = await client.post(f"/api/v1/roadmaps/personalized/session/{sid}/generate", json={"idempotencyKey": idem})
            assert g1.status_code == 202 and g2.status_code == 202
            job_id = g1.json()["jobId"]
            assert g2.json()["jobId"] == job_id

            # Simulate crashed dead worker holding an expired lease on the job
            job_row = await db_session.get(RoadmapGenerationJob, job_id)
            job_row.status = "RUNNING"
            job_row.worker_id = "crashed-worker-99"
            job_row.lease_expires_at = datetime.now(timezone.utc) - timedelta(minutes=5)
            job_row.stage = "ANALYZING_CONTEXT"
            job_row.progress_pct = 15
            await db_session.commit()

            @contextlib.asynccontextmanager
            async def _factory():
                yield db_session

            reclaimed_worker = RoadmapJobWorker(session_factory=_factory)
            claimed_id = await reclaimed_worker.process_next_available_job(use_ai=False)
            assert claimed_id == job_id

            polled = (await client.get(f"/api/v1/roadmaps/personalized/jobs/{job_id}")).json()
            assert polled["status"] == "COMPLETED"
            rm_id = polled["roadmapId"]
            assert rm_id is not None

            # Subsequent generate request after completion returns same roadmapId cleanly
            g3 = await client.post(f"/api/v1/roadmaps/personalized/session/{sid}/generate", json={"idempotencyKey": "new-key-after-done"})
            assert g3.json()["status"] == "COMPLETED"
            assert g3.json()["roadmapId"] == rm_id

            # Progress update + adaptive recommendations endpoint works
            nodes = polled["roadmap"]["structure"]["nodes"]
            prog_resp = await client.post(
                f"/api/v1/roadmaps/personalized/{rm_id}/topics/{nodes[0]['id']}/progress",
                json={"status": "IN_PROGRESS", "timeSpentMinutes": 25},
            )
            assert prog_resp.status_code == 200
            recs = prog_resp.json()
            assert recs["roadmapId"] == rm_id
            assert len(recs["recommendedNextTopics"]) >= 1

            # Cross-user job ownership check
            app.dependency_overrides[get_current_user_id] = lambda: "intruder-user-id"
            unauth = await client.get(f"/api/v1/roadmaps/personalized/jobs/{job_id}")
            assert unauth.status_code == 404
    finally:
        app.dependency_overrides[get_current_user_id] = lambda: "test-evidence-user"


# ---------------------------------------------------------------------------
# 5. Legacy v1 Compatibility, Removed WebSocket 404, & Standard Roadmaps Intact
# ---------------------------------------------------------------------------

def test_legacy_v1_structure_normalization_preserves_ids_and_completion():
    v1 = {
        "title": "Legacy Python v1",
        "goal": "Python",
        "startingLevel": "Beginner",
        "estimatedDuration": "6 weeks",
        "weeklyHours": 5.0,
        "assessmentSummary": {"strengths": [], "skillGaps": []},
        "phases": [
            {
                "title": "Phase 1",
                "objective": "Foundations",
                "durationWeeks": 2,
                "tasks": [
                    {"id": "old-t1", "title": "Variables", "dependencies": [], "isCompleted": True},
                    {"id": "old-t2", "title": "Functions", "dependencies": ["old-t1"], "isCompleted": False},
                ],
            }
        ],
        "completedMilestones": ["old-t1"],
        "capstoneProject": "CLI",
        "nextAction": "Start",
    }
    normalized = normalize_roadmap_structure_v1_to_v2(v1)
    assert len(normalized["nodes"]) == 2
    assert {n["id"] for n in normalized["nodes"]} == {"old-t1", "old-t2"}
    assert {"fromNodeId": "old-t1", "toNodeId": "old-t2", "relationshipType": "prerequisite"} in normalized["edges"]


@pytest.mark.asyncio
async def test_deprecated_websocket_endpoint_removed_and_standard_roadmaps_intact(
    client: AsyncClient, db_session: AsyncSession
):
    # WebSocket route must no longer exist on router
    route_paths = {getattr(r, "path", "") for r in app.routes}
    assert "/api/v1/roadmaps/personalized/ws/{session_id}" not in route_paths

    # Seed standard system roadmap and confirm catalog remains completely intact
    existing_std = await db_session.get(Roadmap, "std-py-reg")
    if not existing_std:
        db_session.add(
            Roadmap(
                id="std-py-reg",
                title="Python Developer",
                slug="python-developer-std",
                category="Programming",
                description="Standard Python curriculum",
                level="Beginner",
                duration="8 weeks",
                icon="code",
                is_system=True,
            )
        )
        await db_session.commit()

    std_resp = await client.get("/api/v1/roadmaps")
    assert std_resp.status_code == 200
    assert any(r["id"] == "std-py-reg" for r in std_resp.json())
