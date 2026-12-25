"""Versioned domain event envelopes and payloads (Schema v1)."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, Generic, Optional, TypeVar
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

PayloadT = TypeVar("PayloadT", bound=BaseModel)


class EventType(str, Enum):
    IDENTITY_USER_CREATED = "IDENTITY_USER_CREATED"
    IDENTITY_USER_DISABLED = "IDENTITY_USER_DISABLED"
    IDENTITY_USER_DELETED = "IDENTITY_USER_DELETED"
    LEARNER_PROFILE_UPDATED = "LEARNER_PROFILE_UPDATED"
    LEARNING_PROGRESS_UPDATED = "LEARNING_PROGRESS_UPDATED"
    AI_GENERATION_COMPLETED = "AI_GENERATION_COMPLETED"
    AI_GENERATION_FAILED = "AI_GENERATION_FAILED"
    ROADMAP_GENERATION_COMPLETED = "ROADMAP_GENERATION_COMPLETED"


class DomainEventEnvelope(BaseModel, Generic[PayloadT]):
    """Standard outbox/inbox event envelope delivered at-least-once."""

    model_config = ConfigDict(populate_by_name=True)

    event_id: str = Field(default_factory=lambda: str(uuid4()))
    event_type: EventType
    schema_version: int = Field(default=1, ge=1)
    occurred_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    aggregate_id: str
    correlation_id: str = Field(default_factory=lambda: str(uuid4()))
    idempotency_key: Optional[str] = None
    payload: PayloadT


class IdentityUserCreatedPayload(BaseModel):
    user_id: str
    email: str
    mobile: Optional[str] = None
    display_name: str


class IdentityUserDisabledPayload(BaseModel):
    user_id: str
    reason: Optional[str] = None


class IdentityUserDeletedPayload(BaseModel):
    user_id: str


class LearnerProfileUpdatedPayload(BaseModel):
    """Minimal versioned learner profile projection payload (ISO language codes only)."""

    user_id: str
    context_version: int = Field(..., ge=1)
    education_mode: str = "general"  # "school" | "general"
    board: Optional[str] = None
    class_grade: Optional[str] = None
    subject: Optional[str] = None
    preferred_language: str = "en"


class LearningProgressUpdatedPayload(BaseModel):
    user_id: str
    course_id: str
    lesson_id: Optional[str] = None
    completion_percentage: float = Field(ge=0.0, le=100.0)
    status: str


class AIGenerationCompletedPayload(BaseModel):
    generation_id: str
    roadmap_job_id: Optional[str] = None
    capability_id: str
    result_schema_version: int = 1
    result: Dict[str, Any] = Field(default_factory=dict)
    usage_metadata: Dict[str, Any] = Field(default_factory=dict)


class AIGenerationFailedPayload(BaseModel):
    generation_id: str
    roadmap_job_id: Optional[str] = None
    capability_id: str
    error_code: str
    error_message: str
    is_retryable: bool = True


class RoadmapGenerationCompletedPayload(BaseModel):
    job_id: str
    session_id: str
    user_id: str
    roadmap_id: str
    status: str = "COMPLETED"


_LANGUAGE_ISO_MAP = {
    "english": "en",
    "hindi": "hi",
    "spanish": "es",
    "french": "fr",
    "german": "de",
    "marathi": "mr",
    "tamil": "ta",
    "telugu": "te",
    "bengali": "bn",
    "kannada": "kn",
}


def normalize_iso_language(raw_language: Optional[str]) -> str:
    """Normalize display language labels into compact ISO codes (e.g. 'en')."""
    if not raw_language or not raw_language.strip():
        return "en"
    cleaned = raw_language.strip().lower()
    if cleaned in _LANGUAGE_ISO_MAP:
        return _LANGUAGE_ISO_MAP[cleaned]
    if "-" in cleaned:
        cleaned = cleaned.split("-", 1)[0]
    if len(cleaned) <= 5 and cleaned.isalpha():
        return cleaned
    return "en"
