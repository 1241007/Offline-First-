"""Tests for Student/General Mode roadmaps, immutable context_snapshot, deterministic assessment, Semaphore(3) enrichment, and Worker A vs Worker B fencing."""

import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import select, func, update
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.database import Base
from app.models import (
    User,
    UserProfile,
    RoadmapAssessmentSession,
    RoadmapGenerationJob,
    Roadmap,
)
from app.services.adaptive_assessment_engine import AdaptiveAssessmentEngine
from app.services.curriculum_composer import (
    CurriculumComposer,
    normalize_curriculum_domain,
)
from app.services.personalized_roadmap_service import (
    PersonalizedRoadmapService,
    normalize_domain_name,
)
from app.services.roadmap_graph_validator import RoadmapGraphValidator
from app.services.roadmap_job_worker import RoadmapJobWorker


@pytest_asyncio.fixture(autouse=True)
async def mock_live_resource_checks():
    with patch(
        "app.services.resource_retrieval_service.ResourceRetrievalService.enrich_nodes_with_resources",
        new=AsyncMock(side_effect=lambda nodes, domain="Python": (nodes, {"verified": len(nodes)})),
    ):
        yield


@pytest_asyncio.fixture
async def isolated_db_factory():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_immutable_context_snapshot_survives_profile_and_session_edits(isolated_db_factory):
    """
    Job must execute from its immutable context_snapshot (schema_version=1)
    even if UserProfile and RoadmapAssessmentSession are mutated after enqueue.
    """
    user_id = f"user-{uuid.uuid4().hex[:8]}"
    async with isolated_db_factory() as db:
        db.add(User(id=user_id, email=f"{user_id}@test.local", hashed_password="x", is_active=True))
        db.add(
            UserProfile(
                user_id=user_id,
                full_name="Aarav",
                email=f"{user_id}@test.local",
                level="Intermediate",
                education_mode="school",
                board="CBSE",
                class_grade="10",
                subject="Science",
            )
        )
        await db.commit()

        svc = PersonalizedRoadmapService(db)
        session_resp = await svc.start_assessment_session(
            user_id=user_id,
            domain="Science",
            app_mode="student",
            board="CBSE",
            class_grade="10",
            subject="Science",
            goal="Ace CBSE Class 10 Science",
            level="Intermediate",
            weekly_hours=8.0,
        )
        assert session_resp.app_mode == "student"
        assert session_resp.education_mode == "school"
        assert session_resp.board == "CBSE"
        assert session_resp.class_grade == "10"
        assert session_resp.subject == "Science"

        job_resp = await svc.enqueue_generation_job(
            user_id=user_id,
            session_id=session_resp.id,
            idempotency_key="snap-test-1",
        )
        job_row = await db.get(RoadmapGenerationJob, job_resp.job_id)
        assert job_row is not None
        assert job_row.context_snapshot is not None
        assert job_row.context_snapshot["schema_version"] == 1
        assert job_row.context_snapshot["education_context"]["class_grade"] == "10"
        assert job_row.context_snapshot["education_context"]["subject"] == "Science"

        # Mutate BOTH UserProfile and RoadmapAssessmentSession after enqueue
        prof = (await db.execute(select(UserProfile).where(UserProfile.user_id == user_id))).scalar_one()
        prof.education_mode = "general"
        prof.class_grade = "12"
        prof.subject = "Mathematics"

        sess_row = await db.get(RoadmapAssessmentSession, session_resp.id)
        sess_row.domain = "Java"
        sess_row.goal = "Mutated Java Goal"
        sess_row.app_mode = "general"
        sess_row.education_mode = "general"
        sess_row.class_grade = "12"
        sess_row.subject = "Mathematics"
        await db.commit()

    # Worker executes strictly from job.context_snapshot
    worker = RoadmapJobWorker(worker_id="worker-snap", session_factory=isolated_db_factory)
    await worker.execute_job(job_resp.job_id, use_ai=False)

    async with isolated_db_factory() as db:
        final_job = await db.get(RoadmapGenerationJob, job_resp.job_id)
        assert final_job.status == "COMPLETED"
        assert final_job.roadmap_id is not None

        rm = await db.get(Roadmap, final_job.roadmap_id)
        assert rm is not None
        assert "Class 10 Science" in rm.structure["domain"]
        assert rm.structure["goal"] == "Ace CBSE Class 10 Science"


