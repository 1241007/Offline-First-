"""add_ai_generation_jobs

Revision ID: k7f8a9b0c1d2
Revises: j6e7f8a9b0c1
Create Date: 2026-12-25 03:10:00.000000

Adds AI-owned `ai_generation_jobs` table and grants runtime DML privileges
to `edunova_ai_runtime` on PostgreSQL.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import text
from sqlalchemy.dialects import postgresql

revision: str = "k7f8a9b0c1d2"
down_revision: Union[str, None] = "j6e7f8a9b0c1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    op.create_table(
        "ai_generation_jobs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column(
            "requester_service",
            sa.String(length=50),
            nullable=False,
            server_default="roadmap",
        ),
        sa.Column("requester_user_id", sa.String(length=36), nullable=False),
        sa.Column("roadmap_job_id", sa.String(length=36), nullable=True),
        sa.Column("capability_id", sa.String(length=80), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column(
            "input_schema_version",
            sa.Integer(),
            nullable=False,
            server_default="1",
        ),
        sa.Column(
            "request_payload",
            sa.JSON().with_variant(
                postgresql.JSONB(astext_type=sa.Text()), "postgresql"
            ),
            nullable=False,
        ),
        sa.Column(
            "result_payload",
            sa.JSON().with_variant(
                postgresql.JSONB(astext_type=sa.Text()), "postgresql"
            ),
            nullable=True,
        ),
        sa.Column(
            "usage_metadata",
            sa.JSON().with_variant(
                postgresql.JSONB(astext_type=sa.Text()), "postgresql"
            ),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.String(length=30),
            nullable=False,
            server_default="QUEUED",
        ),
        sa.Column("max_tokens", sa.Integer(), nullable=True),
        sa.Column(
            "timeout_seconds",
            sa.Float(),
            nullable=False,
            server_default="45.0",
        ),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "requester_service",
            "idempotency_key",
            name="uq_ai_gen_jobs_req_svc_idem",
        ),
    )
    op.create_index(
        "ix_ai_gen_jobs_requester_user_id",
        "ai_generation_jobs",
        ["requester_user_id"],
        unique=False,
    )
    op.create_index(
        "ix_ai_gen_jobs_roadmap_job_id",
        "ai_generation_jobs",
        ["roadmap_job_id"],
        unique=False,
    )
    op.create_index(
        "ix_ai_gen_jobs_status_created",
        "ai_generation_jobs",
        ["status", "created_at"],
        unique=False,
    )

    if bind.dialect.name == "postgresql":
        bind.execute(
            text(
                """
                DO $$
                BEGIN
                    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'edunova_ai_runtime') THEN
                        GRANT SELECT, INSERT, UPDATE, DELETE
                        ON TABLE ai_generation_jobs
                        TO edunova_ai_runtime;
                    END IF;
                END $$;
                """
            )
        )


def downgrade() -> None:
    op.drop_index("ix_ai_gen_jobs_status_created", table_name="ai_generation_jobs")
    op.drop_index("ix_ai_gen_jobs_roadmap_job_id", table_name="ai_generation_jobs")
    op.drop_index(
        "ix_ai_gen_jobs_requester_user_id", table_name="ai_generation_jobs"
    )
    op.drop_table("ai_generation_jobs")
