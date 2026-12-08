"""Privacy-filtered OpenTelemetry instrumentation for FastAPI and HTTPX."""

import logging
import math
import re
import threading
from collections.abc import Sequence
from urllib.parse import urlsplit

from fastapi import FastAPI
from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SpanExportResult,
    SpanExporter,
)
from opentelemetry.trace import Link, SpanContext, SpanKind, Status, TraceState

from app.core.config import settings
from app.middleware.correlation import (
    SPAN_ATTRIBUTE,
    attach_correlation_id_to_span,
    correlation_id_var,
)

logger = logging.getLogger(__name__)

_lock = threading.RLock()
_provider: TracerProvider | None = None
_httpx_instrumented = False
_HTTP_METHODS = frozenset(
    {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE", "CONNECT"}
)
_CORRELATION_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_ROUTE_RE = re.compile(r"^/[A-Za-z0-9._~{}:/-]{0,255}$")
_URL_ATTRIBUTES = (
    "http.target",
    "http.url",
    "url.full",
    "url.path",
    "url.query",
)
_SENSITIVE_HTTP_ATTRIBUTES = (
    "http.host",
    "http.server_name",
    "server.address",
    "server.socket.address",
    "net.peer.ip",
    "net.peer.port",
    "net.host.name",
    "http.user_agent",
    "user_agent.original",
)
_SAFE_RESOURCE_ATTRIBUTES = frozenset(
    {
        "service.name",
        "service.namespace",
        "telemetry.sdk.name",
        "telemetry.sdk.language",
        "telemetry.sdk.version",
    }
)


def _validated_correlation_id() -> str | None:
    correlation_id = correlation_id_var.get()
    if _CORRELATION_ID_RE.fullmatch(correlation_id):
        return correlation_id
    return None


def _record_correlation_id(span: object) -> None:
    if span is trace.get_current_span():
        attach_correlation_id_to_span()
        return
    correlation_id = _validated_correlation_id()
    is_recording = getattr(span, "is_recording", None)
    set_attribute = getattr(span, "set_attribute", None)
    if correlation_id and callable(is_recording) and is_recording() and callable(set_attribute):
        set_attribute(SPAN_ATTRIBUTE, correlation_id)


def _server_request_hook(span: object, scope: dict[str, object]) -> None:
    del scope
    _record_correlation_id(span)
    set_attribute = getattr(span, "set_attribute", None)
    is_recording = getattr(span, "is_recording", None)
    if not callable(set_attribute) or not callable(is_recording) or not is_recording():
        return
    for attribute in _URL_ATTRIBUTES:
        set_attribute(attribute, "/[redacted]")
    for attribute in _SENSITIVE_HTTP_ATTRIBUTES:
        set_attribute(attribute, "[redacted]")


def _httpx_request_hook(span: object, request: object) -> None:
    del request
    _record_correlation_id(span)


async def _httpx_async_request_hook(span: object, request: object) -> None:
    del request
    _record_correlation_id(span)


def _safe_method(attributes: dict[str, object]) -> str | None:
    for key in ("http.request.method", "http.method"):
        value = attributes.get(key)
        if isinstance(value, str):
            method = value.upper()
            return method if method in _HTTP_METHODS else None
    return None


def _safe_route(attributes: dict[str, object]) -> str | None:
    for key in ("http.route", "http.target", "url.path"):
        value = attributes.get(key)
        if isinstance(value, str) and _ROUTE_RE.fullmatch(value) and "?" not in value:
            if any(part.isdigit() or _looks_like_identifier(part) for part in value.split("/")):
                continue
            return value
    return None


def _looks_like_identifier(value: str) -> bool:
    return bool(
        re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F-]{27,}", value)
        or re.fullmatch(r"[A-Za-z0-9_-]{20,}", value)
    )


