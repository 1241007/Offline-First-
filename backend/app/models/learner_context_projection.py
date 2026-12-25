"""AI-owned cached projection of learner curriculum context."""

from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import DateTime, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class LearnerContextProjection(Base):
    """Cached, versioned curriculum gating projection owned by the AI domain."""

    __tablename__ = "learner_context_projections"
    __table_args__ = (
        Index("ix_learner_ctx_proj_account_status", "account_status"),
    )

    # Opaque Auth subject identifier (no cross-database foreign key)
    user_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    context_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    education_mode: Mapped[str] = mapped_column(
        String(20), nullable=False, default="general", server_default="general"
    )
    board: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    class_grade: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    subject: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    preferred_language: Mapped[str] = mapped_column(
        String(20), nullable=False, default="en", server_default="en"
    )
    account_status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="active", server_default="active"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )
