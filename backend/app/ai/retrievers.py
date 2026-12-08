"""LangChain BaseRetriever adapter wrapping EduNova's SupabaseRetrievalService."""

from contextvars import ContextVar
from typing import Any, Mapping, Optional, Sequence

from langchain_core.callbacks import (
    AsyncCallbackManagerForRetrieverRun,
    CallbackManagerForRetrieverRun,
)
from langchain_core.documents import Document
from langchain_core.retrievers import BaseRetriever
from langchain_core.runnables import RunnableConfig
from pydantic import Field

from app.observability.tracing import safe_update_run, suppress_wrapped_service_trace
from app.schemas.rag import (
    ChunkResult,
    EvidenceOutcome,
    RAGRequestContext,
    RetrieveResponse,
)
from app.services.supabase_retrieval_service import SupabaseRetrievalService

__all__ = [
    "SupabaseRetriever",
    "chunk_to_document",
    "documents_to_retrieve_response",
]

_retriever_call_config_var: ContextVar[Optional[dict[str, Any]]] = ContextVar(
    "_retriever_call_config_var",
    default=None,
)


def chunk_to_document(
    chunk: ChunkResult,
    response: Optional[RetrieveResponse] = None,
    context: Optional[RAGRequestContext] = None,
) -> Document:
    """Convert a ChunkResult into a LangChain Document preserving full provenance and scoring."""
    metadata: dict[str, Any] = {
        "chunk_id": chunk.chunk_id,
        "board": chunk.board,
        "class_grade": chunk.class_grade,
        "subject": chunk.subject,
        "chapter": chunk.chapter,
        "section": chunk.section,
        "textbook_title": chunk.textbook_title,
        "page_reference": chunk.page_reference,
        "source_id": chunk.source_id,
        "corpus_version": chunk.corpus_version,
        "relevance_score": chunk.relevance_score,
        "raw_rrf_score": chunk.raw_rrf_score,
        "normalized_score": chunk.normalized_score,
        "similarity_score": chunk.similarity_score,
        "vector_rank": chunk.vector_rank,
        "sparse_rank": chunk.sparse_rank,
        "evidence_outcome": response.evidence_outcome.value if response is not None else None,
        "query_used": response.query_used if response is not None else None,
        "search_time_ms": response.search_time_ms if response is not None else None,
        "error_detail": response.error_detail if response is not None else None,
        "app_mode": context.app_mode.value if context is not None else None,
        "suggested_class": response.suggested_class if response is not None else None,
        "suggested_subject": response.suggested_subject if response is not None else None,
        "suggested_chapter": response.suggested_chapter if response is not None else None,
    }
    return Document(
        id=chunk.chunk_id,
        page_content=chunk.content,
        metadata=metadata,
    )


def _first_meta_value(documents: Sequence[Document], key: str) -> Any:
    for doc in documents:
        meta = doc.metadata if isinstance(doc.metadata, Mapping) else None
        if meta is not None and meta.get(key) is not None:
            return meta.get(key)
    return None


