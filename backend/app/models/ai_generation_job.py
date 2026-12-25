"""AI-owned async generation job model (Phase 4)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Optional

from sqlalchemy import (
    DateTime,
    Float,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class AIGenerationJob(Base):
    """Durable async generation job owned exclusively by the AI domain."""

    __tablename__ = "ai_generation_jobs"
    __table_args__ = (
        UniqueConstraint(
            "requester_service",
            "idempotency_key",
            name="uq_ai_gen_jobs_req_svc_idem",
        ),
        Index("ix_ai_gen_jobs_requester_user_id", "requester_user_id"),
        Index("ix_ai_gen_jobs_roadmap_job_id", "roadmap_job_id"),
        Index("ix_ai_gen_jobs_status_created", "status", "created_at"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    requester_service: Mapped[str] = mapped_column(
        String(50), nullable=False, default="roadmap"
    )
    requester_user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    roadmap_job_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    capability_id: Mapped[str] = mapped_column(String(80), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    input_schema_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    request_payload: Mapped[dict[str, Any]] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=False, default=dict
    )
    result_payload: Mapped[Optional[dict[str, Any]]] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=True
    )
    usage_metadata: Mapped[dict[str, Any]] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=False, default=dict
    )
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="QUEUED", server_default="QUEUED"
    )
    max_tokens: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    timeout_seconds: Mapped[float] = mapped_column(
        Float, nullable=False, default=45.0, server_default="45.0"
    )
    error_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )
    completed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
