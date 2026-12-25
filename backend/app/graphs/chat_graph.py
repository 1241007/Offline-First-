from __future__ import annotations

import importlib
import logging
from collections.abc import Mapping
from contextlib import aclosing
from typing import Any, Optional

from langchain_core.runnables import RunnableConfig
from langgraph.config import get_stream_writer
from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph

from app.graphs.rag_graph import rag_graph
from app.core.graph_config import build_graph_config, get_graph_configurable
from app.graphs.ai_state import ChatGraphState
from app.observability.redaction import redact_secrets
from app.observability.tracing import llm_call_telemetry_scope, safe_trace, safe_update_run
from app.schemas.rag import AppMode, RAGRequestContext, RouteDecision
from app.services.domain_policy import domain_policy_service
from app.services.openrouter_service import openrouter_service
from app.services.routing_service import routing_service

logger = logging.getLogger(__name__)

_RAG_STATE_FIELDS = (
    "student_message",
    "normalized_content",
    "standalone_query",
    "retrieval_query",
    "memory_context",
    "explanation_mode",
    "history",
    "app_mode",
    "board",
    "class_grade",
    "subject",
    "language",
    "selected_chapter",
    "generate_answer",
    "stream_tokens",
    "surface",
    "evidence_outcome",
    "error_detail",
    "suggested_class",
    "suggested_subject",
    "suggested_chapter",
    "search_time_ms",
    "retrieved_chunks",
    "citations",
    "citation_count",
    "grounded_context",
    "combined_memory",
    "abstained",
    "abstention_message",
    "disclaimer_text",
    "answer_text",
)


def _chat_service_module() -> Any:
    return importlib.import_module("app.services.chat_service")


def _field(value: Any, name: str, default: Any = None) -> Any:
    if isinstance(value, Mapping):
        return value.get(name, default)
    return getattr(value, name, default)


def _as_value(value: Any) -> Any:
    return value.value if hasattr(value, "value") else value


def _writer_event(payload: dict[str, Any]) -> None:
    try:
        get_stream_writer()(payload)
    except (RuntimeError, AttributeError):
        return


def _build_rag_context(
    state: ChatGraphState, configurable: Mapping[str, Any]
) -> RAGRequestContext:
    context = configurable.get("rag_context")
    if isinstance(context, RAGRequestContext):
        return context
    if isinstance(context, Mapping):
        return RAGRequestContext.model_validate(context)
    return RAGRequestContext(
        execution_mode="ONLINE",
        app_mode=state.get("app_mode") or AppMode.GENERAL,
        board=state.get("board"),
        class_grade=state.get("class_grade"),
        subject=state.get("subject"),
        language=state.get("language"),
        explanation_mode=state.get("explanation_mode") or "general",
        selected_chapter=state.get("selected_chapter"),
        conversation_history=state.get("history") or [],
    )


def _classification_state(classification: Any) -> dict[str, Any]:
    return {
        "domain_intent": _as_value(_field(classification, "intent")),
        "is_prohibited": bool(_field(classification, "is_prohibited", False)),
        "prohibited_category": _field(classification, "prohibited_category"),
        "refusal_message": _field(classification, "refusal_message"),
        "clarification_prompt": _field(classification, "clarification_prompt"),
        "declined_subquery": _field(classification, "declined_subquery"),
        "educational_subquery": _field(classification, "educational_subquery"),
    }


