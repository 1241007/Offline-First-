"""Behavioral coverage for the compiled LangGraph workflows."""

from __future__ import annotations

import asyncio
import importlib
import json
import os
from types import SimpleNamespace
from typing import Any, TypedDict
from unittest.mock import AsyncMock, patch

import pytest
from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph
from sqlalchemy import select

from app.core.config import settings
from app.graphs import (
    build_graph_config,
    chat_graph,
    learning_graph,
    rag_graph,
    run_chat_graph,
    run_learning_graph,
    run_rag_graph,
    run_tutor_graph,
    tutor_graph,
)
from app.graphs.state import ChatGraphState
from app.models.message import Message
from app.observability.langsmith_config import flush_langsmith, reset_langsmith_state
from app.schemas.rag import AppMode, EvidenceOutcome, RAGRequestContext, RouteDecision
from app.services.chat_service import ChatService
from app.services.embedding_service import embedding_service
from app.services.local_e5_service import CACHE_DIR, local_e5_service
from app.services.openrouter_service import (
    OpenRouterPaymentError,
    OpenRouterRateLimitError,
    openrouter_service,
)
from app.services.supabase_retrieval_service import SupabaseRetrievalService
from tests.test_observability_tracing import (
    _RecordingLangSmithServer,
    _flush_active_client,
    _parse_sse_events,
    _patch_local_e5,
    _configure_recording_langsmith,
)


class _LoopState(TypedDict, total=False):
    iterations: int


@pytest.fixture
def langsmith_server(monkeypatch: pytest.MonkeyPatch):
    env_snapshot = os.environ.copy()
    reset_langsmith_state()
    server = _RecordingLangSmithServer().start()
    server.client = _configure_recording_langsmith(
        monkeypatch, server.endpoint, capture_content=True
    )
    try:
        yield server
    finally:
        server.stop()
        os.environ.clear()
        os.environ.update(env_snapshot)


