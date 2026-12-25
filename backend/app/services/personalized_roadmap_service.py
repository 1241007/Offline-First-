"""Personalized Roadmap Assessment, Durable Job Orchestration & Learning Service for EduNova 2.0"""

import copy
import json
import logging
import os
import re
import uuid
from datetime import datetime, timezone
from typing import Optional, List, Dict, Any, Tuple

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.graph_config import build_graph_config
from app.graphs.learning_graph import run_learning_graph
from app.models import (
    RoadmapAssessmentSession,
    RoadmapGenerationJob,
    Roadmap,
)
from app.repositories.roadmap_assessment_repository import RoadmapAssessmentRepository
from app.repositories.roadmap_repository import RoadmapRepository
from app.schemas.personalized_roadmap import (
    AssessmentQuizPublicDto,
    AssessmentMessageItem,
    AssessmentSessionResponse,
    PersonalizedRoadmapSchema,
    PersonalizedRoadmapDetailResponse,
    SavePersonalizedRoadmapRequest,
    ValidateSubjectResponse,
    TopicLearningContentResponse,
    TopicCodeExampleDto,
    TopicCommonMistakeDto,
    TopicPracticeQuizDto,
    TopicLearningResourceDto,
    CompleteTopicResponse,
    IndependentPracticeTaskDto,
    ProgressiveHintsDto,
    SubmitTopicAssessmentResponse,
    TopicAssessmentFeedbackItem,
    ReviewTopicResponse,
    GenerationJobResponse,
    RoadmapRecommendationsResponse,
    normalize_roadmap_structure_v1_to_v2,
)
from app.schemas.roadmap import RoadmapItemResponse
from app.observability.langsmith_config import build_trace_metadata
from app.observability.tracing import safe_trace, safe_update_run
from app.services.adaptive_assessment_engine import (
    AdaptiveAssessmentEngine,
    _normalize_question_signature,
)
from app.services.roadmap_event_consumer import ensure_roadmap_account_active
from app.services.roadmap_graph_validator import RoadmapGraphValidator
from app.services.roadmap_internal_clients import (
    discover_internal_resources,
    fetch_ai_memories_summary,
    fetch_learning_context,
)

logger = logging.getLogger(__name__)


def _strip_private_assessment_fields(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _strip_private_assessment_fields(item)
            for key, item in value.items()
            if key not in {"correct_index", "explanation", "learner_context_cache"}
        }
    if isinstance(value, list):
        return [_strip_private_assessment_fields(item) for item in value]
    return value


def normalize_domain_name(domain: Optional[str]) -> str:
    raw = (domain or "Python").strip()
    if not raw:
        return "Python"
    if re.sub(r"[\s_-]+", "", raw.lower()) == "langraph":
        return "LangGraph"
    if re.sub(r"[\s_-]+", "", raw.lower()) == "langgraph":
        return "LangGraph"
    return raw


def normalize_class_grade(raw_grade: Optional[str]) -> Optional[str]:
    if not raw_grade:
        return None
    s = str(raw_grade).strip()
    m = re.search(r"\b(9|10|11|12)\b", s)
    if m:
        return m.group(1)
    # Return cleaned string so unsupported grades like "8" or "13" are preserved for explicit rejection
    return s


def resolve_authoritative_education_context(
    learner_context: Dict[str, Any],
    app_mode: Optional[str] = None,
    education_mode: Optional[str] = None,
    board: Optional[str] = None,
    class_grade: Optional[str] = None,
    subject: Optional[str] = None,
    domain: Optional[str] = None,
) -> Dict[str, Optional[str]]:
    """
    Derives authoritative (app_mode, education_mode, board, class_grade, subject)
    from UserProfile (via learner_context) + validated assessment inputs.
    """
    raw_mode = (app_mode or education_mode or learner_context.get("education_mode") or "general").strip().lower()
    if raw_mode in ("student", "school"):
        resolved_app_mode = "student"
        resolved_edu_mode = "school"
    elif raw_mode == "general":
        resolved_app_mode = "general"
        resolved_edu_mode = "general"
    else:
        raise ValueError(f"Unsupported education/app mode: '{raw_mode}'. Expected 'student', 'school', or 'general'.")

    if resolved_app_mode == "student":
        resolved_board = (board or learner_context.get("board") or "CBSE").strip().upper()
        resolved_grade = normalize_class_grade(class_grade or learner_context.get("class_grade"))
        resolved_subject = (
            subject
            or learner_context.get("subject")
            or (domain if domain and domain.strip().lower() not in ("python", "general") else None)
        )
        if resolved_subject:
            resolved_subject = resolved_subject.strip()
        return {
            "app_mode": resolved_app_mode,
            "education_mode": resolved_edu_mode,
            "board": resolved_board,
            "class_grade": resolved_grade,
            "subject": resolved_subject,
        }

    return {
        "app_mode": "general",
        "education_mode": "general",
        "board": None,
        "class_grade": None,
        "subject": subject.strip() if isinstance(subject, str) and subject.strip() else None,
    }


# State machine step identifiers (retained for backward compatibility)
STAGE_GOAL = "STAGE_GOAL"
STAGE_BASELINE = "STAGE_BASELINE"
STAGE_SKILLS = "STAGE_SKILLS"
STAGE_CONSTRAINTS = "STAGE_CONSTRAINTS"
STAGE_REVIEW = "STAGE_REVIEW"
READY_FOR_GENERATION = "READY_FOR_GENERATION"

STEP_GOAL = "STEP_GOAL"
STEP_LEVEL = "STEP_LEVEL"
STEP_AVAILABILITY = "STEP_AVAILABILITY"
STEP_SKILLS = "STEP_SKILLS"
STEP_READY = "READY_FOR_GENERATION"

_DIAGNOSTIC_QUESTION_BANK = {
    "java": [
        {
            "id": "java_1",
            "question": "In Java 8 and later, how does an interface with `default` methods fundamentally differ from an `abstract class`?",
            "options": [
                "An abstract class can maintain mutable instance state (fields), while an interface cannot have instance state",
                "Interfaces can only contain private methods, whereas abstract classes have public methods",
                "Abstract classes cannot implement any methods with bodies",
                "There is no difference; default methods completely deprecated abstract classes",
            ],
            "correct_index": 0,
            "explanation": "Interfaces cannot have instance state/variables (only static final constants), whereas abstract classes can have constructors and mutable instance fields.",
            "skill_tested": "Java OOP & Interface Design",
            "difficulty": "Intermediate",
            "selection_rationale": "Verifies foundational object-oriented design and Java type system principles.",
        },
        {
            "id": "java_2",
            "question": "What is the primary guarantee provided by the `volatile` keyword in Java multi-threaded concurrency?",
            "options": [
                "Guarantees visibility of changes across threads and prevents instruction reordering without acquiring a mutual exclusion lock",
                "Guarantees compound operations like `count++` are executed atomically without race conditions",
                "Prevents garbage collection from ever removing the object from JVM memory",
                "Causes the thread to yield execution immediately to higher priority threads",
            ],
            "correct_index": 0,
            "explanation": "`volatile` establishes a happens-before relationship ensuring memory visibility and preventing reordering, but does NOT guarantee atomicity for compound operations.",
            "skill_tested": "Java Concurrency & Memory Model",
            "difficulty": "Advanced",
            "selection_rationale": "Evaluates understanding of Java concurrency, memory visibility, and thread safety.",
        },
    ],
    "sql": [
        {
            "id": "sql_1",
            "question": "In SQL, what is the fundamental difference between the `WHERE` clause and the `HAVING` clause?",
            "options": [
                "`WHERE` filters rows before aggregations are computed, while `HAVING` filters aggregated groups after `GROUP BY`",
                "`HAVING` is faster than `WHERE` because it uses primary key indexes exclusively",
                "`WHERE` can only be used with numeric columns, while `HAVING` works on strings",
                "`HAVING` can only be used in subqueries, whereas `WHERE` is only for outer queries",
            ],
            "correct_index": 0,
            "explanation": "`WHERE` filters individual records before aggregation. `HAVING` filters group summaries created by `GROUP BY`.",
            "skill_tested": "SQL Filtering & Aggregations",
            "difficulty": "Beginner",
            "selection_rationale": "Validates core query evaluation pipeline and relational aggregation concepts.",
        },
        {
            "id": "sql_2",
            "question": "Given a composite B-Tree index on `(department_id, created_at)`, which query CANNOT efficiently use the index prefix?",
            "options": [
                "SELECT * FROM employees WHERE created_at = '2026-01-01'",
                "SELECT * FROM employees WHERE department_id = 5 AND created_at = '2026-01-01'",
                "SELECT * FROM employees WHERE department_id = 5",
                "All queries use the index equally",
            ],
            "correct_index": 0,
            "explanation": "Composite B-Tree indexes require the leftmost leading column (`department_id`) to seek effectively.",
            "skill_tested": "SQL B-Tree Indexing",
            "difficulty": "Intermediate",
            "selection_rationale": "Evaluates query planner and composite index knowledge.",
        },
    ],
    "backend_systems": [
        {
            "id": "backend_1",
            "question": "In an asynchronous FastAPI service, why is calling a blocking synchronous I/O call (e.g. `requests.get()`) inside an `async def` route hazardous?",
            "options": [
                "It blocks the single asyncio event loop thread, preventing concurrent requests from being processed",
                "FastAPI will automatically abort the request with HTTP 500",
                "SQLAlchemy drops all database connections immediately",
                "Python forbids synchronous calls inside async functions",
            ],
            "correct_index": 0,
            "explanation": "Blocking calls inside the event loop freeze all coroutines on that thread. Use `httpx.AsyncClient` or `run_in_threadpool`.",
            "skill_tested": "Backend Async Concurrency & Non-Blocking I/O",
            "difficulty": "Intermediate",
            "selection_rationale": "Assesses backend concurrency and event-loop safety.",
        },
    ],
    "ml_ai": [
        {
            "id": "ml_1",
            "question": "In classification tasks with severe class imbalance (e.g. 99.9% negative, 0.1% positive), why is standard accuracy misleading?",
            "options": [
                "A trivial classifier predicting always negative achieves 99.9% accuracy while finding zero positive cases; PR-AUC or F1 are required",
                "Accuracy divides by zero on imbalanced data",
                "Scikit-learn refuses to compute accuracy on imbalanced targets",
                "Accuracy requires equal sample variance",
            ],
            "correct_index": 0,
            "explanation": "High accuracy masks total failure on the minority class; Precision, Recall, F1, and PR-AUC are required.",
            "skill_tested": "ML Model Evaluation & Class Imbalance",
            "difficulty": "Intermediate",
            "selection_rationale": "Tests practical evaluation rigor in ML systems.",
        },
    ],
    "go": [
        {
            "id": "go_1",
            "question": "In Go concurrency, what occurs when a goroutine sends into an unbuffered channel (`ch <- val`) with no ready receiver?",
            "options": [
                "The sending goroutine blocks until another goroutine executes a receive (`<-ch`) on that channel",
                "The value is silently dropped",
                "The runtime immediately panics",
                "The unbuffered channel allocates a heap buffer",
            ],
            "correct_index": 0,
            "explanation": "Unbuffered channels synchronize sender and receiver at the transfer point.",
            "skill_tested": "Go Concurrency & Channel Synchronization",
            "difficulty": "Intermediate",
            "selection_rationale": "Verifies Go CSP concurrency fundamentals.",
        },
    ],
    "python_data": [
        {
            "id": "py_core_1",
            "question": "In Python, why is defining a mutable object (e.g. `def add_item(x, target=[])`) as a default argument an anti-pattern?",
            "options": [
                "The default list is instantiated once when the function is defined and shared across all subsequent calls",
                "Python throws a SyntaxError",
                "Default arguments cannot be mutated inside the function",
                "Garbage collection deletes the list on return",
            ],
            "correct_index": 0,
            "explanation": "Default expressions evaluate once at function definition time, persisting state across calls.",
            "skill_tested": "Python Functions & Mutable Defaults",
            "difficulty": "Beginner",
            "selection_rationale": "Tests core Python binding mechanics.",
        },
    ],
    "general": [
        {
            "id": "gen_1",
            "question": "What is the primary benefit of adhering to the Dependency Inversion Principle (DIP) in software engineering?",
            "options": [
                "High-level business logic depends on abstractions rather than concrete details, enabling testability and modularity",
                "It eliminates the need for automated testing",
                "It reduces RAM allocation to zero",
                "It bypasses interface validation",
            ],
            "correct_index": 0,
            "explanation": "Dependency Inversion decouples policy from concrete I/O/framework details through interfaces.",
            "skill_tested": "Software Design Principles & Modularity",
            "difficulty": "Intermediate",
            "selection_rationale": "Tests core software architecture competence.",
        },
    ],
}