def documents_to_retrieve_response(
    documents: Sequence[Document],
    *,
    query: str = "",
    fallback_response: Optional[RetrieveResponse] = None,
) -> RetrieveResponse:
    """Reconstruct a RetrieveResponse from LangChain Documents with empty-chunk fallback."""
    if not documents:
        if fallback_response is not None:
            if query and not fallback_response.query_used:
                return fallback_response.model_copy(update={"query_used": query}, deep=True)
            return fallback_response.model_copy(deep=True)
        return RetrieveResponse(
            chunks=[],
            evidence_outcome=EvidenceOutcome.MISSING,
            query_used=query,
        )

    chunks: list[ChunkResult] = []
    for doc in documents:
        meta = doc.metadata if isinstance(doc.metadata, Mapping) else {}
        raw_chunk_id = meta.get("chunk_id")
        if raw_chunk_id is not None:
            resolved_chunk_id = str(raw_chunk_id)
        elif doc.id is not None:
            resolved_chunk_id = str(doc.id)
        else:
            resolved_chunk_id = ""

        chunks.append(
            ChunkResult(
                chunk_id=resolved_chunk_id,
                content=doc.page_content,
                board=meta.get("board"),
                class_grade=meta.get("class_grade"),
                subject=meta.get("subject"),
                chapter=meta.get("chapter"),
                section=meta.get("section"),
                textbook_title=meta.get("textbook_title"),
                page_reference=meta.get("page_reference"),
                source_id=meta.get("source_id"),
                corpus_version=meta.get("corpus_version"),
                relevance_score=meta.get("relevance_score"),
                raw_rrf_score=meta.get("raw_rrf_score"),
                normalized_score=meta.get("normalized_score"),
                similarity_score=meta.get("similarity_score"),
                vector_rank=meta.get("vector_rank"),
                sparse_rank=meta.get("sparse_rank"),
            )
        )

    raw_outcome = _first_meta_value(documents, "evidence_outcome")
    if isinstance(raw_outcome, EvidenceOutcome):
        evidence_outcome = raw_outcome
    elif isinstance(raw_outcome, str):
        try:
            evidence_outcome = EvidenceOutcome(raw_outcome)
        except ValueError:
            evidence_outcome = (
                fallback_response.evidence_outcome
                if fallback_response is not None
                else EvidenceOutcome.SUFFICIENT
            )
    elif fallback_response is not None:
        evidence_outcome = fallback_response.evidence_outcome
    else:
        evidence_outcome = EvidenceOutcome.SUFFICIENT

    query_used = _first_meta_value(documents, "query_used")
    if not query_used:
        query_used = (
            fallback_response.query_used
            if fallback_response is not None and fallback_response.query_used
            else query
        )

    search_time_ms = _first_meta_value(documents, "search_time_ms")
    if search_time_ms is None and fallback_response is not None:
        search_time_ms = fallback_response.search_time_ms

    error_detail = _first_meta_value(documents, "error_detail")
    if error_detail is None and fallback_response is not None:
        error_detail = fallback_response.error_detail

    suggested_class = _first_meta_value(documents, "suggested_class")
    if suggested_class is None and fallback_response is not None:
        suggested_class = fallback_response.suggested_class

    suggested_subject = _first_meta_value(documents, "suggested_subject")
    if suggested_subject is None and fallback_response is not None:
        suggested_subject = fallback_response.suggested_subject

    suggested_chapter = _first_meta_value(documents, "suggested_chapter")
    if suggested_chapter is None and fallback_response is not None:
        suggested_chapter = fallback_response.suggested_chapter

    return RetrieveResponse(
        chunks=chunks,
        evidence_outcome=evidence_outcome,
        query_used=query_used,
        search_time_ms=search_time_ms,
        error_detail=error_detail,
        suggested_class=suggested_class,
        suggested_subject=suggested_subject,
        suggested_chapter=suggested_chapter,
    )


def _attach_retriever_span_metadata(
    run_manager: Optional[AsyncCallbackManagerForRetrieverRun],
    resp: RetrieveResponse,
    context: RAGRequestContext,
) -> None:
    """Attach scalar RAG outcome metadata onto the active LangChain retriever Run."""
    if run_manager is None:
        return
    handlers = getattr(run_manager, "handlers", None) or []
    run_id = getattr(run_manager, "run_id", None)
    if not handlers or run_id is None:
        return

    top_chunk = resp.chunks[0] if resp.chunks else None
    rag_metadata = {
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
    }
    for handler in handlers:
        run_map = getattr(handler, "run_map", None)
        if not isinstance(run_map, Mapping):
            continue
        run = run_map.get(str(run_id)) or run_map.get(run_id)
        if run is not None:
            safe_update_run(run, metadata=rag_metadata)


