"""Tests for domain-adaptive assessment & resumable job roadmap generation across tech domains"""

import contextlib
from unittest.mock import AsyncMock, patch
import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import User
from app.services.roadmap_job_worker import RoadmapJobWorker


@pytest.fixture(autouse=True)
def mock_openrouter_offline():
    async def _fast_cached_verify(self, url, topic_title, domain, resource_title="", client=None, resolver=None):
        return {
            "verification_status": "cached_verified",
            "is_live_verified": False,
            "verified_at": None,
            "relevance_score": 0.95,
        }

    with patch(
        "app.services.openrouter_service.openrouter_service.generate_response",
        new=AsyncMock(return_value=None),
    ), patch(
        "app.services.resource_retrieval_service.ResourceRetrievalService.verify_url_live",
        new=_fast_cached_verify,
    ):
        yield


@pytest_asyncio.fixture
async def setup_test_learner(db_session: AsyncSession):
    existing = await db_session.get(User, "test-user-id")
    if not existing:
        user = User(
            id="test-user-id",
            email="domain_test@edunova.app",
            mobile="9876543219",
            hashed_password="hashed_password",
        )
        db_session.add(user)
        await db_session.commit()
    return "test-user-id"


async def _run_job_to_completion(client: AsyncClient, db_session: AsyncSession, session_id: str) -> dict:
    gen_resp = await client.post(
        f"/api/v1/roadmaps/personalized/session/{session_id}/generate",
        json={"idempotencyKey": f"idem_{session_id}"},
    )
    assert gen_resp.status_code in (200, 201, 202)
    job_data = gen_resp.json()
    job_id = job_data["jobId"]

    @contextlib.asynccontextmanager
    async def _factory():
        yield db_session

    worker = RoadmapJobWorker(session_factory=_factory)
    await worker.execute_job(job_id, use_ai=False)

    poll_resp = await client.get(f"/api/v1/roadmaps/personalized/jobs/{job_id}")
    assert poll_resp.status_code == 200
    polled = poll_resp.json()
    assert polled["status"] == "COMPLETED", f"Expected COMPLETED job, got {polled}"
    return polled["roadmap"]


@pytest.mark.asyncio
async def test_domain_specific_assessment_initialization(client: AsyncClient, setup_test_learner):
    """Test starting assessments for SQL, Java, and Frontend (React) domains dynamically."""
    resp_sql = await client.post("/api/v1/roadmaps/personalized/start", json={"domain": "SQL"})
    assert resp_sql.status_code == 201
    data_sql = resp_sql.json()
    assert data_sql["domain"] == "SQL"
    assert "SQL" in data_sql["latestMessage"]

    resp_java = await client.post("/api/v1/roadmaps/personalized/start", json={"domain": "Java"})
    assert resp_java.status_code == 201
    data_java = resp_java.json()
    assert data_java["domain"] == "Java"
    assert "Java" in data_java["latestMessage"]

    resp_react = await client.post("/api/v1/roadmaps/personalized/start", json={"domain": "React"})
    assert resp_react.status_code == 201
    data_react = resp_react.json()
    assert data_react["domain"] == "React"
    assert "React" in data_react["latestMessage"]


@pytest.mark.asyncio
async def test_validate_subject_endpoint(client: AsyncClient, setup_test_learner):
    """Test subject validation recognizes technical subjects cleanly."""
    r1 = await client.post(
        "/api/v1/roadmaps/personalized/validate-subject",
        json={"subject": "python programming"},
    )
    assert r1.status_code == 200
    d1 = r1.json()
    assert d1["isValid"] is True
    assert "Python" in d1["standardizedName"]
    assert len(d1["suggestions"]) >= 2

    r2 = await client.post(
        "/api/v1/roadmaps/personalized/validate-subject",
        json={"subject": "spring boot and hibernate"},
    )
    assert r2.status_code == 200
    assert "Java" in r2.json()["standardizedName"]


@pytest.mark.asyncio
async def test_roadmap_generation_and_topic_completion_flow(client: AsyncClient, setup_test_learner, db_session: AsyncSession):
    """Test full flow: assess domain, enqueue/complete job, get topic content, and complete topic."""
    start_resp = await client.post("/api/v1/roadmaps/personalized/start", json={"domain": "SQL"})
    assert start_resp.status_code == 201
    session_id = start_resp.json()["id"]

    await client.post(
        f"/api/v1/roadmaps/personalized/session/{session_id}/message",
        json={"answer": "Relational Database Performance & Analytics"},
    )
    await client.post(
        f"/api/v1/roadmaps/personalized/session/{session_id}/message",
        json={"answer": "Intermediate"},
    )
    resp3 = await client.post(
        f"/api/v1/roadmaps/personalized/session/{session_id}/message",
        json={"answer": "6 hours/week"},
    )
    quiz = resp3.json().get("quiz")
    assert quiz is not None
    resp4 = await client.post(
        f"/api/v1/roadmaps/personalized/session/{session_id}/message",
        json={"answer": "Submitting diagnostic response", "quizSelectedIndex": 0},
    )
    assert resp4.status_code == 200

    roadmap_data = await _run_job_to_completion(client, db_session, session_id)
    roadmap_id = roadmap_data["id"]
    structure = roadmap_data["structure"]
    assert structure["domain"] == "SQL"
    assert len(structure["phases"]) >= 2
    assert len(structure["nodes"]) >= 6

    topic_id = structure["nodes"][0]["id"]
    content_resp = await client.get(
        f"/api/v1/roadmaps/personalized/{roadmap_id}/topics/{topic_id}/content"
    )
    assert content_resp.status_code == 200
    content = content_resp.json()
    assert content["topicId"] == topic_id
    assert content["domain"] == "SQL"
    assert len(content["learningObjectives"]) >= 1

    comp_resp = await client.post(
        f"/api/v1/roadmaps/personalized/{roadmap_id}/topics/{topic_id}/complete",
        json={"quizPassed": True},
    )
    assert comp_resp.status_code == 200
    comp_data = comp_resp.json()
    assert comp_data["isCompleted"] is True
    assert comp_data["progressPercentage"] > 0
    assert topic_id in comp_data["completedTopicIds"]


