import asyncio
import json
import time

import httpx
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind

from app.middleware.correlation import CorrelationIdMiddleware, SPAN_ATTRIBUTE
from app.observability import otel
from app.observability.otel import PrivacyFilteringSpanExporter, configure_otel, shutdown_otel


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