def _safe_attributes(attributes: dict[str, object]) -> dict[str, object]:
    result: dict[str, object] = {}
    method = _safe_method(attributes)
    if method:
        result["http.request.method"] = method
    for key in ("http.response.status_code", "http.status_code"):
        value = attributes.get(key)
        if isinstance(value, int) and 100 <= value <= 599:
            result["http.response.status_code"] = value
            break
    route = _safe_route(attributes)
    if route:
        result["http.route"] = route
    scheme = attributes.get("http.scheme") or attributes.get("url.scheme")
    if isinstance(scheme, str) and scheme in {"http", "https"}:
        result["url.scheme"] = scheme
    protocol = attributes.get("http.flavor") or attributes.get("network.protocol.version")
    if isinstance(protocol, str) and re.fullmatch(r"[0-9.]{1,8}", protocol):
        result["network.protocol.version"] = protocol
    correlation_id = attributes.get("edunova.correlation_id")
    if isinstance(correlation_id, str) and _CORRELATION_ID_RE.fullmatch(correlation_id):
        result[SPAN_ATTRIBUTE] = correlation_id
    return result


def _safe_span_context(context: SpanContext | None) -> SpanContext | None:
    if context is None:
        return None
    return SpanContext(
        trace_id=context.trace_id,
        span_id=context.span_id,
        is_remote=context.is_remote,
        trace_flags=context.trace_flags,
        trace_state=TraceState(),
    )


def _safe_span_name(span: ReadableSpan, attributes: dict[str, object]) -> str:
    method = _safe_method(attributes)
    if span.kind == SpanKind.SERVER:
        route = _safe_route(attributes)
        if method and route:
            return f"{method} {route}"
        if method:
            return method
        return "HTTP Server"
    if span.kind == SpanKind.CLIENT:
        return f"HTTP Client {method}" if method else "HTTP Client"
    return "application"


def _sanitize_span(span: ReadableSpan) -> ReadableSpan:
    source_attributes = dict(span.attributes)
    attributes = _safe_attributes(source_attributes)
    links: list[Link] = []
    for link in span.links:
        context = _safe_span_context(link.context)
        if context is not None:
            links.append(Link(context))
    resource_attributes = {
        key: value
        for key, value in span.resource.attributes.items()
        if key in _SAFE_RESOURCE_ATTRIBUTES and isinstance(value, (str, bool, int, float))
    }
    return ReadableSpan(
        name=_safe_span_name(span, source_attributes),
        context=_safe_span_context(span.context),
        parent=_safe_span_context(span.parent),
        resource=Resource(resource_attributes),
        attributes=attributes,
        events=(),
        links=tuple(links),
        kind=span.kind,
        status=Status(span.status.status_code),
        start_time=span.start_time,
        end_time=span.end_time,
        instrumentation_scope=span.instrumentation_scope,
    )


class PrivacyFilteringSpanExporter(SpanExporter):
    """Keep only operational span attributes and discard exception payloads."""

    def __init__(self, exporter: SpanExporter) -> None:
        self._exporter = exporter

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        try:
            return self._exporter.export(tuple(_sanitize_span(span) for span in spans))
        except Exception as exc:
            logger.warning("OpenTelemetry export failed; continuing fail-open (%s)", type(exc).__name__)
            return SpanExportResult.FAILURE

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        force_flush = getattr(self._exporter, "force_flush", None)
        if not callable(force_flush):
            return True
        try:
            return bool(force_flush(timeout_millis))
        except Exception as exc:
            logger.warning("OpenTelemetry exporter flush failed (%s)", type(exc).__name__)
            return False

    def shutdown(self) -> None:
        try:
            self._exporter.shutdown()
        except Exception as exc:
            logger.warning("OpenTelemetry exporter shutdown failed (%s)", type(exc).__name__)


def _service_name() -> str:
    value = settings.otel_service_name.strip()
    if re.fullmatch(r"[A-Za-z0-9._-]{1,63}", value):
        return value
    logger.warning("Invalid OpenTelemetry service name; using edunova-backend")
    return "edunova-backend"


