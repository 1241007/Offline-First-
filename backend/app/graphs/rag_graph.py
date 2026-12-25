from __future__ import annotations

import importlib
import logging
from contextlib import aclosing
from typing import Any, Mapping, Optional

from langchain_core.runnables import RunnableConfig
from langgraph.config import get_stream_writer
from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph

from app.core.query_normalizer import normalize_query
from app.observability.redaction import redact_secrets
from app.observability.tracing import llm_call_telemetry_scope, safe_trace, safe_update_run
from app.schemas.rag import AppMode, EvidenceOutcome, RAGRequestContext
from app.services.openrouter_service import openrouter_service
from app.services.supabase_retrieval_service import SupabaseRetrievalService
from app.core.graph_config import build_graph_config, get_graph_configurable
from app.graphs.ai_state import RAGGraphState

logger = logging.getLogger(__name__)

_ABSTAIN_OUTCOMES = {
    EvidenceOutcome.CORPUS_NOT_CONFIGURED.value,
    EvidenceOutcome.RETRIEVAL_ERROR.value,
    EvidenceOutcome.CROSS_CURRICULUM_MATCH.value,
    EvidenceOutcome.MISSING.value,
}


def _chat_service_module() -> Any:
    return importlib.import_module("app.services.chat_service")


def _value(value: Any) -> Any:
    return value.value if hasattr(value, "value") else value


def _field(value: Any, name: str, default: Any = None) -> Any:
    if isinstance(value, Mapping):
        return value.get(name, default)
    return getattr(value, name, default)


def _emit_custom_event(state: RAGGraphState, payload: dict[str, Any]) -> None:
    if not state.get("stream_tokens"):
        return
    try:
        get_stream_writer()(payload)
    except (RuntimeError, AttributeError):
        return


def _rag_context(state: RAGGraphState, configurable: Mapping[str, Any]) -> RAGRequestContext:
    context = configurable.get("rag_context")
    if isinstance(context, RAGRequestContext):
        return context
    if isinstance(context, Mapping):
        return RAGRequestContext.model_validate(context)
    return RAGRequestContext(
        execution_mode="ONLINE",
        app_mode=state.get("app_mode") or AppMode.STUDENT,
        board=state.get("board"),
        class_grade=state.get("class_grade"),
        subject=state.get("subject"),
        language=state.get("language"),
        explanation_mode=state.get("explanation_mode") or "general",
        selected_chapter=state.get("selected_chapter"),
        conversation_history=state.get("history") or [],
    )


async def normalize_query_node(
    state: RAGGraphState, config: Optional[RunnableConfig] = None
) -> dict[str, Any]:
    standalone_query = state.get("standalone_query")
    content = state.get("normalized_content") or state.get("student_message", "")
    async with safe_trace(
        "ChatService.query_normalization",
        run_type="chain",
        inputs={"standalone_query": standalone_query, "content": content},
        metadata={"surface": state.get("surface", "chat_stream")},
    ) as run:
        retrieval_query = (
            normalize_query(standalone_query)
            if standalone_query
            else (state.get("normalized_content") or normalize_query(state.get("student_message", "")))
        )
        safe_update_run(
            run,
            outputs={"query": retrieval_query},
            metadata={"used_standalone_query": bool(standalone_query)},
            end=True,
        )
    return {"retrieval_query": retrieval_query}


async def retrieve_evidence_node(
    state: RAGGraphState, config: Optional[RunnableConfig] = None
) -> dict[str, Any]:
    configurable = get_graph_configurable(config)
    rag_context = _rag_context(state, configurable)
    module = _chat_service_module()
    retrieval_service = configurable.get("retrieval_service")
    if retrieval_service is None:
        service_type = getattr(module, "SupabaseRetrievalService", SupabaseRetrievalService)
        retrieval_service = service_type(configurable.get("db"))

    response = await retrieval_service.retrieve(
        state.get("retrieval_query", ""),
        rag_context,
        top_k=int(state.get("top_k") or 5),
    )
    chunks = _field(response, "chunks", []) or []
    serialized_chunks = []
    for chunk in chunks:
        serialized_chunks.append(
            {
                "chunk_id": _field(chunk, "chunk_id"),
                "content": _field(chunk, "content", ""),
                "textbook_title": _field(chunk, "textbook_title"),
                "chapter": _field(chunk, "chapter"),
                "section": _field(chunk, "section"),
                "page_reference": _field(chunk, "page_reference"),
                "normalized_score": _field(chunk, "normalized_score"),
                "similarity_score": _field(chunk, "similarity_score"),
                "board": _field(chunk, "board"),
                "class_grade": _field(chunk, "class_grade"),
                "subject": _field(chunk, "subject"),
            }
        )
    return {
        "evidence_outcome": _value(_field(response, "evidence_outcome", EvidenceOutcome.MISSING)),
        "error_detail": _field(response, "error_detail"),
        "suggested_class": _field(response, "suggested_class"),
        "suggested_subject": _field(response, "suggested_subject"),
        "suggested_chapter": _field(response, "suggested_chapter"),
        "search_time_ms": _field(response, "search_time_ms"),
        "retrieved_chunks": serialized_chunks,
    }


