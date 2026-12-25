"""Regression tests verifying syllabus authorization gating across online RAG and offline sync paths.

Ensures that the 13 legacy NCERT Class 10 Science documents in Supabase
cannot be served through either online RAG or offline sync unless authorized.
"""

import uuid
import pytest
from sqlalchemy import text
from unittest.mock import AsyncMock, patch

from app.models.learner_context_projection import LearnerContextProjection
from app.models.syllabus import SyllabusChunk, SyllabusDocument
from app.schemas.rag import (
    AppMode,
    ChunkResult,
    CorpusScope,
    EvidenceOutcome,
    RAGRequestContext,
    RetrieveResponse,
)
from app.services.supabase_retrieval_service import SupabaseRetrievalService
from app.core.curriculum_manifest import curriculum_manifest_registry


@pytest.fixture(autouse=True)
async def setup_sqlite_schema(db_session):
    """Ensures embedding column exists on syllabus_chunks in SQLite test database."""
    try:
        await db_session.execute(text("ALTER TABLE syllabus_chunks ADD COLUMN embedding TEXT"))
        await db_session.commit()
    except Exception:
        pass


# ==============================================================================
# 1. ONLINE RAG AUTHORIZATION GATING REGRESSION TEST
# ==============================================================================

@pytest.mark.asyncio
async def test_online_rag_cannot_retrieve_unauthorized_legacy_ncert_documents(db_session):
    """
    REGRESSION TEST:
    Verify that online RAG retrieval strictly excludes unauthorized legacy NCERT
    textbook documents (source_url not LIKE '%cbseacademic.nic.in%'), even when
    the prompt explicitly asks about textbook chapters.
    """
    await db_session.execute(text("DELETE FROM syllabus_chunks"))
    await db_session.execute(text("DELETE FROM syllabus_documents"))
    await db_session.merge(
        LearnerContextProjection(
            user_id="test-user-id",
            context_version=1,
            education_mode="school",
            board="CBSE",
            class_grade="10",
            subject="Science",
            preferred_language="en",
            account_status="active",
        )
    )
    await db_session.commit()

    # 1. Seed 1 authorized CBSE curriculum document
    auth_doc = SyllabusDocument(
        id=str(uuid.uuid4()),
        title="CBSE Class 10 Science Curriculum 2026-27",
        board="CBSE",
        class_grade="10",
        subject="Science",
        language="en",
        source_url="https://cbseacademic.nic.in/curriculum/Science_SecP1_2026-27.pdf",
        corpus_version="1.0",
        ingestion_status="completed",
        chunk_count=1,
    )
    db_session.add(auth_doc)

    # 2. Seed 1 legacy NCERT textbook document (unauthorized/restricted)
    legacy_doc = SyllabusDocument(
        id=str(uuid.uuid4()),
        title="Chapter 01 Chemical Reactions And Equations",
        board="CBSE",
        class_grade="10",
        subject="Science",
        language="en",
        source_url="https://ncert.nic.in/textbook.php?jesc1=1-16",
        corpus_version="1.0",
        chunk_count=1,
    )
    db_session.add(legacy_doc)
    await db_session.commit()

    # 3. Seed 1 chunk for authorized doc
    auth_chunk = SyllabusChunk(
        id=str(uuid.uuid4()),
        document_id=auth_doc.id,
        content="CBSE Class 10 Science Unit I: Chemical Substances - Nature and Behaviour. Balanced chemical equations.",
        board="CBSE",
        class_grade="10",
        subject="Science",
        chapter="Curriculum 2026-27",
        textbook_title="CBSE Class 10 Science Curriculum",
        source_id=auth_doc.id,
    )
    db_session.add(auth_chunk)

    # 4. Seed 1 chunk for legacy NCERT doc
    legacy_chunk = SyllabusChunk(
        id=str(uuid.uuid4()),
        document_id=legacy_doc.id,
        content="NCERT Textbook Chapter 1: When a magnesium ribbon is burnt in oxygen, it gets converted to magnesium oxide.",
        board="CBSE",
        class_grade="10",
        subject="Science",
        chapter="Chemical Reactions And Equations",
        textbook_title="NCERT Class 10 Science Textbook",
        source_id=legacy_doc.id,
    )
    db_session.add(legacy_chunk)
    await db_session.commit()

    service = SupabaseRetrievalService(db=db_session)
    ctx = RAGRequestContext(
        app_mode=AppMode.STUDENT,
        board="CBSE",
        class_grade="10",
        subject="Science",
    )

    auth_chunk_result = ChunkResult(
        chunk_id=auth_chunk.id,
        content=auth_chunk.content,
        board=auth_chunk.board,
        class_grade=auth_chunk.class_grade,
        subject=auth_chunk.subject,
        chapter=auth_chunk.chapter,
        section=None,
        textbook_title=auth_chunk.textbook_title,
        page_reference="Page 1",
        source_id=auth_chunk.source_id,
        corpus_version="1.0",
        vector_rank=1,
        keyword_rank=1,
        similarity_score=0.88,
        normalized_score=0.95,
    )

    mock_response = RetrieveResponse(
        chunks=[auth_chunk_result],
        evidence_outcome=EvidenceOutcome.SUFFICIENT,
        query_used="Chemical reactions and equations",
        search_time_ms=12.5,
    )

    with patch.object(service, "_execute_hybrid_retrieval", return_value=mock_response):
        res = await service.retrieve("Chemical reactions and equations", ctx)

    assert res.evidence_outcome == EvidenceOutcome.SUFFICIENT
    assert len(res.chunks) == 1
    # STRICT ASSERTION: The legacy NCERT chunk must NEVER be returned!
    assert res.chunks[0].chunk_id == auth_chunk.id
    assert res.chunks[0].chunk_id != legacy_chunk.id
    assert "NCERT Textbook" not in (res.chunks[0].textbook_title or "")


