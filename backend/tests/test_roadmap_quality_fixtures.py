"""Deterministic Quality & Curriculum Coverage Rubric Evaluation for Representative Learner Fixtures"""

import pytest
from app.services.curriculum_composer import CurriculumComposer
from app.services.curriculum_coverage_evaluator import CurriculumCoverageEvaluator
from app.services.resource_retrieval_service import ResourceRetrievalService
from app.services.roadmap_graph_validator import RoadmapGraphValidator


def _offline_composer() -> CurriculumComposer:
    return CurriculumComposer(resource_service=ResourceRetrievalService(enable_live_verification=False))


@pytest.mark.asyncio
async def test_quality_fixture_1_beginner_python_data_analysis():
    """Fixture 1: Beginner Python for Data Analysis (Level: Beginner, 5 hrs/week)."""
    composer = _offline_composer()
    validator = RoadmapGraphValidator()
    evaluator = CurriculumCoverageEvaluator()

    roadmap = await composer.compose_context_aware_fallback(
        domain="Python Developer",
        goal="Python for Data Analysis",
        starting_level="Beginner",
        weekly_hours=5.0,
        learner_context={"verified_topic_mastery": [], "weak_or_revision_skills": []},
        collected_profile={
            "strengths": ["Basic Computer Literacy"],
            "skill_gaps": ["Pandas", "NumPy", "Data Cleaning"],
        },
        mastered_skills=[],
        weak_skills=["Pandas", "NumPy", "Data Cleaning"],
    )
    verdict = validator.evaluate_publishability(roadmap)
    cov = evaluator.evaluate(roadmap, roadmap["domain"], roadmap["goal"])

    assert verdict["publishable"] is True, f"Errors={verdict['errors']}"
    assert cov["sufficient_coverage"] is True
    assert len(roadmap["phases"]) >= 2
    assert len(roadmap["nodes"]) >= 35
    assert roadmap["workloadSummary"]["mandatoryHours"] > 0
    assert roadmap["workloadSummary"]["expectedCalendarWeeks"] >= 2


@pytest.mark.asyncio
async def test_quality_fixture_2_advanced_python_data_analysis():
    """Fixture 2: Advanced Python Data Engineering (Level: Advanced, 8 hrs/week).
    Verifies preservation of Advanced startingLevel and strong verified topics accelerated."""
    composer = _offline_composer()
    validator = RoadmapGraphValidator()

    roadmap = await composer.compose_context_aware_fallback(
        domain="Python Developer",
        goal="Advanced Python Data Engineering",
        starting_level="Advanced",
        weekly_hours=8.0,
        learner_context={
            "verified_topic_mastery": [{"skill": "Python Syntax", "confidence": 0.95}],
            "weak_or_revision_skills": [],
        },
        collected_profile={
            "strengths": ["Pandas Vectorization", "OOP"],
            "skill_gaps": ["Out-of-Core Processing", "Polars", "Distributed Query Optimization"],
        },
        mastered_skills=["Python Syntax", "OOP"],
        weak_skills=["Out-of-Core Processing", "Polars"],
    )
    verdict = validator.evaluate_publishability(roadmap)

    assert verdict["publishable"] is True, f"Errors={verdict['errors']}"
    assert roadmap["startingLevel"] == "Advanced"
    assert len(roadmap["nodes"]) >= 35
    assert roadmap["workloadSummary"]["criticalPathHours"] > 0


@pytest.mark.asyncio
async def test_quality_fixture_3_focused_android_kotlin_compose():
    """Fixture 3: Focused Skill Objective (Android Jetpack Compose & Offline-First Apps)."""
    composer = _offline_composer()
    validator = RoadmapGraphValidator()

    roadmap = await composer.compose_context_aware_fallback(
        domain="Android Jetpack Compose",
        goal="Android Jetpack Compose & Offline-First Apps",
        starting_level="Intermediate",
        weekly_hours=6.0,
        learner_context={"verified_topic_mastery": [], "weak_or_revision_skills": []},
        collected_profile={
            "strengths": ["Kotlin Basics", "OOP"],
            "skill_gaps": ["Room SQLite", "Offline Sync Flow", "LaunchedEffect"],
        },
        mastered_skills=[],
        weak_skills=["Room SQLite", "Offline Sync Flow"],
    )
    verdict = validator.evaluate_publishability(roadmap)

    assert verdict["publishable"] is True, f"Errors={verdict['errors']}"
    assert verdict["metadata"]["nodeCounts"]["project"] >= 1
    assert verdict["metadata"]["nodeCounts"]["checkpoint"] >= 1


@pytest.mark.asyncio
async def test_quality_fixture_4_machine_learning_engineer():
    """Fixture 4: Broad Career Track (Machine Learning Engineer, Level: Advanced, 10 hrs/week)."""
    composer = _offline_composer()
    validator = RoadmapGraphValidator()

    roadmap = await composer.compose_context_aware_fallback(
        domain="Machine Learning Engineer",
        goal="Machine Learning Engineering & Production MLOps",
        starting_level="Advanced",
        weekly_hours=10.0,
        learner_context={"verified_topic_mastery": [], "weak_or_revision_skills": []},
        collected_profile={
            "strengths": ["PyTorch Basics", "Loss Functions"],
            "skill_gaps": ["Transformer Attention Optimization", "Distributed Training"],
        },
        mastered_skills=[],
        weak_skills=["Transformer Attention Optimization"],
    )
    verdict = validator.evaluate_publishability(roadmap)

    assert verdict["publishable"] is True, f"Errors={verdict['errors']}"
    assert len(roadmap["nodes"]) >= 40
    assert verdict["metadata"]["nodeCounts"]["career_milestone"] >= 1
    assert verdict["metadata"]["nodeCounts"]["project"] >= 2
