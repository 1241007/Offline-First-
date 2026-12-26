"""Roadmap domain SQLAlchemy models (zero cross-DB FKs or relationships)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.core.outbox import make_outbox_inbox_models


class RoadmapBase(DeclarativeBase):
    pass


class Roadmap(RoadmapBase):
    __tablename__ = "roadmaps"
    __table_args__ = (
        Index("ix_roadmaps_user_id", "user_id", postgresql_where="user_id IS NOT NULL"),
        Index("ix_roadmaps_system_category", "is_system", "category"),
        CheckConstraint(
            "level IN ('Beginner', 'Intermediate', 'Advanced', 'All Levels')",
            name="ck_roadmaps_level",
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    slug: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    category: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    level: Mapped[str] = mapped_column(String(50), nullable=False)
    duration: Mapped[str] = mapped_column(String(100), nullable=False)
    icon: Mapped[str] = mapped_column(String(100), nullable=False)
    accent_theme: Mapped[str] = mapped_column(
        String(50), nullable=False, default="primary"
    )
    is_system: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    user_id: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    structure: Mapped[Optional[dict]] = mapped_column(
        JSONB().with_variant(JSON, "sqlite"), nullable=True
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

    items: Mapped[list["RoadmapItem"]] = relationship(
        "RoadmapItem",
        back_populates="roadmap",
        cascade="all, delete-orphan",
        order_by="RoadmapItem.display_order",
    )
    saved_by: Mapped[list["UserSavedRoadmap"]] = relationship(
        "UserSavedRoadmap",
        back_populates="roadmap",
        cascade="all, delete-orphan",
    )


class RoadmapItem(RoadmapBase):
    __tablename__ = "roadmap_items"
    __table_args__ = (
        Index("ix_roadmap_items_roadmap_display", "roadmap_id", "display_order"),
        Index(
            "ix_roadmap_items_course_id",
            "course_id",
            postgresql_where="course_id IS NOT NULL",
        ),
        CheckConstraint("display_order >= 0", name="ck_roadmap_items_display_order"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    roadmap_id: Mapped[str] = mapped_column(
        ForeignKey("roadmaps.id", ondelete="CASCADE"),
        nullable=False,
    )
    # Opaque Learning-service course reference (no cross-database FK or ORM relationship)
    course_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    skills: Mapped[Optional[dict]] = mapped_column(
        JSONB().with_variant(JSON, "sqlite"), nullable=True
    )
    duration: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    display_order: Mapped[int] = mapped_column(Integer, nullable=False)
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

    roadmap: Mapped["Roadmap"] = relationship("Roadmap", back_populates="items")


class UserSavedRoadmap(RoadmapBase):
    __tablename__ = "user_saved_roadmaps"
    __table_args__ = (
        Index(
            "ix_user_saved_roadmaps_user_roadmap",
            "user_id",
            "roadmap_id",
            unique=True,
        ),
        Index("ix_user_saved_roadmaps_user_id", "user_id"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    user_id: Mapped[str] = mapped_column(String(255), nullable=False)
    roadmap_id: Mapped[str] = mapped_column(
        ForeignKey("roadmaps.id", ondelete="CASCADE"),
        nullable=False,
    )
    roadmap_type: Mapped[str] = mapped_column(
        String(50), nullable=False, default="system"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    roadmap: Mapped["Roadmap"] = relationship("Roadmap", back_populates="saved_by")


class RoadmapAssessmentSession(RoadmapBase):
    __tablename__ = "roadmap_assessment_sessions"
    __table_args__ = (
        Index("ix_roadmap_assessments_user_id", "user_id"),
        Index("ix_roadmap_assessments_user_state", "user_id", "state"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    # Opaque Auth subject identity (no cross-database foreign key)
    user_id: Mapped[str] = mapped_column(String(255), nullable=False)
    state: Mapped[str] = mapped_column(
        String(50), nullable=False, default="INITIALIZING"
    )
    domain: Mapped[Optional[str]] = mapped_column(
        String(100), nullable=True, default="Python"
    )
    app_mode: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    education_mode: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    board: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    class_grade: Mapped[Optional[str]] = mapped_column(String(32), nullable=True)
    subject: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    goal: Mapped[Optional[str]] = mapped_column(String(255), nullable=True)
    target_level: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    target_timeline: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    weekly_hours: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    collected_profile: Mapped[Optional[dict]] = mapped_column(
        JSONB().with_variant(JSON, "sqlite"), nullable=True
    )
    messages: Mapped[Optional[list]] = mapped_column(
        JSONB().with_variant(JSON, "sqlite"), nullable=True
    )
    pending_quiz: Mapped[Optional[dict]] = mapped_column(
        JSONB().with_variant(JSON, "sqlite"), nullable=True
    )
    roadmap_id: Mapped[Optional[str]] = mapped_column(
        ForeignKey("roadmaps.id", ondelete="SET NULL"),
        nullable=True,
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


class RoadmapGenerationJob(RoadmapBase):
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
    # Opaque Auth subject identity (no cross-database foreign key)
    user_id: Mapped[str] = mapped_column(String(255), nullable=False)
    session_id: Mapped[str] = mapped_column(
        ForeignKey("roadmap_assessment_sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)

    status: Mapped[str] = mapped_column(String(32), nullable=False, default="QUEUED")
    stage: Mapped[str] = mapped_column(
        String(64), nullable=False, default="ANALYZING_CONTEXT"
    )
    stage_label: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        default="Queued for personalized roadmap generation",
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


class StaticRoadmapCatalog(RoadmapBase):
    """Singleton catalog row holding static Role-based, Skill-based, Lesson Packs, Learning Paths & Projects."""

    __tablename__ = "static_roadmap_catalog"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default="default")
    role_based_courses: Mapped[list] = mapped_column(
        JSONB().with_variant(JSON, "sqlite"), nullable=False, default=list
    )
    skill_based_courses: Mapped[list] = mapped_column(
        JSONB().with_variant(JSON, "sqlite"), nullable=False, default=list
    )
    learning_paths: Mapped[list] = mapped_column(
        JSONB().with_variant(JSON, "sqlite"), nullable=False, default=list
    )
    lesson_packs: Mapped[list] = mapped_column(
        JSONB().with_variant(JSON, "sqlite"), nullable=False, default=list
    )
    projects: Mapped[list] = mapped_column(
        JSONB().with_variant(JSON, "sqlite"), nullable=False, default=list
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )


class StaticRoadmapTrack(RoadmapBase):
    """Static curated visual/study roadmap track keyed by canonical slug (python, java, machine-learning, sql, web-development)."""

    __tablename__ = "static_roadmap_tracks"

    slug: Mapped[str] = mapped_column(String(64), primary_key=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    category: Mapped[str] = mapped_column(String(64), nullable=False, default="Skill-based")
    visual_nodes: Mapped[list] = mapped_column(
        JSONB().with_variant(JSON, "sqlite"), nullable=False, default=list
    )
    staging_modules: Mapped[list] = mapped_column(
        JSONB().with_variant(JSON, "sqlite"), nullable=False, default=list
    )
    study_modules: Mapped[list] = mapped_column(
        JSONB().with_variant(JSON, "sqlite"), nullable=False, default=list
    )
    webdev_nodes: Mapped[list] = mapped_column(
        JSONB().with_variant(JSON, "sqlite"), nullable=False, default=list
    )
    faqs: Mapped[list] = mapped_column(
        JSONB().with_variant(JSON, "sqlite"), nullable=False, default=list
    )
    projects: Mapped[list] = mapped_column(
        JSONB().with_variant(JSON, "sqlite"), nullable=False, default=list
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
        nullable=False,
    )


RoadmapOutboxEvent, RoadmapInboxEvent = make_outbox_inbox_models(RoadmapBase)
