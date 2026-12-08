import asyncio
import json
import time

import httpx
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from prometheus_client import generate_latest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind

from app.middleware.correlation import CorrelationIdMiddleware, SPAN_ATTRIBUTE
from app.observability import otel
from app.observability.otel import PrivacyFilteringSpanExporter, configure_otel, shutdown_otel
from app.observability import metrics
from app.observability.metrics import (
    DB_POOL_CAPACITY,
    DB_POOL_CHECKED_OUT,
    DB_POOL_UTILIZATION,
    DB_QUERY_DURATION_SECONDS,
    EMBEDDING_CALLS_TOTAL,
    EMBEDDING_ERRORS_TOTAL,
    HTTP_ERRORS_TOTAL,
    HTTP_REQUESTS_IN_PROGRESS,
    HTTP_REQUESTS_TOTAL,
    LLM_CALLS_TOTAL,
    LLM_FALLBACKS_TOTAL,
    LLM_RATE_LIMIT_FAILURES_TOTAL,
    LLM_REPORTED_COST_TOTAL,
    LLM_TIMEOUTS_TOTAL,
    LLM_TOKENS_TOTAL,
    RAG_EMPTY_RESULTS_TOTAL,
    RAG_RETRIEVAL_ERRORS_TOTAL,
    RAG_RETRIEVALS_TOTAL,
    REDIS_CONFIGURED,
    REDIS_HEALTH,
    ROADMAP_WORKER_UP,
    HttpMetricsMiddleware,
    configure_metrics,
    refresh_infrastructure_metrics,
    start_redis_health_monitor,
    stop_redis_health_monitor,
    update_redis_health,
)
from app.observability.tracing import record_llm_call_telemetry
from app.schemas.rag import AppMode, ChunkResult, EvidenceOutcome, RAGRequestContext, RetrieveResponse
from app.services.embedding_service import EmbeddingService
from app.services.supabase_retrieval_service import SupabaseRetrievalService
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine


@pytest.mark.asyncio
async def test_configure_otel_without_endpoint_is_noop(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(otel.settings, "otel_exporter_otlp_endpoint", None)
    app = FastAPI()

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    assert configure_otel(app) is None
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.get("/health")
    assert response.status_code == 200
    assert not getattr(app, "_is_instrumented_by_opentelemetry", False)


@pytest.mark.asyncio
async def test_http_spans_propagate_correlation_and_filter_sensitive_data(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(otel.settings, "otel_exporter_otlp_endpoint", None)
    app = FastAPI()
    app.add_middleware(CorrelationIdMiddleware)
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(
        SimpleSpanProcessor(PrivacyFilteringSpanExporter(exporter))
    )

    @app.get("/api/v1/users/{user_id}")
    async def user(user_id: str):
        async with httpx.AsyncClient() as outbound:
            await outbound.get(
                f"http://127.0.0.1:{provider_port}/generate?prompt=outbound-secret-canary"
                "&token=outbound-token-canary"
            )
        return {"ok": bool(user_id)}

    @app.get("/failure")
    async def failure():
        raise ValueError("exception-secret-canary")

    async def respond_to_provider(
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(
            b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}"
        )
        await writer.drain()
        writer.close()
        await writer.wait_closed()

    provider_server = await asyncio.start_server(
        respond_to_provider,
        "127.0.0.1",
        0,
    )
    provider_port = provider_server.sockets[0].getsockname()[1]
    configure_otel(app, tracer_provider=provider)
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app, raise_app_exceptions=False),
            base_url="http://test",
        ) as client:
            response = await client.get(
                "/api/v1/users/person@example.com?prompt=inbound-secret-canary",
                headers={
                    "X-Correlation-ID": "corr-otel-123",
                    "X-Api-Key": "header-secret-canary",
                    "traceparent": "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
                    "tracestate": "vendor=trace-state-secret-canary",
                },
            )
            failure_response = await client.get("/failure")

        assert response.status_code == 200
        assert failure_response.status_code == 500
        assert provider.force_flush(timeout_millis=1000)

        spans = exporter.get_finished_spans()
        server_spans = [span for span in spans if span.kind == SpanKind.SERVER]
        client_spans = [span for span in spans if span.kind == SpanKind.CLIENT]
        assert server_spans
        assert client_spans, [(span.name, span.kind, dict(span.attributes)) for span in spans]
        assert any(
            span.attributes.get(SPAN_ATTRIBUTE) == "corr-otel-123"
            for span in server_spans
        )
        assert any(
            span.attributes.get(SPAN_ATTRIBUTE) == "corr-otel-123"
            for span in client_spans
        )
        exported = json.dumps([span.to_json() for span in spans])
        for canary in (
            "person@example.com",
            "inbound-secret-canary",
            "outbound-secret-canary",
            "outbound-token-canary",
            "header-secret-canary",
            "exception-secret-canary",
            "trace-state-secret-canary",
        ):
            assert canary not in exported
        assert all("?" not in span.name for span in spans)
    finally:
        provider_server.close()
        await provider_server.wait_closed()
        FastAPIInstrumentor.uninstrument_app(app)
        if otel._httpx_instrumented:
            HTTPXClientInstrumentor().uninstrument()
            otel._httpx_instrumented = False


