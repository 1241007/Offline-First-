import asyncio
import json
import math
import threading
import uuid
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, Dict, List
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from httpx import AsyncClient
from pydantic import ValidationError
from sqlalchemy import select

from app.core.query_normalizer import normalize_query
from app.models.chat_generation_request import ChatGenerationRequest
from app.models.conversation import Conversation
from app.models.learner_context_projection import LearnerContextProjection
from app.models.message import Message
from app.observability.langsmith_config import configure_langsmith, flush_langsmith, reset_langsmith_state
from app.schemas.chat import StreamMessageRequest
from app.schemas.rag import (
    AppMode,
    EXPECTED_EMBEDDING_DIM,
    EXPECTED_EMBEDDING_MODEL_ID,
    EXPECTED_EMBEDDING_VERSION,
    EvidenceOutcome,
    RAGRequestContext,
    RetrieveRequest,
)
from app.services.chat_service import ChatService
from app.services.supabase_retrieval_service import (
    ClientEmbeddingPayload,
    SupabaseRetrievalService,
    _client_embedding_ctx,
    build_client_embedding_payload,
)


def _unit_vector(seed: float = 1.0, dim: int = EXPECTED_EMBEDDING_DIM) -> List[float]:
    raw = [seed + (i * 0.001) for i in range(dim)]
    norm = math.sqrt(sum(x * x for x in raw))
    return [x / norm for x in raw]


class _RecordingLangSmithHandler(BaseHTTPRequestHandler):
    captured_bodies: List[str] = []

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length).decode("utf-8", errors="replace")
        self.captured_bodies.append(body)
        self.send_response(202)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"accepted": true}')

    def log_message(self, format, *args):
        return


@pytest.fixture
def langsmith_recorder(monkeypatch: pytest.MonkeyPatch):
    _RecordingLangSmithHandler.captured_bodies = []
    server = HTTPServer(("127.0.0.1", 0), _RecordingLangSmithHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "true")
    monkeypatch.setenv("LANGCHAIN_API_KEY", "lsv2_test_key_1234567890")
    monkeypatch.setenv("LANGCHAIN_ENDPOINT", f"http://127.0.0.1:{port}")
    monkeypatch.setenv("LANGCHAIN_PROJECT", "edunova-test")
    reset_langsmith_state()
    configure_langsmith()

    yield _RecordingLangSmithHandler.captured_bodies

    flush_langsmith(1.0)
    reset_langsmith_state()
    server.shutdown()
    server.server_close()


def test_stream_request_requires_client_message_id():
    with pytest.raises(ValidationError):
        StreamMessageRequest(content="What is photosynthesis?")

    with pytest.raises(ValidationError):
        StreamMessageRequest(content="What is photosynthesis?", client_message_id="   ")

    with pytest.raises(ValidationError):
        StreamMessageRequest(content="What is photosynthesis?", client_message_id="x" * 129)

    req = StreamMessageRequest(
        content="What is photosynthesis?",
        client_message_id="  " + ("a" * 100) + "  ",
    )
    assert req.client_message_id == "a" * 100


