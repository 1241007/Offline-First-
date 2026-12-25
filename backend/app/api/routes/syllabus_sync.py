"""Authenticated syllabus pack synchronization endpoints for EduNova."""

import hashlib
import json
import logging
import re
from typing import Any, List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_ai_db
from app.core.deps import get_current_user_id
from app.core.curriculum_manifest import curriculum_manifest_registry, canonical_subject_name
from app.core.outbox import register_domain_event_handler
from app.services.ai_event_consumer import handle_ai_event
from app.services.learner_context_resolver import LearnerContextResolver
from app.services.local_e5_service import (
    DEFAULT_MODEL_NAME,
    EMBEDDING_DIM,
    EMBEDDING_PIPELINE_FINGERPRINT,
    MODEL_VERSION,
)
from app.schemas.syllabus_sync import (
    SyllabusChunkDTO,
    SyllabusChunksResponse,
    SyllabusManifestResponse,
    SyllabusPackListResponse,
    SyllabusPackSummary,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/syllabus", tags=["Syllabus Sync"])

# Register AI domain inbox handler whenever syllabus routes are mounted.
register_domain_event_handler("ai", handle_ai_event)


def _normalize_grade(grade: Optional[str]) -> str:
    if not grade:
        return ""
    digits = "".join(c for c in grade if c.isdigit())
    return digits if digits else grade.lower().strip()


def format_pack_id(board: str, class_grade: str, subject: str) -> str:
    """Creates a deterministic pack identifier."""
    subj_slug = re.sub(r"[\s_-]+", "-", subject.strip().lower()).strip("-")
    return f"{board.strip().lower()}-{class_grade.strip().lower()}-{subj_slug}"


def parse_vector_string(val: Any) -> Optional[List[float]]:
    """Safely converts pgvector string or list representation to List[float]."""
    if val is None:
        return None
    if isinstance(val, (list, tuple)):
        return [float(x) for x in val]
    if isinstance(val, str):
        cleaned = val.strip().strip("[]()")
        if not cleaned:
            return None
        return [float(x.strip()) for x in cleaned.split(",") if x.strip()]
    return None


@router.get("/packs", response_model=SyllabusPackListResponse)
async def list_available_packs(
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_ai_db),
) -> SyllabusPackListResponse:
    """
    Lists available syllabus curriculum packs stored in the AI knowledge base.
    Restricted strictly to authorized educational curriculum documents (cbseacademic.nic.in).
    Copyrighted NCERT textbooks remain gated and are excluded from downloadable packs.
    """
    context = await LearnerContextResolver(db).resolve_curriculum_context(user_id)

    # Join syllabus_documents to ensure only authorized curriculum documents are packaged
    sql = """
        SELECT sc.board, sc.class_grade, sc.subject, sc.language, sc.corpus_version,
               sc.embedding_model, sc.embedding_version,
               sd.source_url, sd.ingestion_status, sd.title,
               COUNT(*) as chunk_count, MAX(sc.updated_at) as last_updated
        FROM syllabus_chunks sc
        JOIN syllabus_documents sd ON sc.document_id = sd.id
        WHERE sd.source_url IS NOT NULL AND sd.source_url != ''
          AND (sd.source_url LIKE '%cbseacademic.nic.in%' OR sd.source_url LIKE '%cbse.gov.in%')
          AND sd.source_url NOT LIKE '%ncert.nic.in%'
          AND sc.board = sd.board AND sc.class_grade = sd.class_grade AND sc.subject = sd.subject
          AND (sd.ingestion_status IS NULL OR sd.ingestion_status NOT IN ('rejected', 'failed', 'pending'))
          AND sd.title IS NOT NULL AND sd.title != ''
        GROUP BY sc.board, sc.class_grade, sc.subject, sc.language, sc.corpus_version, sc.embedding_model, sc.embedding_version,
                 sd.source_url, sd.ingestion_status, sd.title
        ORDER BY sc.board, sc.class_grade, sc.subject;
    """

    try:
        res = await db.execute(text(sql))
        rows = res.fetchall()
    except Exception as exc:
        logger.debug(f"Syllabus chunks table not yet queried or empty: {exc}")
        return SyllabusPackListResponse(packs=[], total_count=0)

    packs_map: dict[str, SyllabusPackSummary] = {}
    for r in rows:
        if not curriculum_manifest_registry.is_authorized(
            board=r.board,
            class_grade=r.class_grade,
            subject=r.subject,
            source_url=r.source_url,
            ingestion_status=r.ingestion_status,
            title=r.title,
        ):
            continue

        pack_id = format_pack_id(r.board, r.class_grade, r.subject)
        subj_display = canonical_subject_name(r.subject) or r.subject
        if pack_id not in packs_map:
            packs_map[pack_id] = SyllabusPackSummary(
                pack_id=pack_id,
                board=r.board,
                class_grade=r.class_grade,
                subject=subj_display,
                academic_year="2026-27",
                language=r.language or "en",
                chunk_count=r.chunk_count,
                corpus_version=r.corpus_version or "1.0",
                embedding_model=r.embedding_model or DEFAULT_MODEL_NAME,
                embedding_version=r.embedding_version or MODEL_VERSION,
                last_updated=r.last_updated,
            )
        else:
            existing = packs_map[pack_id]
            latest_ts = max(
                [ts for ts in (existing.last_updated, r.last_updated) if ts is not None],
                default=None,
            )
            packs_map[pack_id] = SyllabusPackSummary(
                pack_id=pack_id,
                board=existing.board,
                class_grade=existing.class_grade,
                subject=existing.subject,
                academic_year="2026-27",
                language=existing.language,
                chunk_count=existing.chunk_count + r.chunk_count,
                corpus_version=existing.corpus_version,
                embedding_model=existing.embedding_model,
                embedding_version=existing.embedding_version,
                last_updated=latest_ts,
            )
    packs = list(packs_map.values())

    # Enforce fail-closed trusted learner context projection gating
    if context.education_mode == "school":
        # Missing metadata in school mode never broadens query across unrelated curricula
        if not context.board or not context.class_grade:
            return SyllabusPackListResponse(packs=[], total_count=0)

        target_grade = _normalize_grade(context.class_grade)
        # Strictly restrict to student's enrolled board and class grade
        filtered_packs = [
            p
            for p in packs
            if p.board.lower() == context.board.lower()
            and _normalize_grade(p.class_grade) == target_grade
        ]
        packs = filtered_packs
    else:
        # Verified general-mode learner projection: prioritize matching packs
        def pack_priority(p: SyllabusPackSummary) -> int:
            score = 0
            if context.board and p.board.lower() == context.board.lower():
                score += 4
            if context.class_grade and p.class_grade.lower() == context.class_grade.lower():
                score += 2
            if context.subject and p.subject.lower() in context.subject.lower():
                score += 1
            return -score

        packs.sort(key=pack_priority)

    return SyllabusPackListResponse(packs=packs, total_count=len(packs))


