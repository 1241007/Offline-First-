"""RAG schemas for EduNova."""

import math
from datetime import datetime
from enum import Enum
from typing import List, Optional, Dict, Any
from pydantic import BaseModel, Field, model_validator


EXPECTED_EMBEDDING_DIM = 384
EXPECTED_EMBEDDING_MODEL_ID = "intfloat/multilingual-e5-small"
EXPECTED_EMBEDDING_VERSION = "1.0"
EMBEDDING_MIN_L2_NORM = 0.9
EMBEDDING_MAX_L2_NORM = 1.1


def validate_client_embedding_fields(
    query_embedding: Optional[List[float]],
    embedding_query: Optional[str],
    embedding_model_id: Optional[str],
    embedding_version: Optional[str],
) -> None:
    """
    Validate paired client-side embedding fields (all-or-none).
    Never includes raw vector floats or norms in raised error messages.
    """
    fields = (query_embedding, embedding_query, embedding_model_id, embedding_version)
    present_count = sum(1 for item in fields if item is not None)
    if present_count == 0:
        return
    if present_count != 4:
        raise ValueError(
            "query_embedding, embedding_query, embedding_model_id, and embedding_version "
            "must all be provided together or all omitted."
        )

    if not isinstance(embedding_query, str) or not embedding_query.strip():
        raise ValueError("embedding_query must be a non-empty string.")
    if embedding_model_id != EXPECTED_EMBEDDING_MODEL_ID:
        raise ValueError(
            f"embedding_model_id must be '{EXPECTED_EMBEDDING_MODEL_ID}'."
        )
    if embedding_version != EXPECTED_EMBEDDING_VERSION:
        raise ValueError(
            f"embedding_version must be '{EXPECTED_EMBEDDING_VERSION}'."
        )

    if not isinstance(query_embedding, list) or len(query_embedding) != EXPECTED_EMBEDDING_DIM:
        raise ValueError(
            f"query_embedding must be a list of exactly {EXPECTED_EMBEDDING_DIM} finite floats."
        )

    sq_sum = 0.0
    for val in query_embedding:
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
            raise ValueError(
                "query_embedding must contain only finite floating-point numbers."
            )
        fval = float(val)
        sq_sum += fval * fval

    l2_norm = math.sqrt(sq_sum)
    if not (EMBEDDING_MIN_L2_NORM <= l2_norm <= EMBEDDING_MAX_L2_NORM):
        raise ValueError(
            f"query_embedding L2 norm must be within [{EMBEDDING_MIN_L2_NORM}, {EMBEDDING_MAX_L2_NORM}]."
        )


class RouteDecision(str, Enum):
    DIRECT = "DIRECT"
    RAG = "RAG"


class CorpusScope(str, Enum):
    CURRICULUM = "curriculum"
    GENERAL_DOCUMENTS = "general_documents"


class EvidenceOutcome(str, Enum):
    SUFFICIENT = "SUFFICIENT"
    UNCERTAIN = "UNCERTAIN"
    MISSING = "MISSING"
    RETRIEVAL_ERROR = "RETRIEVAL_ERROR"
    CORPUS_NOT_CONFIGURED = "CORPUS_NOT_CONFIGURED"
    CROSS_CURRICULUM_MATCH = "CROSS_CURRICULUM_MATCH"
    DEGRADED_KEYWORD_ONLY = "DEGRADED_KEYWORD_ONLY"
    CURRICULUM_COVERAGE_INCOMPLETE = "CURRICULUM_COVERAGE_INCOMPLETE"


class AppMode(str, Enum):
    STUDENT = "student"
    GENERAL = "general"


class RAGRequestContext(BaseModel):
    """Carries all routing and retrieval context through the pipeline."""
    execution_mode: str = "ONLINE"  # "ONLINE" or "OFFLINE"
    app_mode: AppMode = AppMode.GENERAL
    board: Optional[str] = None
    class_grade: Optional[str] = None
    subject: Optional[str] = None
    language: Optional[str] = "en"
    explanation_mode: str = "general"
    conversation_history: List[Dict[str, Any]] = Field(default_factory=list)
    standalone_query: Optional[str] = None
    selected_chapter: Optional[str] = None
    corpus_scope: CorpusScope = CorpusScope.CURRICULUM
    corpus_version: Optional[str] = None
    domain_classification: Optional[Dict[str, Any]] = None


class RetrieveRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=1000)
    context: RAGRequestContext = Field(default_factory=RAGRequestContext)
    top_k: int = Field(default=5, ge=1, le=20)
    query_embedding: Optional[List[float]] = None
    embedding_query: Optional[str] = None
    embedding_model_id: Optional[str] = None
    embedding_version: Optional[str] = None

    @model_validator(mode="after")
    def _validate_embeddings(self) -> "RetrieveRequest":
        validate_client_embedding_fields(
            self.query_embedding,
            self.embedding_query,
            self.embedding_model_id,
            self.embedding_version,
        )
        return self


class ChunkResult(BaseModel):
    chunk_id: str
    content: str
    board: Optional[str] = None
    class_grade: Optional[str] = None
    subject: Optional[str] = None
    chapter: Optional[str] = None
    section: Optional[str] = None
    textbook_title: Optional[str] = None
    page_reference: Optional[str] = None
    source_id: Optional[str] = None
    corpus_version: Optional[str] = None
    relevance_score: Optional[float] = None
    raw_rrf_score: Optional[float] = None
    normalized_score: Optional[float] = None
    similarity_score: Optional[float] = None
    vector_rank: Optional[int] = None
    sparse_rank: Optional[int] = None


class RetrieveResponse(BaseModel):
    chunks: List[ChunkResult] = Field(default_factory=list)
    evidence_outcome: EvidenceOutcome = EvidenceOutcome.MISSING
    query_used: str = ""
    search_time_ms: Optional[float] = None
    error_detail: Optional[str] = None
    suggested_class: Optional[str] = None
    suggested_subject: Optional[str] = None
    suggested_chapter: Optional[str] = None


class RetrievalMissRecord(BaseModel):
    query: str
    board: Optional[str] = None
    class_grade: Optional[str] = None
    subject: Optional[str] = None
    corpus_scope: str = "curriculum"
    corpus_version: Optional[str] = None
    search_backend: str = "unknown"
    top_score: Optional[float] = None
    timestamp: datetime = Field(default_factory=lambda: datetime.now())