async def route_and_policy_node(
    state: ChatGraphState, config: Optional[RunnableConfig] = None
) -> dict[str, Any]:
    configurable = get_graph_configurable(config)
    module = _chat_service_module()
    if state.get("mode") == "send":
        policy_service = configurable.get("domain_policy_service") or getattr(
            module, "domain_policy_service", domain_policy_service
        )
        prompt = state.get("normalized_content") or state.get("student_message", "")
        async with safe_trace(
            "ChatService.domain_policy",
            run_type="chain",
            inputs={"prompt": prompt},
            metadata={"surface": state.get("surface", "chat_send")},
        ) as run:
            result = policy_service.classify_prompt(
                prompt, app_mode=state.get("app_mode") or "student"
            )
            classification = _classification_state(result)
            safe_update_run(
                run,
                outputs={"intent": classification["domain_intent"]},
                metadata={
                    "intent": classification["domain_intent"],
                    "is_prohibited": classification["is_prohibited"],
                },
                end=True,
            )
        return {
            **classification,
            "route_decision": RouteDecision.DIRECT.value,
        }

    rag_context = _build_rag_context(state, configurable)
    router = configurable.get("routing_service") or getattr(
        module, "routing_service", routing_service
    )
    route_decision, standalone_query = await router.route_query(
        state.get("normalized_content") or state.get("student_message", ""),
        rag_context,
    )
    route_value = _as_value(route_decision)
    _writer_event(
        {
            "type": "route",
            "decision": route_value,
            "query": standalone_query,
        }
    )
    classification = dict(rag_context.domain_classification or {})
    mixed_notice = ""
    if classification.get("intent") == "MIXED_INTENT":
        declined = classification.get("declined_subquery") or "the non-academic request"
        mixed_notice = (
            f"*(Note: As an educational assistant, I cannot provide advice on '{declined}', "
            "but here is the help for your academic question:)*\n\n"
        )
        _writer_event({"type": "token", "content": mixed_notice})
    return {
        **_classification_state(classification),
        "route_decision": route_value,
        "standalone_query": standalone_query,
        "mixed_notice": mixed_notice,
    }


async def emit_policy_response_node(
    state: ChatGraphState, config: Optional[RunnableConfig] = None
) -> dict[str, Any]:
    response = state.get("refusal_message") or (
        "I am an educational AI tutor focused on academic coursework. "
        "This topic is outside my permitted educational scope."
    )
    if (
        not state.get("is_prohibited")
        and state.get("domain_intent") == "AMBIGUOUS_CLARIFICATION"
        and state.get("clarification_prompt")
    ):
        response = state["clarification_prompt"]
    if state.get("mode") == "stream":
        _writer_event({"type": "token", "content": response})
    return {
        "short_circuited": True,
        "answer_text": response,
    }


async def _load_history(
    state: ChatGraphState, configurable: Mapping[str, Any]
) -> list[dict[str, Any]]:
    if "history" in state and state.get("history") is not None:
        return list(state.get("history") or [])
    repo = configurable.get("repo")
    if repo is None or not state.get("conversation_id"):
        return []
    settings = importlib.import_module("app.core.config").settings
    recent = await repo.get_recent_messages(
        conversation_id=state["conversation_id"],
        limit=state.get("recent_count") or settings.chat_context_messages,
    )
    history = []
    for message in recent:
        role = "user" if _field(message, "role") == "user" else "model"
        history.append({"role": role, "parts": [_field(message, "content", "")]})
    return history


async def run_rag_pipeline_node(
    state: ChatGraphState, config: Optional[RunnableConfig] = None
) -> dict[str, Any]:
    configurable = get_graph_configurable(config)
    rag_context = _build_rag_context(state, configurable)
    rag_input = {
        key: state[key]
        for key in _RAG_STATE_FIELDS
        if key in state and key not in {"generate_answer", "stream_tokens"}
    }
    rag_input.update(
        {
            "app_mode": _as_value(rag_context.app_mode),
            "board": rag_context.board,
            "class_grade": rag_context.class_grade,
            "subject": rag_context.subject,
            "language": rag_context.language,
            "selected_chapter": rag_context.selected_chapter,
            "history": state.get("history") or rag_context.conversation_history,
            "generate_answer": False,
            "stream_tokens": True,
            "surface": state.get("surface", "chat_stream"),
        }
    )
    sub_config = build_graph_config(
        {"rag_context": rag_context},
        base_config=config,
    )
    merged: dict[str, Any] = dict(rag_input)
    async for mode, chunk in rag_graph.astream(
        rag_input,
        config=sub_config,
        stream_mode=["custom", "updates"],
    ):
        if mode == "custom":
            try:
                get_stream_writer()(chunk)
            except (RuntimeError, AttributeError):
                pass
        elif mode == "updates" and isinstance(chunk, Mapping):
            for node_output in chunk.values():
                if isinstance(node_output, Mapping):
                    merged.update(node_output)
    return {
        key: merged[key]
        for key in _RAG_STATE_FIELDS
        if key in merged and key in ChatGraphState.__annotations__
    }