@pytest.mark.parametrize(
    "overrides",
    [
        {"query_embedding": _unit_vector()},  # partial
        {
            "query_embedding": _unit_vector(dim=383),
            "embedding_query": "what is ohm's law",
            "embedding_model_id": EXPECTED_EMBEDDING_MODEL_ID,
            "embedding_version": EXPECTED_EMBEDDING_VERSION,
        },
        {
            "query_embedding": [float("nan")] + _unit_vector(dim=383),
            "embedding_query": "what is ohm's law",
            "embedding_model_id": EXPECTED_EMBEDDING_MODEL_ID,
            "embedding_version": EXPECTED_EMBEDDING_VERSION,
        },
        {
            "query_embedding": [float("inf")] + _unit_vector(dim=383),
            "embedding_query": "what is ohm's law",
            "embedding_model_id": EXPECTED_EMBEDDING_MODEL_ID,
            "embedding_version": EXPECTED_EMBEDDING_VERSION,
        },
        {
            "query_embedding": _unit_vector(),
            "embedding_query": "what is ohm's law",
            "embedding_model_id": "wrong/model",
            "embedding_version": EXPECTED_EMBEDDING_VERSION,
        },
        {
            "query_embedding": _unit_vector(),
            "embedding_query": "what is ohm's law",
            "embedding_model_id": EXPECTED_EMBEDDING_MODEL_ID,
            "embedding_version": "2.0",
        },
        {
            "query_embedding": [x * 0.5 for x in _unit_vector()],
            "embedding_query": "what is ohm's law",
            "embedding_model_id": EXPECTED_EMBEDDING_MODEL_ID,
            "embedding_version": EXPECTED_EMBEDDING_VERSION,
        },
        {
            "query_embedding": [x * 1.5 for x in _unit_vector()],
            "embedding_query": "what is ohm's law",
            "embedding_model_id": EXPECTED_EMBEDDING_MODEL_ID,
            "embedding_version": EXPECTED_EMBEDDING_VERSION,
        },
    ],
)
def test_embedding_validation_rejects_invalid_and_omits_raw_floats(overrides: Dict[str, Any]):
    base = {"content": "What is Ohm's law?", "client_message_id": "cid-1"}
    base.update(overrides)
    with pytest.raises((ValidationError, ValueError)) as exc_info:
        StreamMessageRequest(**base)
    err_str = str(exc_info.value)
    # Ensure validator message never prints vector floats
    assert "0.051" not in err_str

    r_base = {"query": "what is ohm's law"}
    r_base.update(overrides)
    with pytest.raises((ValidationError, ValueError)):
        RetrieveRequest(**r_base)


@pytest.mark.asyncio
async def test_http_422_validation_error_never_leaks_floats(client: AsyncClient):
    sentinel_vec = [x * 0.4 for x in _unit_vector(seed=7.77)]  # bad L2 norm ~0.4
    resp = await client.post(
        "/api/v1/retrieve",
        json={
            "query": "what is ohm's law",
            "query_embedding": sentinel_vec,
            "embedding_query": "what is ohm's law",
            "embedding_model_id": EXPECTED_EMBEDDING_MODEL_ID,
            "embedding_version": EXPECTED_EMBEDDING_VERSION,
        },
    )
    assert resp.status_code == 422
    body_text = resp.text
    assert f"{sentinel_vec[0]:.6f}" not in body_text
    assert "L2 norm" in body_text


@pytest.mark.asyncio
async def test_contextvar_retrieval_canonical_match_and_rewrite_fallback():
    mock_row = MagicMock()
    mock_row.id = "chunk-1"
    mock_row.content = (
        "Ohm's law states that the electric current flowing through a metallic conductor "
        "is directly proportional to the potential difference across its ends."
    )
    mock_row.board = "CBSE"
    mock_row.class_grade = "10"
    mock_row.subject = "Science"
    mock_row.chapter = "Electricity"
    mock_row.section = "12.2"
    mock_row.textbook_title = "Science Class 10"
    mock_row.page_reference = "203"
    mock_row.source_id = "doc-1"
    mock_row.corpus_version = "1.0"
    mock_row.doc_source_url = None
    mock_row.doc_ingestion_status = "completed"
    mock_row.doc_title = "CBSE Class 10 Science"
    mock_row.vector_rank = 1
    mock_row.keyword_rank = 1
    mock_row.similarity_score = 0.89

    mock_result = MagicMock()
    mock_result.fetchall.return_value = [mock_row]
    mock_db = AsyncMock()
    mock_db.execute.return_value = mock_result

    svc = SupabaseRetrievalService(db=mock_db)
    ctx = RAGRequestContext(
        app_mode=AppMode.STUDENT,
        board="CBSE",
        class_grade="10",
        subject="Science",
    )
    canonical = normalize_query("Explain Ohm's Law!")
    payload = ClientEmbeddingPayload(
        query_embedding=tuple(_unit_vector()),
        embedding_query=canonical,
        embedding_model_id=EXPECTED_EMBEDDING_MODEL_ID,
        embedding_version=EXPECTED_EMBEDDING_VERSION,
    )

    with patch("app.services.supabase_retrieval_service.embedding_service.embed_query", new_callable=AsyncMock) as mock_embed:
        tok = _client_embedding_ctx.set(payload)
        try:
            res = await svc.retrieve(canonical, ctx, top_k=5)
        finally:
            _client_embedding_ctx.reset(tok)

        assert res.evidence_outcome == EvidenceOutcome.SUFFICIENT
        mock_embed.assert_not_awaited()

        # Rewritten standalone query != embedding_query -> DEGRADED_KEYWORD_ONLY without embed_query
        mock_row.vector_rank = None
        mock_row.similarity_score = None
        tok = _client_embedding_ctx.set(payload)
        try:
            res_degraded = await svc.retrieve("explain ohm's law in metallic conductors", ctx, top_k=5)
        finally:
            _client_embedding_ctx.reset(tok)

        assert res_degraded.evidence_outcome == EvidenceOutcome.DEGRADED_KEYWORD_ONLY
        mock_embed.assert_not_awaited()


