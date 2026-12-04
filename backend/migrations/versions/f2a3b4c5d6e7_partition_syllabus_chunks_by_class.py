"""partition_syllabus_chunks_by_class

Revision ID: f2a3b4c5d6e7
Revises: e9f0a1b2c3d4
Create Date: 2026-12-04 20:05:00.000000

Converts `syllabus_chunks` into a PostgreSQL LIST-partitioned table on `class_grade`
with four physical partitions (Class 9, 10, 11, 12), backed by a trigger-maintained
`syllabus_chunk_id_registry` preserving global `id` uniqueness, strict ACL/RLS
isolation on physical partitions, and deterministic `(class_grade, document_id, chunk_index)`
identity.
"""

from typing import Sequence, Union
from alembic import op
from sqlalchemy import text


revision: str = "f2a3b4c5d6e7"
down_revision: Union[str, None] = "e9f0a1b2c3d4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        # SQLite path for local unit/migration-lifecycle tests
        op.execute(
            "CREATE INDEX IF NOT EXISTS idx_sc_board_class_subject "
            "ON syllabus_chunks (board, class_grade, subject)"
        )
        op.execute(
            "CREATE INDEX IF NOT EXISTS idx_sc_document_id "
            "ON syllabus_chunks (document_id)"
        )
        return

    # 1. Pre-flight check: ensure all rows belong to Classes 9, 10, 11, 12
    invalid_classes = bind.execute(
        text(
            "SELECT DISTINCT class_grade FROM syllabus_chunks "
            "WHERE class_grade NOT IN ('9', '10', '11', '12')"
        )
    ).fetchall()
    if invalid_classes:
        raise RuntimeError(
            f"Cannot partition syllabus_chunks; unsupported class_grade values: {invalid_classes}"
        )

    # 2. Resolve existing (document_id, chunk_index) collisions deterministically without data loss
    bind.execute(
        text("""
            WITH ordered AS (
                SELECT id, ROW_NUMBER() OVER (ORDER BY chunk_index, created_at, id) - 1 AS new_idx
                FROM syllabus_chunks
                WHERE document_id = '605aa141-8e79-4ba6-8bc8-ba8b1045eed8'
            )
            UPDATE syllabus_chunks sc
            SET chunk_index = ordered.new_idx
            FROM ordered
            WHERE sc.id = ordered.id
        """)
    )
    bind.execute(
        text("""
            UPDATE syllabus_documents
            SET chunk_count = (
                SELECT count(*) FROM syllabus_chunks WHERE document_id = '605aa141-8e79-4ba6-8bc8-ba8b1045eed8'
            )
            WHERE id = '605aa141-8e79-4ba6-8bc8-ba8b1045eed8'
        """)
    )

    dup_idx = bind.execute(
        text("""
            SELECT class_grade, document_id, chunk_index, count(*)
            FROM syllabus_chunks
            GROUP BY class_grade, document_id, chunk_index
            HAVING count(*) > 1
        """)
    ).fetchall()
    if dup_idx:
        raise RuntimeError(f"Unresolved (class_grade, document_id, chunk_index) collisions: {dup_idx}")

    # 3. Create in-DB pre-partition backup table (locked down from anon/authenticated)
    bind.execute(text("DROP TABLE IF EXISTS syllabus_chunks_backup_pre_partition"))
    bind.execute(text("CREATE TABLE syllabus_chunks_backup_pre_partition AS TABLE syllabus_chunks"))
    bind.execute(text("REVOKE ALL ON TABLE syllabus_chunks_backup_pre_partition FROM PUBLIC, anon, authenticated"))
    bind.execute(text("ALTER TABLE syllabus_chunks_backup_pre_partition ENABLE ROW LEVEL SECURITY"))

    orig_count = bind.execute(text("SELECT count(*) FROM syllabus_chunks")).scalar()
    bak_count = bind.execute(text("SELECT count(*) FROM syllabus_chunks_backup_pre_partition")).scalar()
    if orig_count != bak_count:
        raise RuntimeError(f"Backup count mismatch: orig={orig_count}, backup={bak_count}")

    # 4. Registry & Partition Initialization Sequence:
    #    (a) Create empty global ID registry
    bind.execute(
        text("""
            CREATE TABLE syllabus_chunk_id_registry (
                id VARCHAR(36) PRIMARY KEY,
                class_grade VARCHAR(20) NOT NULL
            )
        """)
    )
    bind.execute(text("REVOKE ALL ON TABLE syllabus_chunk_id_registry FROM PUBLIC, anon, authenticated"))
    bind.execute(text("ALTER TABLE syllabus_chunk_id_registry ENABLE ROW LEVEL SECURITY"))

    #    (b) Create partitioned parent table + 4 class partitions
    bind.execute(
        text("""
            CREATE TABLE syllabus_chunks_partitioned (
                id VARCHAR(36) NOT NULL,
                document_id VARCHAR(36) REFERENCES syllabus_documents(id) ON DELETE CASCADE,
                content TEXT NOT NULL,
                chunk_index INTEGER NOT NULL DEFAULT 0,
                board VARCHAR(50) NOT NULL,
                class_grade VARCHAR(20) NOT NULL,
                subject VARCHAR(100) NOT NULL,
                chapter VARCHAR(200),
                section VARCHAR(200),
                language VARCHAR(20) NOT NULL DEFAULT 'en',
                textbook_title VARCHAR(500),
                page_reference VARCHAR(50),
                source_id VARCHAR(36),
                corpus_version VARCHAR(50),
                content_hash VARCHAR(64),
                embedding_model VARCHAR(100) NOT NULL DEFAULT 'intfloat/multilingual-e5-small',
                embedding_version VARCHAR(50) NOT NULL DEFAULT '1.0',
                embedding vector(384),
                created_at TIMESTAMPTZ,
                updated_at TIMESTAMPTZ,
                CONSTRAINT syllabus_chunks_part_pkey PRIMARY KEY (class_grade, id),
                CONSTRAINT uq_sc_class_doc_chunk_idx UNIQUE (class_grade, document_id, chunk_index)
            ) PARTITION BY LIST (class_grade)
        """)
    )
    for cg in ("9", "10", "11", "12"):
        bind.execute(
            text(
                f"CREATE TABLE syllabus_chunks_class_{cg} "
                f"PARTITION OF syllabus_chunks_partitioned FOR VALUES IN ('{cg}')"
            )
        )

    #    (c) Copy existing chunks into partitioned table
    bind.execute(
        text("""
            INSERT INTO syllabus_chunks_partitioned (
                id, document_id, content, chunk_index, board, class_grade, subject,
                chapter, section, language, textbook_title, page_reference, source_id,
                corpus_version, content_hash, embedding_model, embedding_version,
                embedding, created_at, updated_at
            )
            SELECT
                id, document_id, content, chunk_index, board, class_grade, subject,
                chapter, section, language, textbook_title, page_reference, source_id,
                corpus_version, content_hash, embedding_model, embedding_version,
                embedding, created_at, updated_at
            FROM syllabus_chunks
        """)
    )

    #    (d) Populate registry from copied partitioned table
    bind.execute(
        text("""
            INSERT INTO syllabus_chunk_id_registry (id, class_grade)
            SELECT id, class_grade FROM syllabus_chunks_partitioned
        """)
    )

    #    (e) Verify exact 1:1 registry entry per chunk ID
    part_count = bind.execute(text("SELECT count(*) FROM syllabus_chunks_partitioned")).scalar()
    reg_count = bind.execute(text("SELECT count(*) FROM syllabus_chunk_id_registry")).scalar()
    missing_reg = bind.execute(
        text("""
            SELECT count(*)
            FROM syllabus_chunks_partitioned c
            LEFT JOIN syllabus_chunk_id_registry r
              ON r.id = c.id AND r.class_grade = c.class_grade
            WHERE r.id IS NULL
        """)
    ).scalar()
    if part_count != orig_count or reg_count != orig_count or missing_reg != 0:
        raise RuntimeError(
            f"Initialization mismatch: orig={orig_count}, part={part_count}, reg={reg_count}, missing={missing_reg}"
        )

    # 5. Atomic swap (preserving legacy table safely until post-migration validation)
    bind.execute(text("ALTER TABLE syllabus_chunks RENAME TO syllabus_chunks_legacy_backup"))
    bind.execute(text("ALTER TABLE syllabus_chunks_legacy_backup RENAME CONSTRAINT syllabus_chunks_pkey TO syllabus_chunks_legacy_pkey"))
    for old_idx in (
        "idx_sc_board",
        "idx_sc_class",
        "idx_sc_subject",
        "idx_sc_hash",
        "idx_syllabus_chunks_fts",
        "idx_syllabus_chunks_embedding",
    ):
        bind.execute(text(f"ALTER INDEX IF EXISTS {old_idx} RENAME TO {old_idx}_legacy"))
    bind.execute(text("REVOKE ALL ON TABLE syllabus_chunks_legacy_backup FROM PUBLIC, anon, authenticated"))
    bind.execute(text("ALTER TABLE syllabus_chunks_legacy_backup ENABLE ROW LEVEL SECURITY"))

    bind.execute(text("ALTER TABLE syllabus_chunks_partitioned RENAME TO syllabus_chunks"))
    bind.execute(text("ALTER TABLE syllabus_chunks RENAME CONSTRAINT syllabus_chunks_part_pkey TO syllabus_chunks_pkey"))

    #    (f) Install synchronization trigger ONLY AFTER initialization & swap
    bind.execute(
        text("""
            CREATE OR REPLACE FUNCTION sync_syllabus_chunk_id_registry()
            RETURNS TRIGGER AS $$
            BEGIN
                IF TG_OP = 'INSERT' THEN
                    INSERT INTO syllabus_chunk_id_registry (id, class_grade)
                    VALUES (NEW.id, NEW.class_grade);
                    RETURN NEW;
                ELSIF TG_OP = 'UPDATE' THEN
                    IF NEW.id <> OLD.id OR NEW.class_grade <> OLD.class_grade THEN
                        DELETE FROM syllabus_chunk_id_registry WHERE id = OLD.id;
                        INSERT INTO syllabus_chunk_id_registry (id, class_grade)
                        VALUES (NEW.id, NEW.class_grade);
                    END IF;
                    RETURN NEW;
                ELSIF TG_OP = 'DELETE' THEN
                    DELETE FROM syllabus_chunk_id_registry WHERE id = OLD.id;
                    RETURN OLD;
                END IF;
                RETURN NULL;
            END;
            $$ LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp;
        """)
    )
    bind.execute(
        text("""
            CREATE TRIGGER trg_sync_syllabus_chunk_id_registry
            BEFORE INSERT OR UPDATE OR DELETE ON syllabus_chunks
            FOR EACH ROW EXECUTE FUNCTION sync_syllabus_chunk_id_registry();
        """)
    )

    # 6. Recreate standard B-tree & GIN indexes on partitioned parent (propagated to all 4 partitions).
    #    Note: Exact vector scanning is retained over IVFFlat(lists=10) based on empirical recall/latency
    #    benchmarking for 44-254 rows per partition.
    bind.execute(text("CREATE INDEX idx_sc_board ON syllabus_chunks (board)"))
    bind.execute(text("CREATE INDEX idx_sc_class ON syllabus_chunks (class_grade)"))
    bind.execute(text("CREATE INDEX idx_sc_subject ON syllabus_chunks (subject)"))
    bind.execute(text("CREATE INDEX idx_sc_board_class_subject ON syllabus_chunks (board, class_grade, subject)"))
    bind.execute(text("CREATE INDEX idx_sc_hash ON syllabus_chunks (content_hash)"))
    bind.execute(text("CREATE INDEX idx_sc_document_id ON syllabus_chunks (document_id)"))
    bind.execute(text("CREATE INDEX idx_syllabus_chunks_fts ON syllabus_chunks USING gin (to_tsvector('english', content))"))

    # 7. ACLs & RLS: preserve read-only SELECT for anon/authenticated on parent `syllabus_chunks`
    #    without granting write/truncate/references/trigger to anon/authenticated, and prevent
    #    direct access to physical partitions.
    bind.execute(text("REVOKE ALL ON TABLE syllabus_chunks FROM PUBLIC, anon, authenticated"))
    bind.execute(text("GRANT SELECT ON TABLE syllabus_chunks TO anon, authenticated"))
    bind.execute(text("GRANT ALL ON TABLE syllabus_chunks TO postgres, service_role"))
    bind.execute(text("ALTER TABLE syllabus_chunks ENABLE ROW LEVEL SECURITY"))
    bind.execute(
        text("""
            CREATE POLICY "Allow public read-only access on syllabus_chunks"
            ON syllabus_chunks
            FOR SELECT
            TO anon, authenticated
            USING (true)
        """)
    )
    for cg in ("9", "10", "11", "12"):
        part_tbl = f"syllabus_chunks_class_{cg}"
        bind.execute(text(f"REVOKE ALL ON TABLE {part_tbl} FROM PUBLIC, anon, authenticated"))
        bind.execute(text(f"ALTER TABLE {part_tbl} ENABLE ROW LEVEL SECURITY"))


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        op.execute("DROP INDEX IF EXISTS idx_sc_document_id")
        op.execute("DROP INDEX IF EXISTS idx_sc_board_class_subject")
        return

    bind.execute(
        text("""
            CREATE TABLE syllabus_chunks_unpart (
                id VARCHAR(36) PRIMARY KEY,
                document_id VARCHAR(36) REFERENCES syllabus_documents(id) ON DELETE CASCADE,
                content TEXT NOT NULL,
                chunk_index INTEGER NOT NULL DEFAULT 0,
                board VARCHAR(50) NOT NULL,
                class_grade VARCHAR(20) NOT NULL,
                subject VARCHAR(100) NOT NULL,
                chapter VARCHAR(200),
                section VARCHAR(200),
                language VARCHAR(20) NOT NULL DEFAULT 'en',
                textbook_title VARCHAR(500),
                page_reference VARCHAR(50),
                source_id VARCHAR(36),
                corpus_version VARCHAR(50),
                content_hash VARCHAR(64),
                embedding_model VARCHAR(100) NOT NULL DEFAULT 'intfloat/multilingual-e5-small',
                embedding_version VARCHAR(50) NOT NULL DEFAULT '1.0',
                embedding vector(384),
                created_at TIMESTAMPTZ,
                updated_at TIMESTAMPTZ
            )
        """)
    )
    bind.execute(
        text("""
            INSERT INTO syllabus_chunks_unpart (
                id, document_id, content, chunk_index, board, class_grade, subject,
                chapter, section, language, textbook_title, page_reference, source_id,
                corpus_version, content_hash, embedding_model, embedding_version,
                embedding, created_at, updated_at
            )
            SELECT
                id, document_id, content, chunk_index, board, class_grade, subject,
                chapter, section, language, textbook_title, page_reference, source_id,
                corpus_version, content_hash, embedding_model, embedding_version,
                embedding, created_at, updated_at
            FROM syllabus_chunks
        """)
    )

    bind.execute(text("DROP TRIGGER IF EXISTS trg_sync_syllabus_chunk_id_registry ON syllabus_chunks"))
    bind.execute(text("DROP FUNCTION IF EXISTS sync_syllabus_chunk_id_registry()"))
    bind.execute(text("DROP TABLE syllabus_chunks CASCADE"))
    bind.execute(text("DROP TABLE IF EXISTS syllabus_chunk_id_registry"))
    bind.execute(text("ALTER TABLE syllabus_chunks_unpart RENAME TO syllabus_chunks"))
    bind.execute(text("CREATE INDEX idx_sc_board ON syllabus_chunks (board)"))
    bind.execute(text("CREATE INDEX idx_sc_class ON syllabus_chunks (class_grade)"))
    bind.execute(text("CREATE INDEX idx_sc_subject ON syllabus_chunks (subject)"))
    bind.execute(text("CREATE INDEX idx_sc_hash ON syllabus_chunks (content_hash)"))
    bind.execute(text("CREATE INDEX idx_syllabus_chunks_fts ON syllabus_chunks USING gin (to_tsvector('english', content))"))
    bind.execute(text("REVOKE ALL ON TABLE syllabus_chunks FROM PUBLIC, anon, authenticated"))
    bind.execute(text("GRANT SELECT ON TABLE syllabus_chunks TO anon, authenticated"))
    bind.execute(text("GRANT ALL ON TABLE syllabus_chunks TO postgres, service_role"))
    bind.execute(text("ALTER TABLE syllabus_chunks ENABLE ROW LEVEL SECURITY"))
    bind.execute(
        text("""
            CREATE POLICY "Allow public read-only access on syllabus_chunks"
            ON syllabus_chunks
            FOR SELECT
            TO anon, authenticated
            USING (true)
        """)
    )
