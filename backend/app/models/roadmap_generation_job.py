"""Durable Roadmap Generation Job database model"""

import uuid
from datetime import datetime, timezone
from typing import Optional
from sqlalchemy import (
    String,
    Text,
    Integer,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    UniqueConstraint,
    JSON,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.dialects.postgresql import JSONB
from app.core.database import Base


class RoadmapGenerationJob(Base):
    __tablename__ = "roadmap_generation_jobs"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "session_id",
            "idempotency_key",
            name="uq_roadmap_gen_job_user_session_idem",
        ),
        Index("ix_roadmap_gen_jobs_status_lease", "status", "lease_expires_at"),
        Index("ix_roadmap_gen_jobs_user_session", "user_id", "session_id"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
    )
    session_id: Mapped[str] = mapped_column(
        ForeignKey("roadmap_assessment_sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)

    status: Mapped[str] = mapped_column(String(32), nullable=False, default="QUEUED")
    stage: Mapped[str] = mapped_column(String(64), nullable=False, default="ANALYZING_CONTEXT")
    stage_label: Mapped[str] = mapped_column(
        String(255), nullable=False, default="Queued for personalized roadmap generation"
    )
    progress_pct: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    worker_id: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    lease_expires_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    heartbeat_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=3)

    checkpoint_stage: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    checkpoint_data: Mapped[Optional[dict]] = mapped_column(
        JSONB().with_variant(JSON, "sqlite"), nullable=True
    )
    context_snapshot: Mapped[Optional[dict]] = mapped_column(
        JSONB().with_variant(JSON, "sqlite"), nullable=True
    )

    error_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    is_retryable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    roadmap_id: Mapped[Optional[str]] = mapped_column(
        ForeignKey("roadmaps.id", ondelete="SET NULL"), nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    roadmap: Mapped[Optional["Roadmap"]] = relationship("Roadmap")