async def format_abstain_response_node(
    state: RAGGraphState, config: Optional[RunnableConfig] = None
) -> dict[str, Any]:
    outcome = state.get("evidence_outcome")
    board = state.get("board")
    class_grade = state.get("class_grade")
    subject = state.get("subject")
    if outcome == EvidenceOutcome.CORPUS_NOT_CONFIGURED.value:
        message = (
            "General Mode knowledge retrieval is currently not configured in this release. "
            "Please switch to School Mode for syllabus-grounded learning or ask general questions directly."
        )
    elif outcome == EvidenceOutcome.RETRIEVAL_ERROR.value:
        message = (
            f"Unable to retrieve curriculum references: {state.get('error_detail') or 'Retrieval error'}. "
            "Please check network connection and credentials."
        )
    elif outcome == EvidenceOutcome.CROSS_CURRICULUM_MATCH.value:
        board_text = board or "CBSE"
        curriculum_class = f"Class {class_grade}" if class_grade else "your class"
        curriculum_subject = f" {subject}" if subject else ""
        details = []
        if state.get("suggested_class"):
            details.append(f"Class {state['suggested_class']}")
        if state.get("suggested_subject"):
            details.append(state["suggested_subject"])
        if state.get("suggested_chapter"):
            details.append(f"Chapter '{state['suggested_chapter']}'")
        location = " ".join(details) if details else "another class in the official curriculum"
        message = (
            f"This topic is not part of the official curriculum for {board_text} "
            f"{curriculum_class}{curriculum_subject}. However, it is covered in the official "
            f"{board_text} curriculum under **{location}**. To study this topic with verified "
            "curriculum grounding, please update your class or subject in Settings."
        )
    else:
        board_text = board or "your"
        curriculum_class = f" Class {class_grade}" if class_grade else ""
        curriculum_subject = f" {subject}" if subject else ""
        message = (
            f"This topic was not found in the official curriculum corpus for "
            f"{board_text}{curriculum_class}{curriculum_subject}. Please verify the chapter "
            "or check your curriculum topics."
        )
    _emit_custom_event(state, {"type": "token", "content": message})
    return {
        "abstained": True,
        "abstention_message": message,
        "answer_text": message,
        "citations": [],
        "citation_count": 0,
    }


async def construct_rag_context_node(
    state: RAGGraphState, config: Optional[RunnableConfig] = None
) -> dict[str, Any]:
    chunks = state.get("retrieved_chunks") or []
    evidence_outcome = state.get("evidence_outcome")
    async with safe_trace(
        "ChatService.context_construction",
        run_type="chain",
        inputs={"evidence_outcome": evidence_outcome, "chunk_count": len(chunks)},
        metadata={"surface": state.get("surface", "chat_stream"), "evidence_outcome": evidence_outcome},
    ) as run:
        citations = [
            {
                "chunk_id": chunk.get("chunk_id"),
                "textbook_title": chunk.get("textbook_title"),
                "chapter": chunk.get("chapter"),
                "section": chunk.get("section"),
                "page_reference": chunk.get("page_reference"),
                "score": chunk.get("normalized_score"),
            }
            for chunk in chunks
        ]
        grounded_context = "\nOfficial Curriculum References:\n"
        for index, chunk in enumerate(chunks, 1):
            reference = (
                f"[{index}] {chunk.get('textbook_title') or ''} "
                f"(Chapter: {chunk.get('chapter') or 'N/A'}, "
                f"Page: {chunk.get('page_reference') or 'N/A'}):\n"
                f"{chunk.get('content') or ''}\n\n"
            )
            grounded_context += reference
        combined_memory = f"{state.get('memory_context') or ''}\n{grounded_context}".strip()
        safe_update_run(
            run,
            outputs={
                "evidence_outcome": evidence_outcome,
                "citation_count": len(citations),
                "grounded_context_chars": len(grounded_context),
                "grounded_context": grounded_context,
            },
            metadata={
                "evidence_outcome": evidence_outcome,
                "citation_count": len(citations),
                "grounded_context_chars": len(grounded_context),
            },
            end=True,
        )

    _emit_custom_event(
        state,
        {"type": "citations", "outcome": evidence_outcome, "citations": citations},
    )
    disclaimer = ""
    if evidence_outcome == EvidenceOutcome.UNCERTAIN.value:
        disclaimer = (
            "\n> [!NOTE]\n> Limited curriculum evidence was found for this specific query. "
            "If needed, please clarify the exact chapter or topic name.\n\n"
        )
    elif evidence_outcome == EvidenceOutcome.DEGRADED_KEYWORD_ONLY.value:
        disclaimer = (
            "\n> [!WARNING]\n> Semantic vector search is operating in degraded keyword-only mode. "
            "Content was matched via lexical keywords.\n\n"
        )
    if disclaimer:
        _emit_custom_event(state, {"type": "token", "content": disclaimer})
    return {
        "citations": citations,
        "citation_count": len(citations),
        "grounded_context": grounded_context,
        "combined_memory": combined_memory,
        "disclaimer_text": disclaimer,
    }