async def generate_response_node(
    state: ChatGraphState, config: Optional[RunnableConfig] = None
) -> dict[str, Any]:
    configurable = get_graph_configurable(config)
    module = _chat_service_module()
    history = await _load_history(state, configurable)
    explanation_mode = state.get("explanation_mode") or "general"
    memory_context = (
        state.get("combined_memory")
        if state.get("route_decision") == RouteDecision.RAG.value
        else state.get("memory_context")
    )
    telemetry_slot = configurable.get("telemetry_slot")
    call_slot: dict[str, Any] = {}
    mixed_notice = state.get("mixed_notice") or ""
    try:
        with llm_call_telemetry_scope() as call_slot:
            if state.get("mode") == "send":
                service = configurable.get("openrouter_service") or getattr(
                    module, "openrouter_service", openrouter_service
                )
                gen_kwargs = {}
                if state.get("memory_context"):
                    gen_kwargs["memory_context"] = state["memory_context"]
                answer = await service.generate_response(
                    history=history,
                    explanation_mode=explanation_mode,
                    **gen_kwargs,
                )
                return {
                    "answer_text": answer,
                    "recent_count": len(history),
                    "short_circuited": False,
                }

            service = configurable.get("openrouter_service") or getattr(
                module, "openrouter_service", openrouter_service
            )
            output = [mixed_notice] if mixed_notice else []
            async with aclosing(
                service.generate_response_stream(
                    history=history,
                    explanation_mode=explanation_mode,
                    memory_context=memory_context,
                )
            ) as token_stream:
                async for token in token_stream:
                    output.append(token)
                    _writer_event({"type": "token", "content": token})
            return {
                "answer_text": "".join(output),
                "recent_count": len(history),
                "short_circuited": False,
            }
    finally:
        if isinstance(telemetry_slot, dict):
            telemetry_slot.update(call_slot)


def route_chat_branch(state: ChatGraphState) -> str:
    if state.get("is_prohibited") or (
        state.get("domain_intent") == "AMBIGUOUS_CLARIFICATION"
        and state.get("clarification_prompt")
    ):
        return "policy_short_circuit"
    if (
        state.get("mode") == "stream"
        and state.get("route_decision") == RouteDecision.RAG.value
    ):
        return "rag"
    return "direct"


def after_rag_branch(state: ChatGraphState) -> str:
    return "abstained" if state.get("abstained") else "grounded"


def build_chat_graph():
    graph = StateGraph(ChatGraphState)
    graph.add_node("route_and_policy", route_and_policy_node)
    graph.add_node("emit_policy_response", emit_policy_response_node)
    graph.add_node("run_rag_pipeline", run_rag_pipeline_node)
    graph.add_node("generate_response", generate_response_node)
    graph.add_edge(START, "route_and_policy")
    graph.add_conditional_edges(
        "route_and_policy",
        route_chat_branch,
        {
            "policy_short_circuit": "emit_policy_response",
            "rag": "run_rag_pipeline",
            "direct": "generate_response",
        },
    )
    graph.add_edge("emit_policy_response", END)
    graph.add_conditional_edges(
        "run_rag_pipeline",
        after_rag_branch,
        {"abstained": END, "grounded": "generate_response"},
    )
    graph.add_edge("generate_response", END)
    return graph.compile(name="edunova_chat_graph")


chat_graph = build_chat_graph()


async def run_chat_graph(
    initial_state: ChatGraphState, config: Optional[RunnableConfig] = None
) -> ChatGraphState:
    graph_config = build_graph_config(base_config=config)
    configurable = get_graph_configurable(graph_config)
    try:
        return await chat_graph.ainvoke(initial_state, config=graph_config)
    except GraphRecursionError as exc:
        logger.warning("Chat graph recursion limit reached: %s", redact_secrets(str(exc)))
        if configurable.get("raise_on_recursion_error"):
            raise
        fallback = "Unable to complete this response safely. Please try again."
        return {**initial_state, "short_circuited": True, "answer_text": fallback}
    except Exception as exc:
        logger.warning("Chat graph failed: %s", redact_secrets(f"{type(exc).__name__}: {exc}"))
        raise


__all__ = [
    "build_chat_graph",
    "chat_graph",
    "run_chat_graph",
    "route_chat_branch",
    "after_rag_branch",
]
