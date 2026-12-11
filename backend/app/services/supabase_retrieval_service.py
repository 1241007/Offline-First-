import asyncio
import logging
import re
import time
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple, Any
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import text

from app.core.config import settings
from app.core.query_normalizer import normalize_query
from app.observability.metrics import record_retrieval_metrics
from app.observability.tracing import (
    is_wrapped_service_trace_suppressed,
    safe_get_current_run_tree,
    safe_trace,
    safe_traceable,
    safe_update_run,
    traceable_redact_inputs,
    traceable_redact_outputs,
)
from app.schemas.rag import (
    AppMode,
    ChunkResult,
    CorpusScope,
    EvidenceOutcome,
    RAGRequestContext,
    RetrieveResponse,
)
from app.core.curriculum_manifest import curriculum_manifest_registry, canonical_subject_name
from app.services.embedding_service import embedding_service, EmbeddingConfigurationError

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ClientEmbeddingPayload:
    """Immutable request-scoped container for client-computed E5 query embeddings."""

    query_embedding: Tuple[float, ...]
    embedding_query: str
    embedding_model_id: str
    embedding_version: str

    def __repr__(self) -> str:
        return (
            f"ClientEmbeddingPayload(dim={len(self.query_embedding)}, "
            f"model_id={self.embedding_model_id!r}, version={self.embedding_version!r})"
        )


_client_embedding_ctx: ContextVar[Optional[ClientEmbeddingPayload]] = ContextVar(
    "_client_embedding_ctx", default=None
)


def build_client_embedding_payload(
    query_embedding: Optional[List[float]],
    embedding_query: Optional[str],
    embedding_model_id: Optional[str],
    embedding_version: Optional[str],
) -> Optional[ClientEmbeddingPayload]:
    """Construct an immutable ClientEmbeddingPayload when all 4 paired fields are present."""
    if (
        query_embedding is None
        or embedding_query is None
        or embedding_model_id is None
        or embedding_version is None
    ):
        return None
    return ClientEmbeddingPayload(
        query_embedding=tuple(float(v) for v in query_embedding),
        embedding_query=embedding_query,
        embedding_model_id=embedding_model_id,
        embedding_version=embedding_version,
    )

# Constants for RRF and evidence assessment
RRF_K = 60
# Theoretical maximum for k=60 with 2 retrievers (vector + keyword): (1/61) * 2 = 2/61 ≈ 0.032786885
RRF_MAX_SCORE = (1.0 / (RRF_K + 1)) * 2

# Calibrated evidence thresholds against labeled retrieval fixtures and empirical evaluation
SUFFICIENT_NORMALIZED_THRESHOLD = 0.70
DENSE_ONLY_SUFFICIENT_NORMALIZED_THRESHOLD = 0.50
DENSE_ONLY_MIN_SIMILARITY = 0.75
UNCERTAIN_NORMALIZED_THRESHOLD = 0.35
MIN_CONTENT_LENGTH_BYTES = 80
DENSE_MAX_COSINE_DISTANCE = 0.35

# Stopwords for lexical corroboration of single-retriever matches
CORROBORATION_STOPWORDS = {
    "a", "an", "the", "in", "on", "of", "for", "with", "at", "by", "from",
    "up", "about", "into", "over", "after", "is", "are", "was", "were", "be",
    "been", "being", "have", "has", "had", "do", "does", "did", "and", "but",
    "if", "or", "because", "as", "what", "which", "who", "whom", "this",
    "that", "these", "those", "am", "it", "its", "you", "your", "he", "she",
    "they", "their", "we", "us", "our", "how", "why", "when", "where", "can",
    "could", "should", "would", "will", "give", "explain", "state", "calculate",
    "write", "find", "formula", "example", "examples", "definition", "define",
    "between", "using", "points", "point", "textbook", "answer", "question",
    "diagram", "determine", "identify", "describe", "discuss"
}


def check_lexical_corroboration(query: Optional[str], content: str) -> bool:
    """
    Verifies lexical and domain corroboration between the query and retrieved content.
    
    Prevents dense-vector nearest-neighbor distractors (such as out-of-syllabus college/research
    topics that cluster close to high-school science in vector space) from falsely becoming SUFFICIENT.

    Rules:
    - Extracts domain terms (>= 3 chars) excluding general stopwords.
    - If 1 or 2 domain terms exist: requires at least 1 match.
    - If 3 or 4 domain terms exist: requires at least 2 distinct matches.
    - If >= 5 domain terms exist: requires at least 3 distinct matches OR >= 30% overlap.
    """
    if not query or not content:
        return False
    words = re.findall(r"\b[a-zA-Z]{3,}\b", query.lower())
    content_lower = content.lower()
    domain_words = [w for w in words if w not in CORROBORATION_STOPWORDS]
    if not domain_words:
        return True  # If query has no domain words, cannot disqualify

    matches = [w for w in domain_words if w in content_lower or (len(w) >= 6 and w[:5] in content_lower)]

    if len(domain_words) <= 2:
        return len(matches) >= 1
    if len(domain_words) <= 4:
        return len(matches) >= 2
    return len(matches) >= 3 or (len(matches) / len(domain_words)) >= 0.30


