"""initial_roadmap_schema

Revision ID: roadmap_0001
Revises:
Create Date: 2026-12-24 15:35:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import text
from sqlalchemy.dialects import postgresql

revision: str = "roadmap_0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "roadmaps",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("slug", sa.String(length=255), nullable=False),
        sa.Column("category", sa.String(length=100), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("level", sa.String(length=50), nullable=False),
        sa.Column("duration", sa.String(length=100), nullable=False),
        sa.Column("icon", sa.String(length=100), nullable=False),
        sa.Column("accent_theme", sa.String(length=50), nullable=False, server_default="primary"),
        sa.Column("is_system", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("user_id", sa.String(length=255), nullable=True),
        sa.Column(
            "structure",
            postgresql.JSONB(astext_type=sa.Text()).with_variant(sa.JSON(), "sqlite"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("level IN ('Beginner', 'Intermediate', 'Advanced', 'All Levels')", name="ck_roadmaps_level"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("slug"),
    )
    op.create_index("ix_roadmaps_system_category", "roadmaps", ["is_system", "category"], unique=False)
    op.create_index("ix_roadmaps_user_id", "roadmaps", ["user_id"], unique=False, postgresql_where="user_id IS NOT NULL")

    op.create_table(
        "roadmap_items",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("roadmap_id", sa.String(length=36), nullable=False),
        sa.Column("course_id", sa.String(length=36), nullable=True),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "skills",
            postgresql.JSONB(astext_type=sa.Text()).with_variant(sa.JSON(), "sqlite"),
            nullable=True,
        ),
        sa.Column("duration", sa.String(length=100), nullable=True),
        sa.Column("display_order", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("display_order >= 0", name="ck_roadmap_items_display_order"),
        sa.ForeignKeyConstraint(["roadmap_id"], ["roadmaps.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_roadmap_items_course_id", "roadmap_items", ["course_id"], unique=False, postgresql_where="course_id IS NOT NULL")
    op.create_index("ix_roadmap_items_roadmap_display", "roadmap_items", ["roadmap_id", "display_order"], unique=False)

    op.create_table(
        "user_saved_roadmaps",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=255), nullable=False),
        sa.Column("roadmap_id", sa.String(length=36), nullable=False),
        sa.Column("roadmap_type", sa.String(length=50), server_default="system", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["roadmap_id"], ["roadmaps.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_user_saved_roadmaps_user_roadmap", "user_saved_roadmaps", ["user_id", "roadmap_id"], unique=True)
    op.create_index("ix_user_saved_roadmaps_user_id", "user_saved_roadmaps", ["user_id"], unique=False)

    op.create_table(
        "roadmap_assessment_sessions",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=255), nullable=False),
        sa.Column("state", sa.String(length=50), nullable=False, server_default="INITIALIZING"),
        sa.Column("domain", sa.String(length=100), nullable=True, server_default="Python"),
        sa.Column("app_mode", sa.String(length=32), nullable=True),
        sa.Column("education_mode", sa.String(length=32), nullable=True),
        sa.Column("board", sa.String(length=64), nullable=True),
        sa.Column("class_grade", sa.String(length=32), nullable=True),
        sa.Column("subject", sa.String(length=100), nullable=True),
        sa.Column("goal", sa.String(length=255), nullable=True),
        sa.Column("target_level", sa.String(length=50), nullable=True),
        sa.Column("target_timeline", sa.String(length=100), nullable=True),
        sa.Column("weekly_hours", sa.Float(), nullable=True),
        sa.Column(
            "collected_profile",
            postgresql.JSONB(astext_type=sa.Text()).with_variant(sa.JSON(), "sqlite"),
            nullable=True,
        ),
        sa.Column(
            "messages",
            postgresql.JSONB(astext_type=sa.Text()).with_variant(sa.JSON(), "sqlite"),
            nullable=True,
        ),
        sa.Column(
            "pending_quiz",
            postgresql.JSONB(astext_type=sa.Text()).with_variant(sa.JSON(), "sqlite"),
            nullable=True,
        ),
        sa.Column("roadmap_id", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["roadmap_id"], ["roadmaps.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_roadmap_assessments_user_id", "roadmap_assessment_sessions", ["user_id"], unique=False)
    op.create_index("ix_roadmap_assessments_user_state", "roadmap_assessment_sessions", ["user_id", "state"], unique=False)

    op.create_table(
        "roadmap_generation_jobs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=255), nullable=False),
        sa.Column("session_id", sa.String(length=36), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="QUEUED"),
        sa.Column("stage", sa.String(length=64), nullable=False, server_default="ANALYZING_CONTEXT"),
        sa.Column(
            "stage_label",
            sa.String(length=255),
            nullable=False,
            server_default="Queued for personalized roadmap generation",
        ),
        sa.Column("progress_pct", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("worker_id", sa.String(length=128), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("checkpoint_stage", sa.String(length=64), nullable=True),
        sa.Column(
            "checkpoint_data",
            postgresql.JSONB(astext_type=sa.Text()).with_variant(sa.JSON(), "sqlite"),
            nullable=True,
        ),
        sa.Column(
            "context_snapshot",
            postgresql.JSONB(astext_type=sa.Text()).with_variant(sa.JSON(), "sqlite"),
            nullable=True,
        ),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("is_retryable", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("roadmap_id", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["roadmap_id"], ["roadmaps.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["session_id"], ["roadmap_assessment_sessions.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "user_id",
            "session_id",
            "idempotency_key",
            name="uq_roadmap_gen_job_user_session_idem",
        ),
    )
    op.create_index("ix_roadmap_gen_jobs_status_lease", "roadmap_generation_jobs", ["status", "lease_expires_at"], unique=False)
    op.create_index("ix_roadmap_gen_jobs_user_session", "roadmap_generation_jobs", ["user_id", "session_id"], unique=False)

    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.execute(
            text(
                """
                DO $$
                BEGIN
                    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'edunova_roadmap_runtime') THEN
                        GRANT SELECT, INSERT, UPDATE, DELETE
                        ON TABLE roadmaps, roadmap_items, user_saved_roadmaps,
                                 roadmap_assessment_sessions, roadmap_generation_jobs
                        TO edunova_roadmap_runtime;
                    END IF;
                END $$;
                """
            )
        )


def downgrade() -> None:
    op.drop_index("ix_roadmap_gen_jobs_user_session", table_name="roadmap_generation_jobs")
    op.drop_index("ix_roadmap_gen_jobs_status_lease", table_name="roadmap_generation_jobs")
    op.drop_table("roadmap_generation_jobs")

    op.drop_index("ix_roadmap_assessments_user_state", table_name="roadmap_assessment_sessions")
    op.drop_index("ix_roadmap_assessments_user_id", table_name="roadmap_assessment_sessions")
    op.drop_table("roadmap_assessment_sessions")

    op.drop_index("ix_user_saved_roadmaps_user_id", table_name="user_saved_roadmaps")
    op.drop_index("ix_user_saved_roadmaps_user_roadmap", table_name="user_saved_roadmaps")
    op.drop_table("user_saved_roadmaps")

    op.drop_index("ix_roadmap_items_roadmap_display", table_name="roadmap_items")
    op.drop_index("ix_roadmap_items_course_id", table_name="roadmap_items", postgresql_where="course_id IS NOT NULL")
    op.drop_table("roadmap_items")

    op.drop_index("ix_roadmaps_user_id", table_name="roadmaps", postgresql_where="user_id IS NOT NULL")
    op.drop_index("ix_roadmaps_system_category", table_name="roadmaps")
    op.drop_table("roadmaps")