def _extract_json_from_response(raw_text: str) -> Optional[dict]:
    text = (raw_text or "").strip()
    if not text:
        return None
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    try:
        return json.loads(text)
    except Exception:
        pass
    match = re.search(r"(\{.*\})", text, re.DOTALL)
    if match:
        try:
            return json.loads(match.group(1))
        except Exception:
            pass
    return None


def _normalize_experience_level(text: str) -> Optional[str]:
    t = (text or "").lower().strip()
    if re.search(r"^(?:i\s+want\s+to|i\'?d\s+like\s+to|become\s+a|learn)\b", t) and not any(
        k in t for k in ("beginner", "intermediate", "advanced")
    ):
        return None
    if re.search(r"\b(advanced|expert|experienced|senior level|senior developer|senior engineer)\b", t) or "built production" in t:
        return "Advanced"
    if re.search(r"\b(intermediate|medium|moderate|mid-level|mid level|some experience|know fundamentals|built small)\b", t):
        return "Intermediate"
    if re.search(r"\b(beginner|novice|starter|entry-level|no experience|new to|starting fresh)\b", t):
        return "Beginner"
    return None


def _normalize_weekly_hours(text: str) -> Optional[float]:
    t = (text or "").lower().strip()
    daily_match = re.search(r"(\d+(?:\.\d+)?)\s*(?:hours?|hrs?)\s*(?:/|per|\s+a\s+)?\s*day", t)
    if daily_match:
        return min(80.0, float(daily_match.group(1)) * 7.0)
    if "30 min" in t or "half hour" in t:
        return 3.5
    range_match = re.search(r"(\d+(?:\.\d+)?)\s*(?:-|to|–)\s*(\d+(?:\.\d+)?)", t)
    if range_match:
        return (float(range_match.group(1)) + float(range_match.group(2))) / 2.0
    plus_match = re.search(r"(\d+(?:\.\d+)?)\s*\+", t)
    if plus_match:
        return float(plus_match.group(1))
    hours_match = re.search(r"(\d+(?:\.\d+)?)\s*(?:hours?|hrs?|h/w|hrs/week)", t)
    if hours_match:
        return float(hours_match.group(1))
    num_match = re.search(r"\b(\d+(?:\.\d+)?)\b", t)
    if num_match:
        val = float(num_match.group(1))
        if 1.0 <= val <= 80.0 and ("hour" in t or "hr" in t or re.fullmatch(r"\d+(?:\.\d+)?", t)):
            return val
    return None


def _is_availability_string(text: str) -> bool:
    t = (text or "").lower().strip()
    return bool(
        re.search(r"\b\d+\s*(?:-|to|–|\+)?\s*\d*\s*(?:hours?|hrs?|h/w|hrs/week|hours/week|min|day|week)\b", t)
        or _normalize_weekly_hours(text) is not None
    )


def _normalize_goal(text: str) -> str:
    t = (text or "").strip().lower()
    if _is_availability_string(text):
        return ""
    if t in ("beginner", "intermediate", "advanced", "expert", "novice", "starter", "all levels"):
        return ""
    cleaned = (text or "").strip()
    prefixes = [
        r"^(?:i\s+want\s+to\s+become\s+(?:\b(?:a|an|the)\b\s*)?)",
        r"^(?:i\s+want\s+to\s+learn\s+(?:about\s+)?(?:how\s+to\s+)?(?:\b(?:a|an|the)\b\s*)?)",
        r"^(?:i\s+want\s+to\s+master\s+(?:\b(?:a|an|the)\b\s*)?)",
        r"^(?:i\'?d\s+like\s+to\s+(?:learn|become|master)\s+(?:\b(?:a|an|the)\b\s*)?)",
        r"^(?:learn\s+(?:about\s+)?(?:how\s+to\s+)?(?:\b(?:a|an|the)\b\s*)?)",
        r"^(?:master\s+(?:\b(?:a|an|the)\b\s*)?)",
        r"^(?:become\s+(?:\b(?:a|an|the)\b\s*)?)",
    ]
    for p in prefixes:
        cleaned = re.sub(p, "", cleaned, flags=re.IGNORECASE).strip()
    cleaned = cleaned.rstrip(".!?,")
    if not cleaned:
        cleaned = (text or "").strip().rstrip(".!?,")
    if cleaned and cleaned[0].islower():
        cleaned = cleaned[0].upper() + cleaned[1:]
    return cleaned


def _select_diagnostic_question_for_goal(
    goal: Optional[str],
    level: Optional[str],
    already_asked_ids: List[str],
    domain: Optional[str] = None,
) -> dict:
    combined = f"{domain or ''} {goal or ''}".lower().strip()
    pool_key = "general"
    if "java" in combined and "script" not in combined:
        pool_key = "java"
    elif "sql" in combined or "database" in combined or "postgres" in combined:
        pool_key = "sql"
    elif "backend" in combined or "fastapi" in combined or "api" in combined:
        pool_key = "backend_systems"
    elif any(k in combined for k in ("ml", "machine learning", "ai", "rag", "llm", "deep learning", "data scien")):
        pool_key = "ml_ai"
    elif "go" in combined or "golang" in combined:
        pool_key = "go"
    elif "python" in combined or "pandas" in combined:
        pool_key = "python_data"

    candidates = _DIAGNOSTIC_QUESTION_BANK.get(pool_key, _DIAGNOSTIC_QUESTION_BANK["general"])
    for q in candidates:
        if q["id"] not in already_asked_ids:
            return q.copy()
    for q in _DIAGNOSTIC_QUESTION_BANK["general"]:
        if q["id"] not in already_asked_ids:
            return q.copy()
    return _DIAGNOSTIC_QUESTION_BANK["general"][0].copy()


