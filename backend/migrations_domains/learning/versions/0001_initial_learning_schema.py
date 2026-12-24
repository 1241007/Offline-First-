"""initial_learning_schema

Revision ID: learning_0001
Revises:
Create Date: 2026-12-24 15:35:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import text
from sqlalchemy.dialects import postgresql

revision: str = "learning_0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "user_profiles",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=255), nullable=False),
        sa.Column("full_name", sa.String(length=255), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("mobile", sa.String(length=50), nullable=True),
        sa.Column("interests", sa.Text(), nullable=True),
        sa.Column("level", sa.String(length=100), nullable=False),
        sa.Column("education_mode", sa.String(length=20), nullable=False, server_default="general"),
        sa.Column("board", sa.String(length=50), nullable=True),
        sa.Column("class_grade", sa.String(length=20), nullable=True),
        sa.Column("subject", sa.String(length=100), nullable=True),
        sa.Column("preferred_language", sa.String(length=20), nullable=True, server_default="en"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("education_mode IN ('school', 'general')", name="ck_user_profiles_education_mode"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("email"),
        sa.UniqueConstraint("user_id"),
    )

    op.create_table(
        "course_categories",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("slug", sa.String(length=100), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("display_order", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
        sa.UniqueConstraint("slug", name="uq_course_categories_slug"),
    )
    op.create_index("ix_course_categories_display_order", "course_categories", ["display_order"], unique=False)

    op.create_table(
        "courses",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("category_id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("slug", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("icon", sa.String(length=100), nullable=False),
        sa.Column("level", sa.String(length=50), nullable=False),
        sa.Column("duration_hours", sa.Integer(), nullable=True),
        sa.Column("accent_color", sa.String(length=50), nullable=False, server_default="primary"),
        sa.Column(
            "prerequisites",
            postgresql.JSONB(astext_type=sa.Text()).with_variant(sa.JSON(), "sqlite"),
            nullable=False,
            server_default="[]",
        ),
        sa.Column("is_featured", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="active"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("level IN ('Beginner', 'Intermediate', 'Advanced')", name="ck_courses_level"),
        sa.CheckConstraint("status IN ('active', 'archived', 'draft')", name="ck_courses_status"),
        sa.ForeignKeyConstraint(["category_id"], ["course_categories.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("slug"),
    )
    op.create_index("ix_courses_category_id", "courses", ["category_id"], unique=False)
    op.create_index("ix_courses_status_featured", "courses", ["status", "is_featured"], unique=False)

    op.create_table(
        "course_modules",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("course_id", sa.String(length=36), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("display_order", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("display_order >= 0", name="ck_course_modules_display_order"),
        sa.ForeignKeyConstraint(["course_id"], ["courses.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_course_modules_course_display", "course_modules", ["course_id", "display_order"], unique=False)

    op.create_table(
        "lessons",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("module_id", sa.String(length=36), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("content_type", sa.String(length=50), nullable=False),
        sa.Column("duration_minutes", sa.Integer(), nullable=True),
        sa.Column("display_order", sa.Integer(), nullable=False),
        sa.Column("resource_url", sa.Text(), nullable=True),
        sa.Column("resource_provider", sa.String(length=100), nullable=True),
        sa.Column("video_url", sa.Text(), nullable=True),
        sa.Column("video_provider", sa.String(length=100), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("content_type IN ('video', 'article', 'quiz', 'exercise', 'project')", name="ck_lessons_content_type"),
        sa.CheckConstraint("display_order >= 0", name="ck_lessons_display_order"),
        sa.ForeignKeyConstraint(["module_id"], ["course_modules.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_lessons_module_display", "lessons", ["module_id", "display_order"], unique=False)

    op.create_table(
        "user_saved_courses",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=255), nullable=False),
        sa.Column("course_id", sa.String(length=36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["course_id"], ["courses.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_user_saved_courses_user_course", "user_saved_courses", ["user_id", "course_id"], unique=True)
    op.create_index("ix_user_saved_courses_user_id", "user_saved_courses", ["user_id"], unique=False)

    op.create_table(
        "user_course_progress",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=255), nullable=False),
        sa.Column("course_id", sa.String(length=36), nullable=False),
        sa.Column("enrollment_date", sa.Date(), nullable=False),
        sa.Column("last_accessed", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completion_percentage", sa.Float(), nullable=False, server_default="0.0"),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="not_started"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("status IN ('not_started', 'in_progress', 'completed')", name="ck_user_course_progress_status"),
        sa.CheckConstraint("completion_percentage >= 0.0 AND completion_percentage <= 100.0", name="ck_user_course_progress_percentage"),
        sa.ForeignKeyConstraint(["course_id"], ["courses.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_user_course_progress_user_course", "user_course_progress", ["user_id", "course_id"], unique=True)
    op.create_index("ix_user_course_progress_user_status", "user_course_progress", ["user_id", "status"], unique=False)

    op.create_table(
        "user_lesson_progress",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=255), nullable=False),
        sa.Column("lesson_id", sa.String(length=36), nullable=False),
        sa.Column("completed", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("completion_date", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["lesson_id"], ["lessons.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_user_lesson_progress_user_completed", "user_lesson_progress", ["user_id", "completed"], unique=False)
    op.create_index("ix_user_lesson_progress_user_lesson", "user_lesson_progress", ["user_id", "lesson_id"], unique=True)

    op.create_table(
        "user_revision_items",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=255), nullable=False),
        sa.Column("course_id", sa.String(length=36), nullable=False),
        sa.Column("lesson_id", sa.String(length=36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["course_id"], ["courses.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["lesson_id"], ["lessons.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_user_revision_items_user_lesson", "user_revision_items", ["user_id", "lesson_id"], unique=True)
    op.create_index("ix_user_revision_items_user_course", "user_revision_items", ["user_id", "course_id"], unique=False)

    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.execute(
            text(
                """
                DO $$
                BEGIN
                    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'edunova_learning_runtime') THEN
                        GRANT SELECT, INSERT, UPDATE, DELETE
                        ON TABLE user_profiles, course_categories, courses, course_modules,
                                 lessons, user_saved_courses, user_course_progress,
                                 user_lesson_progress, user_revision_items
                        TO edunova_learning_runtime;
                    END IF;
                END $$;
                """
            )
        )


def downgrade() -> None:
    op.drop_index("ix_user_revision_items_user_course", table_name="user_revision_items")
    op.drop_index("ix_user_revision_items_user_lesson", table_name="user_revision_items")
    op.drop_table("user_revision_items")

    op.drop_index("ix_user_lesson_progress_user_lesson", table_name="user_lesson_progress")
    op.drop_index("ix_user_lesson_progress_user_completed", table_name="user_lesson_progress")
    op.drop_table("user_lesson_progress")

    op.drop_index("ix_user_course_progress_user_status", table_name="user_course_progress")
    op.drop_index("ix_user_course_progress_user_course", table_name="user_course_progress")
    op.drop_table("user_course_progress")

    op.drop_index("ix_user_saved_courses_user_id", table_name="user_saved_courses")
    op.drop_index("ix_user_saved_courses_user_course", table_name="user_saved_courses")
    op.drop_table("user_saved_courses")

    op.drop_index("ix_lessons_module_display", table_name="lessons")
    op.drop_table("lessons")

    op.drop_index("ix_course_modules_course_display", table_name="course_modules")
    op.drop_table("course_modules")

    op.drop_index("ix_courses_status_featured", table_name="courses")
    op.drop_index("ix_courses_category_id", table_name="courses")
    op.drop_table("courses")

    op.drop_index("ix_course_categories_display_order", table_name="course_categories")
    op.drop_table("course_categories")

    op.drop_table("user_profiles")
