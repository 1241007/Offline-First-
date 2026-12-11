"""add_roadmap_education_context_and_chat_idem

Revision ID: h4c5d6e7f8a9
Revises: g3b4c5d6e7f8
Create Date: 2026-12-11 10:00:00.000000

Adds:
  - Nullable education context columns on `roadmap_assessment_sessions`:
    app_mode, education_mode, board, class_grade, subject.
  - Nullable `context_snapshot` (JSONB/JSON) on `roadmap_generation_jobs`.
  - `chat_generation_requests` table + unique constraint and status/lease index.
"""

from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "h4c5d6e7f8a9"
down_revision: Union[str, None] = "g3b4c5d6e7f8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. Education context columns on roadmap_assessment_sessions
    op.add_column(
        "roadmap_assessment_sessions",
        sa.Column("app_mode", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "roadmap_assessment_sessions",
        sa.Column("education_mode", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "roadmap_assessment_sessions",
        sa.Column("board", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "roadmap_assessment_sessions",
        sa.Column("class_grade", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "roadmap_assessment_sessions",
        sa.Column("subject", sa.String(length=100), nullable=True),
    )

    # 2. Immutable context_snapshot on roadmap_generation_jobs
    op.add_column(
        "roadmap_generation_jobs",
        sa.Column(
            "context_snapshot",
            postgresql.JSONB(astext_type=sa.Text()).with_variant(sa.JSON(), "sqlite"),
            nullable=True,
        ),
    )

    # 3. Chat generation idempotency & lease table
    op.create_table(
        "chat_generation_requests",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column("conversation_id", sa.String(length=36), nullable=False),
        sa.Column("client_message_id", sa.String(length=128), nullable=False),
        sa.Column("user_message_id", sa.String(length=36), nullable=False),
        sa.Column("assistant_message_id", sa.String(length=36), nullable=False),
        sa.Column("request_fingerprint", sa.String(length=64), nullable=False),
        sa.Column(
            "status",
            sa.String(length=32),
            nullable=False,
            server_default="IN_PROGRESS",
        ),
        sa.Column("lease_owner", sa.String(length=128), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancel_requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="1"),
        sa.Column(
            "retryable",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
        sa.Column("progress_seq", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("partial_content", sa.Text(), nullable=True),
        sa.Column(
            "citations_payload",
            postgresql.JSONB(astext_type=sa.Text()).with_variant(sa.JSON(), "sqlite"),
            nullable=True,
        ),
        sa.Column(
            "response_metadata",
            postgresql.JSONB(astext_type=sa.Text()).with_variant(sa.JSON(), "sqlite"),
            nullable=True,
        ),
        sa.Column("error_detail", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "user_id",
            "conversation_id",
            "client_message_id",
            name="uq_chat_gen_user_conv_client_msg",
        ),
    )
    op.create_index(
        "ix_chat_gen_status_lease",
        "chat_generation_requests",
        ["status", "lease_expires_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_chat_gen_status_lease", table_name="chat_generation_requests")
    op.drop_table("chat_generation_requests")

    with op.batch_alter_table("roadmap_generation_jobs") as batch_op:
        batch_op.drop_column("context_snapshot")

    with op.batch_alter_table("roadmap_assessment_sessions") as batch_op:
        batch_op.drop_column("subject")
        batch_op.drop_column("class_grade")
        batch_op.drop_column("board")
        batch_op.drop_column("education_mode")
        batch_op.drop_column("app_mode")
