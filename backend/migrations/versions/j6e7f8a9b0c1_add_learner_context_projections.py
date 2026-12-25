"""add_learner_context_projections

Revision ID: j6e7f8a9b0c1
Revises: i5d6e7f8a9b0
Create Date: 2026-12-24 22:00:00.000000

Adds AI-owned `learner_context_projections` table and grants runtime DML
privileges to `edunova_ai_runtime` on PostgreSQL.
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import text

revision: str = "j6e7f8a9b0c1"
down_revision: Union[str, None] = "i5d6e7f8a9b0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    op.create_table(
        "learner_context_projections",
        sa.Column("user_id", sa.String(length=36), nullable=False),
        sa.Column(
            "context_version",
            sa.Integer(),
            nullable=False,
            server_default="1",
        ),
        sa.Column(
            "education_mode",
            sa.String(length=20),
            nullable=False,
            server_default="general",
        ),
        sa.Column("board", sa.String(length=50), nullable=True),
        sa.Column("class_grade", sa.String(length=20), nullable=True),
        sa.Column("subject", sa.String(length=100), nullable=True),
        sa.Column(
            "preferred_language",
            sa.String(length=20),
            nullable=False,
            server_default="en",
        ),
        sa.Column(
            "account_status",
            sa.String(length=20),
            nullable=False,
            server_default="active",
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("user_id"),
    )
    op.create_index(
        "ix_learner_ctx_proj_account_status",
        "learner_context_projections",
        ["account_status"],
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
                        ON TABLE learner_context_projections
                        TO edunova_ai_runtime;
                    END IF;
                END $$;
                """
            )
        )


def downgrade() -> None:
    op.drop_index(
        "ix_learner_ctx_proj_account_status",
        table_name="learner_context_projections",
    )
    op.drop_table("learner_context_projections")