@pytest.mark.asyncio
async def test_worker_fails_clearly_on_missing_or_invalid_context_snapshot(isolated_db_factory):
    user_id = f"user-{uuid.uuid4().hex[:8]}"
    async with isolated_db_factory() as db:
        db.add(User(id=user_id, email=f"{user_id}@test.local", hashed_password="x", is_active=True))
        sess = RoadmapAssessmentSession(user_id=user_id, state="READY_FOR_GENERATION", domain="Python")
        db.add(sess)
        await db.flush()
        job = RoadmapGenerationJob(
            user_id=user_id,
            session_id=sess.id,
            idempotency_key="bad-snap",
            status="QUEUED",
            context_snapshot={"schema_version": 99},
        )
        db.add(job)
        await db.commit()
        job_id = job.id

    worker = RoadmapJobWorker(worker_id="worker-bad-snap", session_factory=isolated_db_factory)
    await worker.process_next_available_job(use_ai=False)

    async with isolated_db_factory() as db:
        j = await db.get(RoadmapGenerationJob, job_id)
        assert j.status == "FAILED"
        assert j.error_code == "INVALID_CONTEXT_SNAPSHOT"
        assert j.is_retryable is False


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "class_grade,subject,expected_keyword",
    [
        ("9", "Science", "Matter"),
        ("10", "Science", "Chemical Reactions"),
        ("11", "Physics", "Motion in a Straight Line"),
        ("12", "Mathematics", "Integrals"),
    ],
)
async def test_student_mode_class_9_to_12_blueprints_pass_validation(class_grade, subject, expected_keyword):
    composer = CurriculumComposer()
    validator = RoadmapGraphValidator()
    roadmap = await composer.compose_curriculum(
        domain=subject,
        goal=f"Master Class {class_grade} {subject}",
        starting_level="Intermediate",
        weekly_hours=8.0,
        learner_context={"education_mode": "school", "board": "CBSE", "class_grade": class_grade, "subject": subject},
        collected_profile={
            "education_context": {
                "app_mode": "student",
                "education_mode": "school",
                "board": "CBSE",
                "class_grade": class_grade,
                "subject": subject,
            }
        },
        use_ai=False,
    )
    assert roadmap["validationMetadata"]["publishable"] is True
    verdict = validator.evaluate_publishability(roadmap, enforce_coverage_gate=False)
    assert verdict["publishable"] is True, f"Validation errors: {verdict['errors']}"
    titles = " ".join(n["title"] for n in roadmap["nodes"])
    assert expected_keyword in titles


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "class_grade,subject",
    [
        ("8", "Science"),
        ("9", "Physics"),
        ("12", "Social Science"),
        ("11", "Astrology"),
    ],
)
async def test_student_mode_unsupported_combinations_raise_explicitly(class_grade, subject):
    composer = CurriculumComposer()
    with pytest.raises(ValueError, match="CURRICULUM_COVERAGE_INSUFFICIENT"):
        await composer.compose_curriculum(
            domain=subject,
            goal=f"Study Class {class_grade} {subject}",
            starting_level="Beginner",
            weekly_hours=6.0,
            learner_context={"education_mode": "school"},
            collected_profile={
                "education_context": {
                    "app_mode": "student",
                    "education_mode": "school",
                    "board": "CBSE",
                    "class_grade": class_grade,
                    "subject": subject,
                }
            },
            use_ai=False,
        )


@pytest.mark.asyncio
async def test_langraph_normalizes_to_langgraph_and_passes_publishability():
    assert normalize_domain_name("Langraph") == "LangGraph"
    assert normalize_curriculum_domain("langraph") == "LangGraph"

    composer = CurriculumComposer()
    validator = RoadmapGraphValidator()
    roadmap = await composer.compose_curriculum(
        domain="Langraph",
        goal="Build stateful agents with Langraph",
        starting_level="Intermediate",
        weekly_hours=6.0,
        learner_context={"education_mode": "general"},
        collected_profile={},
        use_ai=False,
    )
    assert roadmap["domain"] == "LangGraph"
    verdict = validator.evaluate_publishability(roadmap)
    assert verdict["publishable"] is True, f"LangGraph validation errors: {verdict['errors']}"
    titles = " ".join(n["title"] for n in roadmap["nodes"])
    assert "StateGraph" in titles
    assert "Checkpointing" in titles


@pytest.mark.asyncio
async def test_deterministic_assessment_no_primary_llm_and_cached_context(isolated_db_factory):
    user_id = f"user-{uuid.uuid4().hex[:8]}"
    async with isolated_db_factory() as db:
        db.add(User(id=user_id, email=f"{user_id}@test.local", hashed_password="x", is_active=True))
        await db.commit()

        svc = PersonalizedRoadmapService(db)
        with patch.object(svc, "assemble_learner_context", wraps=svc.assemble_learner_context) as spy_ctx, \
             patch("app.services.adaptive_assessment_engine.call_internal_tutor_turn") as mock_tutor_rpc:
            sess = await svc.start_assessment_session(user_id=user_id, domain="Python")
            assert spy_ctx.call_count == 1

            resp1 = await svc.process_learner_response(user_id=user_id, session_id=sess.id, answer="Build FastAPI backends")
            resp2 = await svc.process_learner_response(user_id=user_id, session_id=sess.id, answer="Beginner")
            assert spy_ctx.call_count == 1  # Cached per session, not re-queried on turns
            assert mock_tutor_rpc.call_count == 0
            assert resp1.goal is not None
            assert resp2.target_level == "Beginner"

    # Bounded use_ai=True internal tutor turn failure/timeout falls back deterministically
    engine = AdaptiveAssessmentEngine()
    with patch("app.services.adaptive_assessment_engine.call_internal_tutor_turn", new=AsyncMock(return_value=None)):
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
        assert "hours per week" in turn["mentor_message"].lower()