async def generate_grounded_answer_node(
    state: RAGGraphState, config: Optional[RunnableConfig] = None
) -> dict[str, Any]:
    configurable = get_graph_configurable(config)
    module = _chat_service_module()
    service = configurable.get("openrouter_service") or getattr(
        module, "openrouter_service", openrouter_service
    )
    output: list[str] = []
    telemetry_slot = configurable.get("telemetry_slot")
    try:
        with llm_call_telemetry_scope() as telemetry:
            if state.get("stream_tokens"):
                async with aclosing(
                    service.generate_response_stream(
                        history=state.get("history") or [],
                        explanation_mode=state.get("explanation_mode") or "general",
                        memory_context=state.get("combined_memory") or None,
                    )
                ) as stream:
                    async for token in stream:
                        output.append(token)
                        _emit_custom_event(state, {"type": "token", "content": token})
            else:
                answer = await service.generate_response(
                    history=state.get("history") or [],
                    explanation_mode=state.get("explanation_mode") or "general",
                    memory_context=state.get("combined_memory") or None,
                )
                output.append(answer)
    finally:
        if isinstance(telemetry_slot, dict):
            telemetry_slot.update(locals().get("telemetry", {}))
    return {"answer_text": "".join(output)}


def assess_evidence_route(state: RAGGraphState) -> str:
    return "abstain" if state.get("evidence_outcome") in _ABSTAIN_OUTCOMES else "ground"


def route_after_rag_context(state: RAGGraphState) -> str:
    return "generate" if state.get("generate_answer") else "done"


def build_rag_graph():
    graph = StateGraph(RAGGraphState)
    graph.add_node("normalize_query", normalize_query_node)
    graph.add_node("retrieve_evidence", retrieve_evidence_node)
    graph.add_node("format_abstain_response", format_abstain_response_node)
    graph.add_node("construct_rag_context", construct_rag_context_node)
    graph.add_node("generate_grounded_answer", generate_grounded_answer_node)
    graph.add_edge(START, "normalize_query")
    graph.add_edge("normalize_query", "retrieve_evidence")
    graph.add_conditional_edges(
        "retrieve_evidence",
        assess_evidence_route,
        {"abstain": "format_abstain_response", "ground": "construct_rag_context"},
    )
    graph.add_edge("format_abstain_response", END)
    graph.add_conditional_edges(
        "construct_rag_context",
        route_after_rag_context,
        {"generate": "generate_grounded_answer", "done": END},
    )
    graph.add_edge("generate_grounded_answer", END)
    return graph.compile(name="edunova_rag_graph")


rag_graph = build_rag_graph()


async def run_rag_graph(
    initial_state: RAGGraphState, config: Optional[RunnableConfig] = None
) -> RAGGraphState:
    graph_config = build_graph_config(base_config=config)
    configurable = get_graph_configurable(graph_config)
    try:
        return await rag_graph.ainvoke(initial_state, config=graph_config)
    except GraphRecursionError as exc:
        logger.warning("RAG graph recursion limit reached: %s", redact_secrets(str(exc)))
        if configurable.get("raise_on_recursion_error"):
            raise
        return {
            **initial_state,
            "abstained": True,
            "abstention_message": "Unable to complete curriculum retrieval safely. Please try again.",
            "answer_text": "Unable to complete curriculum retrieval safely. Please try again.",
            "citations": [],
            "citation_count": 0,
        }
    except Exception as exc:
        logger.warning("RAG graph failed: %s", redact_secrets(f"{type(exc).__name__}: {exc}"))
        if configurable.get("raise_on_recursion_error"):
            raise
        return {
            **initial_state,
            "abstained": True,
            "abstention_message": "Unable to retrieve curriculum references. Please try again.",
            "answer_text": "Unable to retrieve curriculum references. Please try again.",
            "citations": [],
            "citation_count": 0,
        }


__all__ = [
    "build_rag_graph",
    "rag_graph",
    "run_rag_graph",
    "assess_evidence_route",
    "route_after_rag_context",
]