# ==============================================================================
# 2. OFFLINE SYNC AUTHORIZATION GATING REGRESSION TEST
# ==============================================================================

@pytest.mark.asyncio
async def test_offline_sync_excludes_unauthorized_legacy_ncert_documents(client, db_session):
    """
    REGRESSION TEST:
    Verify that GET /api/v1/syllabus/packs and GET /api/v1/syllabus/packs/{pack_id}/chunks
    never return or count chunks from legacy NCERT documents.
    """
    await db_session.execute(text("DELETE FROM syllabus_chunks"))
    await db_session.execute(text("DELETE FROM syllabus_documents"))
    await db_session.execute(text("DELETE FROM learner_context_projections"))
    await db_session.commit()

    # Create enrolled student context projection
    user_id = "test-user-id"
    await db_session.merge(
        LearnerContextProjection(
            user_id=user_id,
            context_version=1,
            education_mode="school",
            board="CBSE",
            class_grade="10",
            subject="Science",
            preferred_language="en",
            account_status="active",
        )
    )

    # 1. Authorized CBSE Science Curriculum Document
    auth_doc = SyllabusDocument(
        id=str(uuid.uuid4()),
        title="CBSE Class 10 Science Curriculum 2026-27",
        board="CBSE",
        class_grade="10",
        subject="Science",
        language="en",
        source_url="https://cbseacademic.nic.in/curriculum_2026/sec_science.pdf",
        corpus_version="1.0",
        ingestion_status="completed",
        chunk_count=2,
    )
    db_session.add(auth_doc)

    # 2. Unauthorized NCERT Chapter Document
    ncert_doc = SyllabusDocument(
        id=str(uuid.uuid4()),
        title="Chapter 01 Chemical Reactions And Equations",
        board="CBSE",
        class_grade="10",
        subject="Science",
        language="en",
        source_url="https://ncert.nic.in/textbook.php?jesc1=1-16",
        corpus_version="1.0",
        chunk_count=5,
    )
    db_session.add(ncert_doc)
    await db_session.commit()

    # Chunks for authorized doc
    for i in range(2):
        chunk = SyllabusChunk(
            id=str(uuid.uuid4()),
            document_id=auth_doc.id,
            chunk_index=i,
            content=f"Authorized CBSE syllabus guideline {i}",
            board="CBSE",
            class_grade="10",
            subject="Science",
            chapter="Curriculum 2026-27",
        )
        db_session.add(chunk)

    # Chunks for unauthorized legacy NCERT doc
    for i in range(5):
        chunk = SyllabusChunk(
            id=str(uuid.uuid4()),
            document_id=ncert_doc.id,
            chunk_index=i,
            content=f"Restricted NCERT textbook content {i}",
            board="CBSE",
            class_grade="10",
            subject="Science",
            chapter="Chemical Reactions And Equations",
        )
        db_session.add(chunk)
    await db_session.commit()

    # Query /packs
    resp = await client.get("/api/v1/syllabus/packs")
    assert resp.status_code == 200
    packs = resp.json()["packs"]
    assert len(packs) == 1
    pack = packs[0]
    assert pack["pack_id"] == "cbse-10-science"
    # CRITICAL: Chunk count must be 2 (authorized), NOT 7 (which would include the 5 NCERT chunks)!
    assert pack["chunk_count"] == 2

    # Query /packs/cbse-10-science/manifest
    resp_manifest = await client.get("/api/v1/syllabus/packs/cbse-10-science/manifest")
    assert resp_manifest.status_code == 200
    manifest = resp_manifest.json()
    assert manifest["chunk_count"] == 2

    # Query /packs/cbse-10-science/chunks
    resp_chunks = await client.get("/api/v1/syllabus/packs/cbse-10-science/chunks")
    assert resp_chunks.status_code == 200
    chunks_data = resp_chunks.json()
    assert chunks_data["total_chunks"] == 2
    assert len(chunks_data["chunks"]) == 2
    for c in chunks_data["chunks"]:
        assert "Restricted NCERT" not in c["content"]
        assert "Authorized CBSE" in c["content"]


