"""Core Learning domain SQLAlchemy models (zero cross-DB FKs)."""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from typing import Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.core.outbox import make_outbox_inbox_models


class LearningBase(DeclarativeBase):
    pass


class UserProfile(LearningBase):
    __tablename__ = "user_profiles"
    __table_args__ = (
        CheckConstraint(
            "education_mode IN ('school', 'general')",
            name="ck_user_profiles_education_mode",
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    # Opaque Auth subject identity (no cross-database foreign key)
    user_id: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    full_name: Mapped[str] = mapped_column(String(255), nullable=False)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    mobile: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    interests: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    level: Mapped[str] = mapped_column(String(100), nullable=False)
    education_mode: Mapped[str] = mapped_column(
        String(20), nullable=False, default="general"
    )
    board: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    class_grade: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    subject: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    preferred_language: Mapped[Optional[str]] = mapped_column(
        String(20), nullable=True, default="en"
    )
    context_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    account_status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="active", server_default="active"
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


class CourseCategory(LearningBase):
    __tablename__ = "course_categories"
    __table_args__ = (
        Index("ix_course_categories_display_order", "display_order"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    slug: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    display_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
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

    courses: Mapped[list["Course"]] = relationship(
        "Course",
        back_populates="category",
        cascade="all, delete-orphan",
    )


class Course(LearningBase):
    __tablename__ = "courses"
    __table_args__ = (
        Index("ix_courses_category_id", "category_id"),
        Index("ix_courses_status_featured", "status", "is_featured"),
        CheckConstraint(
            "status IN ('active', 'archived', 'draft')",
            name="ck_courses_status",
        ),
        CheckConstraint(
            "level IN ('Beginner', 'Intermediate', 'Advanced')",
            name="ck_courses_level",
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    category_id: Mapped[str] = mapped_column(
        ForeignKey("course_categories.id", ondelete="RESTRICT"),
        nullable=False,
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    slug: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    icon: Mapped[str] = mapped_column(String(100), nullable=False)
    level: Mapped[str] = mapped_column(String(50), nullable=False)
    duration_hours: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    accent_color: Mapped[str] = mapped_column(String(50), nullable=False, default="primary")
    prerequisites: Mapped[list[str]] = mapped_column(
        JSONB().with_variant(JSON, "sqlite"),
        nullable=False,
        default=list,
    )
    is_featured: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="active")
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

    category: Mapped["CourseCategory"] = relationship(
        "CourseCategory", back_populates="courses"
    )
    modules: Mapped[list["CourseModule"]] = relationship(
        "CourseModule",
        back_populates="course",
        cascade="all, delete-orphan",
        order_by="CourseModule.display_order",
    )
    user_progress: Mapped[list["UserCourseProgress"]] = relationship(
        "UserCourseProgress", back_populates="course"
    )
    saved_by: Mapped[list["UserSavedCourse"]] = relationship(
        "UserSavedCourse",
        back_populates="course",
        cascade="all, delete-orphan",
    )


class CourseModule(LearningBase):
    __tablename__ = "course_modules"
    __table_args__ = (
        Index("ix_course_modules_course_display", "course_id", "display_order"),
        CheckConstraint("display_order >= 0", name="ck_course_modules_display_order"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    course_id: Mapped[str] = mapped_column(
        ForeignKey("courses.id", ondelete="CASCADE"),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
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

    course: Mapped["Course"] = relationship("Course", back_populates="modules")
    lessons: Mapped[list["Lesson"]] = relationship(
        "Lesson",
        back_populates="module",
        cascade="all, delete-orphan",
        order_by="Lesson.display_order",
    )


class Lesson(LearningBase):
    __tablename__ = "lessons"
    __table_args__ = (
        Index("ix_lessons_module_display", "module_id", "display_order"),
        CheckConstraint("display_order >= 0", name="ck_lessons_display_order"),
        CheckConstraint(
            "content_type IN ('video', 'article', 'quiz', 'exercise', 'project')",
            name="ck_lessons_content_type",
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    module_id: Mapped[str] = mapped_column(
        ForeignKey("course_modules.id", ondelete="CASCADE"),
        nullable=False,
    )
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    content_type: Mapped[str] = mapped_column(String(50), nullable=False)
    duration_minutes: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    display_order: Mapped[int] = mapped_column(Integer, nullable=False)
    resource_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    resource_provider: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    video_url: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    video_provider: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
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

    module: Mapped["CourseModule"] = relationship(
        "CourseModule", back_populates="lessons"
    )
    user_progress: Mapped[list["UserLessonProgress"]] = relationship(
        "UserLessonProgress", back_populates="lesson"
    )


class UserSavedCourse(LearningBase):
    __tablename__ = "user_saved_courses"
    __table_args__ = (
        Index("ix_user_saved_courses_user_course", "user_id", "course_id", unique=True),
        Index("ix_user_saved_courses_user_id", "user_id"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    user_id: Mapped[str] = mapped_column(String(255), nullable=False)
    course_id: Mapped[str] = mapped_column(
        ForeignKey("courses.id", ondelete="CASCADE"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    course: Mapped["Course"] = relationship("Course", back_populates="saved_by")


class UserCourseProgress(LearningBase):
    __tablename__ = "user_course_progress"
    __table_args__ = (
        Index(
            "ix_user_course_progress_user_course", "user_id", "course_id", unique=True
        ),
        Index("ix_user_course_progress_user_status", "user_id", "status"),
        CheckConstraint(
            "completion_percentage >= 0.0 AND completion_percentage <= 100.0",
            name="ck_user_course_progress_percentage",
        ),
        CheckConstraint(
            "status IN ('not_started', 'in_progress', 'completed')",
            name="ck_user_course_progress_status",
        ),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    user_id: Mapped[str] = mapped_column(String(255), nullable=False)
    course_id: Mapped[str] = mapped_column(
        ForeignKey("courses.id", ondelete="RESTRICT"),
        nullable=False,
    )
    enrollment_date: Mapped[date] = mapped_column(Date, nullable=False)
    last_accessed: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    completion_percentage: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="not_started"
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

    course: Mapped["Course"] = relationship(
        "Course", back_populates="user_progress"
    )


class UserLessonProgress(LearningBase):
    __tablename__ = "user_lesson_progress"
    __table_args__ = (
        Index(
            "ix_user_lesson_progress_user_lesson", "user_id", "lesson_id", unique=True
        ),
        Index("ix_user_lesson_progress_user_completed", "user_id", "completed"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    user_id: Mapped[str] = mapped_column(String(255), nullable=False)
    lesson_id: Mapped[str] = mapped_column(
        ForeignKey("lessons.id", ondelete="RESTRICT"),
        nullable=False,
    )
    completed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    completion_date: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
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

    lesson: Mapped["Lesson"] = relationship(
        "Lesson", back_populates="user_progress"
    )


class UserRevisionItem(LearningBase):
    __tablename__ = "user_revision_items"
    __table_args__ = (
        Index("ix_user_revision_items_user_lesson", "user_id", "lesson_id", unique=True),
        Index("ix_user_revision_items_user_course", "user_id", "course_id"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    user_id: Mapped[str] = mapped_column(String(255), nullable=False)
    course_id: Mapped[str] = mapped_column(
        ForeignKey("courses.id", ondelete="CASCADE"),
        nullable=False,
    )
    lesson_id: Mapped[str] = mapped_column(
        ForeignKey("lessons.id", ondelete="CASCADE"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        nullable=False,
    )

    course: Mapped["Course"] = relationship("Course")
    lesson: Mapped["Lesson"] = relationship("Lesson")


LearningOutboxEvent, LearningInboxEvent = make_outbox_inbox_models(LearningBase)