def compute_rrf_score(
    vector_rank: Optional[int],
    sparse_rank: Optional[int],
    k: int = RRF_K
) -> Tuple[float, float]:
    """
    Computes (raw_rrf, normalized_score) using conventional RRF formula.
    
    Formula:
        raw_rrf = sum(1 / (k + rank)) for each rank present
        normalized_score = raw_rrf / RRF_MAX_SCORE (bounded in [0.0, 1.0])
    """
    raw_rrf = 0.0
    if vector_rank is not None and vector_rank > 0:
        raw_rrf += 1.0 / (k + vector_rank)
    if sparse_rank is not None and sparse_rank > 0:
        raw_rrf += 1.0 / (k + sparse_rank)

    normalized = min(1.0, raw_rrf / RRF_MAX_SCORE)
    return raw_rrf, normalized


def assess_evidence_outcome(
    chunks: List[ChunkResult],
    query: Optional[str] = None
) -> EvidenceOutcome:
    """
    Assesses whether the retrieved chunks provide SUFFICIENT, UNCERTAIN, or MISSING evidence.
    
    Evidence Assessment Policy:
    1. Content length guard:
       Top chunk must have at least MIN_CONTENT_LENGTH_BYTES (80 bytes) of trimmed text.
       Shorter content is downgraded to UNCERTAIN (if normalized score >= 0.35) or MISSING.
    2. Hybrid match (both dense and keyword support):
       Requires normalized RRF score >= SUFFICIENT_NORMALIZED_THRESHOLD (0.70).
    3. Dense-only match:
       When only dense vector retrieval matches (no keyword support):
       - Requires normalized score >= DENSE_ONLY_SUFFICIENT_NORMALIZED_THRESHOLD (0.50).
       - AND cosine similarity >= DENSE_ONLY_MIN_SIMILARITY (0.75).
       - If query is provided, requires lexical/domain corroboration (at least one domain term in content)
         to prevent nearest-neighbor distractors (e.g. quantum entanglement, CRISPR) from becoming SUFFICIENT.
       - Dense-only matches lacking corroboration are downgraded to MISSING to prevent ungrounded generation.
    4. Keyword-only match:
       Capped at 0.5000 in 2-retriever RRF; cannot reach SUFFICIENT (0.70); evaluated against UNCERTAIN.
    5. Fallthrough:
       Top chunk with normalized RRF score >= UNCERTAIN_NORMALIZED_THRESHOLD (0.35) -> UNCERTAIN.
       Otherwise -> MISSING.
    """
    if not chunks:
        return EvidenceOutcome.MISSING

    top_chunk = chunks[0]
    score = top_chunk.normalized_score if top_chunk.normalized_score is not None else 0.0
    content_len = len(top_chunk.content.strip())

    if content_len < MIN_CONTENT_LENGTH_BYTES:
        if score >= UNCERTAIN_NORMALIZED_THRESHOLD:
            return EvidenceOutcome.UNCERTAIN
        return EvidenceOutcome.MISSING

    has_dense = top_chunk.vector_rank is not None and top_chunk.vector_rank > 0
    has_keyword = top_chunk.sparse_rank is not None and top_chunk.sparse_rank > 0
    sim_score = top_chunk.similarity_score

    # Case 1: Dual retriever support (or mathematically proven dual score >= 0.70)
    if score >= SUFFICIENT_NORMALIZED_THRESHOLD:
        return EvidenceOutcome.SUFFICIENT

    # Case 2: Dense-only match requiring dual criteria (score >= 0.50 AND similarity >= 0.75)
    if (has_dense or top_chunk.vector_rank is None) and not has_keyword:
        if (
            score >= DENSE_ONLY_SUFFICIENT_NORMALIZED_THRESHOLD
            and sim_score is not None
            and sim_score >= DENSE_ONLY_MIN_SIMILARITY
        ):
            # If query is provided, enforce domain corroboration to prevent out-of-syllabus distractors
            if query is not None:
                if check_lexical_corroboration(query, top_chunk.content):
                    return EvidenceOutcome.SUFFICIENT
                else:
                    return EvidenceOutcome.MISSING
            return EvidenceOutcome.SUFFICIENT

    # Case 3: Uncertain evidence
    if score >= UNCERTAIN_NORMALIZED_THRESHOLD:
        return EvidenceOutcome.UNCERTAIN

    return EvidenceOutcome.MISSING


_TABLE_EXISTS_CACHE: bool = False


def _summarize_cross_class_inputs(inputs: Dict[str, Any]) -> Dict[str, Any]:
    """Collapse query_embedding vectors before traceable_redact_inputs runs."""
    sanitized = dict(inputs)
    vec = sanitized.get("query_embedding")
    if isinstance(vec, (list, tuple)):
        sanitized["query_embedding"] = {"embedding_dim": len(vec)}
    return sanitized


