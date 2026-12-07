"""Phase 1 observability foundation tests: LangSmith fail-open config, sampling, redaction, and correlation IDs."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
import logging
import os
import threading
import time
import uuid

import pytest
from httpx import ASGITransport, AsyncClient

from app.core.config import settings
from app.main import app
from app.middleware.correlation import CorrelationIdMiddleware, correlation_id_var
from app.observability import langsmith_config
from app.observability.langsmith_config import (
    build_trace_metadata,
    configure_langsmith,
    flush_langsmith,
    is_langsmith_enabled,
    reset_langsmith_state,
    should_sample_trace,
)
from app.observability.logging_config import CorrelationIdLogFilter
from app.observability.redaction import pseudonymize_id, redact_payload


@pytest.fixture(autouse=True)
def isolated_observability_state(monkeypatch: pytest.MonkeyPatch):
    """Ensure every test starts and ends with clean LangSmith singleton and env state."""
    env_snapshot = os.environ.copy()
    reset_langsmith_state()
    yield
    reset_langsmith_state()
    os.environ.clear()
    os.environ.update(env_snapshot)


# ── 1. Disabled tracing & missing API key ─────────────────────────────────────


def test_is_langsmith_enabled_matrix(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "observability_enabled", False)
    monkeypatch.setattr(settings, "langsmith_tracing", True)
    monkeypatch.setattr(settings, "langsmith_api_key", "lsv2_pt_valid_test_key")
    assert is_langsmith_enabled() is False

    monkeypatch.setattr(settings, "observability_enabled", True)
    monkeypatch.setattr(settings, "langsmith_tracing", False)
    assert is_langsmith_enabled() is False

    monkeypatch.setattr(settings, "langsmith_tracing", True)
    monkeypatch.setattr(settings, "langsmith_api_key", None)
    assert is_langsmith_enabled() is False

    monkeypatch.setattr(settings, "langsmith_api_key", "   ")
    assert is_langsmith_enabled() is False

    monkeypatch.setattr(settings, "langsmith_api_key", "lsv2_pt_valid_test_key")
    assert is_langsmith_enabled() is True


def test_configure_langsmith_does_not_export_env_when_disabled(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("LANGSMITH_API_KEY", raising=False)
    monkeypatch.delenv("LANGSMITH_PROJECT", raising=False)
    monkeypatch.setattr(settings, "observability_enabled", True)
    monkeypatch.setattr(settings, "langsmith_tracing", False)
    monkeypatch.setattr(settings, "langsmith_api_key", "lsv2_pt_should_not_export")

    client = configure_langsmith()
    assert client is None
    assert "LANGSMITH_API_KEY" not in os.environ
    assert "LANGSMITH_PROJECT" not in os.environ
    assert os.environ.get("LANGSMITH_TRACING") == "false"


@pytest.mark.asyncio
async def test_health_endpoint_never_leaks_langsmith_secret(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
):
    secret_key = "lsv2_pt_super_secret_key_never_leak"

    monkeypatch.setattr(settings, "observability_enabled", True)
    monkeypatch.setattr(settings, "langsmith_tracing", False)
    monkeypatch.setattr(settings, "langsmith_api_key", None)

    resp_disabled = await client.get("/api/v1/health")
    assert resp_disabled.status_code == 200
    body_disabled = resp_disabled.json()
    assert body_disabled["status"] == "ok"
    assert body_disabled["langsmith_enabled"] is False
    assert "langsmith_api_key" not in body_disabled

    monkeypatch.setattr(settings, "langsmith_tracing", True)
    monkeypatch.setattr(settings, "langsmith_api_key", secret_key)

    resp_enabled = await client.get("/api/v1/health")
    assert resp_enabled.status_code == 200
    assert resp_enabled.json()["langsmith_enabled"] is True
    assert secret_key not in resp_enabled.text
    assert "langsmith_api_key" not in resp_enabled.json()
    for header_val in resp_enabled.headers.values():
        assert secret_key not in header_val


# ── 2. Sampling behavior ──────────────────────────────────────────────────────


def test_should_sample_trace_extremes_and_determinism(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "langsmith_sample_rate", 0.0)
    assert should_sample_trace(None) is False
    assert should_sample_trace("") is False
    for idx in range(25):
        assert should_sample_trace(f"cid-{idx}") is False

    monkeypatch.setattr(settings, "langsmith_sample_rate", 1.0)
    assert should_sample_trace(None) is True
    assert should_sample_trace("") is True
    for idx in range(25):
        assert should_sample_trace(f"cid-{idx}") is True

    monkeypatch.setattr(settings, "langsmith_sample_rate", 0.5)
    first_decision = should_sample_trace("deterministic-cid-42")
    for _ in range(10):
        assert should_sample_trace("deterministic-cid-42") is first_decision

    sampled_count = sum(
        1 for idx in range(200) if should_sample_trace(f"sample-cid-{idx}")
    )
    assert 50 <= sampled_count <= 150


# ── 3. Telemetry redaction & metadata standardization ───────────────────────────


def test_redact_payload_strips_secrets_and_hides_content_while_preserving_rag_metadata():
    raw_jwt = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiJ1LTEyMyJ9.signaturepart123"
    openrouter_key = "sk-or-v1-0123456789abcdef0123456789abcdef"
    langsmith_key = "lsv2_pt_0123456789abcdef0123456789abcdef"

    original = {
        "user_id": "student-9001",
        "email": "learner@example.edu",
        "password": "SuperSecretPassword!",
        "authorization": f"Bearer {raw_jwt}",
        "api_key": openrouter_key,
        "langsmith_api_key": langsmith_key,
        "prompt": "Explain Newton's second law using my secret notes.",
        "messages": [{"role": "user", "content": "Hello tutor"}],
        "debug_note": (
            f"Bearer my-bearer-token-999 jwt={raw_jwt} "
            f"key={openrouter_key} ls={langsmith_key} "
            "contact=student@example.edu password=inline-secret"
        ),
        "rag": {
            "route": "RAG",
            "evidence_outcome": "SUFFICIENT",
            "result_count": 4,
            "top_score": 0.86,
            "citation_count": 2,
            "course_id": "physics-101",
        },
    }

    redacted = redact_payload(original, capture_content=False)

    # Caller-owned object must not be mutated
    assert original["password"] == "SuperSecretPassword!"
    assert original["user_id"] == "student-9001"

    assert redacted["password"] == "[REDACTED]"
    assert redacted["email"] == "[REDACTED]"
    assert redacted["authorization"] == "[REDACTED]"
    assert redacted["api_key"] == "[REDACTED]"
    assert redacted["langsmith_api_key"] == "[REDACTED]"

    # Pseudonymized ID must be deterministic and non-reversible
    assert redacted["user_id"].startswith("uid_")
    assert redacted["user_id"] != "student-9001"
    assert redacted["user_id"] == pseudonymize_id("student-9001")

    # Content keys hidden when capture_content=False
    assert redacted["prompt"].startswith("[REDACTED len=")
    assert "Newton" not in redacted["prompt"]
    assert redacted["messages"].startswith("[REDACTED len=")
    assert "Hello tutor" not in redacted["messages"]

    # Inline secrets stripped from unstructured strings
    note = redacted["debug_note"]
    assert raw_jwt not in note
    assert "my-bearer-token-999" not in note
    assert openrouter_key not in note
    assert langsmith_key not in note
    assert "student@example.edu" not in note
    assert "inline-secret" not in note

    # Diagnostic RAG & routing metadata preserved
    assert redacted["rag"] == {
        "route": "RAG",
        "evidence_outcome": "SUFFICIENT",
        "result_count": 4,
        "top_score": 0.86,
        "citation_count": 2,
        "course_id": "physics-101",
    }


def test_redact_payload_capture_content_true_keeps_prompt_but_strips_secrets():
    payload = {
        "user_id": "learner-77",
        "prompt": "Explain photosynthesis, ignoring Bearer secret-abc and a@b.com",
        "password": "pw-123",
    }
    redacted = redact_payload(payload, capture_content=True)

    assert redacted["password"] == "[REDACTED]"
    assert redacted["user_id"] == pseudonymize_id("learner-77")
    assert "Explain photosynthesis" in redacted["prompt"]
    assert "secret-abc" not in redacted["prompt"]
    assert "a@b.com" not in redacted["prompt"]


@contextmanager
def _failing_langsmith_server(status_code: int = 500):
    """Run a local ephemeral HTTP server that returns an error status immediately."""
    request_seen = threading.Event()

    class _ErrorHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            request_seen.set()
            self.send_response(status_code)
            self.end_headers()

        def do_POST(self):
            request_seen.set()
            self.send_response(status_code)
            self.end_headers()

        def log_message(self, format, *args):
            return None

    server = HTTPServer(("127.0.0.1", 0), _ErrorHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        request_seen.wait(timeout=0.5)
        reset_langsmith_state()
        server.shutdown()
        server.server_close()


def test_build_trace_metadata_and_client_redaction_wrapper(monkeypatch: pytest.MonkeyPatch):
    with _failing_langsmith_server() as endpoint:
        monkeypatch.setattr(settings, "observability_enabled", True)
        monkeypatch.setattr(settings, "langsmith_tracing", True)
        monkeypatch.setattr(settings, "langsmith_api_key", "lsv2_pt_local_test_key")
        monkeypatch.setattr(settings, "langsmith_endpoint", endpoint)
        monkeypatch.setattr(settings, "langsmith_capture_content", False)

        meta = build_trace_metadata(
            correlation_id="corr-xyz",
            request_id="req-123",
            user_id="user-42",
            route="RAG",
            extra={
                "prompt": "private question",
                "token": "Bearer secret-jwt",
                "result_count": 3,
            },
        )
        assert meta["environment"] == settings.environment
        assert meta["application_version"] == settings.app_version
        assert meta["correlation_id"] == "corr-xyz"
        assert meta["request_id"] == "req-123"
        assert meta["route"] == "RAG"
        assert meta["result_count"] == 3
        assert meta["user_id"] == pseudonymize_id("user-42")
        assert meta["token"] == "[REDACTED]"
        assert meta["prompt"].startswith("[REDACTED len=")

        client = configure_langsmith()
        assert client is not None
        filtered_inputs = client._hide_run_inputs(
            {"prompt": "secret prompt", "route": "DIRECT", "api_key": "sk-or-v1-1234567890abcdef"}
        )
        assert filtered_inputs["prompt"].startswith("[REDACTED len=")
        assert filtered_inputs["api_key"] == "[REDACTED]"
        assert filtered_inputs["route"] == "DIRECT"
        flush_langsmith(timeout_seconds=1.0)


# ── 4. Correlation ID propagation & asyncio concurrency safety ────────────────


@pytest.mark.asyncio
async def test_correlation_id_headers_on_success_and_error_responses(client: AsyncClient):
    # 1. Preserves valid client-supplied X-Correlation-ID
    custom_cid = "edunova-corr-12345"
    ok_resp = await client.get("/api/v1/health", headers={"X-Correlation-ID": custom_cid})
    assert ok_resp.status_code == 200
    assert ok_resp.headers.get("X-Correlation-ID") == custom_cid

    # 2. Generates valid UUID when absent
    gen_resp = await client.get("/api/v1/health")
    assert gen_resp.status_code == 200
    generated_cid = gen_resp.headers.get("X-Correlation-ID")
    assert generated_cid is not None
    assert str(uuid.UUID(generated_cid)) == generated_cid

    # 3. Rejects newline header injection and replaces with fresh UUID
    inj_resp = await client.get(
        "/api/v1/health", headers={"X-Correlation-ID": "bad\r\ninjection"}
    )
    assert inj_resp.status_code == 200
    safe_cid = inj_resp.headers.get("X-Correlation-ID")
    assert safe_cid is not None and "\r" not in safe_cid and "\n" not in safe_cid
    assert str(uuid.UUID(safe_cid)) == safe_cid

    # 4. Present on 401 AuthException responses (both client-supplied and generated)
    unauth_supplied = await client.get(
        "/api/v1/auth/me", headers={"X-Correlation-ID": "cid-401-check"}
    )
    assert unauth_supplied.status_code == 401
    assert unauth_supplied.headers.get("X-Correlation-ID") == "cid-401-check"

    unauth_generated = await client.get("/api/v1/auth/me")
    assert unauth_generated.status_code == 401
    assert uuid.UUID(unauth_generated.headers["X-Correlation-ID"])

    # 5. Present on 422 RequestValidationError responses (both client-supplied and generated)
    invalid_supplied = await client.post(
        "/api/v1/auth/login",
        json={},
        headers={"X-Correlation-ID": "cid-422-check"},
    )
    assert invalid_supplied.status_code == 422
    assert invalid_supplied.headers.get("X-Correlation-ID") == "cid-422-check"

    invalid_generated = await client.post("/api/v1/auth/login", json={})
    assert invalid_generated.status_code == 422
    assert uuid.UUID(invalid_generated.headers["X-Correlation-ID"])


@pytest.mark.asyncio
async def test_correlation_id_log_filter_concurrent_asyncio_isolation():
    """Verify CorrelationIdLogFilter never leaks correlation IDs across concurrent tasks."""
    from fastapi import FastAPI

    captured: list[tuple[str, str]] = []

    class _ListHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            captured.append((record.getMessage(), getattr(record, "correlation_id", "<missing>")))

    test_logger = logging.getLogger("test.correlation.isolation")
    test_logger.handlers.clear()
    test_logger.propagate = False
    test_logger.setLevel(logging.INFO)
    handler = _ListHandler()
    handler.addFilter(CorrelationIdLogFilter())
    test_logger.addHandler(handler)

    probe_app = FastAPI()
    probe_app.add_middleware(CorrelationIdMiddleware)

    @probe_app.get("/probe/{task_idx}")
    async def _probe(task_idx: int):
        test_logger.info("start-%d", task_idx)
        await asyncio.sleep(0.01 * ((task_idx % 4) + 1))
        test_logger.info("end-%d", task_idx)
        return {"task": task_idx, "cid": correlation_id_var.get()}

    async with AsyncClient(
        transport=ASGITransport(app=probe_app),
        base_url="http://test",
    ) as probe_client:

        async def _run_one(idx: int):
            cid = f"concurrent-cid-{idx}"
            resp = await probe_client.get(f"/probe/{idx}", headers={"X-Correlation-ID": cid})
            assert resp.status_code == 200
            assert resp.headers["X-Correlation-ID"] == cid
            assert resp.json()["cid"] == cid

        await asyncio.gather(*(_run_one(i) for i in range(20)))

    assert len(captured) == 40
    for message, logged_cid in captured:
        idx_str = message.split("-", 1)[1]
        assert logged_cid == f"concurrent-cid-{idx_str}"
    assert correlation_id_var.get() == ""


# ── 5. Export failure resilience & bounded shutdown flush ─────────────────────


def test_configure_and_flush_fail_open_on_transport_and_init_errors(
    monkeypatch: pytest.MonkeyPatch,
):
    # Invalid endpoint never raises
    monkeypatch.setattr(settings, "observability_enabled", True)
    monkeypatch.setattr(settings, "langsmith_tracing", True)
    monkeypatch.setattr(settings, "langsmith_api_key", "lsv2_pt_test_key")
    monkeypatch.setattr(settings, "langsmith_endpoint", "not-a-valid-endpoint")
    assert configure_langsmith() is None

    # Client.__init__ failure never raises
    def _boom_client(**kwargs):
        raise RuntimeError("simulated network outage during client init")

    monkeypatch.setattr(settings, "langsmith_endpoint", "http://127.0.0.1:59999")
    monkeypatch.setattr(langsmith_config, "Client", _boom_client)
    assert configure_langsmith() is None

    # Client.flush raising transport error never propagates
    class _FailingFlushClient:
        def flush(self):
            raise ConnectionError("api.smith.langchain.com unreachable")

    monkeypatch.setattr(langsmith_config, "_langsmith_client", _FailingFlushClient())
    flush_langsmith(timeout_seconds=0.5)

    # Hanging flush respects bounded timeout without blocking shutdown
    class _HangingFlushClient:
        def flush(self):
            time.sleep(2.5)

    monkeypatch.setattr(langsmith_config, "_langsmith_client", _HangingFlushClient())
    started = time.perf_counter()
    flush_langsmith(timeout_seconds=0.15)
    elapsed = time.perf_counter() - started
    assert elapsed < 1.0


@pytest.mark.asyncio
async def test_app_lifespan_starts_and_flushes_cleanly_when_langsmith_unreachable(
    monkeypatch: pytest.MonkeyPatch,
):
    from app.services.local_e5_service import local_e5_service
    from app.services.roadmap_job_worker import roadmap_job_worker

    with _failing_langsmith_server() as endpoint:
        monkeypatch.setattr(settings, "observability_enabled", True)
        monkeypatch.setattr(settings, "langsmith_tracing", True)
        monkeypatch.setattr(settings, "langsmith_api_key", "lsv2_pt_unreachable_test")
        monkeypatch.setattr(settings, "langsmith_endpoint", endpoint)

        monkeypatch.setattr(local_e5_service, "ensure_quantized_model_cached", lambda *a, **kw: True)
        monkeypatch.setattr(roadmap_job_worker, "start", lambda: None)

        async def _noop_stop():
            return None

        monkeypatch.setattr(roadmap_job_worker, "stop", _noop_stop)

        started = time.perf_counter()
        async with app.router.lifespan_context(app):
            assert langsmith_config.get_langsmith_client() is not None
        elapsed = time.perf_counter() - started
        assert elapsed < 4.0


# ── 6. Wave 1 regression coverage: idempotency, expanded CONTENT_KEYS, single-sampling, tracing ──


def test_pseudonymize_id_idempotent_across_metadata_and_hide_hook(
    monkeypatch: pytest.MonkeyPatch,
):
    first = pseudonymize_id("raw-user-99")
    assert first is not None and first.startswith("uid_")
    assert pseudonymize_id(first) == first

    with _failing_langsmith_server() as endpoint:
        monkeypatch.setattr(settings, "observability_enabled", True)
        monkeypatch.setattr(settings, "langsmith_tracing", True)
        monkeypatch.setattr(settings, "langsmith_api_key", "lsv2_pt_idempotent_test")
        monkeypatch.setattr(settings, "langsmith_endpoint", endpoint)
        monkeypatch.setattr(settings, "langsmith_capture_content", False)

        meta = build_trace_metadata(user_id="raw-user-99")
        assert meta["user_id"] == first

        client = configure_langsmith()
        assert client is not None
        hidden_meta = client._hide_run_metadata(meta)
        assert hidden_meta["user_id"] == meta["user_id"]
        flush_langsmith(timeout_seconds=1.0)


def test_redact_payload_masks_expanded_content_keys_and_preserves_diagnostics():
    payload = {
        "output": "Newton's second law says F = ma.",
        "query": "Explain Newton's second law",
        "query_used": "explain newton second law",
        "text": "query: Explain Newton's second law",
        "texts": ["passage: chunk one", "passage: chunk two"],
        "first_message": "Can you help with physics?",
        "standalone_query": "What is Newton's second law of motion?",
        "response": "Force equals mass times acceleration.",
        "chunk": "Textbook chapter 3 paragraph...",
        "grounded_context": "[Source 1] Force equals mass times acceleration.",
        "combined_memory": "User prefers concise explanations.",
        "route": "RAG",
        "decision": "RAG",
        "evidence_outcome": "SUFFICIENT",
        "result_count": 3,
        "top_score": 0.91,
        "citation_count": 2,
        "course_id": "physics-10",
        "error_detail": "Missing board metadata",
    }

    redacted = redact_payload(payload, capture_content=False)

    for content_key in (
        "output",
        "query",
        "query_used",
        "text",
        "texts",
        "first_message",
        "standalone_query",
        "response",
        "chunk",
        "grounded_context",
        "combined_memory",
    ):
        assert redacted[content_key].startswith("[REDACTED len="), content_key

    assert redacted["route"] == "RAG"
    assert redacted["decision"] == "RAG"
    assert redacted["evidence_outcome"] == "SUFFICIENT"
    assert redacted["result_count"] == 3
    assert redacted["top_score"] == 0.91
    assert redacted["citation_count"] == 2
    assert redacted["course_id"] == "physics-10"
    assert redacted["error_detail"] == "Missing board metadata"


def test_configure_langsmith_avoids_double_sampling_with_client(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("LANGSMITH_TRACING_SAMPLING_RATE", "0.5")

    with _failing_langsmith_server() as endpoint:
        monkeypatch.setattr(settings, "observability_enabled", True)
        monkeypatch.setattr(settings, "langsmith_tracing", True)
        monkeypatch.setattr(settings, "langsmith_api_key", "lsv2_pt_sampling_test")
        monkeypatch.setattr(settings, "langsmith_endpoint", endpoint)
        monkeypatch.setattr(settings, "langsmith_sample_rate", 0.5)

        client = configure_langsmith()
        assert client is not None
        assert client.tracing_sample_rate is None
        assert "LANGSMITH_TRACING_SAMPLING_RATE" not in os.environ
        flush_langsmith(timeout_seconds=1.0)


@pytest.mark.asyncio
async def test_tracing_helpers_fail_open_usage_redaction_and_telemetry_scope(
    monkeypatch: pytest.MonkeyPatch,
):
    from unittest.mock import MagicMock

    from app.observability.tracing import (
        llm_call_telemetry_scope,
        normalize_openrouter_usage,
        record_llm_call_telemetry,
        safe_set_usage_metadata,
        safe_trace,
        safe_traceable,
        traceable_redact_outputs,
    )
    from app.schemas.rag import ChunkResult, EvidenceOutcome, RetrieveResponse

    usage = normalize_openrouter_usage({
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "cost": 0.001,
        "prompt_tokens_details": {"cached_tokens": 2},
        "completion_tokens_details": {"reasoning_tokens": 3},
    })
    assert usage == {
        "input_tokens": 10,
        "output_tokens": 5,
        "total_tokens": 15,
        "total_cost": 0.001,
        "input_token_details": {"cache_read": 2},
        "output_token_details": {"reasoning": 3},
    }
    assert normalize_openrouter_usage({"prompt_tokens": True, "cost": float("nan")}) is None

    monkeypatch.setattr(settings, "langsmith_capture_content", False)
    assert traceable_redact_outputs([0.1] * 384) == {"embedding_dim": 384}
    assert traceable_redact_outputs([[0.1, 0.2], [0.3, 0.4]]) == {
        "embedding_count": 2,
        "embedding_dim": 2,
    }
    retrieve_out = traceable_redact_outputs(
        RetrieveResponse(
            chunks=[ChunkResult(chunk_id="chunk-1", content="Secret textbook body")],
            evidence_outcome=EvidenceOutcome.SUFFICIENT,
            query_used="Secret student query",
        )
    )
    assert retrieve_out["chunks"] == {"result_count": 1, "chunk_ids": ["chunk-1"]}
    assert retrieve_out["query_used"].startswith("[REDACTED len=")
    assert retrieve_out["evidence_outcome"] == "SUFFICIENT"

    monkeypatch.setattr(settings, "observability_enabled", True)
    monkeypatch.setattr(settings, "langsmith_tracing", True)
    monkeypatch.setattr(settings, "langsmith_api_key", "lsv2_pt_fail_open")
    monkeypatch.setattr(settings, "langsmith_sample_rate", 1.0)

    boom_client = MagicMock(auto_batch_tracing=False)
    boom_client.create_run.side_effect = RuntimeError("create failed")
    boom_client.update_run.side_effect = RuntimeError("update failed")
    monkeypatch.setattr(langsmith_config, "_langsmith_client", boom_client)

    async with safe_trace("fail-open-probe", inputs={"query": "hello"}) as run_tree:
        assert run_tree is None

    rec_client = MagicMock(auto_batch_tracing=False)
    monkeypatch.setattr(langsmith_config, "_langsmith_client", rec_client)

    @safe_traceable(name="probe_op", run_type="llm")
    async def _probe_op(query: str) -> str:
        return f"ans:{query}"

    monkeypatch.setattr(settings, "langsmith_tracing", False)
    assert await _probe_op("one") == "ans:one"
    assert rec_client.create_run.call_count == 0

    monkeypatch.setattr(settings, "langsmith_tracing", True)
    assert await _probe_op("two") == "ans:two"
    assert rec_client.create_run.call_count == 1

    async with safe_trace("usage-probe") as active_run:
        assert active_run is not None
        safe_set_usage_metadata(active_run, {"prompt_tokens": 4, "completion_tokens": 6})
        assert active_run.metadata["usage_metadata"]["total_tokens"] == 10

    async def _worker(idx: int) -> dict[str, str]:
        with llm_call_telemetry_scope() as slot:
            record_llm_call_telemetry(model_used=f"model-{idx}")
            await asyncio.sleep(0.01)
            record_llm_call_telemetry(finish_reason=f"stop-{idx}")
            return dict(slot)

    results = await asyncio.gather(*(_worker(i) for i in range(4)))
    assert results == [
        {"model_used": f"model-{i}", "finish_reason": f"stop-{i}"}
        for i in range(4)
    ]