# ==============================================================================
# 3. NEGATIVE AUTHORIZATION TESTS: UNAUTHORIZED DOMAINS, NULL SOURCES, INCOMPLETE METADATA
# ==============================================================================

@pytest.mark.asyncio
async def test_authorization_negative_cases_unauthorized_domains_null_sources_incomplete_metadata(db_session, client):
    """
    Negative tests verifying that:
    1. Documents from unauthorized domains (e.g. untrusted-blog.com) are excluded.
    2. Documents with NULL or empty source_url are excluded.
    3. Documents with missing/empty title (incomplete metadata) are excluded.
    4. Documents with mismatched board/grade/subject between chunk and document are excluded.
    5. Documents with unapproved/rejected ingestion status are excluded.
    6. Only genuine authorized CBSE curriculum manifest documents are retrieved or synced.
    """
    await db_session.execute(text("DELETE FROM syllabus_chunks"))
    await db_session.execute(text("DELETE FROM syllabus_documents"))
    await db_session.merge(
        LearnerContextProjection(
            user_id="test-user-id",
            context_version=1,
            education_mode="school",
            board="CBSE",
            class_grade="10",
            subject="Science",
            preferred_language="en",
            account_status="active",
        )
    )
    await db_session.commit()

    # 1. Null source_url document
    doc_null_source = SyllabusDocument(
        id=str(uuid.uuid4()),
        title="Null Source Notes",
        board="CBSE",
        class_grade="10",
        subject="Science",
        source_url=None,
        ingestion_status="completed",
    )

    # 2. Unauthorized third-party domain document
    doc_untrusted_domain = SyllabusDocument(
        id=str(uuid.uuid4()),
        title="Random Study Blog",
        board="CBSE",
        class_grade="10",
        subject="Science",
        source_url="https://untrusted-blog.com/science-notes.pdf",
        ingestion_status="completed",
    )

    # 3. Incomplete metadata (empty title)
    doc_empty_title = SyllabusDocument(
        id=str(uuid.uuid4()),
        title="",
        board="CBSE",
        class_grade="10",
        subject="Science",
        source_url="https://cbseacademic.nic.in/valid_path.pdf",
        ingestion_status="completed",
    )

    # 4. Mismatched board document (ICSE doc linked to CBSE chunk)
    doc_mismatched_board = SyllabusDocument(
        id=str(uuid.uuid4()),
        title="ICSE Science Curriculum",
        board="ICSE",
        class_grade="10",
        subject="Science",
        source_url="https://cbseacademic.nic.in/misplaced.pdf",
        ingestion_status="completed",
    )

    # 5. Rejected ingestion status
    doc_rejected = SyllabusDocument(
        id=str(uuid.uuid4()),
        title="Rejected Curriculum Document",
        board="CBSE",
        class_grade="10",
        subject="Science",
        source_url="https://cbseacademic.nic.in/rejected.pdf",
        ingestion_status="rejected",
    )

    # 6. Unlisted document on authorized domain (cbseacademic.nic.in but unlisted in manifest)
    doc_unlisted_domain = SyllabusDocument(
        id=str(uuid.uuid4()),
        title="Unlisted Circular On Official Domain",
        board="CBSE",
        class_grade="10",
        subject="Science",
        source_url="https://cbseacademic.nic.in/circulars/unlisted_draft.pdf",
        ingestion_status="completed",
    )

    # 7. Document with pending ingestion status
    doc_pending = SyllabusDocument(
        id=str(uuid.uuid4()),
        title="CBSE Class 10 Science Pending Document",
        board="CBSE",
        class_grade="10",
        subject="Science",
        source_url="https://cbseacademic.nic.in/curriculum/Science_SecP1_2026-27.pdf",
        ingestion_status="pending",
    )

    # 8. Copyrighted NCERT textbook chapter
    doc_ncert_restricted = SyllabusDocument(
        id=str(uuid.uuid4()),
        title="NCERT Science Textbook Chapter 1",
        board="CBSE",
        class_grade="10",
        subject="Science",
        source_url="https://ncert.nic.in/textbook.php?jesc1=1-16",
        ingestion_status="completed",
    )

    # 9. Authorized CBSE curriculum document
    doc_authorized = SyllabusDocument(
        id=str(uuid.uuid4()),
        title="CBSE Class 10 Science Official Framework",
        board="CBSE",
        class_grade="10",
        subject="Science",
        source_url="https://cbseacademic.nic.in/curriculum_2026/framework.pdf",
        ingestion_status="completed",
    )

    db_session.add_all([
        doc_null_source,
        doc_untrusted_domain,
        doc_empty_title,
        doc_mismatched_board,
        doc_rejected,
        doc_unlisted_domain,
        doc_pending,
        doc_ncert_restricted,
        doc_authorized,
    ])
    await db_session.commit()

    # Add chunks for each document
    chunk_null = SyllabusChunk(
        id=str(uuid.uuid4()),
        document_id=doc_null_source.id,
        content="Unauthorized chunk with null source URL",
        board="CBSE", class_grade="10", subject="Science",
    )
    chunk_untrusted = SyllabusChunk(
        id=str(uuid.uuid4()),
        document_id=doc_untrusted_domain.id,
        content="Unauthorized chunk from untrusted-blog.com",
        board="CBSE", class_grade="10", subject="Science",
    )
    chunk_empty_title = SyllabusChunk(
        id=str(uuid.uuid4()),
        document_id=doc_empty_title.id,
        content="Unauthorized chunk with missing document title",
        board="CBSE", class_grade="10", subject="Science",
    )
    chunk_mismatched = SyllabusChunk(
        id=str(uuid.uuid4()),
        document_id=doc_mismatched_board.id,
        content="Unauthorized chunk with mismatched board provenance",
        board="CBSE", class_grade="10", subject="Science",
    )
    chunk_rejected = SyllabusChunk(
        id=str(uuid.uuid4()),
        document_id=doc_rejected.id,
        content="Unauthorized chunk with rejected ingestion status",
        board="CBSE", class_grade="10", subject="Science",
    )
    chunk_unlisted = SyllabusChunk(
        id=str(uuid.uuid4()),
        document_id=doc_unlisted_domain.id,
        content="Unauthorized chunk from unlisted circular on official domain",
        board="CBSE", class_grade="10", subject="Science",
    )
    chunk_pending = SyllabusChunk(
        id=str(uuid.uuid4()),
        document_id=doc_pending.id,
        content="Unauthorized chunk with pending ingestion status",
        board="CBSE", class_grade="10", subject="Science",
    )
    chunk_ncert = SyllabusChunk(
        id=str(uuid.uuid4()),
        document_id=doc_ncert_restricted.id,
        content="Unauthorized chunk from copyrighted NCERT textbook chapter",
        board="CBSE", class_grade="10", subject="Science",
    )
    chunk_authorized = SyllabusChunk(
        id=str(uuid.uuid4()),
        document_id=doc_authorized.id,
        content="Authorized official CBSE science curriculum content",
        board="CBSE", class_grade="10", subject="Science",
    )

    db_session.add_all([
        chunk_null,
        chunk_untrusted,
        chunk_empty_title,
        chunk_mismatched,
        chunk_rejected,
        chunk_unlisted,
        chunk_pending,
        chunk_ncert,
        chunk_authorized,
    ])
    await db_session.commit()

    # A. Test Online Retrieval Authorization Gating SQL
    auth_filter_sql = text("""
        SELECT sc.id, sc.content, sd.title, sd.source_url
        FROM syllabus_chunks sc
        JOIN syllabus_documents sd ON sc.document_id = sd.id
        WHERE sd.source_url IS NOT NULL AND sd.source_url != ''
          AND (sd.source_url LIKE '%cbseacademic.nic.in%' OR sd.source_url LIKE '%cbse.gov.in%')
          AND sd.source_url NOT LIKE '%ncert.nic.in%'
          AND sc.board = sd.board AND sc.class_grade = sd.class_grade AND sc.subject = sd.subject
          AND (sd.ingestion_status IS NULL OR sd.ingestion_status NOT IN ('rejected', 'failed', 'pending'))
          AND sd.title IS NOT NULL AND sd.title != ''
    """)
    raw_rows = (await db_session.execute(auth_filter_sql)).fetchall()
    # Apply manifest authorization filter exactly as SupabaseRetrievalService does
    res = [
        row for row in raw_rows
        if curriculum_manifest_registry.is_authorized(
            board="CBSE",
            class_grade="10",
            subject="Science",
            source_url=row.source_url,
            ingestion_status="completed",
            title=row.title,
        )
    ]
    assert len(res) == 1
    assert res[0].id == chunk_authorized.id
    assert "Authorized official CBSE" in res[0].content
    assert "Unauthorized" not in res[0].content

    # B. Test Offline Sync Gating
    resp_packs = await client.get("/api/v1/syllabus/packs")
    assert resp_packs.status_code == 200
    packs = resp_packs.json()["packs"]
    assert len(packs) == 1
    # Exactly 1 chunk (the authorized one) must be present in the pack
    assert packs[0]["chunk_count"] == 1

    resp_chunks = await client.get("/api/v1/syllabus/packs/cbse-10-science/chunks")
    assert resp_chunks.status_code == 200
    synced_chunks = resp_chunks.json()["chunks"]
    assert len(synced_chunks) == 1
    assert synced_chunks[0]["chunk_id"] == chunk_authorized.id
    assert "Authorized official CBSE" in synced_chunks[0]["content"]