def verify_pack_authorization(
    context: Optional[Any],
    board: str,
    class_grade: str,
    subject: str,
    pack_id: str,
) -> None:
    """Fail-closed check verifying the requested pack is authorized for the learner context."""
    if not context or getattr(context, "account_status", "active") != "active":
        raise HTTPException(
            status_code=403,
            detail="Access forbidden: Learner curriculum context unavailable or inactive.",
        )

    if getattr(context, "education_mode", None) != "school":
        return

    # In school mode, missing curriculum metadata prevents access
    c_board = getattr(context, "board", None)
    c_class = getattr(context, "class_grade", None)
    if not c_board or not c_class:
        raise HTTPException(
            status_code=403,
            detail="Access forbidden: Curriculum profile metadata incomplete.",
        )

    if board.lower() != c_board.lower() or _normalize_grade(class_grade) != _normalize_grade(c_class):
        raise HTTPException(
            status_code=403,
            detail=f"Access forbidden: Pack '{pack_id}' is outside your authorized curriculum profile ({c_board} Class {c_class}).",
        )


@router.get("/packs/{pack_id}/manifest", response_model=SyllabusManifestResponse)
async def get_pack_manifest(
    pack_id: str,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_ai_db),
) -> SyllabusManifestResponse:
    """
    Returns the pack manifest including chunk count, model version, embedding configuration,
    and cryptographic pack content hash for client integrity validation.
    """
    context = await LearnerContextResolver(db).resolve_curriculum_context(user_id)
    sql = """
        SELECT sc.board, sc.class_grade, sc.subject, sc.language, sc.corpus_version,
               sc.embedding_model, sc.embedding_version,
               sd.source_url, sd.ingestion_status, sd.title,
               COUNT(*) as chunk_count, MAX(sc.updated_at) as last_updated
        FROM syllabus_chunks sc
        JOIN syllabus_documents sd ON sc.document_id = sd.id
        WHERE sd.source_url IS NOT NULL AND sd.source_url != ''
          AND (sd.source_url LIKE '%cbseacademic.nic.in%' OR sd.source_url LIKE '%cbse.gov.in%')
          AND sd.source_url NOT LIKE '%ncert.nic.in%'
          AND sc.board = sd.board AND sc.class_grade = sd.class_grade AND sc.subject = sd.subject
          AND (sd.ingestion_status IS NULL OR sd.ingestion_status NOT IN ('rejected', 'failed', 'pending'))
          AND sd.title IS NOT NULL AND sd.title != ''
        GROUP BY sc.board, sc.class_grade, sc.subject, sc.language, sc.corpus_version, sc.embedding_model, sc.embedding_version,
                 sd.source_url, sd.ingestion_status, sd.title;
    """
    res = await db.execute(text(sql))
    rows = res.fetchall()

    matched_rows = []
    for r in rows:
        if format_pack_id(r.board, r.class_grade, r.subject) == pack_id.lower().strip():
            if curriculum_manifest_registry.is_authorized(
                board=r.board,
                class_grade=r.class_grade,
                subject=r.subject,
                source_url=r.source_url,
                ingestion_status=r.ingestion_status,
                title=r.title,
            ):
                matched_rows.append(r)

    if not matched_rows:
        raise HTTPException(
            status_code=404,
            detail=f"Syllabus pack '{pack_id}' not found or has no authorized ingested chunks.",
        )

    matched_row = matched_rows[0]
    total_chunk_count = sum(r.chunk_count for r in matched_rows)
    latest_update = max((r.last_updated for r in matched_rows if r.last_updated), default=matched_row.last_updated)

    # Enforce fail-closed curriculum context authorization
    verify_pack_authorization(context, matched_row.board, matched_row.class_grade, matched_row.subject, pack_id)

    # Compute deterministic SHA-256 content hash across all authorized chunks in pack
    hash_sql = """
        SELECT sc.content_hash, sd.source_url, sd.ingestion_status, sd.title
        FROM syllabus_chunks sc
        JOIN syllabus_documents sd ON sc.document_id = sd.id
        WHERE sc.board = :board AND sc.class_grade = :class_grade AND sc.subject = :subject
          AND sd.source_url IS NOT NULL AND sd.source_url != ''
          AND (sd.source_url LIKE '%cbseacademic.nic.in%' OR sd.source_url LIKE '%cbse.gov.in%')
          AND sd.source_url NOT LIKE '%ncert.nic.in%'
          AND sc.board = sd.board AND sc.class_grade = sd.class_grade AND sc.subject = sd.subject
          AND (sd.ingestion_status IS NULL OR sd.ingestion_status NOT IN ('rejected', 'failed', 'pending'))
          AND sd.title IS NOT NULL AND sd.title != ''
        ORDER BY sc.id ASC;
    """
    hash_res = await db.execute(
        text(hash_sql),
        {"board": matched_row.board, "class_grade": matched_row.class_grade, "subject": matched_row.subject}
    )
    hash_rows = [
        h for h in hash_res.fetchall()
        if curriculum_manifest_registry.is_authorized(
            board=matched_row.board,
            class_grade=matched_row.class_grade,
            subject=matched_row.subject,
            source_url=h.source_url,
            ingestion_status=h.ingestion_status,
            title=h.title,
        )
    ]
    joined_hashes = "".join([h.content_hash or "" for h in hash_rows])
    pack_content_hash = hashlib.sha256(joined_hashes.encode("utf-8")).hexdigest() if joined_hashes else None

    return SyllabusManifestResponse(
        pack_id=pack_id,
        board=matched_row.board,
        class_grade=matched_row.class_grade,
        subject=canonical_subject_name(matched_row.subject) or matched_row.subject,
        academic_year="2026-27",
        language=matched_row.language or "en",
        chunk_count=total_chunk_count,
        corpus_version=matched_row.corpus_version or "1.0",
        embedding_model=matched_row.embedding_model or DEFAULT_MODEL_NAME,
        embedding_version=matched_row.embedding_version or MODEL_VERSION,
        embedding_dimension=EMBEDDING_DIM,
        embedding_fingerprint=EMBEDDING_PIPELINE_FINGERPRINT,
        content_hash=pack_content_hash,
        last_updated=latest_update,
    )