@pytest.mark.asyncio
async def test_unreachable_otlp_otel_export_does_not_block_request_or_shutdown(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        otel.settings,
        "otel_exporter_otlp_endpoint",
        "http://127.0.0.1:1",
    )
    app = FastAPI()
    app.add_middleware(CorrelationIdMiddleware)

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    provider = configure_otel(app)
    assert provider is not None
    started = time.monotonic()
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            response = await client.get(
                "/health",
                headers={"X-Correlation-ID": "corr-otel-fail-open"},
            )
        assert response.status_code == 200
        shutdown_otel(0.25, tracer_provider=provider)
        assert time.monotonic() - started < 1.5
        await asyncio.sleep(2.1)
    finally:
        FastAPIInstrumentor.uninstrument_app(app)
        if otel._httpx_instrumented:
            HTTPXClientInstrumentor().uninstrument()
            otel._httpx_instrumented = False
        if otel._provider is provider:
            otel._provider = None


@pytest.mark.asyncio
async def test_http_metrics_bound_cardinality_and_error_outcomes():
    app = FastAPI()
    app.add_middleware(HttpMetricsMiddleware)

    @app.get("/users/{user_id}")
    async def get_user(user_id: str):
        return {"found": bool(user_id)}

    @app.get("/failures/{user_id}")
    async def fail(user_id: str):
        raise RuntimeError(f"failure for {user_id}")

    async with AsyncClient(
        transport=ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://test",
    ) as client:
        for index in range(25):
            response = await client.get(
                f"/users/customer-{index}?prompt=metric-secret-{index}",
                headers={"X-Api-Key": f"header-secret-{index}"},
            )
            assert response.status_code == 200
        failure_response = await client.get("/failures/customer-unique")

    assert failure_response.status_code == 500
    request_samples = [
        sample
        for sample in HTTP_REQUESTS_TOTAL.collect()[0].samples
        if sample.name == "edunova_http_requests_total"
        and sample.labels.get("route") == "/users/{user_id}"
    ]
    assert len(request_samples) == 1
    assert request_samples[0].labels == {
        "method": "GET",
        "route": "/users/{user_id}",
        "status": "200",
    }
    assert request_samples[0].value == 25

    error_samples = [
        sample
        for sample in HTTP_ERRORS_TOTAL.collect()[0].samples
        if sample.name == "edunova_http_errors_total"
        and sample.labels.get("route") == "/failures/{user_id}"
    ]
    assert len(error_samples) == 1
    assert error_samples[0].labels["status"] == "500"
    assert error_samples[0].value == 1
    assert all(sample.value == 0 for sample in HTTP_REQUESTS_IN_PROGRESS.collect()[0].samples)

    exposition = generate_latest(metrics.REGISTRY).decode("utf-8")
    for canary in ("customer-unique", "metric-secret-", "header-secret-"):
        assert canary not in exposition


