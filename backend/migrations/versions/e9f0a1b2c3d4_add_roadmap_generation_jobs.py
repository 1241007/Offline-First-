"""Add durable roadmap_generation_jobs table for resumable REST roadmap generation

Revision ID: e9f0a1b2c3d4
Revises: d8e9f0a1b2c3
Create Date: 2026-12-04 19:20:00.000000

"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "e9f0a1b2c3d4"
down_revision: Union[str, None] = "d8e9f0a1b2c3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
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
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("is_retryable", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("roadmap_id", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["roadmap_id"], ["roadmaps.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["session_id"], ["roadmap_assessment_sessions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "user_id",
            "session_id",
            "idempotency_key",
            name="uq_roadmap_gen_job_user_session_idem",
        ),
    )
    op.create_index(
        "ix_roadmap_gen_jobs_status_lease",
        "roadmap_generation_jobs",
        ["status", "lease_expires_at"],
        unique=False,
    )
    op.create_index(
        "ix_roadmap_gen_jobs_user_session",
        "roadmap_generation_jobs",
        ["user_id", "session_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_roadmap_gen_jobs_user_session", table_name="roadmap_generation_jobs")
    op.drop_index("ix_roadmap_gen_jobs_status_lease", table_name="roadmap_generation_jobs")
    op.drop_table("roadmap_generation_jobs")