@pytest.mark.asyncio
async def test_concurrent_contextvar_isolation():
    observed: Dict[str, Any] = {}

    async def worker(name: str, seed: float):
        payload = build_client_embedding_payload(
            _unit_vector(seed=seed),
            f"query {name}",
            EXPECTED_EMBEDDING_MODEL_ID,
            EXPECTED_EMBEDDING_VERSION,
        )
        tok = _client_embedding_ctx.set(payload)
        try:
            await asyncio.sleep(0.02)
            current = _client_embedding_ctx.get()
            observed[name] = current.embedding_query if current else None
        finally:
            _client_embedding_ctx.reset(tok)

    await asyncio.gather(worker("A", 1.0), worker("B", 2.0))
    assert observed == {"A": "query A", "B": "query B"}
    assert _client_embedding_ctx.get() is None


@pytest.mark.asyncio
async def test_langsmith_zero_vector_and_embedding_query_leakage(
    db_session,
    langsmith_recorder: List[str],
    monkeypatch: pytest.MonkeyPatch,
):
    conv = Conversation(id=str(uuid.uuid4()), user_id="ls-user", title="New Conversation")
    await db_session.merge(
        LearnerContextProjection(
            user_id="ls-user",
            context_version=1,
            education_mode="general",
            board=None,
            class_grade=None,
            subject=None,
            preferred_language="en",
            account_status="active",
        )
    )
    db_session.add(conv)
    await db_session.commit()

    sentinel_vec = _unit_vector(seed=3.14159)
    sentinel_float_str = f"{sentinel_vec[0]:.8f}"
    sentinel_eq = "sentinel_canonical_embedding_query_xyz_999"

    async def fake_stream(*args, **kwargs):
        yield "Ohm's law answer."

    monkeypatch.setattr("app.services.openrouter_service.openrouter_service.generate_response_stream", fake_stream)
    monkeypatch.setattr("app.services.routing_service.routing_service.route_query", AsyncMock(return_value=("RAG", sentinel_eq)))

    service = ChatService(db_session)
    events = []
    async for raw in service.stream_message(
        conversation_id=conv.id,
        user_id="ls-user",
        content=sentinel_eq,
        client_message_id="ls-client-msg-1",
        app_mode="student",
        board="CBSE",
        class_grade="10",
        subject="Science",
        query_embedding=sentinel_vec,
        embedding_query=sentinel_eq,
        embedding_model_id=EXPECTED_EMBEDDING_MODEL_ID,
        embedding_version=EXPECTED_EMBEDDING_VERSION,
    ):
        events.append(raw)

    flush_langsmith(1.0)
    combined_traces = "\n".join(langsmith_recorder)
    assert sentinel_float_str not in combined_traces
    assert _client_embedding_ctx.get() is None