@pytest.mark.asyncio
async def test_semaphore_3_parallel_enrichment_and_sequential_checkpoints():
    from app.services.ai_curriculum_service import AICurriculumService

    composer = CurriculumComposer()
    blueprint_nodes = [
        {"id": f"n_{i}", "nodeType": "topic", "title": f"Topic {i}", "phaseId": "p1", "phaseTitle": "1. Phase"}
        for i in range(50)  # 4 batches of 15
    ]
    blueprint_edges = [
        {"fromNodeId": f"n_{i}", "toNodeId": f"n_{i+1}", "relationshipType": "prerequisite"}
        for i in range(49)
    ]
    blueprint_phases = [{"id": "p1", "title": "1. Phase", "objective": "Obj", "nodeIds": [n["id"] for n in blueprint_nodes]}]

    in_flight = 0
    max_in_flight = 0

    async def fake_enrichment_ainvoke(payload):
        nonlocal in_flight, max_in_flight
        in_flight += 1
        max_in_flight = max(max_in_flight, in_flight)
        await asyncio.sleep(0.03)
        in_flight -= 1
        items = json.loads(payload["nodes_json"])
        parsed = MagicMock()
        parsed.model_dump.return_value = {
            "nodes": [
                {"id": it["id"], "description": f"Desc for {it['id']}", "whyItMatters": "Important"}
                for it in items
            ]
        }
        return {"parsed": parsed}

    ai_svc = AICurriculumService()
    with patch("app.services.ai_curriculum_service.openrouter_service") as mock_or, \
         patch("app.services.ai_curriculum_service.EduNovaChatModel") as mock_llm_cls, \
         patch("app.services.ai_curriculum_service.CURRICULUM_NODE_ENRICHMENT_PROMPT") as mock_prompt, \
         patch("app.services.roadmap_internal_clients.discover_internal_resources", new=AsyncMock(return_value=[{"title": "Python Docs", "url": "https://docs.python.org/3/", "sourceName": "PSF", "description": "Docs", "resourceType": "official_docs", "authorityTier": "official", "discoverySource": "test", "verifiedAt": "2026-11-15T00:00:00Z", "verificationStatus": "cached_verified", "isLiveVerified": False, "isVerified": True, "relevanceScore": 0.9}])):
        mock_or.is_configured = True
        mock_llm_cls.return_value.with_structured_output.return_value = MagicMock()
        chain_mock = MagicMock()
        chain_mock.ainvoke = AsyncMock(side_effect=fake_enrichment_ainvoke)
        mock_prompt.__or__ = MagicMock(return_value=chain_mock)

        enriched_out = await ai_svc.enrich_nodes({"nodes": blueprint_nodes})
        assert 1 <= max_in_flight <= 3

        checkpoint_concurrency = 0
        max_checkpoint_concurrency = 0

        async def fake_on_checkpoint(stage, cp_data, pct, label):
            nonlocal checkpoint_concurrency, max_checkpoint_concurrency
            checkpoint_concurrency += 1
            max_checkpoint_concurrency = max(max_checkpoint_concurrency, checkpoint_concurrency)
            await asyncio.sleep(0.005)
            checkpoint_concurrency -= 1

        cp = {
            "ai_candidate": {
                "title": "Test Roadmap",
                "nodes": blueprint_nodes,
                "edges": blueprint_edges,
                "phases": blueprint_phases,
            },
            "enriched_batches": {"0": enriched_out["enriched_nodes"]},
        }
        result = await composer._compose_ai_candidate(
            domain="Python",
            goal="Master Python",
            starting_level="Beginner",
            weekly_hours=6.0,
            scope="broad_career",
            learner_context={},
            collected_profile={},
            mastered_skills=[],
            weak_skills=[],
            cp=cp,
            on_checkpoint=fake_on_checkpoint,
        )
        assert result is not None
        assert 1 <= max_in_flight <= 3
        assert max_checkpoint_concurrency == 1