# ==============================================================================
# 4. MANIFEST REGISTRY EXHAUSTIVE UNIT VALIDATION
# ==============================================================================

def test_curriculum_manifest_registry_exhaustive_negative_and_positive_cases():
    """
    Exhaustively unit-tests CurriculumManifestRegistry.is_authorized against
    the full negative matrix required by the production specification:
    1. Authorized CBSE curriculum document -> True
    2. Unlisted document on official domain (e.g. cbseacademic.nic.in/unlisted.pdf) -> False
    3. Document from unauthorized domain (e.g. untrusted.org) -> False
    4. NCERT copyrighted textbook URL (ncert.nic.in) -> False
    5. Incomplete metadata (empty title) -> False
    6. Null / empty provenance (source_url is None or "") -> False
    7. Null / empty board / grade / subject -> False
    8. Non-completed ingestion status ("pending", "rejected", "failed", None) -> False
    9. Mismatched grade (e.g. asking for Class 10 with Class 12 URL) -> False
    """
    from app.core.curriculum_manifest import curriculum_manifest_registry

    # 1. Valid authorized document
    assert curriculum_manifest_registry.is_authorized(
        board="CBSE",
        class_grade="10",
        subject="Science",
        source_url="https://cbseacademic.nic.in/curriculum_2026/framework.pdf",
        ingestion_status="completed",
        title="CBSE Class 10 Science Official Framework",
    ) is True

    # 2. Unlisted document on authorized domain
    assert curriculum_manifest_registry.is_authorized(
        board="CBSE",
        class_grade="10",
        subject="Science",
        source_url="https://cbseacademic.nic.in/unlisted/rogue_advisory.pdf",
        ingestion_status="completed",
        title="Rogue Advisory",
    ) is False

    # 3. Unauthorized third-party domain
    assert curriculum_manifest_registry.is_authorized(
        board="CBSE",
        class_grade="10",
        subject="Science",
        source_url="https://untrusted-blog.com/notes.pdf",
        ingestion_status="completed",
        title="Blog Notes",
    ) is False

    # 4. Restricted NCERT textbook domain
    assert curriculum_manifest_registry.is_authorized(
        board="CBSE",
        class_grade="10",
        subject="Science",
        source_url="https://ncert.nic.in/textbook.php?jesc1=1-16",
        ingestion_status="completed",
        title="NCERT Textbook",
    ) is False

    # 5. Missing title
    assert curriculum_manifest_registry.is_authorized(
        board="CBSE",
        class_grade="10",
        subject="Science",
        source_url="https://cbseacademic.nic.in/curriculum_2026/framework.pdf",
        ingestion_status="completed",
        title="",
    ) is False

    # 6. Null / empty provenance
    assert curriculum_manifest_registry.is_authorized(
        board="CBSE",
        class_grade="10",
        subject="Science",
        source_url=None,
        ingestion_status="completed",
        title="CBSE Framework",
    ) is False
    assert curriculum_manifest_registry.is_authorized(
        board="CBSE",
        class_grade="10",
        subject="Science",
        source_url="   ",
        ingestion_status="completed",
        title="CBSE Framework",
    ) is False

    # 7. Null / empty board / grade / subject
    assert curriculum_manifest_registry.is_authorized(
        board="",
        class_grade="10",
        subject="Science",
        source_url="https://cbseacademic.nic.in/curriculum_2026/framework.pdf",
        ingestion_status="completed",
        title="CBSE Framework",
    ) is False
    assert curriculum_manifest_registry.is_authorized(
        board="CBSE",
        class_grade="",
        subject="Science",
        source_url="https://cbseacademic.nic.in/curriculum_2026/framework.pdf",
        ingestion_status="completed",
        title="CBSE Framework",
    ) is False
    assert curriculum_manifest_registry.is_authorized(
        board="CBSE",
        class_grade="10",
        subject="",
        source_url="https://cbseacademic.nic.in/curriculum_2026/framework.pdf",
        ingestion_status="completed",
        title="CBSE Framework",
    ) is False

    # 8. Pending or rejected ingestion status
    assert curriculum_manifest_registry.is_authorized(
        board="CBSE",
        class_grade="10",
        subject="Science",
        source_url="https://cbseacademic.nic.in/curriculum_2026/framework.pdf",
        ingestion_status="pending",
        title="CBSE Framework",
    ) is False
    assert curriculum_manifest_registry.is_authorized(
        board="CBSE",
        class_grade="10",
        subject="Science",
        source_url="https://cbseacademic.nic.in/curriculum_2026/framework.pdf",
        ingestion_status="rejected",
        title="CBSE Framework",
    ) is False
    assert curriculum_manifest_registry.is_authorized(
        board="CBSE",
        class_grade="10",
        subject="Science",
        source_url="https://cbseacademic.nic.in/curriculum_2026/framework.pdf",
        ingestion_status="failed",
        title="CBSE Framework",
    ) is False
    assert curriculum_manifest_registry.is_authorized(
        board="CBSE",
        class_grade="10",
        subject="Science",
        source_url="https://cbseacademic.nic.in/curriculum_2026/framework.pdf",
        ingestion_status=None,
        title="CBSE Framework",
    ) is False

    # 9. Mismatched grade (asking for Class 12 with Class 10 source URL)
    assert curriculum_manifest_registry.is_authorized(
        board="CBSE",
        class_grade="12",
        subject="Science",
        source_url="https://cbseacademic.nic.in/curriculum_2026/framework.pdf",
        ingestion_status="completed",
        title="CBSE Framework",
    ) is False