@pytest.mark.asyncio
async def test_metrics_auth_fails_closed_and_disabled_route_is_absent(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(metrics.settings, "prometheus_metrics_enabled", False)
    monkeypatch.setattr(metrics.settings, "metrics_auth_token", None)
    disabled_app = FastAPI()
    configure_metrics(disabled_app)
    async with AsyncClient(
        transport=ASGITransport(app=disabled_app),
        base_url="http://test",
    ) as client:
        disabled_response = await client.get("/metrics")
    assert disabled_response.status_code == 404

    monkeypatch.setattr(metrics.settings, "prometheus_metrics_enabled", True)
    enabled_without_secret = FastAPI()
    configure_metrics(enabled_without_secret)
    async with AsyncClient(
        transport=ASGITransport(app=enabled_without_secret),
        base_url="http://test",
    ) as client:
        no_secret_response = await client.get("/metrics")
    assert no_secret_response.status_code == 503

    monkeypatch.setattr(metrics.settings, "metrics_auth_token", "phase5-token-test")
    enabled_app = FastAPI()
    configure_metrics(enabled_app)

    def request_count() -> float:
        return sum(
            sample.value
            for sample in HTTP_REQUESTS_TOTAL.collect()[0].samples
            if sample.name == "edunova_http_requests_total"
        )

    count_before_scrapes = request_count()
    async with AsyncClient(
        transport=ASGITransport(app=enabled_app),
        base_url="http://test",
    ) as client:
        missing_token_response = await client.get("/metrics")
        wrong_token_response = await client.get(
            "/metrics",
            headers={"Authorization": "Bearer wrong-token"},
        )
        valid_token_response = await client.get(
            "/metrics",
            headers={"Authorization": "Bearer phase5-token-test"},
        )

    assert missing_token_response.status_code == 401
    assert wrong_token_response.status_code == 403
    assert valid_token_response.status_code == 200
    assert request_count() == count_before_scrapes
    assert valid_token_response.headers["content-type"].startswith("text/plain")
    assert b"edunova_http_requests_total" in valid_token_response.content


def test_llm_metrics_cover_usage_fallback_and_bounded_failures():
    def metric_value(metric, name: str, labels: dict[str, str]) -> float:
        return sum(
            sample.value
            for sample in metric.collect()[0].samples
            if sample.name == name and sample.labels == labels
        )

    record_llm_call_telemetry(
        provider="Google",
        model_used="google/gemini-3.8-flash",
        finish_reason="stop",
        usage_metadata={"input_tokens": 12, "output_tokens": 7, "total_cost": 0.004},
        fallback_used=False,
        error_codes=[],
        stream=False,
        duration_ms=125,
        user_id="private-user-canary",
        prompt="private-prompt-canary",
    )
    record_llm_call_telemetry(
        provider="unlisted-provider-canary",
        model_used="unlisted-model-canary",
        finish_reason="stop",
        fallback_used=True,
        error_codes=[],
        stream=True,
        duration_ms=250,
    )
    for code in ("ReadTimeout", "RATE_LIMIT_EXCEEDED", "PAYMENT_REQUIRED"):
        record_llm_call_telemetry(
            provider="Google",
            model_used="google/gemini-3.8-flash",
            finish_reason="error",
            fallback_used=False,
            error_codes=[code],
            stream=False,
            duration_ms=500,
        )

    provider_model = {"provider": "google", "model": "gemini"}
    assert metric_value(
        LLM_CALLS_TOTAL,
        "edunova_llm_calls_total",
        {**provider_model, "outcome": "success", "stream": "false"},
    ) >= 1
    assert metric_value(
        LLM_TOKENS_TOTAL,
        "edunova_llm_tokens_total",
        {**provider_model, "direction": "input"},
    ) >= 12
    assert metric_value(
        LLM_REPORTED_COST_TOTAL,
        "edunova_llm_reported_cost_total",
        provider_model,
    ) >= 0.004
    assert metric_value(
        LLM_FALLBACKS_TOTAL,
        "edunova_llm_fallbacks_total",
        {"provider": "other", "model": "other"},
    ) >= 1
    assert metric_value(
        LLM_TIMEOUTS_TOTAL,
        "edunova_llm_timeouts_total",
        provider_model,
    ) >= 1
    assert metric_value(
        LLM_RATE_LIMIT_FAILURES_TOTAL,
        "edunova_llm_rate_limit_failures_total",
        {**provider_model, "status_code": "429"},
    ) >= 1
    assert metric_value(
        LLM_RATE_LIMIT_FAILURES_TOTAL,
        "edunova_llm_rate_limit_failures_total",
        {**provider_model, "status_code": "402"},
    ) >= 1

    exposition = generate_latest(metrics.REGISTRY).decode("utf-8")
    for canary in (
        "private-user-canary",
        "private-prompt-canary",
        "unlisted-provider-canary",
        "unlisted-model-canary",
    ):
        assert canary not in exposition


@pytest.mark.asyncio
async def test_embedding_and_retrieval_metrics_use_bounded_outcomes(
    monkeypatch: pytest.MonkeyPatch,
):
    def metric_value(metric, name: str, labels: dict[str, str]) -> float:
        return sum(
            sample.value
            for sample in metric.collect()[0].samples
            if sample.name == name and sample.labels == labels
        )

    service = EmbeddingService(
        provider="custom",
        model="private-model-canary",
        base_url="http://embedding.test/v1",
        api_key="test-key",
        dimensions=3,
    )

    async def successful_embedding(input_text: str) -> list[float]:
        return [0.1, 0.2, 0.3]

    async def failed_embedding(input_text: str) -> list[float]:
        raise RuntimeError("private embedding error canary")

    monkeypatch.setattr(service, "_remote_embed", successful_embedding)
    await service.embed_query("private query text canary")
    monkeypatch.setattr(service, "_remote_embed", failed_embedding)
    with pytest.raises(RuntimeError):
        await service.embed_passage("private passage text canary")

    retriever = SupabaseRetrievalService()
    context = RAGRequestContext(
        app_mode=AppMode.STUDENT,
        board="board-canary",
        class_grade="grade-canary",
        subject="subject-canary",
    )
    retriever._finalize_retrieve_response(
        RetrieveResponse(
            chunks=[
                ChunkResult(
                    chunk_id="private-chunk-id-canary",
                    content="private retrieved content canary",
                )
            ],
            evidence_outcome=EvidenceOutcome.SUFFICIENT,
            query_used="private retrieval query canary",
            search_time_ms=12.5,
        ),
        context,
    )
    retriever._finalize_retrieve_response(
        RetrieveResponse(
            evidence_outcome=EvidenceOutcome.MISSING,
            query_used="private empty query canary",
            search_time_ms=4.0,
        ),
        context,
    )
    retriever._finalize_retrieve_response(
        RetrieveResponse(
            evidence_outcome=EvidenceOutcome.RETRIEVAL_ERROR,
            query_used="private error query canary",
            error_detail="private retrieval error canary",
            search_time_ms=8.0,
        ),
        context,
    )

    assert metric_value(
        EMBEDDING_CALLS_TOTAL,
        "edunova_embedding_calls_total",
        {"operation": "query", "provider": "custom", "outcome": "success"},
    ) >= 1
    assert metric_value(
        EMBEDDING_ERRORS_TOTAL,
        "edunova_embedding_errors_total",
        {"operation": "passage", "provider": "custom", "outcome": "error"},
    ) >= 1
    assert metric_value(
        RAG_RETRIEVALS_TOTAL,
        "edunova_rag_retrievals_total",
        {"outcome": "SUFFICIENT"},
    ) >= 1
    assert metric_value(
        RAG_EMPTY_RESULTS_TOTAL,
        "edunova_rag_empty_results_total",
        {"outcome": "MISSING"},
    ) >= 1
    assert metric_value(
        RAG_RETRIEVAL_ERRORS_TOTAL,
        "edunova_rag_retrieval_errors_total",
        {},
    ) >= 1

    exposition = generate_latest(metrics.REGISTRY).decode("utf-8")
    for canary in (
        "private-model-canary",
        "private query text canary",
        "private passage text canary",
        "private-chunk-id-canary",
        "private retrieved content canary",
        "private retrieval query canary",
        "private retrieval error canary",
        "board-canary",
        "grade-canary",
        "subject-canary",
    ):
        assert canary not in exposition


@pytest.mark.asyncio
async def test_infrastructure_metrics_cover_database_worker_and_optional_redis(
    monkeypatch: pytest.MonkeyPatch,
):
    from app.core import database
    from app.services.roadmap_job_worker import roadmap_job_worker

    def metric_value(metric, name: str) -> float | None:
        return next(
            (sample.value for sample in metric.collect()[0].samples if sample.name == name),
            None,
        )

    class Pool:
        def checkedout(self) -> int:
            return 3

        def size(self) -> int:
            return 5

    class WorkerTask:
        def __init__(self, is_done: bool):
            self.is_done = is_done

        def done(self) -> bool:
            return self.is_done

    fake_engine = type(
        "Engine",
        (),
        {"sync_engine": type("SyncEngine", (), {"pool": Pool()})()},
    )()
    monkeypatch.setattr(database, "_engine", fake_engine)
    monkeypatch.setattr(database.settings, "db_max_overflow", 2)
    database.update_database_pool_metrics()
    assert metric_value(DB_POOL_CHECKED_OUT, "edunova_db_pool_checked_out") == 3
    assert metric_value(DB_POOL_CAPACITY, "edunova_db_pool_capacity") == 7
    assert metric_value(DB_POOL_UTILIZATION, "edunova_db_pool_utilization") == pytest.approx(
        3 / 7
    )

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    database.instrument_database_engine(engine)
    before_query_count = metric_value(
        DB_QUERY_DURATION_SECONDS,
        "edunova_db_query_duration_seconds_count",
    ) or 0
    try:
        async with engine.connect() as connection:
            await connection.execute(text("SELECT 'private-query-canary'"))
            with pytest.raises(Exception):
                await connection.execute(text("SELECT invalid SQL private-sql-canary"))
    finally:
        await engine.dispose()
    after_query_count = metric_value(
        DB_QUERY_DURATION_SECONDS,
        "edunova_db_query_duration_seconds_count",
    )
    assert after_query_count == before_query_count + 2

    monkeypatch.setattr(roadmap_job_worker, "_task", WorkerTask(is_done=False))
    refresh_infrastructure_metrics()
    assert metric_value(ROADMAP_WORKER_UP, "edunova_roadmap_job_worker_up") == 1
    monkeypatch.setattr(roadmap_job_worker, "_task", WorkerTask(is_done=True))
    refresh_infrastructure_metrics()
    assert metric_value(ROADMAP_WORKER_UP, "edunova_roadmap_job_worker_up") == 0

    monkeypatch.setattr(metrics.settings, "redis_url", None)
    assert await update_redis_health(storage=object()) is None
    assert metric_value(REDIS_CONFIGURED, "edunova_redis_configured") == 0

    class HealthyStorage:
        def check(self) -> bool:
            return True

    class UnhealthyStorage:
        def check(self) -> bool:
            return False

    monkeypatch.setattr(metrics.settings, "redis_url", "redis://127.0.0.1:6379")
    assert await update_redis_health(storage=HealthyStorage()) is True
    assert metric_value(REDIS_HEALTH, "edunova_redis_health") == 1
    assert await update_redis_health(storage=UnhealthyStorage()) is False
    assert metric_value(REDIS_HEALTH, "edunova_redis_health") == 0

    from app.core.rate_limit import limiter

    class CountingStorage:
        calls = 0

        def check(self) -> bool:
            self.calls += 1
            return True

    counting_storage = CountingStorage()
    monkeypatch.setattr(limiter, "_storage", counting_storage)
    start_redis_health_monitor()
    await asyncio.sleep(0.02)
    await stop_redis_health_monitor()
    assert counting_storage.calls >= 1

    exposition = generate_latest(metrics.REGISTRY).decode("utf-8")
    assert "private-query-canary" not in exposition
    assert "private-sql-canary" not in exposition




def test_monitoring_provisioning_and_grafana_dashboards():
    import json
    from pathlib import Path
    import yaml

    repo_root = Path(__file__).resolve().parents[2]
    monitoring_dir = repo_root / "monitoring"

    prometheus_cfg = yaml.safe_load((monitoring_dir / "prometheus.yml").read_text(encoding="utf-8"))
    scrape_cfg = prometheus_cfg["scrape_configs"][0]
    assert scrape_cfg["metrics_path"] == "/metrics"
    assert scrape_cfg["authorization"]["type"] == "Bearer"
    assert scrape_cfg["authorization"]["credentials_file"] == "/etc/prometheus/secrets/metrics_token"
    assert "credentials" not in scrape_cfg["authorization"]

    alerts_cfg = yaml.safe_load((monitoring_dir / "alerts.yml").read_text(encoding="utf-8"))
    assert len(alerts_cfg["groups"]) == 4
    rule_names = {
        rule["alert"]
        for group in alerts_cfg["groups"]
        for rule in group["rules"]
    }
    assert {
        "EduNovaHighHttpErrorRate",
        "EduNovaHighHttpLatencyP95",
        "EduNovaLlmProviderUnavailable",
        "EduNovaHighLlmFailureRate",
        "EduNovaRagRetrievalErrors",
        "EduNovaDbPoolExhaustionRisk",
        "EduNovaRoadmapWorkerDown",
        "EduNovaRedisUnhealthy",
    }.issubset(rule_names)

    ds_cfg = yaml.safe_load(
        (monitoring_dir / "grafana" / "provisioning" / "datasources" / "prometheus.yml").read_text(
            encoding="utf-8"
        )
    )
    assert ds_cfg["datasources"][0]["uid"] == "edunova-prometheus"

    dash_prov = yaml.safe_load(
        (monitoring_dir / "grafana" / "provisioning" / "dashboards" / "dashboards.yml").read_text(
            encoding="utf-8"
        )
    )
    assert dash_prov["providers"][0]["options"]["path"] == "/var/lib/grafana/dashboards"

    expected_dashboards = {
        "http.json": ("edunova-http", "edunova_http_requests_total"),
        "llm.json": ("edunova-llm", "edunova_llm_call_duration_seconds_bucket"),
        "rag.json": ("edunova-rag", "edunova_rag_retrieval_duration_seconds_bucket"),
        "infrastructure.json": ("edunova-infrastructure", "edunova_db_pool_utilization"),
    }
    dashboards_dir = monitoring_dir / "grafana" / "dashboards"
    for filename, (expected_uid, expected_metric) in expected_dashboards.items():
        raw_text = (dashboards_dir / filename).read_text(encoding="utf-8")
        payload = json.loads(raw_text)
        assert payload["uid"] == expected_uid
        exprs = [
            target["expr"]
            for panel in payload["panels"]
            for target in panel.get("targets", [])
        ]
        assert any(expected_metric in expr for expr in exprs)
        for forbidden in ("user_id", "prompt", "Bearer ", "sk-or-v1", "lsv2_"):
            assert forbidden not in raw_text