@pytest.mark.asyncio
async def test_worker_a_vs_worker_b_fencing_creates_exactly_one_roadmap(isolated_db_factory):
    """
    Worker A claims job and stalls mid-generation. Lease expires, Worker B reclaims.
    Worker A resumes and tries to checkpoint/finalize; fencing rejects Worker A.
    Worker B completes and finalizes exactly 1 roadmap.
    """
    user_id = f"user-{uuid.uuid4().hex[:8]}"
    async with isolated_db_factory() as db:
        db.add(User(id=user_id, email=f"{user_id}@test.local", hashed_password="x", is_active=True))
        await db.commit()

        svc = PersonalizedRoadmapService(db)
        sess = await svc.start_assessment_session(user_id=user_id, domain="LangGraph", goal="Master LangGraph")
        job_resp = await svc.enqueue_generation_job(user_id=user_id, session_id=sess.id, idempotency_key="fence-1")
        job_id = job_resp.job_id

    worker_a = RoadmapJobWorker(worker_id="worker-a", lease_seconds=2, session_factory=isolated_db_factory)
    worker_b = RoadmapJobWorker(worker_id="worker-b", lease_seconds=2, session_factory=isolated_db_factory)

    async with isolated_db_factory() as db:
        claimed_a = await worker_a.claim_next_job(db)
        assert claimed_a == job_id

    entered_graph = asyncio.Event()
    release_worker_a = asyncio.Event()

    async def slow_graph_for_a(state, config=None):
        entered_graph.set()
        await release_worker_a.wait()
        from app.graphs.learning_graph import run_learning_graph as real_run
        return await real_run(state, config=config)

    with patch("app.services.roadmap_job_worker.run_learning_graph", side_effect=slow_graph_for_a):
        task_a = asyncio.create_task(worker_a.execute_job(job_id, use_ai=False))
        await entered_graph.wait()

        # Simulate lease expiry for Worker A, then Worker B reclaims
        past = datetime.now(timezone.utc) - timedelta(seconds=10)
        async with isolated_db_factory() as db:
            await db.execute(
                update(RoadmapGenerationJob)
                .where(RoadmapGenerationJob.id == job_id)
                .values(lease_expires_at=past)
            )
            await db.commit()

        async with isolated_db_factory() as db:
            claimed_b = await worker_b.claim_next_job(db)
            assert claimed_b == job_id

        # Release Worker A; Worker A must abort cleanly without overwriting Worker B
        release_worker_a.set()
        await task_a

    # Worker B runs to completion
    await worker_b.execute_job(job_id, use_ai=False)

    async with isolated_db_factory() as db:
        final_job = await db.get(RoadmapGenerationJob, job_id)
        final_sess = await db.get(RoadmapAssessmentSession, sess.id)
        roadmap_count = (
            await db.execute(select(func.count(Roadmap.id)).where(Roadmap.user_id == user_id))
        ).scalar_one()

        assert final_job.status == "COMPLETED"
        assert final_job.roadmap_id is not None
        assert final_sess.state == "COMPLETED"
        assert final_sess.roadmap_id == final_job.roadmap_id
        assert roadmap_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "domain,goal,expected_keywords",
    [
        ("Fast Api", "Job-ready Fast Api developer", ["Pydantic v2", "Async SQLAlchemy"]),
        ("Go Language", "Prepare for Go Language technical interviews", ["Goroutines", "net/http"]),
    ],
)
async def test_focused_domain_blueprints_are_personalized_and_publishable(domain: str, goal: str, expected_keywords: list[str]):
    composer = CurriculumComposer(
        resource_fetcher=AsyncMock(
            return_value=[
                {
                    "title": f"{domain} Official Documentation",
                    "url": "https://docs.python.org/3/",
                    "sourceName": "Official Docs",
                    "description": "Verified documentation.",
                    "resourceType": "official_docs",
                    "authorityTier": "official",
                    "discoverySource": "test",
                    "verifiedAt": "2026-11-15T00:00:00Z",
                    "verificationStatus": "cached_verified",
                    "isLiveVerified": False,
                    "isVerified": True,
                    "relevanceScore": 0.9,
                }
            ]
        )
    )
    roadmap = await composer.compose_context_aware_fallback(
        domain=domain,
        goal=goal,
        starting_level="Beginner",
        weekly_hours=5.0,
        learner_context={"education_mode": "general"},
        collected_profile={},
        mastered_skills=[],
        weak_skills=[],
    )
    titles = [n["title"] for n in roadmap["nodes"]]
    assert not any("Core Concepts & Mental Model" in t for t in titles)
    for kw in expected_keywords:
        assert any(kw in t for t in titles), f"Expected {kw!r} in {titles}"
    verdict = composer.validator.evaluate_publishability(roadmap)
    assert verdict["publishable"] is True, verdict["errors"]
