"""partition_syllabus_chunks_and_provider_safe_rls

Revision ID: ai_0002
Revises: ai_0001
Create Date: 2026-12-24 15:36:00.000000

Converts `syllabus_chunks` into LIST-partitioned table by `class_grade` (9..12) with
`syllabus_chunk_id_registry`, and applies provider-safe RLS lockdown + explicit
`edunova_ai_runtime` policies across documents, parent, partitions, and registry.
"""

from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "ai_0002"
down_revision: Union[str, None] = "ai_0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_SYLLABUS_PROTECTED_TABLES = (
    "syllabus_documents",
    "syllabus_chunks",
    "syllabus_chunks_class_9",
    "syllabus_chunks_class_10",
    "syllabus_chunks_class_11",
    "syllabus_chunks_class_12",
    "syllabus_chunk_id_registry",
)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        op.execute(
            "CREATE INDEX IF NOT EXISTS idx_sc_board_class_subject "
            "ON syllabus_chunks (board, class_grade, subject)"
        )
        op.execute(
            "CREATE INDEX IF NOT EXISTS idx_sc_document_id "
            "ON syllabus_chunks (document_id)"
        )
        return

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

    relkind = bind.execute(
        text("SELECT relkind FROM pg_class WHERE relname = 'syllabus_chunks' AND relnamespace = 'public'::regnamespace")
    ).scalar()

    if relkind != "p":
        bind.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS syllabus_chunk_id_registry (
                    id VARCHAR(36) PRIMARY KEY,
                    class_grade VARCHAR(20) NOT NULL
                )
                """
            )
        )
        bind.execute(
            text(
                """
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
                """
            )
        )
        for cg in ("9", "10", "11", "12"):
            bind.execute(
                text(
                    f"CREATE TABLE syllabus_chunks_class_{cg} "
                    f"PARTITION OF syllabus_chunks_partitioned FOR VALUES IN ('{cg}')"
                )
            )

        bind.execute(
            text(
                """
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
                """
            )
        )
        bind.execute(
            text(
                """
                INSERT INTO syllabus_chunk_id_registry (id, class_grade)
                SELECT id, class_grade FROM syllabus_chunks_partitioned
                ON CONFLICT (id) DO NOTHING
                """
            )
        )

        bind.execute(text("DROP TABLE syllabus_chunks"))
        bind.execute(text("ALTER TABLE syllabus_chunks_partitioned RENAME TO syllabus_chunks"))
        bind.execute(text("ALTER TABLE syllabus_chunks RENAME CONSTRAINT syllabus_chunks_part_pkey TO syllabus_chunks_pkey"))

        bind.execute(
            text(
                """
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
                """
            )
        )
        bind.execute(
            text(
                """
                CREATE TRIGGER trg_sync_syllabus_chunk_id_registry
                BEFORE INSERT OR UPDATE OR DELETE ON syllabus_chunks
                FOR EACH ROW EXECUTE FUNCTION sync_syllabus_chunk_id_registry();
                """
            )
        )

        bind.execute(text("CREATE INDEX idx_sc_board ON syllabus_chunks (board)"))
        bind.execute(text("CREATE INDEX idx_sc_class ON syllabus_chunks (class_grade)"))
        bind.execute(text("CREATE INDEX idx_sc_subject ON syllabus_chunks (subject)"))
        bind.execute(text("CREATE INDEX idx_sc_board_class_subject ON syllabus_chunks (board, class_grade, subject)"))
        bind.execute(text("CREATE INDEX idx_sc_hash ON syllabus_chunks (content_hash)"))
        bind.execute(text("CREATE INDEX idx_sc_document_id ON syllabus_chunks (document_id)"))
        bind.execute(
            text("CREATE INDEX idx_syllabus_chunks_fts ON syllabus_chunks USING gin (to_tsvector('english', content))")
        )

    # Provider-safe ACL lockdown + RLS + explicit non-owner edunova_ai_runtime policies
    for tbl in _SYLLABUS_PROTECTED_TABLES:
        bind.execute(text(f"REVOKE ALL ON TABLE {tbl} FROM PUBLIC"))
        bind.execute(
            text(
                f"""
                DO $$
                BEGIN
                    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
                        REVOKE ALL ON TABLE {tbl} FROM anon;
                    END IF;
                    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
                        REVOKE ALL ON TABLE {tbl} FROM authenticated;
                    END IF;
                    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'service_role') THEN
                        GRANT ALL ON TABLE {tbl} TO service_role;
                    END IF;
                    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'postgres') THEN
                        GRANT ALL ON TABLE {tbl} TO postgres;
                    END IF;
                END $$;
                """
            )
        )
        bind.execute(text(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY"))
        bind.execute(
            text(
                f"""
                DO $$
                BEGIN
                    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'edunova_ai_runtime') THEN
                        GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE {tbl} TO edunova_ai_runtime;
                        DROP POLICY IF EXISTS edunova_ai_runtime_all_{tbl} ON {tbl};
                        CREATE POLICY edunova_ai_runtime_all_{tbl}
                        ON {tbl}
                        FOR ALL
                        TO edunova_ai_runtime
                        USING (true)
                        WITH CHECK (true);
                    END IF;
                END $$;
                """
            )
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        op.execute("DROP INDEX IF EXISTS idx_sc_document_id")
        op.execute("DROP INDEX IF EXISTS idx_sc_board_class_subject")
        return

    for tbl in _SYLLABUS_PROTECTED_TABLES:
        bind.execute(text(f"DROP POLICY IF EXISTS edunova_ai_runtime_all_{tbl} ON {tbl}"))

    bind.execute(
        text(
            """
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
            """
        )
    )
    bind.execute(
        text(
            """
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
            """
        )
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
    bind.execute(
        text("CREATE INDEX idx_syllabus_chunks_fts ON syllabus_chunks USING gin (to_tsvector('english', content))")
    )
    bind.execute(text("ALTER TABLE syllabus_documents DISABLE ROW LEVEL SECURITY"))
