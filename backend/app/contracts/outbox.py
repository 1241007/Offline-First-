"""Framework-neutral transactional Outbox/Inbox transport contracts."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

from pydantic import BaseModel, ConfigDict, Field


class OutboxStatus(str, Enum):
    PENDING = "PENDING"
    PUBLISHED = "PUBLISHED"
    DEAD_LETTER = "DEAD_LETTER"


class InboxStatus(str, Enum):
    PROCESSED = "PROCESSED"
    FAILED = "FAILED"


EVENT_TARGET_DOMAINS: Dict[str, Tuple[str, ...]] = {
    "IDENTITY_USER_CREATED": ("learning",),
    "IDENTITY_USER_DISABLED": ("learning", "ai", "roadmap"),
    "IDENTITY_USER_DELETED": ("learning", "ai", "roadmap"),
    "LEARNER_PROFILE_UPDATED": ("ai", "roadmap"),
    "LEARNING_PROGRESS_UPDATED": ("ai", "roadmap"),
    "AI_GENERATION_COMPLETED": ("roadmap",),
    "AI_GENERATION_FAILED": ("roadmap",),
    "ROADMAP_GENERATION_COMPLETED": ("roadmap",),
}


class EventDeliveryRequest(BaseModel):
    """Payload delivered to POST /internal/v1/events/deliver."""

    model_config = ConfigDict(populate_by_name=True)

    target_domain: Optional[str] = None
    envelope: Dict[str, Any]


class EventDeliveryResponse(BaseModel):
    """Response returned by POST /internal/v1/events/deliver."""

    model_config = ConfigDict(populate_by_name=True)

    event_id: str
    event_type: str
    target_domain: str
    processed: bool
    duplicate: bool = False
    status: str = "PROCESSED"
    detail: Optional[str] = None


class OutboxSweepRequest(BaseModel):
    """Optional parameters for POST /internal/v1/outbox/sweep."""

    model_config = ConfigDict(populate_by_name=True)

    domain: str = "auth"
    limit: int = Field(default=50, ge=1, le=500)


class OutboxSweepResponse(BaseModel):
    """Summary returned by POST /internal/v1/outbox/sweep."""

    model_config = ConfigDict(populate_by_name=True)

    domain: str
    attempted: int = 0
    published: int = 0
    failed: int = 0
    dead_lettered: int = 0
    errors: List[str] = Field(default_factory=list)


class OutboxMessageRecord(BaseModel):
    """Transport representation of a persisted outbox row."""

    model_config = ConfigDict(populate_by_name=True)

    id: str
    event_id: str
    event_type: str
    schema_version: int = 1
    aggregate_id: str
    correlation_id: str
    idempotency_key: Optional[str] = None
    payload_json: Dict[str, Any]
    status: OutboxStatus = OutboxStatus.PENDING
    attempts: int = 0
    created_at: datetime
    published_at: Optional[datetime] = None
