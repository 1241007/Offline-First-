"""Internal Learning Service REST transport contracts (/internal/v1/*)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field


class ProfileProvisioningPendingResponse(BaseModel):
    """Typed HTTP 202 payload returned before eventual profile provisioning completes."""

    model_config = ConfigDict(populate_by_name=True)

    code: str = "PROFILE_PROVISIONING"
    message: str = "Learner profile provisioning is in progress. Please retry shortly."
    retry_after_seconds: int = Field(default=1, ge=1, alias="retryAfterSeconds")


class LearnerCurriculumContextResponse(BaseModel):
    """Minimal authoritative curriculum gating projection returned by Learning."""

    user_id: str
    context_version: int = Field(..., ge=1)
    education_mode: str = "general"  # "school" | "general"
    board: Optional[str] = None
    class_grade: Optional[str] = None
    subject: Optional[str] = None
    preferred_language: str = "en"
    updated_at: Optional[datetime] = None


class LearnerProgressCourseRecord(BaseModel):
    course_id: str
    course_name: str
    status: str
    completion_percentage: float = Field(ge=0.0, le=100.0)
    updated_at: Optional[datetime] = None


class LearnerRevisionItemRecord(BaseModel):
    course_id: str
    lesson_id: str
    lesson_title: str


class LearnerProgressSummaryResponse(BaseModel):
    user_id: str
    completed_courses: List[LearnerProgressCourseRecord] = Field(default_factory=list)
    in_progress_courses: List[LearnerProgressCourseRecord] = Field(default_factory=list)
    completed_lessons_total: int = 0
    completed_lessons_last_30d: int = 0
    revision_items: List[LearnerRevisionItemRecord] = Field(default_factory=list)


class LearnerContextResponse(BaseModel):
    """Authoritative Learning-domain snapshot for Roadmap assessment & generation."""

    user_id: str
    target_domain: str = "Python"
    name: str = "Learner"
    education_mode: str = "general"
    board: Optional[str] = None
    class_grade: Optional[str] = None
    subject: Optional[str] = None
    stated_level: str = "Beginner"
    interests: str = ""
    preferred_language: str = "en"
    course_completion_evidence: List[Dict[str, Any]] = Field(default_factory=list)
    verified_records: List[Dict[str, Any]] = Field(default_factory=list)
    weak_or_revision_skills: List[Dict[str, Any]] = Field(default_factory=list)
    self_reported_skills: List[Dict[str, Any]] = Field(default_factory=list)
    learner_reported: List[Dict[str, Any]] = Field(default_factory=list)
    completed_lessons_total: int = 0
    completed_lessons_last_30d: int = 0


class CourseLessonInternalDto(BaseModel):
    id: str
    title: str
    content_type: str
    duration_minutes: Optional[int] = None
    display_order: int


class CourseModuleInternalDto(BaseModel):
    id: str
    title: str
    display_order: int
    lessons: List[CourseLessonInternalDto] = Field(default_factory=list)


class CourseDetailInternalResponse(BaseModel):
    id: str
    name: str
    slug: str
    description: str
    category: str = ""
    level: str
    duration_hours: Optional[int] = None
    prerequisites: List[str] = Field(default_factory=list)
    modules: List[CourseModuleInternalDto] = Field(default_factory=list)
