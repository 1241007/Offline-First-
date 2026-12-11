"""Authenticated RAG retrieval endpoint."""

import logging
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.deps import get_current_user_id, get_db
from app.observability.langsmith_config import build_trace_metadata
from app.observability.tracing import safe_trace, safe_update_run
from app.repositories.profile_repository import ProfileRepository
from app.schemas.rag import RetrieveRequest, RetrieveResponse
from app.services.supabase_retrieval_service import (
    SupabaseRetrievalService,
    _client_embedding_ctx,
    build_client_embedding_payload,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/retrieve", tags=["RAG Retrieval"])


@router.post("", response_model=RetrieveResponse)
async def retrieve_chunks(
    request: RetrieveRequest,
    user_id: str = Depends(get_current_user_id),
    db: AsyncSession = Depends(get_db),
) -> RetrieveResponse:
    """
    Authenticated endpoint to retrieve relevant curriculum chunks.
    
    Enforces:
    - User authentication
    - Context-aware retrieval with user profile resolution
    - General Mode policy (returns CORPUS_NOT_CONFIGURED)
    - Curriculum isolation (prevents silent query broadening)
    - Calibrated RRF evidence scoring
    - Retrieval timeout deadlines
    """
    if not request.query.strip():
        raise HTTPException(status_code=400, detail="Query cannot be empty")

    cleaned_query = request.query.strip()
    root_metadata = build_trace_metadata(
        user_id=user_id,
        surface="retrieve_api",
        extra={
            "app_mode": request.context.app_mode.value,
            "corpus_scope": request.context.corpus_scope.value,
            "board": request.context.board,
            "class_grade": request.context.class_grade,
            "subject": request.context.subject,
        },
    )

    async with safe_trace(
        "EduNova AI Request",
        run_type="chain",
        inputs={
            "query": cleaned_query,
            "top_k": request.top_k,
            "app_mode": request.context.app_mode.value,
            "board": request.context.board,
            "class_grade": request.context.class_grade,
            "subject": request.context.subject,
        },
        metadata=root_metadata,
    ) as root_run:
        # Resolve profile context if omitted from request
        profile_repo = ProfileRepository(db)
        profile = await profile_repo.get_by_user_id(user_id)
        if profile:
            if not request.context.board and profile.board:
                request.context.board = profile.board
            if not request.context.class_grade and profile.class_grade:
                request.context.class_grade = profile.class_grade
            if not request.context.subject and profile.subject:
                request.context.subject = profile.subject
            if not request.context.language and profile.preferred_language:
                request.context.language = profile.preferred_language

        service = SupabaseRetrievalService(db)
        embedding_payload = build_client_embedding_payload(
            request.query_embedding,
            request.embedding_query,
            request.embedding_model_id,
            request.embedding_version,
        )
        token = _client_embedding_ctx.set(embedding_payload)
        try:
            resp = await service.retrieve(
                query=cleaned_query,
                context=request.context,
                top_k=request.top_k,
            )
        finally:
            _client_embedding_ctx.reset(token)
        safe_update_run(
            root_run,
            outputs=resp,
            metadata={
                "evidence_outcome": resp.evidence_outcome.value,
                "result_count": len(resp.chunks),
                "search_time_ms": resp.search_time_ms,
                "board": request.context.board,
                "class_grade": request.context.class_grade,
                "subject": request.context.subject,
            },
            end=True,
        )
        return resp