class PersonalizedRoadmapService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.assessment_repo = RoadmapAssessmentRepository(db)
        self.roadmap_repo = RoadmapRepository(db)
        self.assessment_engine = AdaptiveAssessmentEngine()
        self.validator = RoadmapGraphValidator()

    async def assemble_learner_context(
        self, user_id: str, target_domain: str = "Python"
    ) -> Dict[str, Any]:
        """Build domain-boundary-clean learner context using Learning + AI REST/bridges + Roadmap history."""
        await ensure_roadmap_account_active(self.db, user_id)
        context = await fetch_learning_context(
            self.db, user_id=user_id, target_domain=target_domain
        )
        context.setdefault("stated_level", "Beginner")
        context.setdefault("interests", "")
        context.setdefault("memories", [])
        context.setdefault("memory_snippets", [])
        context.setdefault("existing_projects", [])
        context.setdefault("verified_topic_mastery", [])
        context.setdefault("weak_or_revision_skills", [])
        context.setdefault("self_reported_skills", [])
        context.setdefault("course_completion_evidence", [])
        context.setdefault("verified_records", [])
        context.setdefault("learner_reported", [])

        mem_summary = await fetch_ai_memories_summary(self.db, user_id=user_id)
        if mem_summary is not None:
            if mem_summary.memories:
                context["memories"] = list(mem_summary.memories)
                context["memory_snippets"] = list(mem_summary.memories)
            if mem_summary.self_reported_skills:
                context["self_reported_skills"] = list(context["self_reported_skills"]) + [
                    dict(s) for s in mem_summary.self_reported_skills
                ]

        # Enrich with Roadmap-owned completion & assessment history (zero cross-domain reads)
        user_roadmaps = await self.roadmap_repo.get_user_roadmaps(user_id=user_id)
        for rm in user_roadmaps:
            if not rm or not isinstance(rm.structure, dict):
                continue
            struct = normalize_roadmap_structure_v1_to_v2(dict(rm.structure))
            completed_ids = set(struct.get("completedMilestones") or [])
            telemetry = struct.get("topic_telemetry") or {}
            nodes_by_id = {
                str(n.get("id")): n
                for n in (struct.get("nodes") or [])
                if isinstance(n, dict) and n.get("id")
            }
            for tid in completed_ids:
                node = nodes_by_id.get(str(tid))
                if not node:
                    continue
                score_pct = (
                    (telemetry.get(str(tid)) or {}).get("last_score_pct")
                    if isinstance(telemetry.get(str(tid)), dict)
                    else None
                )
                context["verified_topic_mastery"].append(
                    {
                        "skill": node.get("title") or str(tid),
                        "evidence_category": "verified_topic_mastery",
                        "source": "verified_topic_mastery",
                        "score": float(score_pct) if score_pct is not None else 90.0,
                        "confidence": 0.90 if score_pct is None or float(score_pct) >= 85 else 0.70,
                        "verified_at": rm.updated_at.isoformat() if rm.updated_at else None,
                        "rationale": f"Verified topic mastery in roadmap '{rm.title}'.",
                        "is_outdated": False,
                    }
                )
        return context

    async def compose_learning_roadmap(
        self,
        *,
        user_id: str,
        domain: str,
        goal: str,
        starting_level: str,
        weekly_hours: float,
        learner_context: Optional[Dict[str, Any]] = None,
        collected_profile: Optional[Dict[str, Any]] = None,
        checkpoint_data: Optional[Dict[str, Any]] = None,
        on_checkpoint: Optional[Any] = None,
        use_ai: bool = True,
    ) -> Dict[str, Any]:
        initial_state = {
            "domain": domain,
            "goal": goal,
            "starting_level": starting_level,
            "weekly_hours": weekly_hours,
            "learner_context": learner_context,
            "collected_profile": collected_profile or {},
            "checkpoint_data": checkpoint_data or {},
            "use_ai": use_ai,
        }
        config = build_graph_config(
            {
                "db": self.db,
                "user_id": user_id,
                "on_checkpoint": on_checkpoint,
            }
        )
        return await run_learning_graph(initial_state, config=config)

    async def start_assessment_session(
        self,
        user_id: str,
        domain: str = "Python",
        app_mode: Optional[str] = None,
        education_mode: Optional[str] = None,
        board: Optional[str] = None,
        class_grade: Optional[str] = None,
        subject: Optional[str] = None,
        goal: Optional[str] = None,
        level: Optional[str] = None,
        weekly_hours: Optional[float] = None,
    ) -> AssessmentSessionResponse:
        await ensure_roadmap_account_active(self.db, user_id)
        target_domain = normalize_domain_name(domain)
        context = await self.assemble_learner_context(user_id=user_id, target_domain=target_domain)
        edu_ctx = resolve_authoritative_education_context(
            learner_context=context,
            app_mode=app_mode,
            education_mode=education_mode,
            board=board,
            class_grade=class_grade,
            subject=subject,
            domain=target_domain,
        )
        if edu_ctx["app_mode"] == "student" and edu_ctx["subject"] and target_domain.lower() == "python":
            target_domain = edu_ctx["subject"]

        initial_turn = self.assessment_engine.build_initial_dynamic_question(target_domain, context)
        q_sig = _normalize_question_signature(initial_turn["mentor_message"])

        initial_profile = {
            "domain": target_domain,
            "app_mode": edu_ctx["app_mode"],
            "education_mode": edu_ctx["education_mode"],
            "board": edu_ctx["board"],
            "class_grade": edu_ctx["class_grade"],
            "subject": edu_ctx["subject"],
            "learner_context_cache": copy.deepcopy(context),
            "verified_evidence": [r["description"] for r in context.get("verified_records", [])],
            "self_reported_information": [],
            "self_reported_skills": context.get("self_reported_skills", []),
            "course_completion_evidence": context.get("course_completion_evidence", []),
            "assessment_demonstrated_skills": [],
            "verified_topic_mastery": context.get("verified_topic_mastery", []),
            "weak_or_revision_skills": context.get("weak_or_revision_skills", []),
            "strengths": [],
            "skill_gaps": [],
            "verified_mastery": [],
            "skill_gap_breakdown": [],
            "stated_level": level or context.get("stated_level", "Beginner"),
            "interests": context.get("interests", ""),
            "memories": context.get("memories", []),
            "existing_languages": [],
            "previous_projects": context.get("existing_projects", []),
            "preferred_learning_approach": None,
            "learning_constraints_captured": False,
            "prerequisites_checked": False,
            "current_step_id": "goal",
            "completed_step_ids": [],
            "quiz_history": [],
            "asked_quiz_ids": [],
            "asked_question_signatures": [q_sig] if q_sig else [],
            "answer_history": [],
        }

        initial_messages = [
            {
                "sender": "mentor",
                "text": initial_turn["mentor_message"],
                "options": initial_turn.get("quick_options", []),
                "quiz": None,
                "step_id": "goal",
                "dimension": "goal",
                "turn_index": 0,
                "allow_free_text": True,
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
        ]

        session = await self.assessment_repo.create_session(
            user_id=user_id,
            state="COLLECTING_GOALS",
            domain=target_domain,
            goal=goal,
            collected_profile=initial_profile,
            messages=initial_messages,
            pending_quiz=None,
        )
        session.app_mode = edu_ctx["app_mode"]
        session.education_mode = edu_ctx["education_mode"]
        session.board = edu_ctx["board"]
        session.class_grade = edu_ctx["class_grade"]
        session.subject = edu_ctx["subject"]
        if level:
            session.target_level = level
        if weekly_hours is not None:
            session.weekly_hours = float(weekly_hours)
        await self.db.commit()
        await self.db.refresh(session)

        return self._format_session_response(session, completeness=20)

    async def get_active_session(self, user_id: str) -> Optional[AssessmentSessionResponse]:
        await ensure_roadmap_account_active(self.db, user_id)
        session = await self.assessment_repo.get_active_session_for_user(user_id)
        if not session:
            return None
        return self._format_session_response(session)

    async def get_session_by_id(self, session_id: str, user_id: str) -> Optional[AssessmentSessionResponse]:
        await ensure_roadmap_account_active(self.db, user_id)
        session = await self.assessment_repo.get_session_by_id(session_id, user_id)
        if not session:
            return None
        return self._format_session_response(session)

    async def process_learner_response(
        self,
        user_id: str,
        session_id: str,
        answer: str,
        quiz_selected_index: Optional[int] = None,
    ) -> AssessmentSessionResponse:
        await ensure_roadmap_account_active(self.db, user_id)
        session = await self.assessment_repo.get_session_by_id(session_id, user_id)
        if not session:
            raise ValueError("Assessment session not found or unauthorized")
        if session.state in ("COMPLETED", "ERROR"):
            raise ValueError(f"Session is in {session.state} state and cannot accept further messages")

        user_turn_text = (answer or "").strip()
        if not user_turn_text and quiz_selected_index is None:
            raise ValueError("Answer text or quiz selection cannot be empty")

        collected = dict(session.collected_profile or {})
        messages = list(session.messages or [])
        pending_quiz = session.pending_quiz
        current_dim = collected.get("current_step_id", "goal")
        completed_steps = list(collected.get("completed_step_ids", []))
        quiz_history = list(collected.get("quiz_history", []))
        asked_quiz_ids = list(collected.get("asked_quiz_ids", []))
        asked_sigs = list(collected.get("asked_question_signatures", []))
        answer_history = list(collected.get("answer_history", []))

        # Idempotency: immediate duplicate submission returns existing state without appending
        if answer_history:
            last_entry = answer_history[-1]
            if (
                str(last_entry.get("answer", "")).strip().lower() == user_turn_text.lower()
                and last_entry.get("quiz_selected_index") == quiz_selected_index
            ):
                return self._format_session_response(session)

        domain = normalize_domain_name(getattr(session, "domain", None) or collected.get("domain") or "Python")
        learner_context = collected.get("learner_context_cache")
        if not isinstance(learner_context, dict) or not learner_context:
            learner_context = await self.assemble_learner_context(user_id=user_id, target_domain=domain)
            collected["learner_context_cache"] = copy.deepcopy(learner_context)

        quiz_feedback_note = ""
        is_quiz_turn = False
        is_correct_quiz: Optional[bool] = None

        # 1. Score pending diagnostic quiz strictly on server
        if pending_quiz is not None and (
            quiz_selected_index is not None
            or any(opt.lower() == user_turn_text.lower() for opt in pending_quiz.get("options", []))
        ):
            is_quiz_turn = True
            if quiz_selected_index is None:
                for idx, opt in enumerate(pending_quiz.get("options", [])):
                    if opt.lower() == user_turn_text.lower():
                        quiz_selected_index = idx
                        break

            correct_idx = int(pending_quiz.get("correct_index", 0))
            is_correct_quiz = (quiz_selected_index == correct_idx)
            tested_skill = pending_quiz.get("skill_tested", f"{domain} Fundamentals")
            exp = pending_quiz.get("explanation", "")

            quiz_history.append({
                "question": pending_quiz.get("question"),
                "skill_tested": tested_skill,
                "selected_index": quiz_selected_index,
                "correct_index": correct_idx,
                "is_correct": is_correct_quiz,
            })

            now_iso = datetime.now(timezone.utc).isoformat()
            if is_correct_quiz:
                quiz_feedback_note = f"Verified: {tested_skill} (Demonstrated solid proficiency)."
                collected.setdefault("strengths", []).append(tested_skill)
                collected.setdefault("verified_mastery", []).append(tested_skill)
                collected.setdefault("assessment_demonstrated_skills", []).append({
                    "skill": tested_skill,
                    "evidence_category": "assessment_demonstrated",
                    "source": "diagnostic_verified",
                    "score": 100.0,
                    "confidence": 0.90,
                    "verified_at": now_iso,
                    "rationale": "Answered adaptive diagnostic probe accurately.",
                })
            else:
                quiz_feedback_note = f"Focus Area: {tested_skill}. Concept insight: {exp}"
                collected.setdefault("skill_gaps", []).append(tested_skill)
                collected.setdefault("assessment_demonstrated_skills", []).append({
                    "skill": tested_skill,
                    "evidence_category": "assessment_demonstrated",
                    "source": "diagnostic_verified",
                    "score": 0.0,
                    "confidence": 0.85,
                    "verified_at": now_iso,
                    "rationale": f"Diagnostic probe revealed gap in {tested_skill}.",
                })
            collected["prerequisites_checked"] = True
            pending_quiz = None
            if "prerequisites" not in completed_steps:
                completed_steps.append("prerequisites")
        else:
            # 2. Extract structured profile fields from natural learner reply
            self._extract_fields_into_session(session, collected, user_turn_text, current_dim, completed_steps)

        turn_idx = len(answer_history)
        answer_history.append({
            "turn_index": turn_idx,
            "dimension": current_dim,
            "answer": user_turn_text,
            "quiz_selected_index": quiz_selected_index,
            "is_quiz": is_quiz_turn,
            "is_correct": is_correct_quiz,
        })

        messages.append({
            "sender": "learner",
            "text": user_turn_text,
            "options": [],
            "quiz": None,
            "step_id": current_dim,
            "dimension": current_dim,
            "turn_index": turn_idx,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        })

        # 3. Deterministic backend readiness evaluation
        readiness = self.assessment_engine.evaluate_readiness(
            collected_profile=collected,
            goal=session.goal,
            target_level=session.target_level,
            weekly_hours=session.weekly_hours,
            target_timeline=session.target_timeline,
            domain=domain,
        )

        new_pending_quiz = None
        next_quiz_dto = None
        next_options: List[str] = []

        correction_note = collected.pop("_last_correction_note", "")
        combined_prefix = " ".join(x for x in (correction_note, quiz_feedback_note) if x).strip()

        if readiness["is_ready"]:
            next_state = "READY_FOR_GENERATION"
            next_dim = READY_FOR_GENERATION
            prefix = f"{combined_prefix}\n\n" if combined_prefix else ""
            next_mentor_text = (
                f"{prefix}Great — I have a complete picture of your profile "
                f"(Goal: {session.goal}, Level: {session.target_level}, Pace: {session.weekly_hours}h/week). "
                "Review your summary below or tap Generate My Personalized Roadmap to build your full curriculum!"
            )
            next_options = ["Generate My Personalized Roadmap"]
            completeness = 100
        else:
            async with safe_trace(
                "EduNova AI Request",
                run_type="chain",
                inputs={
                    "session_id": session_id,
                    "domain": domain,
                    "goal": session.goal,
                    "target_level": session.target_level,
                },
                metadata=build_trace_metadata(
                    user_id=user_id,
                    surface="roadmap_tutor",
                    extra={"domain": domain, "session_id": session_id},
                ),
            ) as tutor_root:
                next_turn = await self.assessment_engine.generate_next_dynamic_turn(
                    domain=domain,
                    collected_profile=collected,
                    messages=messages,
                    readiness=readiness,
                    learner_context=learner_context,
                    goal=session.goal,
                    target_level=session.target_level,
                    weekly_hours=session.weekly_hours,
                    target_timeline=session.target_timeline,
                    quiz_feedback_note=combined_prefix,
                    use_ai=bool(settings.ai_service_internal_url),
                    db=self.db,
                    user_id=user_id,
                    session_id=session_id,
                )
                next_dim = next_turn.get("dimension") or "goal"
                diag = next_turn.get("diagnostic_quiz")
                safe_update_run(
                    tutor_root,
                    outputs={
                        "dimension": next_dim,
                        "has_quiz": bool(diag),
                        "used_fallback": not bool(settings.ai_service_internal_url),
                    },
                    end=True,
                )
            next_mentor_text = next_turn["mentor_message"]
            next_dim = next_turn.get("dimension") or "goal"
            next_options = list(next_turn.get("quick_options") or [])
            if next_turn.get("signature"):
                asked_sigs.append(next_turn["signature"])

            diag = next_turn.get("diagnostic_quiz")
            if diag:
                new_pending_quiz = diag
                if diag.get("id"):
                    asked_quiz_ids.append(diag["id"])
                next_state = "ASSESSING_SKILLS"
                next_quiz_dto = {
                    "question": diag["question"],
                    "questionType": diag.get("question_type", "multiple_choice"),
                    "codeSnippet": diag.get("code_snippet"),
                    "options": diag["options"],
                    "skillTested": diag.get("skill_tested"),
                    "difficulty": diag.get("difficulty"),
                    "selectionRationale": diag.get("selection_rationale"),
                }
            else:
                next_state = {
                    "goal": "COLLECTING_GOALS",
                    "baseline_proficiency": "COLLECTING_PROGRESS",
                    "availability": "ASSESSING_AVAILABILITY",
                    "learning_constraints": "COLLECTING_CONSTRAINTS",
                }.get(next_dim, "ASSESSING_SKILLS")
            completeness = readiness["completeness_percentage"]

        messages.append({
            "sender": "mentor",
            "text": next_mentor_text,
            "options": next_options,
            "quiz": next_quiz_dto,
            "step_id": next_dim,
            "dimension": next_dim,
            "turn_index": len(answer_history),
            "allow_free_text": bool(new_pending_quiz is None),
            "timestamp": datetime.now(timezone.utc).isoformat(),
        })

        collected["current_step_id"] = next_dim
        collected["completed_step_ids"] = completed_steps
        collected["quiz_history"] = quiz_history
        collected["asked_quiz_ids"] = asked_quiz_ids
        collected["asked_question_signatures"] = asked_sigs
        collected["answer_history"] = answer_history
        collected["covered_dimensions"] = readiness["covered_dimensions"]
        collected["missing_dimensions"] = readiness["missing_dimensions"]

        session = await self.assessment_repo.update_session(
            session=session,
            state=next_state,
            goal=session.goal,
            target_level=session.target_level,
            target_timeline=session.target_timeline,
            weekly_hours=session.weekly_hours,
            collected_profile=collected,
            messages=messages,
            pending_quiz=new_pending_quiz,
        )
        await self.db.commit()
        return self._format_session_response(session, completeness)

    def _extract_fields_into_session(
        self,
        session: RoadmapAssessmentSession,
        collected: Dict[str, Any],
        user_turn_text: str,
        current_dim: str,
        completed_steps: List[str],
    ) -> None:
        tl_lower = user_turn_text.lower()
        is_explicit_correction = any(
            marker in tl_lower for marker in ("actually", "change my", "correction", "instead", "update my")
        )

        norm_goal = _normalize_goal(user_turn_text)
        norm_level = _normalize_experience_level(user_turn_text)
        norm_hours = _normalize_weekly_hours(user_turn_text)

        # Capture timeline if mentioned
        tl_match = re.search(r"\b(\d+\s*(?:weeks?|months?|days?))\b", user_turn_text, re.IGNORECASE)
        if tl_match and "hour" not in tl_match.group(1).lower():
            session.target_timeline = tl_match.group(1)

        goal_correction = is_explicit_correction and "goal" in tl_lower
        if (
            current_dim in ("goal", STEP_GOAL, STAGE_GOAL)
            or goal_correction
            or (norm_goal and not session.goal and not _is_availability_string(user_turn_text) and not is_explicit_correction)
        ):
            if norm_goal:
                session.goal = norm_goal
                if "goal" not in completed_steps:
                    completed_steps.append("goal")
                collected.setdefault("self_reported_information", []).append(f"Primary Goal: {norm_goal}")

        level_correction = is_explicit_correction and norm_level is not None and any(
            k in tl_lower for k in ("level", "beginner", "intermediate", "advanced")
        )
        if current_dim in ("baseline_proficiency", STEP_LEVEL, STAGE_BASELINE) or level_correction or (norm_level and not session.target_level):
            if norm_level:
                session.target_level = norm_level
                if "baseline_proficiency" not in completed_steps:
                    completed_steps.append("baseline_proficiency")
                collected.setdefault("self_reported_information", []).append(f"Declared Level: {norm_level}")
            elif current_dim == "baseline_proficiency" and not session.target_level:
                session.target_level = "Intermediate" if any(k in tl_lower for k in ("built", "used", "know", "experience")) else "Beginner"
                if "baseline_proficiency" not in completed_steps:
                    completed_steps.append("baseline_proficiency")

            # Extract known languages/tools mentioned
            known_tools = [
                lang for lang in ("Python", "Java", "SQL", "JavaScript", "TypeScript", "React", "FastAPI", "Django", "Spring", "Docker", "Go", "Kotlin")
                if lang.lower() in tl_lower
            ]
            if known_tools:
                collected["existing_languages"] = list(dict.fromkeys((collected.get("existing_languages") or []) + known_tools))

        hours_correction = is_explicit_correction and norm_hours is not None
        if current_dim in ("availability", STEP_AVAILABILITY, STAGE_CONSTRAINTS) or hours_correction or (norm_hours and session.weekly_hours is None):
            if norm_hours:
                session.weekly_hours = norm_hours
                if "availability" not in completed_steps:
                    completed_steps.append("availability")
                collected.setdefault("self_reported_information", []).append(f"Weekly Study Hours: {norm_hours}h/week")

        if level_correction:
            collected["_last_correction_note"] = f"Updated your level to {session.target_level}."

        if current_dim == "learning_constraints":
            collected["preferred_learning_approach"] = user_turn_text
            collected["learning_constraints_captured"] = True
            if "learning_constraints" not in completed_steps:
                completed_steps.append("learning_constraints")
            collected.setdefault("self_reported_information", []).append(f"Learning Preference: {user_turn_text}")

        if current_dim == "prerequisites" and session.pending_quiz is None:
            collected["prerequisites_checked"] = True
            if "prerequisites" not in completed_steps:
                completed_steps.append("prerequisites")

    async def correct_profile_field(
        self, user_id: str, session_id: str, field: str, value: Any
    ) -> AssessmentSessionResponse:
        await ensure_roadmap_account_active(self.db, user_id)
        session = await self.assessment_repo.get_session_by_id(session_id, user_id)
        if not session:
            raise ValueError("Assessment session not found or unauthorized")

        collected = dict(session.collected_profile or {})
        f = field.strip().lower()

        if f in ("goal", "primary_goal"):
            cand = _normalize_goal(str(value))
            if cand:
                session.goal = cand
        elif f in ("target_level", "level", "starting_level"):
            cand = _normalize_experience_level(str(value)) or str(value).strip().title()
            if cand in ("Beginner", "Intermediate", "Advanced", "All Levels"):
                session.target_level = cand
        elif f in ("weekly_hours", "hours"):
            cand = _normalize_weekly_hours(str(value))
            if cand:
                session.weekly_hours = cand
        elif f in ("target_timeline", "timeline"):
            session.target_timeline = str(value).strip()
        elif f in ("preferred_learning_approach", "learning_approach", "constraints"):
            collected["preferred_learning_approach"] = str(value).strip()
            collected["learning_constraints_captured"] = True
        elif f in ("existing_languages", "languages"):
            langs = value if isinstance(value, list) else [x.strip() for x in str(value).split(",") if x.strip()]
            collected["existing_languages"] = langs

        domain = getattr(session, "domain", None) or collected.get("domain") or "Python"
        readiness = self.assessment_engine.evaluate_readiness(
            collected_profile=collected,
            goal=session.goal,
            target_level=session.target_level,
            weekly_hours=session.weekly_hours,
            target_timeline=session.target_timeline,
            domain=domain,
        )
        collected["covered_dimensions"] = readiness["covered_dimensions"]
        collected["missing_dimensions"] = readiness["missing_dimensions"]

        new_state = "READY_FOR_GENERATION" if readiness["is_ready"] else session.state
        session = await self.assessment_repo.update_session(
            session=session,
            state=new_state,
            goal=session.goal,
            target_level=session.target_level,
            target_timeline=session.target_timeline,
            weekly_hours=session.weekly_hours,
            collected_profile=collected,
            messages=session.messages,
            pending_quiz=session.pending_quiz,
        )
        await self.db.commit()
        return self._format_session_response(session, completeness=readiness["completeness_percentage"])

    async def edit_assessment_answer(
        self,
        user_id: str,
        session_id: str,
        new_answer: str,
        turn_index: Optional[int] = None,
        dimension: Optional[str] = None,
    ) -> AssessmentSessionResponse:
        await ensure_roadmap_account_active(self.db, user_id)
        session = await self.assessment_repo.get_session_by_id(session_id, user_id)
        if not session:
            raise ValueError("Assessment session not found or unauthorized")

        collected = dict(session.collected_profile or {})
        answer_history = list(collected.get("answer_history") or [])
        messages = list(session.messages or [])

        target_dim = dimension
        for entry in answer_history:
            if (turn_index is not None and entry.get("turn_index") == turn_index) or (
                dimension and entry.get("dimension") == dimension
            ):
                entry["answer"] = new_answer
                target_dim = entry.get("dimension") or target_dim

        for m in messages:
            if m.get("sender") == "learner" and (
                (turn_index is not None and m.get("turn_index") == turn_index)
                or (target_dim and m.get("dimension") == target_dim)
            ):
                m["text"] = new_answer

        if target_dim:
            self._extract_fields_into_session(
                session, collected, new_answer, target_dim, list(collected.get("completed_step_ids") or [])
            )

        domain = getattr(session, "domain", None) or collected.get("domain") or "Python"
        readiness = self.assessment_engine.evaluate_readiness(
            collected_profile=collected,
            goal=session.goal,
            target_level=session.target_level,
            weekly_hours=session.weekly_hours,
            target_timeline=session.target_timeline,
            domain=domain,
        )
        collected["answer_history"] = answer_history
        collected["covered_dimensions"] = readiness["covered_dimensions"]
        collected["missing_dimensions"] = readiness["missing_dimensions"]

        session = await self.assessment_repo.update_session(
            session=session,
            state="READY_FOR_GENERATION" if readiness["is_ready"] else session.state,
            goal=session.goal,
            target_level=session.target_level,
            target_timeline=session.target_timeline,
            weekly_hours=session.weekly_hours,
            collected_profile=collected,
            messages=messages,
            pending_quiz=session.pending_quiz,
        )
        await self.db.commit()
        return self._format_session_response(session, completeness=readiness["completeness_percentage"])

    # --- Durable Idempotent Generation Jobs ---

    async def enqueue_generation_job(
        self,
        user_id: str,
        session_id: str,
        idempotency_key: Optional[str] = None,
        force_retry: bool = False,
    ) -> GenerationJobResponse:
        await ensure_roadmap_account_active(self.db, user_id)
        session = await self.assessment_repo.get_session_by_id(session_id, user_id)
        if not session:
            raise ValueError("Assessment session not found or unauthorized")

        eff_key = (idempotency_key or f"gen:{user_id}:{session_id}").strip()[:128]

        # Check existing job for same (user_id, session_id, idempotency_key)
        existing_q = select(RoadmapGenerationJob).where(
            RoadmapGenerationJob.user_id == user_id,
            RoadmapGenerationJob.session_id == session_id,
            RoadmapGenerationJob.idempotency_key == eff_key,
        )
        existing_job = (await self.db.execute(existing_q)).scalar_one_or_none()
        if existing_job:
            if existing_job.status == "FAILED" and force_retry and existing_job.is_retryable:
                return await self.retry_generation_job(user_id=user_id, job_id=existing_job.id)
            return await self._format_job_response(existing_job, user_id)

        domain = normalize_domain_name(getattr(session, "domain", None) or (session.collected_profile or {}).get("domain") or "Python")
        collected_snap = copy.deepcopy(session.collected_profile or {})
        cached_ctx = collected_snap.pop("learner_context_cache", None)
        if not isinstance(cached_ctx, dict) or not cached_ctx:
            cached_ctx = await self.assemble_learner_context(user_id=user_id, target_domain=domain)
        edu_ctx = resolve_authoritative_education_context(
            learner_context=cached_ctx,
            app_mode=getattr(session, "app_mode", None) or collected_snap.get("app_mode"),
            education_mode=getattr(session, "education_mode", None) or collected_snap.get("education_mode"),
            board=getattr(session, "board", None) or collected_snap.get("board"),
            class_grade=getattr(session, "class_grade", None) or collected_snap.get("class_grade"),
            subject=getattr(session, "subject", None) or collected_snap.get("subject"),
            domain=domain,
        )
        context_snapshot = {
            "schema_version": 1,
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "user_id": user_id,
            "session_id": session.id,
            "domain": domain,
            "goal": session.goal or f"Master {domain}",
            "target_level": session.target_level or cached_ctx.get("stated_level") or "Beginner",
            "target_timeline": session.target_timeline,
            "weekly_hours": float(session.weekly_hours or 6.0),
            "education_context": edu_ctx,
            "collected_profile": collected_snap,
            "learner_context": copy.deepcopy(cached_ctx),
        }

        # If session already has a completed roadmap, create/return completed job idempotently
        if session.roadmap_id:
            completed_job = RoadmapGenerationJob(
                user_id=user_id,
                session_id=session_id,
                idempotency_key=eff_key,
                status="COMPLETED",
                stage="FINALIZING",
                stage_label="Personalized roadmap ready",
                progress_pct=100,
                roadmap_id=session.roadmap_id,
                context_snapshot=context_snapshot,
            )
            self.db.add(completed_job)
            try:
                await self.db.commit()
            except IntegrityError:
                await self.db.rollback()
                completed_job = (await self.db.execute(existing_q)).scalar_one()
            return await self._format_job_response(completed_job, user_id)

        new_job = RoadmapGenerationJob(
            user_id=user_id,
            session_id=session_id,
            idempotency_key=eff_key,
            status="QUEUED",
            stage="ANALYZING_CONTEXT",
            stage_label="Queued for personalized roadmap generation",
            progress_pct=0,
            context_snapshot=context_snapshot,
        )
        self.db.add(new_job)
        try:
            await self.db.commit()
        except IntegrityError:
            await self.db.rollback()
            existing_job = (await self.db.execute(existing_q)).scalar_one()
            return await self._format_job_response(existing_job, user_id)

        from app.services.roadmap_worker_dispatcher import dispatch_roadmap_job_trigger
        await dispatch_roadmap_job_trigger(new_job.id)
        return await self._format_job_response(new_job, user_id)

    async def get_generation_job(self, user_id: str, job_id: str) -> Optional[GenerationJobResponse]:
        await ensure_roadmap_account_active(self.db, user_id)
        job = (
            await self.db.execute(
                select(RoadmapGenerationJob).where(
                    RoadmapGenerationJob.id == job_id,
                    RoadmapGenerationJob.user_id == user_id,
                )
            )
        ).scalar_one_or_none()
        if not job:
            return None
        return await self._format_job_response(job, user_id)

    async def get_session_generation_job(self, user_id: str, session_id: str) -> Optional[GenerationJobResponse]:
        await ensure_roadmap_account_active(self.db, user_id)
        job = (
            await self.db.execute(
                select(RoadmapGenerationJob)
                .where(
                    RoadmapGenerationJob.session_id == session_id,
                    RoadmapGenerationJob.user_id == user_id,
                )
                .order_by(RoadmapGenerationJob.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if not job:
            return None
        return await self._format_job_response(job, user_id)

    async def retry_generation_job(self, user_id: str, job_id: str) -> GenerationJobResponse:
        await ensure_roadmap_account_active(self.db, user_id)
        job = (
            await self.db.execute(
                select(RoadmapGenerationJob).where(
                    RoadmapGenerationJob.id == job_id,
                    RoadmapGenerationJob.user_id == user_id,
                )
            )
        ).scalar_one_or_none()
        if not job:
            raise ValueError("Generation job not found or unauthorized")
        if job.status == "COMPLETED":
            return await self._format_job_response(job, user_id)

        job.status = "QUEUED"
        job.attempt_count = 0
        job.worker_id = None
        job.lease_expires_at = None
        job.error_code = None
        job.error_message = None
        job.stage_label = "Retrying generation from last checkpoint..."
        job.updated_at = datetime.now(timezone.utc)
        await self.db.commit()

        from app.services.roadmap_worker_dispatcher import dispatch_roadmap_job_trigger
        await dispatch_roadmap_job_trigger(job.id)
        return await self._format_job_response(job, user_id)

    async def _format_job_response(self, job: RoadmapGenerationJob, user_id: str) -> GenerationJobResponse:
        roadmap_detail = None
        if job.status == "COMPLETED" and job.roadmap_id:
            rm = await self.roadmap_repo.get_roadmap_by_id_and_user(job.roadmap_id, user_id)
            if rm and rm.structure:
                roadmap_detail = self._format_roadmap_detail_response(rm)
        return GenerationJobResponse(
            jobId=job.id,
            sessionId=job.session_id,
            idempotencyKey=job.idempotency_key,
            status=job.status,
            stage=job.stage,
            stageLabel=job.stage_label,
            progressPct=job.progress_pct,
            attemptCount=job.attempt_count,
            maxAttempts=job.max_attempts,
            isRetryable=job.is_retryable,
            errorCode=job.error_code,
            errorMessage=job.error_message,
            roadmapId=job.roadmap_id,
            roadmap=roadmap_detail,
            createdAt=job.created_at.isoformat() if job.created_at else None,
            updatedAt=job.updated_at.isoformat() if job.updated_at else None,
        )

    # --- Legacy Direct Validation Helpers (kept for existing quality tests) ---

    def _step1_normalize_profile(self, session: RoadmapAssessmentSession, context: Dict[str, Any]) -> Dict[str, Any]:
        collected = session.collected_profile or {}
        goal = session.goal or "Master Core Technical Engineering"
        level = session.target_level or collected.get("stated_level", "Beginner")
        if level not in ("Beginner", "Intermediate", "Advanced", "All Levels"):
            level = "Beginner"
        return {
            "goal": goal,
            "starting_level": level,
            "weekly_hours": float(session.weekly_hours or 6.0),
            "verified_evidence": collected.get("verified_evidence", context.get("verified_evidence", [])),
            "strengths": list(dict.fromkeys(collected.get("strengths", []))),
            "skill_gaps": list(dict.fromkeys(collected.get("skill_gaps", []))),
            "skill_gap_breakdown": collected.get("skill_gap_breakdown", []),
            "memories": context.get("memories", []),
        }

    def _validate_roadmap_quality(self, roadmap_data: Dict[str, Any], profile: Dict[str, Any]) -> Tuple[bool, List[str]]:
        errors = []
        gen_goal = str(roadmap_data.get("goal", "")).strip().lower()
        if not gen_goal or _is_availability_string(gen_goal) or gen_goal == "beginner":
            errors.append(f"Check 1 Failed: Generated goal '{gen_goal}' is invalid.")
        if profile.get("starting_level") == "Advanced" and roadmap_data.get("startingLevel") == "Beginner":
            errors.append("Check 2 Failed: Advanced learner level was downgraded to Beginner.")
        if float(roadmap_data.get("weeklyHours") or 0) <= 0:
            errors.append("Check 3 Failed: Weekly hours must be positive.")
        if len(roadmap_data.get("phases") or []) < 2:
            errors.append("Check 4 Failed: Roadmap must contain at least 2 phases.")
        if not roadmap_data.get("weeklySchedule"):
            errors.append("Check 6 Failed: Weekly schedule missing.")
        if not roadmap_data.get("capstoneProject"):
            errors.append("Check 9 Failed: Capstone project missing.")
        if not roadmap_data.get("nextAction"):
            errors.append("Check 10 Failed: Next action missing.")
        return len(errors) == 0, errors

    # --- CRUD & Sync ---

    async def save_or_sync_personalized_roadmap(
        self, user_id: str, payload: SavePersonalizedRoadmapRequest
    ) -> PersonalizedRoadmapDetailResponse:
        await ensure_roadmap_account_active(self.db, user_id)
        roadmap = None
        if payload.id:
            roadmap = await self.roadmap_repo.get_roadmap_by_id_and_user(payload.id, user_id)

        structure_dict = normalize_roadmap_structure_v1_to_v2(
            payload.structure.model_dump(by_alias=True)
        )
        items = [
            {
                "title": phase.get("title", "Phase"),
                "description": phase.get("objective"),
                "skills": phase.get("topics", []),
                "duration": f"{phase.get('durationWeeks', 2)} weeks",
                "course_id": (phase.get("recommendedCourseIds") or [None])[0],
            }
            for phase in structure_dict.get("phases", [])
        ]

        if roadmap:
            roadmap = await self.roadmap_repo.update_personalized_roadmap(
                roadmap=roadmap,
                title=payload.title,
                category=payload.category or "General",
                description=payload.goal,
                level=payload.level or "Beginner",
                duration=payload.duration or "8 weeks",
                icon=payload.icon or "school",
                accent_theme=payload.accent_theme or "primary",
                structure=structure_dict,
                items=items,
            )
            await self.db.commit()
        else:
            roadmap_id = payload.id or str(uuid.uuid4())
            slug = f"personalized-{uuid.uuid4().hex[:8]}"
            roadmap = await self.roadmap_repo.create_personalized_roadmap(
                user_id=user_id,
                title=payload.title,
                slug=slug,
                category=payload.category or "General",
                description=payload.goal,
                level=payload.level or "Beginner",
                duration=payload.duration or "8 weeks",
                icon=payload.icon or "school",
                accent_theme=payload.accent_theme or "primary",
                structure=structure_dict,
                items=items,
                id=roadmap_id,
            )
            await self.db.commit()
        return self._format_roadmap_detail_response(roadmap)

    async def delete_personalized_roadmap(self, roadmap_id: str, user_id: str) -> bool:
        await ensure_roadmap_account_active(self.db, user_id)
        success = await self.roadmap_repo.delete_personalized_roadmap(roadmap_id=roadmap_id, user_id=user_id)
        if success:
            await self.db.commit()
        return success

    async def rename_personalized_roadmap(
        self, roadmap_id: str, user_id: str, new_title: str
    ) -> Optional[PersonalizedRoadmapDetailResponse]:
        await ensure_roadmap_account_active(self.db, user_id)
        roadmap = await self.roadmap_repo.rename_personalized_roadmap(
            roadmap_id=roadmap_id, user_id=user_id, new_title=new_title
        )
        if not roadmap:
            return None
        await self.db.commit()
        return self._format_roadmap_detail_response(roadmap)

    async def get_user_personalized_roadmaps(
        self, user_id: str, limit: Optional[int] = None, offset: int = 0
    ) -> List[PersonalizedRoadmapDetailResponse]:
        await ensure_roadmap_account_active(self.db, user_id)
        roadmaps = await self.roadmap_repo.get_user_roadmaps(user_id=user_id, limit=limit, offset=offset)
        return [self._format_roadmap_detail_response(r) for r in roadmaps if r.structure]

    async def get_personalized_roadmap_detail(
        self, roadmap_id: str, user_id: str
    ) -> Optional[PersonalizedRoadmapDetailResponse]:
        await ensure_roadmap_account_active(self.db, user_id)
        roadmap = await self.roadmap_repo.get_roadmap_by_id_and_user(roadmap_id, user_id)
        if not roadmap or not roadmap.structure:
            return None
        return self._format_roadmap_detail_response(roadmap)

    async def get_roadmap_milestones(self, roadmap_id: str, user_id: str) -> List[str]:
        await ensure_roadmap_account_active(self.db, user_id)
        roadmap = await self.roadmap_repo.get_roadmap_by_id_and_user(roadmap_id, user_id)
        if not roadmap or not roadmap.structure:
            return []
        return list(roadmap.structure.get("completedMilestones", []))

    async def sync_roadmap_milestones(
        self,
        roadmap_id: str,
        user_id: str,
        milestone_key: Optional[str] = None,
        is_completed: Optional[bool] = None,
        completed_milestones: Optional[List[str]] = None,
    ) -> List[str]:
        await ensure_roadmap_account_active(self.db, user_id)
        roadmap = await self.roadmap_repo.get_roadmap_by_id_and_user(roadmap_id, user_id)
        if not roadmap or not roadmap.structure:
            raise ValueError("Personalized roadmap not found or unauthorized")

        current_structure = dict(roadmap.structure)
        current_completed = set(current_structure.get("completedMilestones", []))
        if completed_milestones is not None:
            current_completed.update(completed_milestones)
        if milestone_key is not None:
            if is_completed is True:
                current_completed.add(milestone_key)
            elif is_completed is False:
                current_completed.discard(milestone_key)

        updated_list = sorted(list(current_completed))
        current_structure["completedMilestones"] = updated_list
        roadmap.structure = current_structure
        await self.db.commit()
        return updated_list

    # --- Topic Learning, Verification & Progress Adaptation ---

    def _find_node_and_prereqs(self, structure: Dict[str, Any], topic_id: str) -> Tuple[Optional[Dict[str, Any]], List[str]]:
        norm_struct = normalize_roadmap_structure_v1_to_v2(structure)
        nodes = norm_struct.get("nodes") or []
        edges = norm_struct.get("edges") or []
        node = next((n for n in nodes if str(n.get("id")) == topic_id), None)
        if not node:
            return None, []
        title_by_id = {str(n["id"]): n.get("title", str(n["id"])) for n in nodes}
        prereqs = [
            title_by_id.get(str(e["fromNodeId"]), str(e["fromNodeId"]))
            for e in edges
            if str(e.get("toNodeId")) == topic_id and str(e.get("relationshipType", "prerequisite")) == "prerequisite"
        ]
        return node, prereqs

    async def get_topic_learning_content(
        self, roadmap_id: str, topic_id: str, user_id: Optional[str] = None
    ) -> Optional[TopicLearningContentResponse]:
        if user_id:
            await ensure_roadmap_account_active(self.db, user_id)
        roadmap = (
            await self.roadmap_repo.get_roadmap_by_id_and_user(roadmap_id, user_id)
            if user_id else await self.roadmap_repo.get_roadmap_by_id(roadmap_id)
        )
        if not roadmap or not roadmap.structure:
            return None

        structure = normalize_roadmap_structure_v1_to_v2(dict(roadmap.structure))
        node, prereq_titles = self._find_node_and_prereqs(structure, topic_id)
        title = node.get("title", f"Topic {topic_id}") if node else f"Topic {topic_id}"
        desc = node.get("description", "") if node else ""
        why = node.get("whyItMatters", "") if node else ""
        objectives = list(node.get("learningObjectives") or []) if node else [f"Master {title}"]
        exercises = list(node.get("practicalExercises") or []) if node else []
        deliverables = list(node.get("deliverables") or []) if node else []
        domain = structure.get("domain") or "Python"
        node_type = str(node.get("nodeType") or "topic") if node else "topic"
        difficulty = str(node.get("difficulty") or "beginner") if node else "beginner"
        classification = str(node.get("classification") or "mandatory") if node else "mandatory"
        est_hours = float(node.get("estimatedHours") or 2.0) if node else 2.0

        # Subtopics referencing this topic via parentTopicId
        child_subtopics = [
            n.get("title", "") for n in (structure.get("nodes") or [])
            if str(n.get("parentTopicId") or "") == topic_id
        ]
        subtopics_labels = child_subtopics or list((node or {}).get("subtopics") or [])

        # Ground resources via internal AI discovery client if node has none yet
        raw_resources = list((node or {}).get("resources") or [])
        if not raw_resources:
            raw_resources = await discover_internal_resources(
                topic_title=title,
                domain=domain,
                subtopics=subtopics_labels,
                verify_live=False,
                max_results=2,
            )

        resources_dto = [TopicLearningResourceDto.model_validate(r) for r in raw_resources]

        # Build / cache topic assessment questions securely on server
        topic_assessments = structure.setdefault("topic_assessments", {})
        if topic_id not in topic_assessments:
            topic_assessments[topic_id] = self._generate_topic_questions(domain, topic_id, title, objectives)
            roadmap.structure = structure
            await self.db.commit()

        public_questions = [
            TopicPracticeQuizDto(
                id=q.get("id", f"{topic_id}_q{idx}"),
                question=q["question"],
                options=q["options"],
                correctOptionIndex=None,
                explanation=None,
                skillTested=q.get("skill_tested"),
                difficulty=q.get("difficulty"),
            )
            for idx, q in enumerate(topic_assessments.get(topic_id, []))
        ]

        completed_set = set(structure.get("completedMilestones", []))
        topic_statuses = structure.get("topic_statuses", {})
        curr_status = topic_statuses.get(topic_id) or (
            "VERIFIED_COMPLETE" if topic_id in completed_set else (node.get("status") if node else "NOT_STARTED")
        )

        exercise_prompt = exercises[0] if exercises else f"Implement and test a working solution applying {title}."
        independent_task = IndependentPracticeTaskDto(
            title=f"Hands-on Lab: {title}",
            prompt=exercise_prompt,
            instructions="\n".join(exercises) if exercises else f"1. Implement {title}\n2. Add automated tests for edge cases\n3. Verify against criteria.",
            expectedDeliverable=deliverables[0] if deliverables else f"Tested implementation demonstrating {title}",
        )
        hints = ProgressiveHintsDto(
            hint1Concept=f"Review the core mechanism and why {title} matters in {domain}.",
            hint2Strategy="Break the requirement into inputs, invariants, error paths, and verification.",
            hint3Scaffold=f"Validate boundary cases explicitly and verify outputs against your acceptance criteria for {title}.",
            solution=(node or {}).get("codeExample"),
        )
        code_examples = []
        if (node or {}).get("codeExample"):
            code_examples.append(
                TopicCodeExampleDto(
                    title=f"Reference Pattern: {title}",
                    code=node["codeExample"],
                    explanation=f"Idiomatic {domain} example for {title}.",
                    expectedOutput="Executes cleanly without errors.",
                )
            )
        common_mistakes = [
            TopicCommonMistakeDto.model_validate(m) for m in ((node or {}).get("commonMistakes") or [])
        ] or [
            TopicCommonMistakeDto(
                mistake=f"Skipping boundary validation in {title}",
                whyItHappens="Testing only happy-path inputs during initial implementation.",
                howToFix="Write automated tests covering invalid, empty, and edge-case inputs.",
            )
        ]

        return TopicLearningContentResponse(
            topicId=topic_id,
            topicTitle=title,
            nodeType=node_type,
            domain=domain,
            difficulty=difficulty,
            classification=classification,
            estimatedHours=est_hours,
            whyItMatters=why or f"{title} builds essential engineering mastery in {domain}.",
            prerequisites=prereq_titles,
            subtopics=subtopics_labels,
            investigationGuidance=f"Study the official {domain} documentation for {title} and trace key edge cases before writing code.",
            learningObjectives=objectives,
            beginnerExplanation=desc or f"Focused study module for {title}.",
            syntaxAndConcepts="\n".join(f"• {s}" for s in subtopics_labels) if subtopics_labels else desc,
            practicalExercises=exercises,
            deliverables=deliverables,
            independentTask=independent_task,
            hints=hints,
            codeExamples=code_examples,
            commonMistakes=common_mistakes,
            practiceQuiz=public_questions[0] if public_questions else None,
            assessmentQuestions=public_questions,
            verificationCriteria=(node or {}).get("assessmentCriteria") or "Score >= 70% on topic assessment.",
            currentStatus=curr_status,
            nextRecommendedAction="Review materials, complete the hands-on exercise, and pass the verification assessment.",
            resources=resources_dto,
        )

    def _generate_topic_questions(
        self, domain: str, topic_id: str, title: str, objectives: List[str]
    ) -> List[Dict[str, Any]]:
        d_low = (domain or "").lower()
        pool = "general"
        if "java" in d_low and "script" not in d_low:
            pool = "java"
        elif "sql" in d_low or "database" in d_low:
            pool = "sql"
        elif "go" in d_low:
            pool = "go"
        elif "backend" in d_low:
            pool = "backend_systems"
        elif any(k in d_low for k in ("ml", "machine learning", "ai", "data")):
            pool = "ml_ai"
        elif "python" in d_low:
            pool = "python_data"

        bank_qs = _DIAGNOSTIC_QUESTION_BANK.get(pool, _DIAGNOSTIC_QUESTION_BANK["general"])
        obj_hint = objectives[0] if objectives else f"apply {title} reliably"
        qs = [
            {
                "id": f"{topic_id}_q1",
                "question": f"What is the primary engineering objective when implementing {title} in {domain}?",
                "options": [
                    f"Satisfy '{obj_hint}' with clean boundaries, error handling, and automated verification",
                    "Skip validation and hardcode assumptions to minimize lines of code",
                    "Bypass dependency checks and ignore failure modes",
                    "Disable logging and tests in production",
                ],
                "correct_index": 0,
                "explanation": f"Effective mastery of {title} requires meeting its core objectives with validation and tests.",
                "skill_tested": title,
                "difficulty": "Intermediate",
            }
        ]
        for idx, bq in enumerate(bank_qs[:2]):
            qs.append({
                "id": f"{topic_id}_q{idx + 2}",
                "question": bq["question"],
                "options": bq["options"],
                "correct_index": bq["correct_index"],
                "explanation": bq["explanation"],
                "skill_tested": bq["skill_tested"],
                "difficulty": bq["difficulty"],
            })
        return qs

    async def review_topic(self, roadmap_id: str, topic_id: str, user_id: Optional[str] = None) -> ReviewTopicResponse:
        if user_id:
            await ensure_roadmap_account_active(self.db, user_id)
        roadmap = (
            await self.roadmap_repo.get_roadmap_by_id_and_user(roadmap_id, user_id)
            if user_id else await self.roadmap_repo.get_roadmap_by_id(roadmap_id)
        )
        if not roadmap or not roadmap.structure:
            raise ValueError("Personalized roadmap not found or unauthorized")
        structure = dict(roadmap.structure)
        topic_statuses = structure.setdefault("topic_statuses", {})
        if topic_statuses.get(topic_id) not in ("VERIFIED_COMPLETE", "MASTERED"):
            topic_statuses[topic_id] = "REVIEWED"
            roadmap.structure = structure
            await self.db.commit()
        return ReviewTopicResponse(roadmapId=roadmap_id, topicId=topic_id, status=topic_statuses.get(topic_id, "REVIEWED"))

    async def submit_topic_assessment(
        self,
        roadmap_id: str,
        topic_id: str,
        user_id: Optional[str] = None,
        answers: Optional[List[int]] = None,
        hints_used: int = 0,
        solution_revealed: bool = False,
        time_spent_minutes: Optional[int] = None,
    ) -> SubmitTopicAssessmentResponse:
        if user_id:
            await ensure_roadmap_account_active(self.db, user_id)
        answers = answers or []
        roadmap = (
            await self.roadmap_repo.get_roadmap_by_id_and_user(roadmap_id, user_id)
            if user_id else await self.roadmap_repo.get_roadmap_by_id(roadmap_id)
        )
        if not roadmap or not roadmap.structure:
            raise ValueError("Personalized roadmap not found or unauthorized")

        structure = normalize_roadmap_structure_v1_to_v2(dict(roadmap.structure))
        questions = (structure.get("topic_assessments") or {}).get(topic_id)
        if not questions:
            node, _ = self._find_node_and_prereqs(structure, topic_id)
            questions = self._generate_topic_questions(
                structure.get("domain") or "Python",
                topic_id,
                (node or {}).get("title", topic_id),
                (node or {}).get("learningObjectives") or [],
            )
            structure.setdefault("topic_assessments", {})[topic_id] = questions

        feedback: List[TopicAssessmentFeedbackItem] = []
        correct_count = 0
        missed = []
        for idx, q in enumerate(questions):
            chosen = answers[idx] if idx < len(answers) else -1
            expected = int(q.get("correct_index", 0))
            is_corr = (chosen == expected)
            if is_corr:
                correct_count += 1
            else:
                missed.append(q.get("skill_tested", f"Question {idx + 1}"))
            feedback.append(TopicAssessmentFeedbackItem(
                question=q["question"],
                selectedOptionIndex=chosen,
                correctOptionIndex=expected,
                isCorrect=is_corr,
                explanation=q.get("explanation", "Review the concept reference."),
            ))

        score_pct = int((correct_count / max(1, len(questions))) * 100)
        passed = score_pct >= 70
        completed_set = set(structure.get("completedMilestones", []))
        topic_statuses = structure.setdefault("topic_statuses", {})
        telemetry = structure.setdefault("topic_telemetry", {}).setdefault(topic_id, {})
        if time_spent_minutes is not None:
            telemetry["time_spent_minutes"] = int(telemetry.get("time_spent_minutes") or 0) + max(0, time_spent_minutes)
        telemetry["attempts"] = int(telemetry.get("attempts") or 0) + 1
        telemetry["last_score_pct"] = score_pct
        telemetry["last_attempt_at"] = datetime.now(timezone.utc).isoformat()

        structure.setdefault("topic_assessment_history", {}).setdefault(topic_id, []).append({
            "score_percentage": score_pct,
            "passed": passed,
            "timestamp": datetime.now(timezone.utc).isoformat(),
        })

        unlocked_ids: List[str] = []
        revision_guidance = None

        if passed:
            final_status = "MASTERED" if (score_pct == 100 and not solution_revealed and hints_used <= 1) else "VERIFIED_COMPLETE"
            completed_set.add(topic_id)
            topic_statuses[topic_id] = final_status
        else:
            final_status = "NEEDS_REVISION"
            topic_statuses[topic_id] = final_status
            telemetry["mistake_count"] = int(telemetry.get("mistake_count") or 0) + 1
            revision_guidance = f"Achieved {score_pct}%. Review {', '.join(missed)} and retry the assessment."

        # Update canonical nodes & unlock downstream nodes whose prerequisite edges are satisfied
        nodes = structure.get("nodes") or []
        edges = structure.get("edges") or []
        skipped_set = {str(n["id"]) for n in nodes if str(n.get("status", "")).upper() == "SKIPPED"}
        satisfied = completed_set | skipped_set

        prereqs_of: Dict[str, List[str]] = {}
        for e in edges:
            if str(e.get("relationshipType") or "prerequisite") == "prerequisite":
                prereqs_of.setdefault(str(e["toNodeId"]), []).append(str(e["fromNodeId"]))

        for n in nodes:
            nid = str(n["id"])
            if nid == topic_id:
                n["status"] = final_status
            elif nid not in satisfied and n.get("status") == "LOCKED":
                req = prereqs_of.get(nid, [])
                if all(p in satisfied for p in req):
                    n["status"] = "UNLOCKED"
                    topic_statuses.setdefault(nid, "UNLOCKED")
                    unlocked_ids.append(nid)

        structure["completedMilestones"] = sorted(list(completed_set))
        active_total = max(1, len(nodes) - len(skipped_set))
        progress_pct = min(100, int((len(completed_set) / active_total) * 100))

        roadmap.structure = structure
        await self.db.commit()

        return SubmitTopicAssessmentResponse(
            roadmapId=roadmap_id,
            topicId=topic_id,
            scorePercentage=score_pct,
            passed=passed,
            status=final_status,
            feedback=feedback,
            revisionGuidance=revision_guidance,
            progressPercentage=progress_pct,
            completedTopicIds=sorted(list(completed_set)),
            unlockedTopicIds=unlocked_ids,
        )

    async def complete_topic(
        self, roadmap_id: str, topic_id: str, user_id: Optional[str] = None, quiz_passed: bool = True
    ) -> Optional[CompleteTopicResponse]:
        if user_id:
            await ensure_roadmap_account_active(self.db, user_id)
        roadmap = (
            await self.roadmap_repo.get_roadmap_by_id_and_user(roadmap_id, user_id)
            if user_id else await self.roadmap_repo.get_roadmap_by_id(roadmap_id)
        )
        if not roadmap or not roadmap.structure:
            return None

        structure = normalize_roadmap_structure_v1_to_v2(dict(roadmap.structure))
        completed_set = set(structure.get("completedMilestones", []))
        topic_statuses = structure.setdefault("topic_statuses", {})
        if quiz_passed:
            completed_set.add(topic_id)
            topic_statuses[topic_id] = "VERIFIED_COMPLETE"
        else:
            completed_set.discard(topic_id)
            topic_statuses[topic_id] = "UNLOCKED"

        nodes = structure.get("nodes") or []
        edges = structure.get("edges") or []
        skipped_set = {str(n["id"]) for n in nodes if str(n.get("status", "")).upper() == "SKIPPED"}
        satisfied = completed_set | skipped_set
        prereqs_of: Dict[str, List[str]] = {}
        for e in edges:
            if str(e.get("relationshipType") or "prerequisite") == "prerequisite":
                prereqs_of.setdefault(str(e["toNodeId"]), []).append(str(e["fromNodeId"]))

        for n in nodes:
            nid = str(n["id"])
            if nid == topic_id:
                n["status"] = topic_statuses[topic_id]
            elif nid not in satisfied and str(n.get("status", "")).upper() == "LOCKED":
                if all(p in satisfied for p in prereqs_of.get(nid, [])):
                    n["status"] = "UNLOCKED"

        structure["completedMilestones"] = sorted(list(completed_set))
        active_total = max(1, len(nodes) - len(skipped_set))
        progress_pct = min(100, int((len(completed_set) / active_total) * 100))

        roadmap.structure = structure
        await self.db.commit()
        return CompleteTopicResponse(
            roadmapId=roadmap_id,
            topicId=topic_id,
            isCompleted=quiz_passed,
            progressPercentage=progress_pct,
            completedTopicIds=sorted(list(completed_set)),
        )

    async def update_topic_progress(
        self,
        roadmap_id: str,
        topic_id: str,
        user_id: str,
        status: Optional[str] = None,
        time_spent_minutes: Optional[int] = None,
        mistake_note: Optional[str] = None,
    ) -> RoadmapRecommendationsResponse:
        await ensure_roadmap_account_active(self.db, user_id)
        roadmap = await self.roadmap_repo.get_roadmap_by_id_and_user(roadmap_id, user_id)
        if not roadmap or not roadmap.structure:
            raise ValueError("Personalized roadmap not found or unauthorized")

        structure = normalize_roadmap_structure_v1_to_v2(dict(roadmap.structure))
        topic_statuses = structure.setdefault("topic_statuses", {})
        telemetry = structure.setdefault("topic_telemetry", {}).setdefault(topic_id, {})

        if time_spent_minutes is not None:
            telemetry["time_spent_minutes"] = int(telemetry.get("time_spent_minutes") or 0) + max(0, time_spent_minutes)
        if mistake_note:
            telemetry.setdefault("mistakes", []).append(mistake_note)
            telemetry["mistake_count"] = int(telemetry.get("mistake_count") or 0) + 1
        if status and topic_statuses.get(topic_id) not in ("VERIFIED_COMPLETE", "MASTERED"):
            topic_statuses[topic_id] = status
            for n in (structure.get("nodes") or []):
                if str(n.get("id")) == topic_id:
                    n["status"] = status

        roadmap.structure = structure
        await self.db.commit()
        return await self.get_roadmap_recommendations(roadmap_id=roadmap_id, user_id=user_id)

    async def get_roadmap_recommendations(
        self, roadmap_id: str, user_id: str
    ) -> RoadmapRecommendationsResponse:
        await ensure_roadmap_account_active(self.db, user_id)
        roadmap = await self.roadmap_repo.get_roadmap_by_id_and_user(roadmap_id, user_id)
        if not roadmap or not roadmap.structure:
            raise ValueError("Personalized roadmap not found or unauthorized")

        structure = normalize_roadmap_structure_v1_to_v2(dict(roadmap.structure))
        nodes = structure.get("nodes") or []
        edges = structure.get("edges") or []
        topic_statuses = structure.get("topic_statuses") or {}
        completed_set = set(structure.get("completedMilestones") or [])
        telemetry = structure.get("topic_telemetry") or {}

        recommended_next = []
        revision_required = []
        weak_prereqs = []
        unlocked_branches = []

        node_by_id = {str(n["id"]): n for n in nodes}
        prereqs_of: Dict[str, List[str]] = {}
        for e in edges:
            if str(e.get("relationshipType") or "prerequisite") == "prerequisite":
                prereqs_of.setdefault(str(e["toNodeId"]), []).append(str(e["fromNodeId"]))

        for n in nodes:
            nid = str(n["id"])
            st = str(topic_statuses.get(nid) or n.get("status") or "UNLOCKED").upper()
            if nid in completed_set or st in ("COMPLETED", "VERIFIED_COMPLETE", "MASTERED", "SKIPPED"):
                continue

            tel = telemetry.get(nid) or {}
            if st == "NEEDS_REVISION" or (tel.get("mistake_count") or 0) >= 2:
                revision_required.append({
                    "id": nid,
                    "title": n.get("title"),
                    "reason": "Scored < 70% or repeated mistakes recorded",
                })
                for p_id in prereqs_of.get(nid, []):
                    if p_id in node_by_id:
                        weak_prereqs.append({
                            "id": p_id,
                            "title": node_by_id[p_id].get("title"),
                            "reason": f"Prerequisite for revision-flagged topic '{n.get('title')}'",
                        })
            elif st in ("UNLOCKED", "IN_PROGRESS", "REVIEWED"):
                item = {
                    "id": nid,
                    "title": n.get("title"),
                    "nodeType": n.get("nodeType", "topic"),
                    "estimatedHours": n.get("estimatedHours", 2.0),
                    "classification": n.get("classification", "mandatory"),
                }
                if n.get("classification") in ("optional", "specialization", "alternative"):
                    unlocked_branches.append(item)
                else:
                    recommended_next.append(item)

        total_minutes = sum(int(t.get("time_spent_minutes") or 0) for t in telemetry.values() if isinstance(t, dict))
        weekly_target = float(structure.get("weeklyHours") or 6.0)
        schedule_adj = (
            f"Focus on {len(revision_required)} revision item(s) before advancing."
            if revision_required
            else f"On track at {weekly_target:.1f}h/week target; {len(recommended_next)} mandatory node(s) currently unlocked."
        )

        return RoadmapRecommendationsResponse(
            roadmapId=roadmap_id,
            recommendedNextTopics=recommended_next[:5],
            revisionRequiredTopics=revision_required[:5],
            weakPrerequisiteTopics=weak_prereqs[:5],
            newlyUnlockedBranches=unlocked_branches[:5],
            scheduleAdjustment=schedule_adj,
            paceSummary={
                "completedCount": len(completed_set),
                "totalNodes": len(nodes),
                "loggedStudyMinutes": total_minutes,
                "targetWeeklyHours": weekly_target,
            },
        )

    def _format_session_response(
        self, session: RoadmapAssessmentSession, completeness: Optional[int] = None
    ) -> AssessmentSessionResponse:
        messages = session.messages or []
        latest_text = messages[-1]["text"] if messages else None
        latest_options = messages[-1].get("options", []) if messages else []
        latest_quiz = None
        if messages and messages[-1].get("quiz"):
            q = messages[-1]["quiz"]
            latest_quiz = AssessmentQuizPublicDto(
                question=q["question"],
                options=q["options"],
                questionType=q.get("questionType") or q.get("question_type") or "multiple_choice",
                codeSnippet=q.get("codeSnippet") or q.get("code_snippet"),
                skillTested=q.get("skill_tested") or q.get("skillTested"),
                difficulty=q.get("difficulty"),
                selectionRationale=q.get("selection_rationale") or q.get("selectionRationale"),
            )

        collected = session.collected_profile or {}
        domain = getattr(session, "domain", None) or collected.get("domain") or "Python"
        if completeness is None:
            if session.state in ("READY_FOR_GENERATION", "COMPLETED"):
                completeness = 100
            else:
                readiness = self.assessment_engine.evaluate_readiness(
                    collected_profile=collected,
                    goal=session.goal,
                    target_level=session.target_level,
                    weekly_hours=session.weekly_hours,
                    target_timeline=session.target_timeline,
                    domain=domain,
                )
                completeness = readiness["completeness_percentage"]

        items = [
            AssessmentMessageItem(
                sender=m["sender"],
                text=m["text"],
                options=m.get("options", []),
                quiz=AssessmentQuizPublicDto(
                    question=m["quiz"]["question"],
                    options=m["quiz"]["options"],
                    questionType=m["quiz"].get("questionType") or "multiple_choice",
                    codeSnippet=m["quiz"].get("codeSnippet"),
                    skillTested=m["quiz"].get("skill_tested") or m["quiz"].get("skillTested"),
                    difficulty=m["quiz"].get("difficulty"),
                    selectionRationale=m["quiz"].get("selection_rationale") or m["quiz"].get("selectionRationale"),
                ) if m.get("quiz") else None,
                step_id=m.get("step_id"),
                dimension=m.get("dimension"),
                turn_index=m.get("turn_index"),
                allow_free_text=m.get("allow_free_text", True),
                timestamp=m.get("timestamp"),
            )
            for m in messages
        ]

        return AssessmentSessionResponse(
            id=session.id,
            state=session.state,
            domain=domain,
            appMode=getattr(session, "app_mode", None) or collected.get("app_mode"),
            educationMode=getattr(session, "education_mode", None) or collected.get("education_mode"),
            board=getattr(session, "board", None) or collected.get("board"),
            classGrade=getattr(session, "class_grade", None) or collected.get("class_grade"),
            subject=getattr(session, "subject", None) or collected.get("subject"),
            current_step_id=collected.get("current_step_id", "goal"),
            completed_steps=collected.get("completed_step_ids", []),
            goal=session.goal,
            targetLevel=session.target_level,
            targetTimeline=session.target_timeline,
            weeklyHours=session.weekly_hours,
            latestMessage=latest_text,
            options=latest_options,
            quiz=latest_quiz,
            completenessPercentage=completeness,
            summary=_strip_private_assessment_fields(collected),
            roadmapId=session.roadmap_id,
            allowFreeText=bool(messages[-1].get("allow_free_text", True)) if messages else True,
            coveredDimensions=collected.get("covered_dimensions", []),
            missingDimensions=collected.get("missing_dimensions", []),
            messages=items,
        )

    def _format_roadmap_detail_response(self, roadmap: Roadmap) -> PersonalizedRoadmapDetailResponse:
        items = [
            RoadmapItemResponse(
                id=item.id,
                title=item.title,
                description=item.description,
                courseId=item.course_id,
                skills=item.skills if isinstance(item.skills, list) else [],
                duration=item.duration,
            )
            for item in roadmap.items
        ]
        norm_struct = normalize_roadmap_structure_v1_to_v2(roadmap.structure or {})
        structure_obj = PersonalizedRoadmapSchema.model_validate(norm_struct)
        return PersonalizedRoadmapDetailResponse(
            id=roadmap.id,
            title=roadmap.title,
            goal=roadmap.description,
            category=roadmap.category,
            level=roadmap.level,
            duration=roadmap.duration,
            stages=len(roadmap.items) or len(structure_obj.phases),
            icon=roadmap.icon,
            accentTheme=roadmap.accent_theme,
            structure=structure_obj,
            items=items,
            createdAt=roadmap.created_at.isoformat() if roadmap.created_at else None,
        )

    def validate_subject(self, subject: str) -> ValidateSubjectResponse:
        sub = (subject or "").strip().lower()
        if not sub:
            return ValidateSubjectResponse(
                isValid=False,
                standardizedName="General",
                suggestions=["Backend Developer", "Python Developer", "Java Developer", "Machine Learning Engineer", "Full Stack Developer"],
            )
        mappings = [
            ("full stack", "Full Stack Developer", ["React + FastAPI Full Stack", "TypeScript + Node.js Full Stack", "Next.js & PostgreSQL"]),
            ("fullstack", "Full Stack Developer", ["React + FastAPI Full Stack", "TypeScript + Node.js Full Stack", "Next.js & PostgreSQL"]),
            ("backend", "Backend Developer", ["Python & FastAPI Backend", "Java & Spring Boot Backend", "Distributed Systems & APIs"]),
            ("ai engineer", "AI Engineer", ["LLM Applications & RAG", "Agents & Evaluation", "Fine-Tuning & Inference"]),
            ("langraph", "LangGraph", ["LangGraph StateGraph & Reducers", "Checkpointing & Persistence", "Multi-Agent & Subgraphs"]),
            ("langgraph", "LangGraph", ["LangGraph StateGraph & Reducers", "Checkpointing & Persistence", "Multi-Agent & Subgraphs"]),
            ("data scien", "Data Scientist", ["Statistical Modeling & A/B Testing", "Pandas, SQL & ML", "Applied Forecasting"]),
            ("machine learning", "Machine Learning Engineer", ["Classical ML & Scikit-learn", "Deep Learning with PyTorch", "MLOps & Model Serving"]),
            ("ml", "Machine Learning Engineer", ["Classical ML & Scikit-learn", "Deep Learning with PyTorch", "MLOps & Model Serving"]),
            ("java", "Java Developer", ["Spring Boot Microservices", "Core Java & JVM Concurrency", "Java Backend Interviews"]),
            ("spring", "Java Developer", ["Spring Boot Microservices", "Spring Data JPA", "Spring Security"]),
            ("sql", "SQL & Database Engineering", ["PostgreSQL Indexing & Tuning", "Window Functions & Analytics", "ACID & Transactions"]),
            ("postgres", "SQL & Database Engineering", ["PostgreSQL Indexing & Tuning", "Window Functions & Analytics", "ACID & Transactions"]),
            ("android", "Android / Kotlin", ["Jetpack Compose UI", "Offline-First Room Architecture", "Kotlin Coroutines"]),
            ("kotlin", "Android / Kotlin", ["Jetpack Compose UI", "Kotlin Coroutines & Flow", "Clean Mobile Architecture"]),
            ("python", "Python Developer", ["FastAPI Async APIs", "Python Core & OOP", "Testing & Packaging"]),
        ]
        for key, std, sugs in mappings:
            if key in sub:
                return ValidateSubjectResponse(isValid=True, standardizedName=std, suggestions=sugs)
        return ValidateSubjectResponse(
            isValid=True,
            standardizedName=subject.strip().title(),
            suggestions=["Core Foundations", "Applied Practice Projects", "Production Mastery"],
        )