def _roots(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [run for run in runs if not run.get("parent_run_id")]


def _assert_trace(runs: list[dict[str, Any]]) -> dict[str, Any]:
    roots = _roots(runs)
    assert len(roots) == 1
    root = roots[0]
    assert root["name"] == "EduNova AI Request"
    ids = {run["id"] for run in runs}
    for run in runs:
        assert run["trace_id"] == root["trace_id"]
        if run.get("parent_run_id"):
            assert run["parent_run_id"] in ids
    assert not [run for run in runs if run.get("name") == "Unnamed"]
    return root


def _names(runs: list[dict[str, Any]]) -> list[str]:
    return [str(run.get("name")) for run in runs]


class _RoutingStub:
    def __init__(self, decision: RouteDecision) -> None:
        self.decision = decision

    async def route_query(self, query: str, context: RAGRequestContext):
        return self.decision, query


class _RetrievalStub:
    def __init__(
        self,
        outcome: EvidenceOutcome,
        chunks: list[dict[str, Any]] | None = None,
    ) -> None:
        self.outcome = outcome
        self.chunks = chunks or []

    async def retrieve(self, query: str, context: RAGRequestContext, top_k: int = 5):
        return SimpleNamespace(
            evidence_outcome=self.outcome,
            chunks=self.chunks,
            error_detail="simulated retrieval timeout",
            suggested_class="11",
            suggested_subject="Physics",
            suggested_chapter="Waves",
            search_time_ms=1.0,
        )


class _StreamStub:
    def __init__(self, *tokens: str) -> None:
        self.tokens = tokens

    async def generate_response_stream(self, **kwargs: Any):
        for token in self.tokens:
            yield token

    async def generate_response(self, **kwargs: Any) -> str:
        return "direct answer"


@pytest.mark.asyncio
async def test_chat_graph_routing_and_named_conditional_spans(
    client: Any,
    db_session: Any,
    monkeypatch: pytest.MonkeyPatch,
    langsmith_server: _RecordingLangSmithServer,
):
    _patch_local_e5(monkeypatch)
    service_cls = __import__(
        "app.services.chat_service", fromlist=["ChatService"]
    )
    service = ChatService(db_session)
    monkeypatch.setattr(service.memory_service, "extract_and_save_memories", AsyncMock())
    monkeypatch.setattr(
        service.memory_service, "get_relevant_memory_context", AsyncMock(return_value="")
    )
    monkeypatch.setattr(service_cls, "_generate_title", AsyncMock(return_value="Workflow test"))
    conversation = await service.create_conversation(user_id="test-user-id")

    async def route_query(query: str, context: RAGRequestContext):
        return route_query.decision, query

    route_query.decision = RouteDecision.DIRECT
    monkeypatch.setattr(
        "app.services.chat_service.routing_service.route_query", route_query
    )

    async def retrieve(self: Any, query: str, context: RAGRequestContext, top_k: int = 5):
        return SimpleNamespace(
            evidence_outcome=EvidenceOutcome.SUFFICIENT,
            chunks=[
                {
                    "chunk_id": "chunk-1",
                    "content": "verified curriculum evidence",
                    "textbook_title": "Science",
                    "chapter": "Matter",
                    "page_reference": "3",
                    "normalized_score": 0.9,
                }
            ],
            error_detail=None,
            suggested_class=None,
            suggested_subject=None,
            suggested_chapter=None,
            search_time_ms=1.0,
        )

    rag_module = importlib.import_module("app.graphs.rag_graph")
    monkeypatch.setattr(rag_module.SupabaseRetrievalService, "retrieve", retrieve)
    original_context = service_cls.RAGRequestContext
    classifications: dict[str, Any] = {}

    def build_context(**kwargs: Any):
        context = original_context(**kwargs)
        context.domain_classification = classifications.get("current", {})
        return context

    monkeypatch.setattr(service_cls, "RAGRequestContext", build_context)

    async def token_stream(**kwargs: Any):
        yield "grounded "
        yield "answer"

    monkeypatch.setattr(
        "app.services.chat_service.openrouter_service.generate_response_stream",
        token_stream,
    )
    cases = [
        ("DIRECT", RouteDecision.DIRECT, {}),
        (
            "OUT_OF_DOMAIN_PROHIBITED",
            RouteDecision.DIRECT,
            {
                "intent": "OUT_OF_DOMAIN_PROHIBITED",
                "is_prohibited": True,
                "refusal_message": "outside academic scope",
            },
        ),
        (
            "AMBIGUOUS_CLARIFICATION",
            RouteDecision.DIRECT,
            {
                "intent": "AMBIGUOUS_CLARIFICATION",
                "clarification_prompt": "Which topic do you mean?",
            },
        ),
        (
            "MIXED_INTENT",
            RouteDecision.RAG,
            {"intent": "MIXED_INTENT", "declined_subquery": "personal finance"},
        ),
        ("RAG", RouteDecision.RAG, {}),
    ]
    for label, decision, classification in cases:
        langsmith_server.clear()
        classifications["current"] = classification
        route_query.decision = decision
        response = await client.post(
            f"/api/v1/chat/conversations/{conversation.id}/messages/stream",
            headers={"X-Correlation-ID": f"cid-langgraph-routing-{label.lower()}"},
            json={
                "content": f"question {label}",
                "app_mode": "student",
                "board": "CBSE",
                "class_grade": "10",
                "subject": "Science",
            },
        )
        assert response.status_code == 200
        events = _parse_sse_events(response.text)
        assert any(event.get("type") == "route" for event in events)
        _flush_active_client()
        runs = langsmith_server.all_runs()
        assert langsmith_server.request_paths, "LangSmith received no ingest requests"
        root = _assert_trace(runs)
        names = _names(runs)
        assert names.count("edunova_chat_graph") == 1
        assert "route_chat_branch" in names
        assert root["end_time"] is not None
        if decision == RouteDecision.RAG and not classification.get("is_prohibited"):
            assert "edunova_rag_graph" in names
            assert "assess_evidence_route" in names
            assert "after_rag_branch" in names


@pytest.mark.asyncio
async def test_chat_service_direct_send_stream_and_authorization(
    db_session: Any,
    monkeypatch: pytest.MonkeyPatch,
):
    service = ChatService(db_session)
    service_module = importlib.import_module("app.services.chat_service")
    user_id = "workflow-direct-user"
    conversation = await service.create_conversation(user_id=user_id)
    original_run_chat_graph = service_module.run_chat_graph
    graph_calls = AsyncMock(wraps=original_run_chat_graph)
    monkeypatch.setattr(service_module, "run_chat_graph", graph_calls)
    monkeypatch.setattr(
        service.memory_service,
        "extract_and_save_memories",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(
        service.memory_service,
        "get_relevant_memory_context",
        AsyncMock(return_value=""),
    )
    monkeypatch.setattr(
        "app.services.chat_service.domain_policy_service.classify_prompt",
        lambda *args, **kwargs: SimpleNamespace(
            intent="EDUCATIONAL", is_prohibited=False
        ),
    )
    monkeypatch.setattr(
        "app.services.chat_service.gemini_service.generate_response",
        AsyncMock(return_value="send response"),
    )
    user_msg, assistant_msg = await service.send_message(
        conversation.id, user_id, "Explain photosynthesis"
    )
    assert assistant_msg.content == "send response"

    monkeypatch.setattr(
        "app.services.chat_service.routing_service.route_query",
        AsyncMock(return_value=(RouteDecision.DIRECT, "Explain gravity")),
    )

    async def stream_response(**kwargs: Any):
        yield "stream "
        yield "response"

    monkeypatch.setattr(
        "app.services.chat_service.openrouter_service.generate_response_stream",
        stream_response,
    )
    events = [
        json.loads(line[6:])
        for line in [
            item
            async for item in service.stream_message(
                conversation.id,
                user_id,
                "Explain gravity",
                app_mode="general",
            )
            if item.startswith("data: {")
        ]
    ]
    assert any(event.get("type") == "token" for event in events)
    messages = list(
        (
            await db_session.execute(
                select(Message).where(Message.conversation_id == conversation.id)
            )
        )
        .scalars()
        .all()
    )
    assert sum(message.role == "user" for message in messages) == 2
    assert sum(message.role == "assistant" for message in messages) == 2
    assert len({message.id for message in messages}) == len(messages)
    assert user_msg.conversation_id == conversation.id

    async def partial_then_rate_limit(**kwargs: Any):
        yield "Partial "
        yield "answer"
        raise OpenRouterRateLimitError("stream rate limited", is_daily_limit=True)

    monkeypatch.setattr(
        service_module.openrouter_service,
        "generate_response_stream",
        partial_then_rate_limit,
    )
    rate_events = [
        json.loads(item[6:])
        for item in [
            line
            async for line in service.stream_message(
                conversation.id,
                user_id,
                "Explain tides",
                app_mode="general",
            )
            if line.startswith("data: {")
        ]
    ]
    assert any(
        event.get("type") == "error"
        and event.get("error_code") == "RATE_LIMIT_EXCEEDED"
        for event in rate_events
    )
    messages = list(
        (
            await db_session.execute(
                select(Message).where(Message.conversation_id == conversation.id)
            )
        )
        .scalars()
        .all()
    )
    assert [message.content for message in messages if message.role == "assistant"][-1] == "Partial answer"

    async def payment_failure(**kwargs: Any):
        raise OpenRouterPaymentError("provider credits exhausted")
        yield "unreachable"

    monkeypatch.setattr(
        service_module.openrouter_service,
        "generate_response_stream",
        payment_failure,
    )
    payment_events = [
        json.loads(item[6:])
        for item in [
            line
            async for line in service.stream_message(
                conversation.id,
                user_id,
                "Explain lunar phases",
                app_mode="general",
            )
            if line.startswith("data: {")
        ]
    ]
    assert any(
        event.get("type") == "error" and event.get("error_code") == "PAYMENT_REQUIRED"
        for event in payment_events
    )

    async def disconnect_stream(**kwargs: Any):
        yield "disconnect partial"
        await asyncio.Event().wait()

    monkeypatch.setattr(
        service_module.openrouter_service,
        "generate_response_stream",
        disconnect_stream,
    )
    disconnect_generator = service.stream_message(
        conversation.id,
        user_id,
        "Explain eclipses",
        app_mode="general",
    )
    while True:
        line = await anext(disconnect_generator)
        if line.startswith("data: {"):
            event = json.loads(line[6:])
            if event.get("type") == "token":
                break
    await disconnect_generator.aclose()
    messages = list(
        (
            await db_session.execute(
                select(Message).where(Message.conversation_id == conversation.id)
            )
        )
        .scalars()
        .all()
    )
    assert [message.content for message in messages if message.role == "assistant"][-1] == "disconnect partial"

    with pytest.raises(Exception) as forbidden:
        await service.send_message(conversation.id, "different-user", "no access")
    assert getattr(forbidden.value, "status_code", None) == 403
    with pytest.raises(Exception) as missing:
        await service.send_message("missing-workflow-conversation", user_id, "no conversation")
    assert getattr(missing.value, "status_code", None) == 404
    assert graph_calls.await_count == 1


@pytest.mark.asyncio
async def test_rag_graph_evidence_abstention_disclaimers_and_timeout(
    monkeypatch: pytest.MonkeyPatch,
):
    context = RAGRequestContext(
        app_mode=AppMode.STUDENT, board="CBSE", class_grade="10", subject="Science"
    )
    chunk = {
        "chunk_id": "evidence-1",
        "content": "Verified source passage",
        "textbook_title": "Science Textbook",
        "chapter": "Chemical Reactions",
        "page_reference": "12",
        "normalized_score": 0.91,
    }

    async def invoke(outcome: EvidenceOutcome):
        events: list[dict[str, Any]] = []
        config = build_graph_config(
            {
                "rag_context": context,
                "retrieval_service": _RetrievalStub(
                    outcome, [chunk] if outcome in {
                        EvidenceOutcome.SUFFICIENT,
                        EvidenceOutcome.UNCERTAIN,
                        EvidenceOutcome.DEGRADED_KEYWORD_ONLY,
                    } else []
                ),
                "openrouter_service": _StreamStub("grounded answer"),
            }
        )
        async for mode, payload in rag_graph.astream(
            {
                "student_message": "Explain a curriculum topic",
                "stream_tokens": True,
                "generate_answer": True,
                "app_mode": "student",
                "board": "CBSE",
                "class_grade": "10",
                "subject": "Science",
            },
            config=config,
            stream_mode=["custom", "updates"],
        ):
            if mode == "custom":
                events.append(payload)
        return events

    sufficient = await invoke(EvidenceOutcome.SUFFICIENT)
    assert any(event.get("type") == "citations" for event in sufficient)
    assert any(event.get("type") == "token" and "grounded answer" in event.get("content", "") for event in sufficient)
    uncertain = await invoke(EvidenceOutcome.UNCERTAIN)
    assert any(event.get("type") == "token" and "Limited curriculum evidence" in event.get("content", "") for event in uncertain)
    degraded = await invoke(EvidenceOutcome.DEGRADED_KEYWORD_ONLY)
    assert any(event.get("type") == "token" and "keyword-only mode" in event.get("content", "") for event in degraded)

    for outcome in (
        EvidenceOutcome.MISSING,
        EvidenceOutcome.CROSS_CURRICULUM_MATCH,
        EvidenceOutcome.RETRIEVAL_ERROR,
    ):
        called = False

        class NoCall:
            async def generate_response_stream(self, **kwargs: Any):
                nonlocal called
                called = True
                yield "must never run"

        config = build_graph_config(
            {
                "rag_context": context,
                "retrieval_service": _RetrievalStub(outcome),
                "openrouter_service": NoCall(),
            }
        )
        result = await run_rag_graph(
            {
                "student_message": "unknown topic",
                "stream_tokens": False,
                "generate_answer": True,
                "app_mode": "student",
                "board": "CBSE",
                "class_grade": "10",
                "subject": "Science",
            },
            config=config,
        )
        assert result["abstained"] is True
        assert called is False

    monkeypatch.setattr(settings, "retrieval_timeout_seconds", 0.05)
    monkeypatch.setattr(embedding_service, "provider", "openai")
    monkeypatch.setattr(embedding_service, "api_key", "test-embedding-key")
    retrieval = SupabaseRetrievalService(None)

    async def slow_search(*args: Any, **kwargs: Any):
        await asyncio.sleep(1)

    monkeypatch.setattr(retrieval, "_execute_hybrid_retrieval", slow_search)
    timed_out = await retrieval.retrieve(
        "timeout query",
        context,
        top_k=5,
    )
    assert timed_out.evidence_outcome == EvidenceOutcome.RETRIEVAL_ERROR
    assert CACHE_DIR == local_e5_service.cache_dir


@pytest.mark.asyncio
async def test_chat_and_rag_graph_recursion_limit_enforcement():
    def loop_node(state: _LoopState) -> dict[str, int]:
        return {"iterations": int(state.get("iterations", 0)) + 1}

    def continue_loop(state: _LoopState) -> str:
        return "loop"

    loop = StateGraph(_LoopState)
    loop.add_node("loop", loop_node)
    loop.add_edge(START, "loop")
    loop.add_conditional_edges("loop", continue_loop, {"loop": "loop"})
    compiled_loop = loop.compile()
    with pytest.raises(GraphRecursionError):
        await compiled_loop.ainvoke({"iterations": 0}, config={"recursion_limit": 2})

    context = RAGRequestContext(
        app_mode=AppMode.STUDENT, board="CBSE", class_grade="10", subject="Science"
    )
    rag_config = build_graph_config(
        {
            "rag_context": context,
            "retrieval_service": _RetrievalStub(EvidenceOutcome.MISSING),
            "raise_on_recursion_error": True,
        },
        recursion_limit=2,
    )
    with pytest.raises(GraphRecursionError):
        await run_rag_graph(
            {
                "student_message": "test query",
                "app_mode": "student",
                "board": "CBSE",
                "class_grade": "10",
                "subject": "Science",
            },
            config=rag_config,
        )

    chat_config = build_graph_config(
        {
            "rag_context": context,
            "routing_service": _RoutingStub(RouteDecision.RAG),
            "retrieval_service": _RetrievalStub(EvidenceOutcome.MISSING),
            "raise_on_recursion_error": True,
        },
        recursion_limit=2,
    )
    with pytest.raises(GraphRecursionError):
        await run_chat_graph(
            {
                "mode": "stream",
                "student_message": "test query",
                "normalized_content": "test query",
                "history": [],
                "app_mode": "student",
                "board": "CBSE",
                "class_grade": "10",
                "subject": "Science",
            },
            config=chat_config,
        )