@pytest.mark.asyncio
async def test_long_client_message_id_and_409_fingerprint_mismatch(
    client: AsyncClient,
    db_session,
    monkeypatch: pytest.MonkeyPatch,
):
    conv = Conversation(id=str(uuid.uuid4()), user_id="test-user-id", title="New Conversation")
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
    db_session.add(conv)
    await db_session.commit()

    async def fake_stream(*args, **kwargs):
        yield "Hello "
        yield "world"

    monkeypatch.setattr("app.services.openrouter_service.openrouter_service.generate_response_stream", fake_stream)

    long_cid = "client-msg-" + ("x" * 90)  # > 36 chars, <= 128 chars
    vec1 = _unit_vector(seed=1.0)

    resp1 = await client.post(
        f"/api/v1/chat/conversations/{conv.id}/messages/stream",
        json={
            "content": "Explain gravity",
            "explanation_mode": "general",
            "client_message_id": long_cid,
            "app_mode": "student",
            "board": "CBSE",
            "class_grade": "10",
            "subject": "Science",
            "query_embedding": vec1,
            "embedding_query": "explain gravity",
            "embedding_model_id": EXPECTED_EMBEDDING_MODEL_ID,
            "embedding_version": EXPECTED_EMBEDDING_VERSION,
        },
    )
    assert resp1.status_code == 200
    assert '"type": "done"' in resp1.text

    gen_row = (
        await db_session.execute(
            select(ChatGenerationRequest).where(
                ChatGenerationRequest.client_message_id == long_cid
            )
        )
    ).scalar_one()
    assert len(gen_row.user_message_id) == 36
    assert len(gen_row.assistant_message_id) == 36
    assert gen_row.status == "COMPLETED"

    # Altered vector (single float changed) -> HTTP 409
    vec2 = list(vec1)
    vec2[0] += 0.001
    resp_409_vec = await client.post(
        f"/api/v1/chat/conversations/{conv.id}/messages/stream",
        json={
            "content": "Explain gravity",
            "explanation_mode": "general",
            "client_message_id": long_cid,
            "app_mode": "student",
            "board": "CBSE",
            "class_grade": "10",
            "subject": "Science",
            "query_embedding": vec2,
            "embedding_query": "explain gravity",
            "embedding_model_id": EXPECTED_EMBEDDING_MODEL_ID,
            "embedding_version": EXPECTED_EMBEDDING_VERSION,
        },
    )
    assert resp_409_vec.status_code == 409

    # Altered content -> HTTP 409
    resp_409_content = await client.post(
        f"/api/v1/chat/conversations/{conv.id}/messages/stream",
        json={
            "content": "Explain thermodynamics",
            "explanation_mode": "general",
            "client_message_id": long_cid,
            "app_mode": "student",
            "board": "CBSE",
            "class_grade": "10",
            "subject": "Science",
            "query_embedding": vec1,
            "embedding_query": "explain gravity",
            "embedding_model_id": EXPECTED_EMBEDDING_MODEL_ID,
            "embedding_version": EXPECTED_EMBEDDING_VERSION,
        },
    )
    assert resp_409_content.status_code == 409


@pytest.mark.asyncio
async def test_concurrent_duplicate_idempotency_and_completed_replay(
    client: AsyncClient,
    db_session,
    monkeypatch: pytest.MonkeyPatch,
):
    conv = Conversation(id=str(uuid.uuid4()), user_id="test-user-id", title="New Conversation")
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
    db_session.add(conv)
    await db_session.commit()

    llm_calls = 0

    async def slow_stream(*args, **kwargs):
        nonlocal llm_calls
        llm_calls += 1
        yield "Token1 "
        await asyncio.sleep(0.1)
        yield "Token2"

    monkeypatch.setattr("app.services.openrouter_service.openrouter_service.generate_response_stream", slow_stream)

    payload = {
        "content": "What is inertia?",
        "explanation_mode": "general",
        "client_message_id": "dup-cid-001",
    }
    r1, r2 = await asyncio.gather(
        client.post(f"/api/v1/chat/conversations/{conv.id}/messages/stream", json=payload),
        client.post(f"/api/v1/chat/conversations/{conv.id}/messages/stream", json=payload),
    )
    assert r1.status_code == 200
    assert r2.status_code == 200
    assert llm_calls == 1
    assert '"type": "done"' in r1.text
    assert '"type": "done"' in r2.text

    msgs = (
        await db_session.execute(select(Message).where(Message.conversation_id == conv.id))
    ).scalars().all()
    assert len(msgs) == 2

    # Replay COMPLETED with citations without calling LLM
    gen = (
        await db_session.execute(
            select(ChatGenerationRequest).where(ChatGenerationRequest.client_message_id == "dup-cid-001")
        )
    ).scalar_one()
    gen.citations_payload = {
        "outcome": "SUFFICIENT",
        "citations": [{"chunk_id": "c1", "textbook_title": "Science", "chapter": "Force"}],
    }
    await db_session.commit()

    r3 = await client.post(f"/api/v1/chat/conversations/{conv.id}/messages/stream", json=payload)
    assert r3.status_code == 200
    assert llm_calls == 1
    assert '"type": "citations"' in r3.text
    assert '"type": "done"' in r3.text


