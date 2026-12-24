"""Internal AI Service REST transport contracts (/internal/v1/*)."""

from __future__ import annotations

from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field


class AIGenerationStatus(str, Enum):
    QUEUED = "QUEUED"
    RUNNING = "RUNNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class AIGenerationRequest(BaseModel):
    """Async AI generation job request for long-running CurriculumComposer / Worker flows."""

    model_config = ConfigDict(populate_by_name=True)

    requester_service: str = "roadmap"
    requester_user_id: str
    roadmap_job_id: Optional[str] = None
    capability_id: str  # e.g. "curriculum_blueprint" | "curriculum_node_enrichment" | "curriculum_repair"
    input_schema_version: int = Field(default=1, ge=1)
    payload: Dict[str, Any] = Field(default_factory=dict)
    max_tokens: Optional[int] = Field(default=None, ge=64, le=16384)
    timeout_seconds: float = Field(default=45.0, ge=1.0, le=180.0)


class AIGenerationAcceptedResponse(BaseModel):
    generation_id: str
    status: AIGenerationStatus = AIGenerationStatus.QUEUED


class AIGenerationStatusResponse(BaseModel):
    generation_id: str
    status: AIGenerationStatus
    capability_id: str
    result: Optional[Dict[str, Any]] = None
    usage_metadata: Dict[str, Any] = Field(default_factory=dict)
    error_code: Optional[str] = None
    error_message: Optional[str] = None


class TutorTurnRequest(BaseModel):
    """Bounded synchronous internal request for interactive AdaptiveAssessmentEngine / tutor_graph."""

    user_id: str
    session_id: str
    domain: str = "Python"
    mode: str = "assessment_turn"  # "assessment_turn" | "topic_guidance"
    goal: Optional[str] = None
    target_level: Optional[str] = None
    weekly_hours: Optional[float] = None
    target_timeline: Optional[str] = None
    collected_profile: Dict[str, Any] = Field(default_factory=dict)
    messages: List[Dict[str, Any]] = Field(default_factory=list)
    readiness: Dict[str, Any] = Field(default_factory=dict)
    learner_context: Dict[str, Any] = Field(default_factory=dict)
    quiz_feedback_note: str = ""
    topic_title: Optional[str] = None
    student_message: Optional[str] = None
    use_ai: bool = True
    timeout_seconds: float = Field(default=12.0, ge=1.0, le=20.0)


class TutorTurnResponse(BaseModel):
    tutor_turn: Dict[str, Any]
    used_fallback: bool = False
    fallback_reason: Optional[str] = None
    usage_metadata: Dict[str, Any] = Field(default_factory=dict)


class ResourceDiscoveryRequest(BaseModel):
    topic_title: str
    domain: str
    subtopics: List[str] = Field(default_factory=list)
    verify_live: bool = False
    max_results: int = Field(default=2, ge=1, le=5)


class ResourceDiscoveryResponse(BaseModel):
    resources: List[Dict[str, Any]] = Field(default_factory=list)


class MemorySummaryResponse(BaseModel):
    user_id: str
    memories: List[str] = Field(default_factory=list)
    self_reported_skills: List[Dict[str, Any]] = Field(default_factory=list)