@router.get("/packs/{pack_id}/chunks", response_model=SyllabusChunksResponse)
async def get_pack_chunks(
    pack_id: str,
    cursor: Optional[str] = Query(None, description="Cursor for pagination (chunk id)"),
    limit: int = Query(200, ge=1, le=1000, description="Max chunks to return per page"),
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_ai_db),
) -> SyllabusChunksResponse:
    """
    Paginated retrieval of authorized syllabus chunks including precomputed 384-dimensional
    embeddings for on-device vector search.
    """
    context = await LearnerContextResolver(db).resolve_curriculum_context(user_id)
    # Find matching curriculum parameters
    manifest_sql = """
        SELECT sc.board, sc.class_grade, sc.subject, sc.corpus_version, sc.embedding_model, sc.embedding_version,
               sd.source_url, sd.ingestion_status, sd.title, COUNT(*) as total
        FROM syllabus_chunks sc
        JOIN syllabus_documents sd ON sc.document_id = sd.id
        WHERE sd.source_url IS NOT NULL AND sd.source_url != ''
          AND (sd.source_url LIKE '%cbseacademic.nic.in%' OR sd.source_url LIKE '%cbse.gov.in%')
          AND sd.source_url NOT LIKE '%ncert.nic.in%'
          AND sc.board = sd.board AND sc.class_grade = sd.class_grade AND sc.subject = sd.subject
          AND (sd.ingestion_status IS NULL OR sd.ingestion_status NOT IN ('rejected', 'failed', 'pending'))
          AND sd.title IS NOT NULL AND sd.title != ''
        GROUP BY sc.board, sc.class_grade, sc.subject, sc.corpus_version, sc.embedding_model, sc.embedding_version,
                 sd.source_url, sd.ingestion_status, sd.title;
    """
    res = await db.execute(text(manifest_sql))
    rows = res.fetchall()

    matched_rows = []
    for r in rows:
        if format_pack_id(r.board, r.class_grade, r.subject) == pack_id.lower().strip():
            if curriculum_manifest_registry.is_authorized(
                board=r.board,
                class_grade=r.class_grade,
                subject=r.subject,
                source_url=r.source_url,
                ingestion_status=r.ingestion_status,
                title=r.title,
            ):
                matched_rows.append(r)

    if not matched_rows:
        raise HTTPException(
            status_code=404,
            detail=f"Syllabus pack '{pack_id}' not found.",
        )

    matched = matched_rows[0]
    total_chunks = sum(r.total for r in matched_rows)
    authorized_subjects = list(dict.fromkeys(r.subject for r in matched_rows))

    # Enforce fail-closed curriculum context authorization
    verify_pack_authorization(context, matched.board, matched.class_grade, matched.subject, pack_id)

    # Query chunks with cursor pagination, filtering authorized documents before slicing limit
    subject_placeholders = ", ".join(f":subj_{idx}" for idx in range(len(authorized_subjects)))
    query_parts = [
        f"""
        SELECT sc.id, sc.content, sc.board, sc.class_grade, sc.subject, sc.chapter, sc.section,
               sc.language, sc.textbook_title, sc.page_reference, sc.source_id, sc.corpus_version,
               sc.content_hash, sc.embedding_model, sc.embedding_version,
               CAST(sc.embedding AS text) as embedding_text,
               sd.source_url, sd.ingestion_status, sd.title
        FROM syllabus_chunks sc
        JOIN syllabus_documents sd ON sc.document_id = sd.id
        WHERE sc.board = :board AND sc.class_grade = :class_grade AND sc.subject IN ({subject_placeholders})
          AND sd.source_url IS NOT NULL AND sd.source_url != ''
          AND (sd.source_url LIKE '%cbseacademic.nic.in%' OR sd.source_url LIKE '%cbse.gov.in%')
          AND sd.source_url NOT LIKE '%ncert.nic.in%'
          AND sc.board = sd.board AND sc.class_grade = sd.class_grade AND sc.subject = sd.subject
          AND (sd.ingestion_status IS NULL OR sd.ingestion_status NOT IN ('rejected', 'failed', 'pending'))
          AND sd.title IS NOT NULL AND sd.title != ''
        """
    ]
    params: dict = {
        "board": matched.board,
        "class_grade": matched.class_grade,
    }
    for idx, subj_val in enumerate(authorized_subjects):
        params[f"subj_{idx}"] = subj_val

    if cursor is not None and isinstance(cursor, str) and cursor.strip():
        query_parts.append("AND sc.id > :cursor")
        params["cursor"] = cursor.strip()

    query_parts.append("ORDER BY sc.id ASC")
    sql = "\n".join(query_parts)

    chunk_res = await db.execute(text(sql), params)
    chunk_rows = chunk_res.fetchall()

    # Filter by manifest authorization BEFORE applying pagination limit
    auth_chunk_rows = [
        r for r in chunk_rows
        if curriculum_manifest_registry.is_authorized(
            board=r.board,
            class_grade=r.class_grade,
            subject=r.subject,
            source_url=r.source_url,
            ingestion_status=r.ingestion_status,
            title=r.title,
        )
    ]

    has_more = len(auth_chunk_rows) > limit
    returned_rows = auth_chunk_rows[:limit]
    next_cursor = str(returned_rows[-1].id) if has_more and returned_rows else None

    dtos: List[SyllabusChunkDTO] = []
    for r in returned_rows:
        emb = parse_vector_string(r.embedding_text)
        if emb is not None and len(emb) != EMBEDDING_DIM:
            logger.warning(
                "Chunk '%s' has unexpected embedding dimension %d (expected %d).",
                r.id,
                len(emb),
                EMBEDDING_DIM,
            )
        dtos.append(
            SyllabusChunkDTO(
                chunk_id=str(r.id),
                content=r.content,
                board=r.board,
                class_grade=r.class_grade,
                subject=canonical_subject_name(r.subject) or r.subject,
                chapter=r.chapter,
                section=r.section,
                language=r.language or "en",
                textbook_title=r.textbook_title,
                page_reference=r.page_reference,
                source_id=str(r.source_id) if r.source_id else None,
                corpus_version=r.corpus_version,
                content_hash=r.content_hash,
                embedding_model=r.embedding_model or DEFAULT_MODEL_NAME,
                embedding_version=r.embedding_version or MODEL_VERSION,
                embedding=emb,
            )
        )

    return SyllabusChunksResponse(
        pack_id=pack_id,
        chunks=dtos,
        next_cursor=next_cursor,
        has_more=has_more,
        total_chunks=total_chunks,
        embedding_model=matched.embedding_model or DEFAULT_MODEL_NAME,
        embedding_version=matched.embedding_version or MODEL_VERSION,
        embedding_dimension=EMBEDDING_DIM,
    )
