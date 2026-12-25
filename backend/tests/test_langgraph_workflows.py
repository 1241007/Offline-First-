"""Behavioral coverage for the compiled LangGraph workflows."""

from __future__ import annotations

import asyncio
import copy
import contextlib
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
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.config import settings
from app.graphs import (
    build_graph_config,
    chat_graph,
    rag_graph,
    run_chat_graph,
    run_learning_graph,
    run_rag_graph,
    run_tutor_graph,
)
from app.models import LearnerContextProjection, Message, Roadmap, RoadmapAssessmentSession, RoadmapGenerationJob
from app.middleware.correlation import correlation_id_var
from app.observability.langsmith_config import reset_langsmith_state
from app.schemas.rag import AppMode, EvidenceOutcome, RAGRequestContext, RouteDecision
from app.services.personalized_roadmap_service import PersonalizedRoadmapService
from app.services.roadmap_job_worker import RoadmapJobWorker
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


class _AssessmentEngineStub:
    def evaluate_readiness(self, **kwargs: Any) -> dict[str, Any]:
        return {
            "is_ready": False,
            "completeness_percentage": 20,
            "covered_dimensions": [],
            "missing_dimensions": ["goal"],
        }

    def _contextual_fallback_turn(self, **kwargs: Any) -> dict[str, Any]:
        return {
            "mentor_message": "deterministic tutor fallback",
            "dimension": "goal",
            "quick_options": [],
            "allow_free_text": True,
            "diagnostic_quiz": None,
        }

    async def generate_next_dynamic_turn(self, **kwargs: Any) -> dict[str, Any]:
        return self._contextual_fallback_turn(**kwargs)


class _RoadmapValidatorStub:
    def evaluate_publishability(self, roadmap: dict[str, Any]) -> dict[str, Any]:
        defective = any(
            "TBD" in str(node.get("description", ""))
            for node in roadmap.get("nodes", [])
        )
        return {
            "publishable": not defective,
            "metadata": {"node_count": len(roadmap.get("nodes", []))},
            "errors": ["node description is TBD"] if defective else [],
        }


def _roadmap_structure(description: str = "A focused learning activity") -> dict[str, Any]:
    return {
        "title": "Learning Roadmap",
        "goal": "Build foundational knowledge",
        "category": "Python",
        "estimatedDuration": "4 weeks",
        "phases": [
            {"title": "Foundations", "objective": "Learn core concepts", "durationWeeks": 4, "nodeIds": ["n1"]}
        ],
        "nodes": [
            {
                "id": "n1",
                "title": "Core concepts",
                "description": description,
                "estimatedHours": 4,
            }
        ],
    }