def _valid_otlp_endpoint(endpoint: str | None) -> str | None:
    if not endpoint:
        return None
    try:
        parsed = urlsplit(endpoint)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("invalid OTLP endpoint")
    except ValueError:
        logger.warning("Invalid OpenTelemetry endpoint; OTLP export is disabled")
        return None
    return endpoint.rstrip("/")


def _create_provider(endpoint: str) -> TracerProvider:
    provider = TracerProvider(resource=Resource({"service.name": _service_name()}))
    try:
        exporter = PrivacyFilteringSpanExporter(OTLPSpanExporter(endpoint=endpoint, timeout=2.0))
        provider.add_span_processor(
            BatchSpanProcessor(
                exporter,
                max_queue_size=512,
                schedule_delay_millis=1000,
                max_export_batch_size=128,
                export_timeout_millis=2000,
            )
        )
    except Exception as exc:
        logger.warning("OpenTelemetry exporter setup failed; continuing without export (%s)", type(exc).__name__)
    return provider


def configure_otel(
    app: FastAPI,
    *,
    tracer_provider: TracerProvider | None = None,
) -> TracerProvider | None:
    """Instrument one FastAPI app and the process HTTPX clients exactly once."""
    global _httpx_instrumented, _provider

    with _lock:
        provider = tracer_provider if tracer_provider is not None else _provider
        if provider is None:
            endpoint = _valid_otlp_endpoint(settings.otel_exporter_otlp_endpoint)
            if endpoint is None:
                return None
            provider = _create_provider(endpoint)
            _provider = provider
            try:
                trace.set_tracer_provider(provider)
            except Exception as exc:
                logger.warning("OpenTelemetry global provider setup failed (%s)", type(exc).__name__)

        try:
            if not getattr(app, "_is_instrumented_by_opentelemetry", False):
                FastAPIInstrumentor.instrument_app(
                    app,
                    server_request_hook=_server_request_hook,
                    tracer_provider=provider,
                )
            if not _httpx_instrumented:
                HTTPXClientInstrumentor().instrument(
                    tracer_provider=provider,
                    request_hook=_httpx_request_hook,
                    async_request_hook=_httpx_async_request_hook,
                )
                _httpx_instrumented = True
        except Exception as exc:
            logger.warning("OpenTelemetry instrumentation setup failed (%s)", type(exc).__name__)
        return provider


def shutdown_otel(
    timeout_seconds: float = 2.0,
    *,
    tracer_provider: TracerProvider | None = None,
) -> None:
    """Flush and shut down the provider on a daemon thread with a strict time bound."""
    provider = tracer_provider if tracer_provider is not None else _provider
    if provider is None:
        return
    try:
        numeric_timeout = float(timeout_seconds)
    except (TypeError, ValueError):
        numeric_timeout = 2.0
    timeout = min(max(numeric_timeout, 0.0), 5.0) if math.isfinite(numeric_timeout) else 2.0
    errors: list[Exception] = []

    def _flush_and_shutdown() -> None:
        try:
            flushed = provider.force_flush(timeout_millis=int(timeout * 1000))
            if not flushed:
                logger.warning("OpenTelemetry force-flush did not complete before timeout")
        except Exception as exc:
            errors.append(exc)
        try:
            provider.shutdown()
        except Exception as exc:
            errors.append(exc)

    worker = threading.Thread(
        target=_flush_and_shutdown,
        name="otel-shutdown-flush",
        daemon=True,
    )
    try:
        worker.start()
        worker.join(timeout=timeout)
        if worker.is_alive():
            logger.warning("OpenTelemetry shutdown timed out after %.2fs", timeout)
        elif errors:
            logger.warning("OpenTelemetry shutdown failed (%s)", type(errors[0]).__name__)
    except Exception as exc:
        logger.warning("OpenTelemetry shutdown could not complete (%s)", type(exc).__name__)
