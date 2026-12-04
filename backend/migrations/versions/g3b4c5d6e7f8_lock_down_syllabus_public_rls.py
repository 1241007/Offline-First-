"""lock_down_syllabus_public_rls

Revision ID: g3b4c5d6e7f8
Revises: f2a3b4c5d6e7
Create Date: 2026-12-04 21:36:00.000000

Revokes direct SELECT/write privileges and removes permissive public RLS policies
on `syllabus_chunks` and `syllabus_documents` for `anon` and `authenticated` roles
so copyright-gated NCERT records cannot be read via direct SQL or Supabase REST API,
while preserving `postgres` and `service_role` backend access.
"""

from typing import Sequence, Union
from alembic import op
from sqlalchemy import text


revision: str = "g3b4c5d6e7f8"
down_revision: Union[str, None] = "f2a3b4c5d6e7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    # 1. Remove permissive public SELECT policies on syllabus_chunks and syllabus_documents
    bind.execute(text('DROP POLICY IF EXISTS "Allow public read-only access on syllabus_chunks" ON syllabus_chunks'))
    bind.execute(text('DROP POLICY IF EXISTS "Allow public read-only access on syllabus_documents" ON syllabus_documents'))

    # 2. Revoke all direct privileges from PUBLIC, anon, and authenticated across parent, documents, partitions, registry, and backups
    protected_tables = (
        "syllabus_documents",
        "syllabus_chunks",
        "syllabus_chunks_class_9",
        "syllabus_chunks_class_10",
        "syllabus_chunks_class_11",
        "syllabus_chunks_class_12",
        "syllabus_chunk_id_registry",
        "syllabus_chunks_legacy_backup",
        "syllabus_chunks_backup_pre_partition",
    )
    for tbl in protected_tables:
        bind.execute(text(f"REVOKE ALL ON TABLE {tbl} FROM PUBLIC, anon, authenticated"))
        bind.execute(text(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY"))

    # 3. Preserve backend access for postgres and service_role
    for tbl in (
        "syllabus_documents",
        "syllabus_chunks",
        "syllabus_chunks_class_9",
        "syllabus_chunks_class_10",
        "syllabus_chunks_class_11",
        "syllabus_chunks_class_12",
        "syllabus_chunk_id_registry",
    ):
        bind.execute(text(f"GRANT ALL ON TABLE {tbl} TO postgres, service_role"))


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    bind.execute(text("GRANT SELECT ON TABLE syllabus_chunks TO anon, authenticated"))
    bind.execute(text("GRANT SELECT ON TABLE syllabus_documents TO anon, authenticated"))
    bind.execute(
        text("""
            CREATE POLICY "Allow public read-only access on syllabus_chunks"
            ON syllabus_chunks FOR SELECT TO anon, authenticated USING (true)
        """)
    )
    bind.execute(
        text("""
            CREATE POLICY "Allow public read-only access on syllabus_documents"
            ON syllabus_documents FOR SELECT TO anon, authenticated USING (true)
        """)
    )