class _ComposerStub:
    def __init__(
        self,
        *,
        initial: dict[str, Any] | None = None,
        repair: dict[str, Any] | None = None,
        fallback: dict[str, Any] | None = None,
        fail_with: Exception | None = None,
    ) -> None:
        self.initial = initial if initial is not None else _roadmap_structure("TBD")
        self.repair = repair if repair is not None else _roadmap_structure()
        self.fallback = fallback if fallback is not None else _roadmap_structure("Fallback curriculum")
        self.fail_with = fail_with
        self.validator = _RoadmapValidatorStub()
        self.repair_calls = 0

    async def _compose_ai_candidate(self, **kwargs: Any) -> dict[str, Any]:
        if self.fail_with:
            raise self.fail_with
        return copy.deepcopy(self.initial)

    async def _attempt_ai_repair(self, roadmap: dict[str, Any], errors: list[str]):
        self.repair_calls += 1
        return copy.deepcopy(self.repair)

    async def compose_context_aware_fallback(self, **kwargs: Any) -> dict[str, Any]:
        return copy.deepcopy(self.fallback)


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
    await db_session.merge(
        LearnerContextProjection(
            user_id="test-user-id",
            context_version=1,
            education_mode="general",
            board=None,
            class_grade=None,
            subject=None,
            preferred_language="en",
            account_status="active",
        )
    )
    await db_session.commit()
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
                "client_message_id": f"lg-routing-{label.lower()}",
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
async def test_chat_and_rag_graph_state_redaction_preserves_diagnostics(
    client: Any,
    db_session: Any,
    monkeypatch: pytest.MonkeyPatch,
    langsmith_server: _RecordingLangSmithServer,
):
    await db_session.merge(
        LearnerContextProjection(
            user_id="test-user-id",
            context_version=1,
            education_mode="general",
            board=None,
            class_grade=None,
            subject=None,
            preferred_language="en",
            account_status="active",
        )
    )
    await db_session.commit()
    monkeypatch.setattr(settings, "langsmith_capture_content", False)
    monkeypatch.setattr(
        "app.services.memory_service.MemoryService.extract_and_save_memories",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(
        "app.services.memory_service.MemoryService.get_relevant_memory_context",
        AsyncMock(return_value=""),
    )
    monkeypatch.setattr(
        "app.services.chat_service._generate_title",
        AsyncMock(return_value="Redaction workflow"),
    )

    async def route_query(query: str, context: RAGRequestContext):
        return RouteDecision.RAG, query

    monkeypatch.setattr(
        "app.services.chat_service.routing_service.route_query", route_query
    )
    rag_module = importlib.import_module("app.graphs.rag_graph")

    async def retrieve(self: Any, query: str, context: RAGRequestContext, top_k: int = 5):
        return SimpleNamespace(
            evidence_outcome=EvidenceOutcome.SUFFICIENT,
            chunks=[
                {
                    "chunk_id": "redaction-chunk",
                    "content": "grounded-context-canary",
                    "textbook_title": "citation-canary",
                    "chapter": "Privacy",
                    "page_reference": "9",
                    "normalized_score": 0.99,
                }
            ],
            error_detail=None,
            suggested_class=None,
            suggested_subject=None,
            suggested_chapter=None,
            search_time_ms=1.0,
        )

    monkeypatch.setattr(rag_module.SupabaseRetrievalService, "retrieve", retrieve)

    async def answer_stream(**kwargs: Any):
        yield "answer-text-canary"

    monkeypatch.setattr(
        "app.services.chat_service.openrouter_service.generate_response_stream",
        answer_stream,
    )
    created = await client.post("/api/v1/chat/conversations")
    assert created.status_code == 201
    response = await client.post(
        f"/api/v1/chat/conversations/{created.json()['id']}/messages/stream",
        headers={"X-Correlation-ID": "cid-langgraph-content-redaction"},
        json={
            "content": "student-message-canary",
            "client_message_id": "lg-redaction-msg-1",
            "app_mode": "student",
            "board": "CBSE",
            "class_grade": "10",
            "subject": "Science",
        },
    )
    assert response.status_code == 200
    _flush_active_client()
    runs = langsmith_server.all_runs()
    root = _assert_trace(runs)
    serialized_runs = json.dumps(runs, sort_keys=True)
    for canary in (
        "student-message-canary",
        "grounded-context-canary",
        "citation-canary",
        "answer-text-canary",
    ):
        assert canary not in serialized_runs
    metadata = root.get("extra", {}).get("metadata", {})
    assert metadata["route"] == "RAG"
    assert metadata["evidence_outcome"] == "SUFFICIENT"
    assert metadata["citation_count"] == 1


@pytest.mark.asyncio
async def test_concurrent_chat_and_tutor_graph_state_isolation(db_session: Any):
    session_factory = async_sessionmaker(db_session.bind, expire_on_commit=False)
    observed_sessions: list[Any] = []

    async def invoke_chat(index: int) -> tuple[int, dict[str, Any]]:
        async with session_factory() as session:
            observed_sessions.append(session)
            result = await chat_graph.ainvoke(
                {
                    "mode": "stream",
                    "student_message": f"chat-message-{index}",
                    "normalized_content": f"chat-message-{index}",
                    "history": [],
                    "surface": "concurrency-test",
                },
                config=build_graph_config(
                    {
                        "db": session,
                        "routing_service": _RoutingStub(RouteDecision.DIRECT),
                        "openrouter_service": _StreamStub(f"chat-reply-{index}"),
                    }
                ),
            )
            return index, result

    async def invoke_tutor(index: int) -> tuple[int, dict[str, Any]]:
        async with session_factory() as session:
            observed_sessions.append(session)
            result = await run_tutor_graph(
                {
                    "mode": "topic_guidance",
                    "domain": "Python",
                    "goal": f"tutor-goal-{index}",
                    "topic_title": f"tutor-topic-{index}",
                    "student_message": f"tutor-message-{index}",
                    "learner_context": {},
                    "use_ai": False,
                },
                config=build_graph_config(
                    {"db": session, "assessment_engine": _AssessmentEngineStub()}
                ),
            )
            return index, result

    results = await asyncio.gather(
        *(invoke_chat(index) for index in range(3)),
        *(invoke_tutor(index) for index in range(3)),
    )
    assert len({id(session) for session in observed_sessions}) == 6
    for index, result in results[:3]:
        assert result["answer_text"] == f"chat-reply-{index}"
        for other in range(3):
            if other != index:
                assert f"chat-reply-{other}" not in result["answer_text"]
    for index, result in results[3:]:
        assert f"tutor-topic-{index}" in result["tutor_turn"]["mentor_message"]
        for other in range(3):
            if other != index:
                assert f"tutor-topic-{other}" not in result["tutor_turn"]["mentor_message"]


@pytest.mark.asyncio
async def test_chat_service_direct_send_stream_and_authorization(
    db_session: Any,
    monkeypatch: pytest.MonkeyPatch,
):
    service = ChatService(db_session)
    service_module = importlib.import_module("app.services.chat_service")
    user_id = "workflow-direct-user"
    await db_session.merge(
        LearnerContextProjection(user_id=user_id, education_mode="general", account_status="active")
    )
    await db_session.commit()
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
        await asyncio.sleep(0.35)

    monkeypatch.setattr(
        service_module.openrouter_service,
        "generate_response_stream",
        disconnect_stream,
    )
    disconnect_generator = service.stream_message(
        conversation.id,
        user_id,
        "Explain eclipses",
        client_message_id="lg-disconnect-msg-1",
        app_mode="general",
    )
    while True:
        line = await anext(disconnect_generator)
        if line.startswith("data: {"):
            event = json.loads(line[6:])
            if event.get("type") == "token":
                break
    await disconnect_generator.aclose()
    await service.request_generation_stop(
        conversation_id=conversation.id,
        user_id=user_id,
        client_message_id="lg-disconnect-msg-1",
    )
    await asyncio.sleep(0.45)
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
async def test_chat_graph_provider_failure_fallback_telemetry(
    db_session: Any,
    monkeypatch: pytest.MonkeyPatch,
    langsmith_server: _RecordingLangSmithServer,
):
    service = ChatService(db_session)
    user_id = "workflow-provider-fallback-user"
    conversation = await service.create_conversation(user_id=user_id)
    monkeypatch.setattr(
        service.memory_service, "extract_and_save_memories", AsyncMock()
    )
    monkeypatch.setattr(
        service.memory_service, "get_relevant_memory_context", AsyncMock(return_value="")
    )
    monkeypatch.setattr(
        "app.services.chat_service.domain_policy_service.classify_prompt",
        lambda *args, **kwargs: SimpleNamespace(
            intent="EDUCATIONAL", is_prohibited=False
        ),
    )
    monkeypatch.setattr(openrouter_service, "_api_key", "sk-or-v1-workflow-fallback")
    monkeypatch.setattr(openrouter_service, "_model_name", "primary-model")
    monkeypatch.setattr(
        openrouter_service, "_fallback_models", ["fallback-model"]
    )
    monkeypatch.setattr(
        "app.services.openrouter_service.asyncio.sleep", AsyncMock(return_value=None)
    )
    post_calls = 0

    async def provider_post(*args: Any, **kwargs: Any):
        nonlocal post_calls
        post_calls += 1
        response = SimpleNamespace()
        if post_calls <= 2:
            response.status_code = 503
            response.content = b'{"error":{"message":"primary unavailable"}}'
            response.headers = {}
        else:
            response.status_code = 200
            response.json = lambda: {
                "model": "fallback-model",
                "provider": "fallback-provider",
                "choices": [
                    {
                        "message": {"content": "fallback graph answer"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 4,
                    "completion_tokens": 3,
                    "total_tokens": 7,
                    "cost": 0.0001,
                },
            }
        return response

    token = correlation_id_var.set("cid-workflow-provider-fallback")
    try:
        with patch("httpx.AsyncClient.post", side_effect=provider_post):
            user_message, assistant_message = await service.send_message(
                conversation.id,
                user_id,
                "Explain how stars form",
            )
    finally:
        correlation_id_var.reset(token)
    assert user_message.content == "Explain how stars form"
    assert assistant_message.content == "fallback graph answer"
    assert post_calls == 3
    _flush_active_client()
    runs = langsmith_server.all_runs()
    root = _assert_trace(runs)
    metadata = root.get("extra", {}).get("metadata", {})
    assert metadata["fallback_used"] is True, (
        {key: metadata.get(key) for key in ("fallback_used", "model_used", "usage_metadata")},
        [
            (
                run.get("name"),
                {
                    key: run.get("extra", {}).get("metadata", {}).get(key)
                    for key in (
                        "fallback_used",
                        "model_used",
                        "attempted_models",
                        "retry_count",
                        "usage_metadata",
                    )
                },
            )
            for run in runs
            if run.get("name") == "OpenRouterService.generate_response"
        ],
    )
    assert metadata["model_used"] == "fallback-model"
    assert metadata["usage_metadata"]["total_tokens"] == 7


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


@pytest.mark.asyncio
async def test_tutor_graph_tool_bounds_identity_and_recursion(
    db_session: Any,
    monkeypatch: pytest.MonkeyPatch,
):
    from app.ai.tools import build_edunova_tools
    from app.services.memory_service import MemoryService

    authenticated_user = "server-authenticated-user"
    memory_users: list[str] = []

    async def memory_context(
        self: Any, *, user_id: str, current_prompt: str, limit: int = 5
    ) -> str:
        memory_users.append(user_id)
        return "authenticated preference" if user_id == authenticated_user else "foreign secret"

    monkeypatch.setattr(MemoryService, "get_relevant_memory_context", memory_context)

    class ResourceStub:
        max_live_checks_per_run = 1

        def discover_candidates(self, **kwargs: Any) -> list[dict[str, Any]]:
            return [{"title": "Official learning resource", "url": "https://example.edu"}]

    tools = build_edunova_tools(
        db=db_session,
        user_id=authenticated_user,
        resource_service=ResourceStub(),
    )
    engine = _AssessmentEngineStub()
    initial = {
        "mode": "topic_guidance",
        "domain": "Python",
        "goal": "Learn concurrency",
        "topic_title": "Concurrency",
        "student_message": "Explain async tasks",
        "learner_context": {},
        "use_ai": False,
        "max_tool_steps": 2,
        "requested_tools": [
            {
                "name": "retrieve_user_memories",
                "args": {
                    "query": "learning preferences",
                    "user_id": "attacker-controlled-user",
                },
            },
            {
                "name": "retrieve_learning_resources",
                "args": {
                    "topic_title": "Concurrency",
                    "domain": "Python",
                    "user_id": "attacker-controlled-user",
                },
            },
        ],
    }
    config = build_graph_config(
        {
            "db": db_session,
            "user_id": authenticated_user,
            "assessment_engine": engine,
            "tools": tools,
            "resource_service": ResourceStub(),
        }
    )
    result = await run_tutor_graph(initial, config=config)
    assert result["tool_iterations"] == 2
    assert [item["tool_name"] for item in result["tool_results"]] == [
        "retrieve_user_memories",
        "retrieve_learning_resources",
    ]
    assert memory_users == [authenticated_user]

    bounded = await run_tutor_graph(
        {**initial, "max_tool_steps": 1},
        config=config,
    )
    assert bounded["tool_iterations"] == 1
    assert bounded["used_fallback"] is True
    assert bounded["fallback_reason"] == "max_tool_steps_exceeded"

    looping = {
        **initial,
        "force_tool_loop": True,
        "max_tool_steps": 1,
        "requested_tools": [initial["requested_tools"][0]],
    }
    with pytest.raises(GraphRecursionError):
        await run_tutor_graph(
            looping,
            config=build_graph_config(
                {
                    "db": db_session,
                    "user_id": authenticated_user,
                    "assessment_engine": engine,
                    "tools": tools,
                    "raise_on_recursion_error": True,
                },
                recursion_limit=4,
            ),
        )
    recovered = await run_tutor_graph(
        looping,
        config=build_graph_config(
            {
                "db": db_session,
                "user_id": authenticated_user,
                "assessment_engine": engine,
                "tools": tools,
            },
            recursion_limit=4,
        ),
    )
    assert recovered["used_fallback"] is True
    assert recovered["fallback_reason"] == "graph_recursion_limit"


@pytest.mark.asyncio
async def test_learning_graph_repair_fallback_and_recursion(
    monkeypatch: pytest.MonkeyPatch,
):
    learning_module = importlib.import_module("app.graphs.learning_graph")
    monkeypatch.setattr(
        learning_module,
        "openrouter_service",
        SimpleNamespace(is_configured=True),
    )
    state = {
        "domain": "Python",
        "goal": "Learn asynchronous programming",
        "starting_level": "Beginner",
        "weekly_hours": 4,
        "learner_context": {},
        "use_ai": True,
    }
    repaired_composer = _ComposerStub(
        initial=_roadmap_structure("TBD"),
        repair=_roadmap_structure("A repaired description"),
    )
    repaired = await run_learning_graph(
        state,
        config=build_graph_config(
            {"composer": repaired_composer, "validator": repaired_composer.validator}
        ),
    )
    assert repaired["repair_attempts"] == 1
    assert repaired["publishable"] is True
    assert repaired["roadmap_struct"]["nodes"][0]["description"] == "A repaired description"

    failed_repair_composer = _ComposerStub(
        initial=_roadmap_structure("TBD"),
        repair=_roadmap_structure("TBD"),
        fallback=_roadmap_structure("context_aware_fallback curriculum"),
    )
    fallback = await run_learning_graph(
        {**state, "max_repair_attempts": 2},
        config=build_graph_config(
            {
                "composer": failed_repair_composer,
                "validator": failed_repair_composer.validator,
            }
        ),
    )
    assert failed_repair_composer.repair_calls == 2
    assert fallback["used_fallback"] is True
    assert fallback["publishable"] is True
    assert "context_aware_fallback" in fallback["roadmap_struct"]["nodes"][0]["description"]

    looping_composer = _ComposerStub(
        initial=_roadmap_structure("TBD"),
        repair=_roadmap_structure("TBD"),
    )
    looping_state = {**state, "force_repair_loop": True}
    loop_config = build_graph_config(
        {
            "composer": looping_composer,
            "validator": looping_composer.validator,
            "raise_on_recursion_error": True,
        },
        recursion_limit=6,
    )
    with pytest.raises(GraphRecursionError):
        await run_learning_graph(looping_state, config=loop_config)
    recovered = await run_learning_graph(
        looping_state,
        config=build_graph_config(
            {
                "composer": looping_composer,
                "validator": looping_composer.validator,
            },
            recursion_limit=6,
        ),
    )
    assert recovered["used_fallback"] is True
    assert recovered["fallback_reason"] == "graph_recursion_limit"
    assert recovered["publishable"] is True

    unsupported = _ComposerStub()
    unsupported.fallback = None

    async def unsupported_domain(**kwargs: Any):
        raise ValueError("CURRICULUM_COVERAGE_INSUFFICIENT: unsupported domain")

    unsupported.compose_context_aware_fallback = unsupported_domain
    with pytest.raises(ValueError, match="CURRICULUM_COVERAGE_INSUFFICIENT"):
        await run_learning_graph(
            {**state, "use_ai": False},
            config=build_graph_config({"composer": unsupported}),
        )


@pytest.mark.asyncio
async def test_personalized_roadmap_tutor_trace_and_private_assessment_response(
    db_session: Any,
    monkeypatch: pytest.MonkeyPatch,
    langsmith_server: _RecordingLangSmithServer,
):
    monkeypatch.setattr(settings, "langsmith_capture_content", False)
    user_id = "workflow-tutor-learner"
    service = PersonalizedRoadmapService(db_session)
    session_response = await service.start_assessment_session(user_id, domain="Python")
    session = await db_session.get(RoadmapAssessmentSession, session_response.id)
    assert session is not None
    session.pending_quiz = {
        "id": "private-quiz",
        "question": "Which option is correct?",
        "options": ["A", "B"],
        "correct_index": 1,
        "explanation": "quiz-explanation-canary",
        "skill_tested": "Concurrency",
    }
    await db_session.commit()

    monkeypatch.setattr(
        service.context_assembler,
        "assemble_context",
        AsyncMock(return_value={}),
    )
    service.assessment_engine = _AssessmentEngineStub()
    token = correlation_id_var.set("cid-workflow-tutor-service")
    try:
        response = await service.process_learner_response(
            user_id,
            session_response.id,
            answer="tutor-student-message-canary",
            quiz_selected_index=1,
        )
    finally:
        correlation_id_var.reset(token)

    public_json = json.dumps(response.model_dump(), sort_keys=True)
    assert "correct_index" not in public_json
    assert "quiz-explanation-canary" not in public_json
    _flush_active_client()
    runs = langsmith_server.all_runs()
    root = _assert_trace(runs)
    assert root["end_time"] is not None
    assert "edunova_tutor_graph" in _names(runs)
    assert not any(run.get("error") for run in runs)
    serialized_runs = json.dumps(runs, sort_keys=True)
    assert "tutor-student-message-canary" not in serialized_runs
    assert "quiz-explanation-canary" not in serialized_runs


@pytest.mark.asyncio
async def test_roadmap_worker_learning_graph_trace_persistence_and_failure(
    db_session: Any,
    monkeypatch: pytest.MonkeyPatch,
    langsmith_server: _RecordingLangSmithServer,
):
    monkeypatch.setattr(settings, "langsmith_capture_content", False)
    learning_module = importlib.import_module("app.graphs.learning_graph")
    composer = _ComposerStub(
        fallback=_roadmap_structure("learning-roadmap-canary")
    )
    monkeypatch.setattr(learning_module, "_resolve_composer", lambda config: composer)

    @contextlib.asynccontextmanager
    async def session_factory():
        yield db_session

    service = PersonalizedRoadmapService(db_session)
    successful_session = await service.start_assessment_session(
        "workflow-roadmap-worker", domain="Python"
    )
    session_record = await db_session.get(
        RoadmapAssessmentSession, successful_session.id
    )
    assert session_record is not None
    session_record.goal = "learning-goal-canary"
    await db_session.commit()
    successful_job = await service.enqueue_generation_job(
        "workflow-roadmap-worker",
        successful_session.id,
        idempotency_key="workflow-success",
    )
    worker = RoadmapJobWorker(
        worker_id="workflow-test-worker",
        session_factory=session_factory,
    )
    token = correlation_id_var.set("cid-workflow-roadmap-success")
    try:
        await worker.execute_job(successful_job.job_id, use_ai=False)
    finally:
        correlation_id_var.reset(token)

    job = await db_session.get(RoadmapGenerationJob, successful_job.job_id)
    assert job is not None
    assert job.status == "COMPLETED"
    roadmap = await db_session.get(Roadmap, job.roadmap_id)
    assert roadmap is not None
    assert roadmap.structure["nodes"][0]["description"] == "learning-roadmap-canary"
    _flush_active_client()
    runs = langsmith_server.all_runs()
    root = _assert_trace(runs)
    assert root["end_time"] is not None
    assert "edunova_learning_graph" in _names(runs)
    assert root["extra"]["metadata"]["publishable"] is True
    serialized_runs = json.dumps(runs, sort_keys=True)
    assert "learning-roadmap-canary" not in serialized_runs
    assert "learning-goal-canary" not in serialized_runs

    failed_session = await service.start_assessment_session(
        "workflow-roadmap-unsupported", domain="Unsupported Subject"
    )
    failed_job = await service.enqueue_generation_job(
        "workflow-roadmap-unsupported",
        failed_session.id,
        idempotency_key="workflow-unsupported",
    )
    unsupported = _ComposerStub()

    async def coverage_failure(**kwargs: Any):
        raise ValueError("CURRICULUM_COVERAGE_INSUFFICIENT: no supported modules")

    unsupported.compose_context_aware_fallback = coverage_failure
    monkeypatch.setattr(
        learning_module,
        "_resolve_composer",
        lambda config: unsupported,
    )
    await worker.execute_job(failed_job.job_id, use_ai=False)
    failed = await db_session.get(RoadmapGenerationJob, failed_job.job_id)
    assert failed is not None
    assert failed.status == "FAILED"
    assert failed.error_code == "CURRICULUM_COVERAGE_INSUFFICIENT"