@pytest.mark.asyncio
async def test_stale_attempt_fencing_and_reset_sse_event(db_session):
    conv = Conversation(id=str(uuid.uuid4()), user_id="fence-user", title="New Conversation")
    await db_session.merge(
        LearnerContextProjection(
            user_id="fence-user",
            context_version=1,
            education_mode="general",
            board=None,
            class_grade=None,
            subject=None,
            preferred_language="en",
            account_status="active",
        )
    )
    db_session.add(conv)
    await db_session.commit()

    service = ChatService(db_session)
    prep = await service.prepare_stream_generation(
        conversation_id=conv.id,
        user_id="fence-user",
        content="Explain osmosis",
        client_message_id="fence-cid-1",
    )
    assert prep.is_producer is True
    assert prep.attempt_count == 1

    # Simulate lease expiration so Attempt 2 reclaims
    expired_at = datetime.now(timezone.utc) - timedelta(seconds=60)
    gen = (
        await db_session.execute(
            select(ChatGenerationRequest).where(ChatGenerationRequest.id == prep.generation_id)
        )
    ).scalar_one()
    gen.lease_expires_at = expired_at
    gen.partial_content = "stale prefix"
    gen.progress_seq = 1
    await db_session.commit()

    # Reclaim as Attempt 2
    prep2 = await service.prepare_stream_generation(
        conversation_id=conv.id,
        user_id="fence-user",
        content="Explain osmosis",
        client_message_id="fence-cid-1",
    )
    assert prep2.is_producer is True
    assert prep2.attempt_count == 2

    # Stale Attempt 1 write MUST be fenced out (rowcount == 0)
    rows_updated = await service._fenced_generation_update(
        db_session,
        generation_id=prep.generation_id,
        expected_lease_owner=prep.lease_owner,
        expected_attempt_count=1,
        now=datetime.now(timezone.utc),
        partial_content="hijacked",
        status="COMPLETED",
    )
    assert rows_updated == 0

    # Subscriber tailing Attempt 1 observes Attempt 2 -> emits `reset`
    prep_sub = PreparedSub = prep
    prep_sub.is_producer = False

    async def drive_attempt2():
        await asyncio.sleep(0.2)
        now = datetime.now(timezone.utc)
        await service._fenced_generation_update(
            db_session,
            generation_id=prep2.generation_id,
            expected_lease_owner=prep2.lease_owner,
            expected_attempt_count=2,
            now=now,
            partial_content="Fresh attempt 2 answer",
            progress_seq=1,
            status="COMPLETED",
            lease_owner=None,
            lease_expires_at=None,
        )
        await db_session.commit()

    driver = asyncio.create_task(drive_attempt2())
    events = []
    async for raw in service._tail_generation_events(prep_sub):
        if raw.startswith("data: "):
            events.append(json.loads(raw[6:]))
    await driver

    event_types = [e["type"] for e in events]
    assert "reset" in event_types
    reset_evt = next(e for e in events if e["type"] == "reset")
    assert reset_evt["attempt_count"] == 2
    assert any(e.get("content") == "Fresh attempt 2 answer" for e in events if e["type"] == "token")
    assert event_types[-1] == "done"