class SupabaseRetrievalService:
    """Hybrid vector + full-text retrieval against Supabase / PostgreSQL."""

    def __init__(self, db: Optional[AsyncSession] = None):
        self.db = db

    def _finalize_retrieve_response(
        self,
        resp: RetrieveResponse,
        context: RAGRequestContext,
    ) -> RetrieveResponse:
        """Attach scalar RAG outcome metadata to the active retrieve span."""
        record_retrieval_metrics(
            resp.evidence_outcome,
            len(resp.chunks),
            resp.search_time_ms,
            has_error=bool(resp.error_detail)
            or resp.evidence_outcome == EvidenceOutcome.RETRIEVAL_ERROR,
        )
        if not is_wrapped_service_trace_suppressed("retriever"):
            top_chunk = resp.chunks[0] if resp.chunks else None
            safe_update_run(
                safe_get_current_run_tree(),
                metadata={
                    "evidence_outcome": resp.evidence_outcome.value,
                    "result_count": len(resp.chunks),
                    "search_time_ms": resp.search_time_ms,
                    "top_normalized_score": top_chunk.normalized_score if top_chunk else None,
                    "top_similarity_score": top_chunk.similarity_score if top_chunk else None,
                    "board": context.board,
                    "class_grade": context.class_grade,
                    "subject": context.subject,
                    "suggested_class": resp.suggested_class,
                    "suggested_subject": resp.suggested_subject,
                    "app_mode": context.app_mode.value,
                },
            )
        return resp

    @safe_traceable(
        name="SupabaseRetrievalService.retrieve",
        run_type="retriever",
        process_inputs=traceable_redact_inputs,
        process_outputs=traceable_redact_outputs,
    )
    async def retrieve(
        self,
        query: str,
        context: RAGRequestContext,
        top_k: int = 5
    ) -> RetrieveResponse:
        """
        Executes hybrid retrieval enforcing:
        - General Mode disabled with CORPUS_NOT_CONFIGURED
        - End-to-end deadline enforcement
        - Evidence assessment with calibrated thresholds
        - Zero silent fallthrough
        """
        start_time = time.perf_counter()

        # Mandatory Rule 8: General Mode RAG is disabled until a real corpus exists
        if context.app_mode == AppMode.GENERAL or context.corpus_scope == CorpusScope.GENERAL_DOCUMENTS:
            return self._finalize_retrieve_response(
                RetrieveResponse(
                    chunks=[],
                    evidence_outcome=EvidenceOutcome.CORPUS_NOT_CONFIGURED,
                    query_used=query,
                    search_time_ms=(time.perf_counter() - start_time) * 1000,
                    error_detail="General Mode RAG is disabled because no document corpus is configured for general queries in this release."
                ),
                context,
            )

        # Enforce curriculum target to prevent silent cross-curriculum broadening
        if context.app_mode == AppMode.STUDENT or context.corpus_scope == CorpusScope.CURRICULUM:
            if not context.board or not context.class_grade:
                return self._finalize_retrieve_response(
                    RetrieveResponse(
                        chunks=[],
                        evidence_outcome=EvidenceOutcome.MISSING,
                        query_used=query,
                        search_time_ms=(time.perf_counter() - start_time) * 1000,
                        error_detail="Curriculum target (board and class grade) is required for syllabus retrieval to prevent cross-curriculum broadening."
                    ),
                    context,
                )

        try:
            # Enforce overall retrieval deadline
            resp = await asyncio.wait_for(
                self._execute_hybrid_retrieval(query, context, top_k, start_time),
                timeout=settings.retrieval_timeout_seconds
            )
            return self._finalize_retrieve_response(resp, context)
        except asyncio.TimeoutError:
            if self.db:
                try:
                    await self.db.rollback()
                except Exception:
                    pass
            logger.error(f"Retrieval timed out after {settings.retrieval_timeout_seconds}s for query: {query}")
            return self._finalize_retrieve_response(
                RetrieveResponse(
                    chunks=[],
                    evidence_outcome=EvidenceOutcome.RETRIEVAL_ERROR,
                    query_used=query,
                    search_time_ms=(time.perf_counter() - start_time) * 1000,
                    error_detail=f"Online retrieval deadline ({settings.retrieval_timeout_seconds}s) exceeded."
                ),
                context,
            )
        except Exception as exc:
            if self.db:
                try:
                    await self.db.rollback()
                except Exception:
                    pass
            logger.error(f"Retrieval error: {exc}", exc_info=True)
            return self._finalize_retrieve_response(
                RetrieveResponse(
                    chunks=[],
                    evidence_outcome=EvidenceOutcome.RETRIEVAL_ERROR,
                    query_used=query,
                    search_time_ms=(time.perf_counter() - start_time) * 1000,
                    error_detail=str(exc)
                ),
                context,
            )

    async def _execute_hybrid_retrieval(
        self,
        query: str,
        context: RAGRequestContext,
        top_k: int,
        start_time: float
    ) -> RetrieveResponse:
        """Internal retrieval worker reading request-scoped client embedding from ContextVar."""
        client_payload = _client_embedding_ctx.get()
        query_embedding: Optional[List[float]] = None
        is_degraded_keyword = True
        embedding_meta: Dict[str, Any] = {"embedding_source": "none"}

        canonical_query = normalize_query(query)
        if (
            context.app_mode == AppMode.STUDENT
            and client_payload is not None
            and client_payload.embedding_query == canonical_query
        ):
            query_embedding = list(client_payload.query_embedding)
            is_degraded_keyword = False
            embedding_meta = {
                "embedding_source": "client",
                "embedding_model_id": client_payload.embedding_model_id,
                "embedding_version": client_payload.embedding_version,
                "embedding_dim": len(query_embedding),
            }
        elif client_payload is not None:
            logger.info(
                "Client embedding bypassed (query_mismatch=%s, app_mode=%s); using keyword-only retrieval.",
                client_payload.embedding_query != canonical_query,
                context.app_mode.value,
            )
            embedding_meta = {
                "embedding_source": "bypassed_query_mismatch",
                "embedding_model_id": client_payload.embedding_model_id,
                "embedding_version": client_payload.embedding_version,
                "embedding_dim": len(client_payload.query_embedding),
            }

        if not self.db:
            return RetrieveResponse(
                chunks=[],
                evidence_outcome=EvidenceOutcome.MISSING,
                query_used=query,
                search_time_ms=(time.perf_counter() - start_time) * 1000,
                error_detail="Database session unavailable for online retrieval."
            )

        # Check if syllabus_chunks table exists in DB (cached to avoid redundant catalog scans)
        global _TABLE_EXISTS_CACHE
        if not _TABLE_EXISTS_CACHE:
            try:
                await self.db.execute(text("SELECT 1 FROM syllabus_chunks LIMIT 1;"))
                _TABLE_EXISTS_CACHE = True
            except Exception:
                return RetrieveResponse(
                    chunks=[],
                    evidence_outcome=EvidenceOutcome.MISSING,
                    query_used=query,
                    search_time_ms=(time.perf_counter() - start_time) * 1000,
                    error_detail="No authorized syllabus curriculum chunks table found in database."
                )

        norm_board = context.board.strip().upper() if context.board else None
        norm_class = context.class_grade.strip() if context.class_grade else None
        norm_subject = canonical_subject_name(context.subject) if context.subject else None

        filter_clauses = []
        base_params: Dict[str, Any] = {"query": query}
        if norm_board:
            filter_clauses.append("AND sc.board = :board")
            base_params["board"] = norm_board
        if norm_class:
            filter_clauses.append("AND sc.class_grade = :class_grade")
            base_params["class_grade"] = norm_class
        if norm_subject:
            if norm_class in ("11", "12") and norm_subject == "Science":
                filter_clauses.append("AND sc.subject IN ('Physics', 'Chemistry', 'Biology')")
            else:
                filter_clauses.append("AND sc.subject = :subject")
                base_params["subject"] = norm_subject
        dynamic_filters = "\n                      ".join(filter_clauses)

        if not is_degraded_keyword and query_embedding is not None:
            sql = f"""
                WITH vector_matches AS (
                    SELECT sc.id, sc.content, sc.board, sc.class_grade, sc.subject, sc.chapter, sc.section,
                           sc.textbook_title, sc.page_reference, sc.source_id, sc.corpus_version,
                           sd.source_url as doc_source_url, sd.ingestion_status as doc_ingestion_status, sd.title as doc_title,
                           (1.0 - (sc.embedding <=> CAST(:embedding AS vector))) AS similarity_score,
                           ROW_NUMBER() OVER (ORDER BY sc.embedding <=> CAST(:embedding AS vector)) AS rank
                    FROM syllabus_chunks sc
                    JOIN syllabus_documents sd ON sc.document_id = sd.id
                    WHERE (sc.embedding <=> CAST(:embedding AS vector)) < :max_cosine_distance
                      AND sd.source_url IS NOT NULL AND sd.source_url != ''
                      AND (sd.source_url LIKE '%cbseacademic.nic.in%' OR sd.source_url LIKE '%cbse.gov.in%')
                      AND sd.source_url NOT LIKE '%ncert.nic.in%'
                      AND sc.board = sd.board AND sc.class_grade = sd.class_grade AND sc.subject = sd.subject
                      AND (sd.ingestion_status IS NULL OR sd.ingestion_status NOT IN ('rejected', 'failed', 'pending'))
                      AND sd.title IS NOT NULL AND sd.title != ''
                      {dynamic_filters}
                    LIMIT 20
                ),
                keyword_matches AS (
                    SELECT sc.id, sc.content, sc.board, sc.class_grade, sc.subject, sc.chapter, sc.section,
                           sc.textbook_title, sc.page_reference, sc.source_id, sc.corpus_version,
                           sd.source_url as doc_source_url, sd.ingestion_status as doc_ingestion_status, sd.title as doc_title,
                           ROW_NUMBER() OVER (ORDER BY ts_rank_cd(to_tsvector('english', sc.content), plainto_tsquery('english', :query)) DESC) AS rank
                    FROM syllabus_chunks sc
                    JOIN syllabus_documents sd ON sc.document_id = sd.id
                    WHERE to_tsvector('english', sc.content) @@ plainto_tsquery('english', :query)
                      AND sd.source_url IS NOT NULL AND sd.source_url != ''
                      AND (sd.source_url LIKE '%cbseacademic.nic.in%' OR sd.source_url LIKE '%cbse.gov.in%')
                      AND sd.source_url NOT LIKE '%ncert.nic.in%'
                      AND sc.board = sd.board AND sc.class_grade = sd.class_grade AND sc.subject = sd.subject
                      AND (sd.ingestion_status IS NULL OR sd.ingestion_status NOT IN ('rejected', 'failed', 'pending'))
                      AND sd.title IS NOT NULL AND sd.title != ''
                      {dynamic_filters}
                    LIMIT 20
                )
                SELECT 
                    COALESCE(v.id, k.id) as id,
                    COALESCE(v.content, k.content) as content,
                    COALESCE(v.board, k.board) as board,
                    COALESCE(v.class_grade, k.class_grade) as class_grade,
                    COALESCE(v.subject, k.subject) as subject,
                    COALESCE(v.chapter, k.chapter) as chapter,
                    COALESCE(v.section, k.section) as section,
                    COALESCE(v.textbook_title, k.textbook_title) as textbook_title,
                    COALESCE(v.page_reference, k.page_reference) as page_reference,
                    COALESCE(v.source_id, k.source_id) as source_id,
                    COALESCE(v.corpus_version, k.corpus_version) as corpus_version,
                    COALESCE(v.doc_source_url, k.doc_source_url) as doc_source_url,
                    COALESCE(v.doc_ingestion_status, k.doc_ingestion_status) as doc_ingestion_status,
                    COALESCE(v.doc_title, k.doc_title) as doc_title,
                    v.rank as vector_rank,
                    k.rank as keyword_rank,
                    v.similarity_score as similarity_score
                FROM vector_matches v
                FULL OUTER JOIN keyword_matches k ON v.id = k.id;
            """
            params = {
                **base_params,
                "embedding": str(query_embedding),
                "max_cosine_distance": DENSE_MAX_COSINE_DISTANCE,
            }
        else:
            sql = f"""
                SELECT sc.id, sc.content, sc.board, sc.class_grade, sc.subject, sc.chapter, sc.section,
                       sc.textbook_title, sc.page_reference, sc.source_id, sc.corpus_version,
                       sd.source_url as doc_source_url, sd.ingestion_status as doc_ingestion_status, sd.title as doc_title,
                       NULL as vector_rank,
                       ROW_NUMBER() OVER (ORDER BY ts_rank_cd(to_tsvector('english', sc.content), plainto_tsquery('english', :query)) DESC) AS keyword_rank,
                       NULL as similarity_score
                FROM syllabus_chunks sc
                JOIN syllabus_documents sd ON sc.document_id = sd.id
                WHERE to_tsvector('english', sc.content) @@ plainto_tsquery('english', :query)
                  AND sd.source_url IS NOT NULL AND sd.source_url != ''
                  AND (sd.source_url LIKE '%cbseacademic.nic.in%' OR sd.source_url LIKE '%cbse.gov.in%')
                  AND sd.source_url NOT LIKE '%ncert.nic.in%'
                  AND sc.board = sd.board AND sc.class_grade = sd.class_grade AND sc.subject = sd.subject
                  AND (sd.ingestion_status IS NULL OR sd.ingestion_status NOT IN ('rejected', 'failed', 'pending'))
                  AND sd.title IS NOT NULL AND sd.title != ''
                  {dynamic_filters}
                LIMIT 20;
            """
            params = base_params

        async with safe_trace(
            "SupabaseRetrievalService.hybrid_sql_search",
            run_type="retriever",
            metadata={
                "mode": "degraded_keyword" if is_degraded_keyword else "hybrid_vector_keyword",
                "board": norm_board,
                "class_grade": norm_class,
                "subject": norm_subject,
                **embedding_meta,
            },
        ) as sql_run:
            result = await self.db.execute(text(sql), params)
            rows = result.fetchall()
            vector_match_count = sum(
                1
                for row in rows
                if isinstance(getattr(row, "vector_rank", None), (int, float))
                and not isinstance(getattr(row, "vector_rank", None), bool)
                and getattr(row, "vector_rank", 0) > 0
            )
            keyword_match_count = sum(
                1
                for row in rows
                if isinstance(getattr(row, "keyword_rank", None), (int, float))
                and not isinstance(getattr(row, "keyword_rank", None), bool)
                and getattr(row, "keyword_rank", 0) > 0
            )
            sql_metrics = {
                "row_count": len(rows),
                "vector_match_count": vector_match_count,
                "keyword_match_count": keyword_match_count,
            }
            safe_update_run(sql_run, outputs=sql_metrics, metadata=sql_metrics)

        if not rows:
            # Check for cross-class curriculum match before concluding MISSING
            if context.class_grade:
                cross_resp = await self._execute_cross_class_search(query, context, query_embedding, start_time)
                if cross_resp is not None:
                    return cross_resp

            return RetrieveResponse(
                chunks=[],
                evidence_outcome=EvidenceOutcome.MISSING,
                query_used=query,
                search_time_ms=(time.perf_counter() - start_time) * 1000,
            )

        scored_chunks: List[ChunkResult] = []
        top_chunks: List[ChunkResult] = []
        returned_chunks: List[ChunkResult] = []
        outcome = EvidenceOutcome.MISSING

        async with safe_trace(
            "SupabaseRetrievalService.rrf_and_evidence_assessment",
            run_type="chain",
            metadata={
                "rrf_k": RRF_K,
                "sufficient_threshold": SUFFICIENT_NORMALIZED_THRESHOLD,
                "dense_only_threshold": DENSE_ONLY_SUFFICIENT_NORMALIZED_THRESHOLD,
                "uncertain_threshold": UNCERTAIN_NORMALIZED_THRESHOLD,
            },
        ) as rrf_run:
            for row in rows:
                # Validate document against authoritative curriculum manifest
                doc_url = getattr(row, "doc_source_url", None)
                doc_status = getattr(row, "doc_ingestion_status", None)
                doc_title = getattr(row, "doc_title", None)
                if doc_url is not None and isinstance(doc_url, str):
                    if not curriculum_manifest_registry.is_authorized(
                        board=row.board,
                        class_grade=row.class_grade,
                        subject=row.subject,
                        source_url=doc_url,
                        ingestion_status=doc_status,
                        title=doc_title,
                    ):
                        continue

                v_rank = row.vector_rank
                k_rank = row.keyword_rank
                raw_rrf, normalized = compute_rrf_score(v_rank, k_rank)

                scored_chunks.append(
                    ChunkResult(
                        chunk_id=str(row.id),
                        content=row.content,
                        board=row.board,
                        class_grade=row.class_grade,
                        subject=row.subject,
                        chapter=row.chapter,
                        section=row.section,
                        textbook_title=row.textbook_title,
                        page_reference=row.page_reference,
                        source_id=row.source_id,
                        corpus_version=row.corpus_version,
                        relevance_score=normalized,
                        raw_rrf_score=raw_rrf,
                        normalized_score=normalized,
                        similarity_score=float(row.similarity_score) if row.similarity_score is not None else None,
                        vector_rank=row.vector_rank,
                        sparse_rank=row.keyword_rank,
                    )
                )

            if scored_chunks:
                # Sort descending by normalized score, with similarity_score and chunk_id as deterministic tie-breakers
                scored_chunks.sort(
                    key=lambda c: (
                        c.normalized_score or 0.0,
                        c.similarity_score or 0.0,
                        str(c.chunk_id or ""),
                    ),
                    reverse=True,
                )
                top_chunks = scored_chunks[:top_k]

                if is_degraded_keyword:
                    top_c = top_chunks[0]
                    if len(top_c.content.strip()) >= MIN_CONTENT_LENGTH_BYTES and (top_c.normalized_score or 0.0) >= UNCERTAIN_NORMALIZED_THRESHOLD:
                        outcome = EvidenceOutcome.DEGRADED_KEYWORD_ONLY
                    else:
                        outcome = EvidenceOutcome.MISSING
                else:
                    outcome = assess_evidence_outcome(top_chunks, query=query)

                # When evidence outcome is MISSING, clear candidate chunks so downstream prompt assembly
                # and evaluation metrics correctly observe zero evidence rather than ungrounded distractors.
                returned_chunks = top_chunks if outcome != EvidenceOutcome.MISSING else []

            top_candidate = top_chunks[0] if top_chunks else None
            rrf_metrics = {
                "candidate_count": len(rows),
                "authorized_count": len(scored_chunks),
                "returned_count": len(returned_chunks),
                "evidence_outcome": outcome.value,
                "top_raw_rrf": top_candidate.raw_rrf_score if top_candidate else None,
                "top_normalized_score": top_candidate.normalized_score if top_candidate else None,
                "top_similarity_score": top_candidate.similarity_score if top_candidate else None,
                "is_degraded_keyword": is_degraded_keyword,
            }
            safe_update_run(rrf_run, outputs=rrf_metrics, metadata=rrf_metrics)

        if not scored_chunks:
            # All candidates were rejected by manifest authorization gating. Check cross-class fallback
            if context.class_grade:
                cross_resp = await self._execute_cross_class_search(query, context, query_embedding, start_time)
                if cross_resp is not None:
                    return cross_resp

            return RetrieveResponse(
                chunks=[],
                evidence_outcome=EvidenceOutcome.MISSING,
                query_used=query,
                search_time_ms=(time.perf_counter() - start_time) * 1000,
            )

        # If outcome is MISSING for this class, check for cross-class match
        if outcome == EvidenceOutcome.MISSING and context.class_grade:
            cross_resp = await self._execute_cross_class_search(query, context, query_embedding, start_time)
            if cross_resp is not None:
                return cross_resp

        return RetrieveResponse(
            chunks=returned_chunks,
            evidence_outcome=outcome,
            query_used=query,
            search_time_ms=(time.perf_counter() - start_time) * 1000,
        )

    @safe_traceable(
        name="SupabaseRetrievalService.cross_class_search",
        run_type="retriever",
        process_inputs=_summarize_cross_class_inputs,
        process_outputs=traceable_redact_outputs,
    )
    async def _execute_cross_class_search(
        self,
        query: str,
        context: RAGRequestContext,
        query_embedding: Optional[List[float]],
        start_time: float,
    ) -> Optional[RetrieveResponse]:
        """
        Executes cross-class curriculum search when the topic is missing from the active class/subject.
        Discovers if the requested topic belongs to another class or subject within the authorized syllabus.
        """
        if not is_wrapped_service_trace_suppressed("retriever"):
            safe_update_run(
                safe_get_current_run_tree(),
                metadata={
                    "board": context.board,
                    "matched": False,
                },
            )
        if not self.db or not context.board:
            return None

        norm_board = context.board.strip().upper()
        norm_class = context.class_grade.strip() if context.class_grade else ""
        norm_subject = canonical_subject_name(context.subject) if context.subject else None
        if norm_subject and norm_class in ("11", "12") and norm_subject == "Science":
            exclude_clause = "AND NOT (sc.class_grade = :class_grade AND sc.subject IN ('Physics', 'Chemistry', 'Biology'))"
            norm_subject_param = None
        elif norm_subject:
            exclude_clause = "AND NOT (sc.class_grade = :class_grade AND sc.subject = :subject)"
            norm_subject_param = norm_subject
        else:
            exclude_clause = "AND NOT (sc.class_grade = :class_grade)"
            norm_subject_param = None

        try:
            if query_embedding is not None:
                cross_sql = f"""
                    WITH vector_matches AS (
                        SELECT sc.id, sc.content, sc.board, sc.class_grade, sc.subject, sc.chapter, sc.section,
                               sc.textbook_title, sc.page_reference, sc.source_id, sc.corpus_version,
                               sd.source_url as doc_source_url, sd.ingestion_status as doc_ingestion_status, sd.title as doc_title,
                               (1.0 - (sc.embedding <=> CAST(:embedding AS vector))) AS similarity_score,
                               ROW_NUMBER() OVER (ORDER BY sc.embedding <=> CAST(:embedding AS vector)) AS rank
                        FROM syllabus_chunks sc
                        JOIN syllabus_documents sd ON sc.document_id = sd.id
                        WHERE (sc.embedding <=> CAST(:embedding AS vector)) < :max_cosine_distance
                          AND sd.source_url IS NOT NULL AND sd.source_url != ''
                          AND (sd.source_url LIKE '%cbseacademic.nic.in%' OR sd.source_url LIKE '%cbse.gov.in%')
                          AND sd.source_url NOT LIKE '%ncert.nic.in%'
                          AND sc.board = sd.board AND sc.class_grade = sd.class_grade AND sc.subject = sd.subject
                          AND (sd.ingestion_status IS NULL OR sd.ingestion_status NOT IN ('rejected', 'failed', 'pending'))
                          AND sd.title IS NOT NULL AND sd.title != ''
                          AND sc.board = :board
                          {exclude_clause}
                        LIMIT 10
                    ),
                    keyword_matches AS (
                        SELECT sc.id, sc.content, sc.board, sc.class_grade, sc.subject, sc.chapter, sc.section,
                               sc.textbook_title, sc.page_reference, sc.source_id, sc.corpus_version,
                               sd.source_url as doc_source_url, sd.ingestion_status as doc_ingestion_status, sd.title as doc_title,
                               ROW_NUMBER() OVER (ORDER BY ts_rank_cd(to_tsvector('english', sc.content), plainto_tsquery('english', :query)) DESC) AS rank
                        FROM syllabus_chunks sc
                        JOIN syllabus_documents sd ON sc.document_id = sd.id
                        WHERE to_tsvector('english', sc.content) @@ plainto_tsquery('english', :query)
                          AND sd.source_url IS NOT NULL AND sd.source_url != ''
                          AND (sd.source_url LIKE '%cbseacademic.nic.in%' OR sd.source_url LIKE '%cbse.gov.in%')
                          AND sd.source_url NOT LIKE '%ncert.nic.in%'
                          AND sc.board = sd.board AND sc.class_grade = sd.class_grade AND sc.subject = sd.subject
                          AND (sd.ingestion_status IS NULL OR sd.ingestion_status NOT IN ('rejected', 'failed', 'pending'))
                          AND sd.title IS NOT NULL AND sd.title != ''
                          AND sc.board = :board
                          {exclude_clause}
                        LIMIT 10
                    )
                    SELECT 
                        COALESCE(v.id, k.id) as id,
                        COALESCE(v.content, k.content) as content,
                        COALESCE(v.board, k.board) as board,
                        COALESCE(v.class_grade, k.class_grade) as class_grade,
                        COALESCE(v.subject, k.subject) as subject,
                        COALESCE(v.chapter, k.chapter) as chapter,
                        COALESCE(v.section, k.section) as section,
                        COALESCE(v.textbook_title, k.textbook_title) as textbook_title,
                        COALESCE(v.page_reference, k.page_reference) as page_reference,
                        COALESCE(v.source_id, k.source_id) as source_id,
                        COALESCE(v.corpus_version, k.corpus_version) as corpus_version,
                        COALESCE(v.doc_source_url, k.doc_source_url) as doc_source_url,
                        COALESCE(v.doc_ingestion_status, k.doc_ingestion_status) as doc_ingestion_status,
                        COALESCE(v.doc_title, k.doc_title) as doc_title,
                        v.rank as vector_rank,
                        k.rank as keyword_rank,
                        v.similarity_score as similarity_score
                    FROM vector_matches v
                    FULL OUTER JOIN keyword_matches k ON v.id = k.id;
                """
                cross_params = {
                    "embedding": str(query_embedding),
                    "query": query,
                    "max_cosine_distance": DENSE_MAX_COSINE_DISTANCE,
                    "board": norm_board,
                    "class_grade": norm_class,
                }
                if norm_subject_param:
                    cross_params["subject"] = norm_subject_param
            else:
                cross_sql = f"""
                    SELECT sc.id, sc.content, sc.board, sc.class_grade, sc.subject, sc.chapter, sc.section,
                           sc.textbook_title, sc.page_reference, sc.source_id, sc.corpus_version,
                           sd.source_url as doc_source_url, sd.ingestion_status as doc_ingestion_status, sd.title as doc_title,
                           NULL as vector_rank,
                           ROW_NUMBER() OVER (ORDER BY ts_rank_cd(to_tsvector('english', sc.content), plainto_tsquery('english', :query)) DESC) AS keyword_rank,
                           NULL as similarity_score
                    FROM syllabus_chunks sc
                    JOIN syllabus_documents sd ON sc.document_id = sd.id
                    WHERE to_tsvector('english', sc.content) @@ plainto_tsquery('english', :query)
                      AND sd.source_url IS NOT NULL AND sd.source_url != ''
                      AND (sd.source_url LIKE '%cbseacademic.nic.in%' OR sd.source_url LIKE '%cbse.gov.in%')
                      AND sd.source_url NOT LIKE '%ncert.nic.in%'
                      AND sc.board = sd.board AND sc.class_grade = sd.class_grade AND sc.subject = sd.subject
                      AND (sd.ingestion_status IS NULL OR sd.ingestion_status NOT IN ('rejected', 'failed', 'pending'))
                      AND sd.title IS NOT NULL AND sd.title != ''
                      AND sc.board = :board
                      {exclude_clause}
                    LIMIT 10;
                """
                cross_params = {
                    "query": query,
                    "board": norm_board,
                    "class_grade": norm_class,
                }
                if norm_subject_param:
                    cross_params["subject"] = norm_subject_param

            res = await self.db.execute(text(cross_sql), cross_params)
            rows = res.fetchall()
            if not rows:
                return None

            cross_chunks: List[ChunkResult] = []
            for row in rows:
                # Validate against authoritative manifest
                doc_url = getattr(row, "doc_source_url", None)
                doc_status = getattr(row, "doc_ingestion_status", None)
                doc_title = getattr(row, "doc_title", None)
                if doc_url is not None and isinstance(doc_url, str):
                    if not curriculum_manifest_registry.is_authorized(
                        board=row.board,
                        class_grade=row.class_grade,
                        subject=row.subject,
                        source_url=doc_url,
                        ingestion_status=doc_status,
                        title=doc_title,
                    ):
                        continue
                v_rank = row.vector_rank
                k_rank = row.keyword_rank
                raw_rrf, normalized = compute_rrf_score(v_rank, k_rank)
                cross_chunks.append(
                    ChunkResult(
                        chunk_id=str(row.id),
                        content=row.content,
                        board=row.board,
                        class_grade=row.class_grade,
                        subject=row.subject,
                        chapter=row.chapter,
                        section=row.section,
                        textbook_title=row.textbook_title,
                        page_reference=row.page_reference,
                        source_id=row.source_id,
                        corpus_version=row.corpus_version,
                        relevance_score=normalized,
                        raw_rrf_score=raw_rrf,
                        normalized_score=normalized,
                        similarity_score=float(row.similarity_score) if row.similarity_score is not None else None,
                        vector_rank=v_rank,
                        sparse_rank=k_rank,
                    )
                )

            if not cross_chunks:
                return None

            cross_chunks.sort(
                key=lambda c: (c.normalized_score or 0.0, c.similarity_score or 0.0),
                reverse=True
            )

            top_cross = cross_chunks[0]
            is_relevant = (top_cross.normalized_score or 0.0) >= UNCERTAIN_NORMALIZED_THRESHOLD
            if (top_cross.similarity_score or 0.0) >= 0.70:
                is_relevant = True

            if is_relevant and check_lexical_corroboration(query, top_cross.content):
                logger.info(
                    f"Cross-class curriculum match found: query='{query}' -> Class {top_cross.class_grade} "
                    f"{top_cross.subject} (Chapter: {top_cross.chapter})"
                )
                if not is_wrapped_service_trace_suppressed("retriever"):
                    safe_update_run(
                        safe_get_current_run_tree(),
                        metadata={
                            "board": norm_board,
                            "matched": True,
                            "suggested_class": top_cross.class_grade,
                            "suggested_subject": top_cross.subject,
                        },
                    )
                return RetrieveResponse(
                    chunks=[],
                    evidence_outcome=EvidenceOutcome.CROSS_CURRICULUM_MATCH,
                    query_used=query,
                    search_time_ms=(time.perf_counter() - start_time) * 1000,
                    suggested_class=top_cross.class_grade,
                    suggested_subject=top_cross.subject,
                    suggested_chapter=top_cross.chapter,
                )
        except Exception as e:
            logger.warning(f"Cross-class search encountered an exception: {e}")
        return None