class SupabaseRetriever(BaseRetriever):
    """LangChain BaseRetriever wrapping SupabaseRetrievalService without replacing hybrid RAG."""

    db: Optional[Any] = Field(default=None, exclude=True, repr=False)
    retrieval_service: Optional[Any] = Field(default=None, exclude=True, repr=False)
    context: RAGRequestContext = Field(default_factory=RAGRequestContext)
    top_k: int = Field(default=5, ge=1, le=20)
    last_response: Optional[RetrieveResponse] = Field(default=None, exclude=True, repr=False)

    async def ainvoke(
        self,
        input: str,
        config: Optional[RunnableConfig] = None,
        **kwargs: Any,
    ) -> list[Document]:
        """Invoke async retrieval with per-call RunnableConfig configurable isolation."""
        raw_cfg = config.get("configurable") if isinstance(config, Mapping) else None
        call_cfg = dict(raw_cfg) if isinstance(raw_cfg, Mapping) else {}
        token = _retriever_call_config_var.set(call_cfg)
        try:
            return await super().ainvoke(input, config=config, **kwargs)
        finally:
            _retriever_call_config_var.reset(token)

    async def _aget_relevant_documents(
        self,
        query: str,
        *,
        run_manager: AsyncCallbackManagerForRetrieverRun,
    ) -> list[Document]:
        """Delegate to SupabaseRetrievalService.retrieve while suppressing duplicate service spans."""
        call_cfg = _retriever_call_config_var.get() or {}

        effective_db = call_cfg.get("db") if call_cfg.get("db") is not None else self.db
        effective_service = (
            call_cfg.get("retrieval_service")
            if call_cfg.get("retrieval_service") is not None
            else self.retrieval_service
        )

        raw_context = call_cfg.get("context")
        if isinstance(raw_context, RAGRequestContext):
            effective_context = raw_context
        elif isinstance(raw_context, Mapping):
            effective_context = RAGRequestContext(**raw_context)
        else:
            effective_context = self.context

        raw_top_k = call_cfg.get("top_k")
        if raw_top_k is not None:
            effective_top_k = max(1, min(int(raw_top_k), 20))
        else:
            effective_top_k = self.top_k

        response_slot = call_cfg.get("response_slot")

        svc = (
            effective_service
            if effective_service is not None
            else SupabaseRetrievalService(db=effective_db)
        )

        # Suppress inner @safe_traceable retriever/embedding/chain spans so LangChainTracer emits one span.
        with suppress_wrapped_service_trace("retriever"):
            resp = await svc.retrieve(
                query=query,
                context=effective_context,
                top_k=effective_top_k,
            )

        self.last_response = resp
        if isinstance(response_slot, dict):
            response_slot["response"] = resp

        _attach_retriever_span_metadata(run_manager, resp, effective_context)

        return [
            chunk_to_document(chunk, response=resp, context=effective_context)
            for chunk in resp.chunks
        ]

    def _get_relevant_documents(
        self,
        query: str,
        *,
        run_manager: CallbackManagerForRetrieverRun,
    ) -> list[Document]:
        raise NotImplementedError(
            "Use async ainvoke() or retrieve_with_response() with SupabaseRetriever"
        )

    async def retrieve_with_response(
        self,
        query: str,
        *,
        context: Optional[RAGRequestContext] = None,
        top_k: Optional[int] = None,
        db: Optional[Any] = None,
        retrieval_service: Optional[Any] = None,
        config: Optional[RunnableConfig] = None,
    ) -> tuple[list[Document], RetrieveResponse]:
        """Execute retrieval and return both LangChain Documents and the authoritative RetrieveResponse."""
        response_slot: dict[str, Any] = {}
        merged_config: dict[str, Any] = dict(config) if isinstance(config, Mapping) else {}
        existing_cfg = merged_config.get("configurable")
        configurable: dict[str, Any] = (
            dict(existing_cfg) if isinstance(existing_cfg, Mapping) else {}
        )

        if context is not None:
            configurable["context"] = context
        if top_k is not None:
            configurable["top_k"] = top_k
        if db is not None:
            configurable["db"] = db
        if retrieval_service is not None:
            configurable["retrieval_service"] = retrieval_service
        configurable["response_slot"] = response_slot
        merged_config["configurable"] = configurable

        docs = await self.ainvoke(query, config=merged_config)  # type: ignore[arg-type]
        resp = response_slot.get("response")
        if resp is None:
            resp = documents_to_retrieve_response(
                docs,
                query=query,
                fallback_response=self.last_response,
            )
        return docs, resp
