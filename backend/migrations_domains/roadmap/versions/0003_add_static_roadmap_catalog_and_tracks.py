"""add_static_roadmap_catalog_and_tracks

Revision ID: roadmap_0003
Revises: roadmap_0002
Create Date: 2026-12-26 14:00:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy import text
from sqlalchemy.dialects import postgresql

revision: str = "roadmap_0003"
down_revision: Union[str, None] = "roadmap_0002"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    json_type = postgresql.JSONB(astext_type=sa.Text()).with_variant(sa.JSON(), "sqlite")

    op.create_table(
        "static_roadmap_catalog",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("role_based_courses", json_type, nullable=False),
        sa.Column("skill_based_courses", json_type, nullable=False),
        sa.Column("learning_paths", json_type, nullable=False),
        sa.Column("lesson_packs", json_type, nullable=False),
        sa.Column("projects", json_type, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "static_roadmap_tracks",
        sa.Column("slug", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("category", sa.String(length=64), nullable=False),
        sa.Column("visual_nodes", json_type, nullable=False),
        sa.Column("staging_modules", json_type, nullable=False),
        sa.Column("study_modules", json_type, nullable=False),
        sa.Column("webdev_nodes", json_type, nullable=False),
        sa.Column("faqs", json_type, nullable=False),
        sa.Column("projects", json_type, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("slug"),
    )

    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.execute(
            text(
                """
                DO $$
                BEGIN
                    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'edunova_roadmap_runtime') THEN
                        GRANT SELECT, INSERT, UPDATE, DELETE
                        ON TABLE static_roadmap_catalog, static_roadmap_tracks
                        TO edunova_roadmap_runtime;
                    END IF;
                END $$;
                """
            )
        )


def downgrade() -> None:
    op.drop_table("static_roadmap_tracks")
    op.drop_table("static_roadmap_catalog")