@pytest.mark.asyncio
async def test_cross_instance_stop_and_cancellation_aware_reclaim(
    client: AsyncClient,
    db_session,
    monkeypatch: pytest.MonkeyPatch,
):
    conv = Conversation(id=str(uuid.uuid4()), user_id="test-user-id", title="New Conversation")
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
    db_session.add(conv)
    await db_session.commit()

    first_chunk_emitted = asyncio.Event()

    async def slow_tokens(*args, **kwargs):
        for i in range(30):
            yield f"chunk-{i} "
            first_chunk_emitted.set()
            await asyncio.sleep(0.08)

    monkeypatch.setattr("app.services.openrouter_service.openrouter_service.generate_response_stream", slow_tokens)

    # Start stream in background and issue Stop deterministically once generation is active
    stream_task = asyncio.create_task(
        client.post(
            f"/api/v1/chat/conversations/{conv.id}/messages/stream",
            json={
                "content": "Long derivation",
                "explanation_mode": "general",
                "client_message_id": "stop-cid-1",
            },
        )
    )
    await asyncio.wait_for(first_chunk_emitted.wait(), timeout=5.0)
    await asyncio.sleep(0)
    stop_resp = await client.post(
        f"/api/v1/chat/conversations/{conv.id}/generations/stop-cid-1/stop"
    )
    assert stop_resp.status_code == 200
    assert stop_resp.json()["cancel_requested"] is True

    stream_resp = await stream_task
    assert stream_resp.status_code == 200
    assert '"finish_reason": "cancelled"' in stream_resp.text

    # Cancellation-aware expired-lease reclaim: must transition to CANCELLED, not start new attempt
    gen_id = str(uuid.uuid4())
    now = datetime.now(timezone.utc)
    service = ChatService(db_session)
    from app.services.chat_service import compute_stream_request_fingerprint

    fp = compute_stream_request_fingerprint(
        normalized_content="cancel reclaim test",
        explanation_mode="general",
        parent_id=None,
        eff_app_mode="general",
        eff_board=None,
        eff_class=None,
        eff_subject=None,
        eff_language="en",
        selected_chapter=None,
        embedding_payload=None,
    )
    db_session.add(
        ChatGenerationRequest(
            id=gen_id,
            user_id="test-user-id",
            conversation_id=conv.id,
            client_message_id="expired-cancelled-cid",
            user_message_id=str(uuid.uuid4()),
            assistant_message_id=str(uuid.uuid4()),
            request_fingerprint=fp,
            status="IN_PROGRESS",
            lease_owner="dead-worker",
            lease_expires_at=now - timedelta(seconds=60),
            cancel_requested_at=now - timedelta(seconds=10),
            attempt_count=1,
            retryable=True,
            progress_seq=0,
            partial_content="",
            created_at=now,
            updated_at=now,
        )
    )
    await db_session.commit()

    prep = await service.prepare_stream_generation(
        conversation_id=conv.id,
        user_id="test-user-id",
        content="cancel reclaim test",
        client_message_id="expired-cancelled-cid",
    )
    assert prep.is_producer is False

    refreshed = (
        await db_session.execute(select(ChatGenerationRequest).where(ChatGenerationRequest.id == gen_id))
    ).scalar_one()
    assert refreshed.status == "CANCELLED"
    assert refreshed.attempt_count == 1


@pytest.mark.asyncio
async def test_class_12_science_expands_to_physics_chemistry_biology():
    captured_sql: list[str] = []
    mock_db = AsyncMock()

    async def _fake_execute(stmt, params=None):
        sql_str = str(stmt)
        captured_sql.append(sql_str)
        res = MagicMock()
        if "SELECT 1 FROM syllabus_chunks" in sql_str:
            res.fetchall.return_value = [(1,)]
        else:
            res.fetchall.return_value = []
        return res

    mock_db.execute.side_effect = _fake_execute
    svc = SupabaseRetrievalService(db=mock_db)
    ctx = RAGRequestContext(
        app_mode=AppMode.STUDENT,
        board="CBSE",
        class_grade="12",
        subject="Science",
    )
    await svc.retrieve("tell me about entropy", ctx, top_k=5)
    assert any("IN ('Physics', 'Chemistry', 'Biology')" in s for s in captured_sql)