@pytest.mark.asyncio
async def test_go_domain_adaptive_assessment_and_roadmap(client: AsyncClient, setup_test_learner, db_session: AsyncSession):
    """Test start assessment with domain='Go' and verify Go diagnostic questions and canonical curriculum."""
    start_resp = await client.post("/api/v1/roadmaps/personalized/start", json={"domain": "Go"})
    assert start_resp.status_code == 201
    data = start_resp.json()
    session_id = data["id"]
    assert data["domain"] == "Go"

    await client.post(
        f"/api/v1/roadmaps/personalized/session/{session_id}/message",
        json={"answer": "High-Throughput Concurrent Microservices in Go"},
    )
    await client.post(
        f"/api/v1/roadmaps/personalized/session/{session_id}/message",
        json={"answer": "Intermediate"},
    )
    resp = await client.post(
        f"/api/v1/roadmaps/personalized/session/{session_id}/message",
        json={"answer": "8 hours/week"},
    )
    assert resp.status_code == 200
    quiz_data = resp.json().get("quiz")
    assert quiz_data is not None

    await client.post(
        f"/api/v1/roadmaps/personalized/session/{session_id}/message",
        json={"answer": "Submitting Go quiz answer", "quizSelectedIndex": 0},
    )

    roadmap = await _run_job_to_completion(client, db_session, session_id)
    assert roadmap["structure"]["domain"] == "Go"
    assert len(roadmap["structure"]["phases"]) >= 2
    assert len(roadmap["structure"]["nodes"]) >= 6


@pytest.mark.asyncio
async def test_assessment_gated_completion_and_review(client: AsyncClient, setup_test_learner, db_session: AsyncSession):
    """Verify topic content security, review state, failing/passing assessment gates, and recommendations."""
    start_resp = await client.post("/api/v1/roadmaps/personalized/start", json={"domain": "Python"})
    assert start_resp.status_code == 201
    session_id = start_resp.json()["id"]

    await client.post(f"/api/v1/roadmaps/personalized/session/{session_id}/message", json={"answer": "Backend API Development"})
    await client.post(f"/api/v1/roadmaps/personalized/session/{session_id}/message", json={"answer": "Intermediate"})
    await client.post(f"/api/v1/roadmaps/personalized/session/{session_id}/message", json={"answer": "10 hours/week"})
    await client.post(f"/api/v1/roadmaps/personalized/session/{session_id}/message", json={"answer": "Quiz answer", "quizSelectedIndex": 0})

    roadmap = await _run_job_to_completion(client, db_session, session_id)
    roadmap_id = roadmap["id"]
    topic_id = roadmap["structure"]["nodes"][0]["id"]

    content_resp = await client.get(f"/api/v1/roadmaps/personalized/{roadmap_id}/topics/{topic_id}/content")
    assert content_resp.status_code == 200
    content = content_resp.json()
    assert content["independentTask"] is not None
    assert content["hints"] is not None
    assert len(content["assessmentQuestions"]) >= 1
    for q in content["assessmentQuestions"]:
        assert q["correctOptionIndex"] is None

    review_resp = await client.post(f"/api/v1/roadmaps/personalized/{roadmap_id}/topics/{topic_id}/review")
    assert review_resp.status_code == 200
    assert review_resp.json()["status"] == "REVIEWED"

    fail_resp = await client.post(
        f"/api/v1/roadmaps/personalized/{roadmap_id}/topics/{topic_id}/submit-assessment",
        json={"answers": [99, 99, 99], "hintsUsed": 3, "solutionRevealed": True},
    )
    assert fail_resp.status_code == 200
    fail_data = fail_resp.json()
    assert fail_data["passed"] is False
    assert fail_data["status"] == "NEEDS_REVISION"

    correct_answers = [fb["correctOptionIndex"] for fb in fail_data["feedback"]]
    pass_resp = await client.post(
        f"/api/v1/roadmaps/personalized/{roadmap_id}/topics/{topic_id}/submit-assessment",
        json={"answers": correct_answers, "hintsUsed": 0, "solutionRevealed": False},
    )
    assert pass_resp.status_code == 200
    pass_data = pass_resp.json()
    assert pass_data["passed"] is True
    assert pass_data["status"] in ("VERIFIED_COMPLETE", "MASTERED")
    assert pass_data["scorePercentage"] == 100
    assert topic_id in pass_data["completedTopicIds"]
    assert pass_data["progressPercentage"] > 0
