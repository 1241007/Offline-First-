"""Authenticated Prometheus exposition and bounded HTTP request metrics."""

import asyncio
import hmac
import logging
import math
import re
import time
from typing import Any, Callable, Optional

from fastapi import FastAPI, Request
from fastapi.responses import Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    ProcessCollector,
    generate_latest,
)

from app.core.config import settings

REGISTRY = CollectorRegistry(auto_describe=True)
logger = logging.getLogger(__name__)

LLM_CALLS_TOTAL = Counter(
    "edunova_llm_calls",
    "LLM calls by bounded provider, model family, outcome, and stream mode.",
    ("provider", "model", "outcome", "stream"),
    registry=REGISTRY,
)
LLM_CALL_DURATION_SECONDS = Histogram(
    "edunova_llm_call_duration_seconds",
    "Duration of completed LLM calls in seconds.",
    ("provider", "model", "stream"),
    buckets=(0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120),
    registry=REGISTRY,
)
LLM_PROVIDER_AVAILABILITY = Gauge(
    "edunova_llm_provider_available",
    "Whether the latest LLM call to a provider succeeded.",
    ("provider",),
    registry=REGISTRY,
)
LLM_MODEL_USAGE_TOTAL = Counter(
    "edunova_llm_model_usage",
    "LLM calls by bounded provider and model family.",
    ("provider", "model"),
    registry=REGISTRY,
)
LLM_TOKENS_TOTAL = Counter(
    "edunova_llm_tokens",
    "LLM tokens reported by providers.",
    ("provider", "model", "direction"),
    registry=REGISTRY,
)
LLM_REPORTED_COST_TOTAL = Counter(
    "edunova_llm_reported_cost",
    "Provider-reported LLM cost in USD.",
    ("provider", "model"),
    registry=REGISTRY,
)
LLM_FALLBACKS_TOTAL = Counter(
    "edunova_llm_fallbacks",
    "LLM calls that used a fallback model.",
    ("provider", "model"),
    registry=REGISTRY,
)
LLM_TIMEOUTS_TOTAL = Counter(
    "edunova_llm_timeouts",
    "LLM calls that timed out.",
    ("provider", "model"),
    registry=REGISTRY,
)
LLM_RATE_LIMIT_FAILURES_TOTAL = Counter(
    "edunova_llm_rate_limit_failures",
    "LLM calls rejected with HTTP 429 or 402.",
    ("provider", "model", "status_code"),
    registry=REGISTRY,
)
LLM_FAILURES_TOTAL = Counter(
    "edunova_llm_failures",
    "LLM calls by bounded failure category.",
    ("provider", "model", "outcome"),
    registry=REGISTRY,
)
EMBEDDING_CALLS_TOTAL = Counter(
    "edunova_embedding_calls",
    "Embedding calls by finite operation, provider, and outcome.",
    ("operation", "provider", "outcome"),
    registry=REGISTRY,
)
EMBEDDING_DURATION_SECONDS = Histogram(
    "edunova_embedding_duration_seconds",
    "Embedding operation duration in seconds.",
    ("operation", "provider", "outcome"),
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
    registry=REGISTRY,
)
EMBEDDING_ERRORS_TOTAL = Counter(
    "edunova_embedding_errors",
    "Embedding operations that failed.",
    ("operation", "provider", "outcome"),
    registry=REGISTRY,
)
RAG_RETRIEVALS_TOTAL = Counter(
    "edunova_rag_retrievals",
    "Hybrid retrievals by evidence outcome.",
    ("outcome",),
    registry=REGISTRY,
)
RAG_RETRIEVAL_DURATION_SECONDS = Histogram(
    "edunova_rag_retrieval_duration_seconds",
    "Hybrid retrieval duration in seconds.",
    ("outcome",),
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 15, 30),
    registry=REGISTRY,
)
RAG_RESULT_COUNT = Histogram(
    "edunova_rag_result_count",
    "Number of chunks returned by hybrid retrieval.",
    ("outcome",),
    buckets=(0, 1, 2, 3, 5, 10, 20, 50),
    registry=REGISTRY,
)
RAG_EMPTY_RESULTS_TOTAL = Counter(
    "edunova_rag_empty_results",
    "Hybrid retrievals returning no chunks.",
    ("outcome",),
    registry=REGISTRY,
)
RAG_RETRIEVAL_ERRORS_TOTAL = Counter(
    "edunova_rag_retrieval_errors",
    "Hybrid retrievals with an error detail.",
    registry=REGISTRY,
)
DB_POOL_CHECKED_OUT = Gauge(
    "edunova_db_pool_checked_out",
    "Database connections currently checked out of the pool.",
    registry=REGISTRY,
)
DB_POOL_CAPACITY = Gauge(
    "edunova_db_pool_capacity",
    "Configured database connection pool capacity.",
    registry=REGISTRY,
)
DB_POOL_UTILIZATION = Gauge(
    "edunova_db_pool_utilization",
    "Fraction of configured database connection pool capacity in use.",
    registry=REGISTRY,
)
DB_QUERY_DURATION_SECONDS = Histogram(
    "edunova_db_query_duration_seconds",
    "Database query duration without SQL or parameter labels.",
    buckets=(0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
    registry=REGISTRY,
)
ROADMAP_WORKER_UP = Gauge(
    "edunova_roadmap_job_worker_up",
    "Whether the roadmap job worker task is active.",
    registry=REGISTRY,
)
REDIS_HEALTH = Gauge(
    "edunova_redis_health",
    "Whether the configured Redis rate-limit store is reachable.",
    registry=REGISTRY,
)
REDIS_CONFIGURED = Gauge(
    "edunova_redis_configured",
    "Whether Redis is configured as the rate-limit store.",
    registry=REGISTRY,
)
HTTP_REQUESTS_TOTAL = Counter(
    "edunova_http_requests",
    "Total HTTP requests handled by EduNova.",
    ("method", "route", "status"),
    registry=REGISTRY,
)
HTTP_ERRORS_TOTAL = Counter(
    "edunova_http_errors",
    "Total HTTP requests completed with an error status.",
    ("method", "route", "status"),
    registry=REGISTRY,
)
HTTP_REQUEST_DURATION_SECONDS = Histogram(
    "edunova_http_request_duration_seconds",
    "HTTP request duration in seconds.",
    ("method", "route"),
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
    registry=REGISTRY,
)
HTTP_REQUESTS_IN_PROGRESS = Gauge(
    "edunova_http_requests_in_progress",
    "HTTP requests currently being handled.",
    ("method",),
    registry=REGISTRY,
)

_METHODS = frozenset(
    {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE", "CONNECT"}
)
_ROUTE_TEMPLATE_RE = re.compile(r"^/[A-Za-z0-9._~{}:/-]{0,255}$")
_UNKNOWN_ROUTE = "__unmatched__"
_PROVIDERS = frozenset({"google", "openai", "anthropic", "meta", "mistral", "deepseek", "other"})
_EMBEDDING_PROVIDERS = frozenset({"local", "openai", "openrouter", "custom", "other"})
_EMBEDDING_OPERATIONS = frozenset({"query", "passage", "batch"})
_EMBEDDING_OUTCOMES = frozenset({"success", "error", "timeout"})
_EVIDENCE_OUTCOMES = frozenset(
    {
        "SUFFICIENT",
        "UNCERTAIN",
        "MISSING",
        "RETRIEVAL_ERROR",
        "CORPUS_NOT_CONFIGURED",
        "CROSS_CURRICULUM_MATCH",
        "DEGRADED_KEYWORD_ONLY",
        "CURRICULUM_COVERAGE_INCOMPLETE",
    }
)
_redis_health_task: asyncio.Task[None] | None = None
_roadmap_worker_status_provider: Optional[Callable[[], bool]] = None
_NON_WORKER_SERVICE_DOMAINS = frozenset({"auth", "learning", "ai", "roadmap", "core"})

ProcessCollector(registry=REGISTRY)


def _provider_label(value: object) -> str:
    if not isinstance(value, str):
        return "other"
    normalized = value.strip().casefold().split("/", 1)[0]
    return normalized if normalized in _PROVIDERS else "other"


def _model_label(value: object) -> str:
    if not isinstance(value, str):
        return "other"
    normalized = value.strip().casefold()
    if "free" in normalized:
        return "free"
    for family in ("gemini", "claude", "gpt", "llama", "mistral", "deepseek"):
        if family in normalized:
            return family
    return "other"


def _embedding_provider_label(value: object) -> str:
    if not isinstance(value, str):
        return "other"
    normalized = value.strip().casefold()
    if normalized in {"local", "local_e5", "onnx"}:
        return "local"
    return normalized if normalized in _EMBEDDING_PROVIDERS else "other"


def _nonnegative_number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) and number >= 0 else None


def record_llm_metrics(fields: dict[str, Any]) -> None:
    """Record LLM telemetry using only finite label domains and validated numeric values."""
    try:
        provider = _provider_label(fields.get("provider"))
        model = _model_label(fields.get("model_used"))
        finish_reason = str(fields.get("finish_reason", "")).casefold()
        outcome = "error" if finish_reason == "error" else "success"
        stream = "true" if fields.get("stream") is True else "false"
        LLM_CALLS_TOTAL.labels(provider, model, outcome, stream).inc()
        LLM_MODEL_USAGE_TOTAL.labels(provider, model).inc()
        LLM_PROVIDER_AVAILABILITY.labels(provider).set(1 if outcome == "success" else 0)

        duration_ms = _nonnegative_number(fields.get("duration_ms"))
        if duration_ms is not None:
            LLM_CALL_DURATION_SECONDS.labels(provider, model, stream).observe(
                duration_ms / 1000
            )

        usage = fields.get("usage_metadata")
        if isinstance(usage, dict):
            for key, direction in (("input_tokens", "input"), ("output_tokens", "output")):
                token_count = _nonnegative_number(usage.get(key))
                if token_count is not None:
                    LLM_TOKENS_TOTAL.labels(provider, model, direction).inc(token_count)
            reported_cost = _nonnegative_number(usage.get("total_cost"))
            if reported_cost is not None:
                LLM_REPORTED_COST_TOTAL.labels(provider, model).inc(reported_cost)

        if fields.get("fallback_used") is True:
            LLM_FALLBACKS_TOTAL.labels(provider, model).inc()

        error_codes = fields.get("error_codes")
        normalized_errors = (
            [str(code).casefold() for code in error_codes]
            if isinstance(error_codes, (list, tuple))
            else []
        )
        if any("timeout" in code for code in normalized_errors):
            LLM_TIMEOUTS_TOTAL.labels(provider, model).inc()
        if any("rate_limit" in code or "429" in code for code in normalized_errors):
            LLM_RATE_LIMIT_FAILURES_TOTAL.labels(provider, model, "429").inc()
            LLM_FAILURES_TOTAL.labels(provider, model, "rate_limited").inc()
        elif any("payment" in code or "402" in code for code in normalized_errors):
            LLM_RATE_LIMIT_FAILURES_TOTAL.labels(provider, model, "402").inc()
            LLM_FAILURES_TOTAL.labels(provider, model, "payment_required").inc()
        elif outcome == "error":
            LLM_FAILURES_TOTAL.labels(provider, model, "error").inc()
    except Exception:
        logger.exception("Failed to record bounded LLM metrics")


def record_embedding_metrics(
    operation: str,
    provider: str,
    outcome: str,
    duration_ms: float,
) -> None:
    try:
        safe_operation = operation if operation in _EMBEDDING_OPERATIONS else "batch"
        safe_provider = _embedding_provider_label(provider)
        safe_outcome = outcome if outcome in _EMBEDDING_OUTCOMES else "error"
        duration = _nonnegative_number(duration_ms)
        EMBEDDING_CALLS_TOTAL.labels(safe_operation, safe_provider, safe_outcome).inc()
        if duration is not None:
            EMBEDDING_DURATION_SECONDS.labels(
                safe_operation, safe_provider, safe_outcome
            ).observe(duration / 1000)
        if safe_outcome != "success":
            EMBEDDING_ERRORS_TOTAL.labels(
                safe_operation, safe_provider, safe_outcome
            ).inc()
    except Exception:
        logger.exception("Failed to record bounded embedding metrics")


def record_retrieval_metrics(
    outcome: object,
    result_count: int,
    duration_ms: object,
    has_error: bool,
) -> None:
    try:
        raw_outcome = getattr(outcome, "value", outcome)
        safe_outcome = (
            raw_outcome
            if isinstance(raw_outcome, str) and raw_outcome in _EVIDENCE_OUTCOMES
            else "MISSING"
        )
        safe_count = result_count if isinstance(result_count, int) and result_count >= 0 else 0
        RAG_RETRIEVALS_TOTAL.labels(safe_outcome).inc()
        RAG_RESULT_COUNT.labels(safe_outcome).observe(safe_count)
        if safe_count == 0:
            RAG_EMPTY_RESULTS_TOTAL.labels(safe_outcome).inc()
        if has_error:
            RAG_RETRIEVAL_ERRORS_TOTAL.inc()
        duration = _nonnegative_number(duration_ms)
        if duration is not None:
            RAG_RETRIEVAL_DURATION_SECONDS.labels(safe_outcome).observe(
                duration / 1000
            )
    except Exception:
        logger.exception("Failed to record bounded RAG metrics")


def record_database_pool_metrics(checked_out: int, capacity: int) -> None:
    if (
        isinstance(checked_out, bool)
        or not isinstance(checked_out, int)
        or checked_out < 0
        or isinstance(capacity, bool)
        or not isinstance(capacity, int)
        or capacity <= 0
    ):
        return
    DB_POOL_CHECKED_OUT.set(checked_out)
    DB_POOL_CAPACITY.set(capacity)
    DB_POOL_UTILIZATION.set(min(1.0, checked_out / capacity))


def register_roadmap_worker_status_provider(
    provider: Optional[Callable[[], bool]],
) -> None:
    """Register a domain-neutral status callback so metrics never import worker services."""
    global _roadmap_worker_status_provider
    _roadmap_worker_status_provider = provider


def get_roadmap_worker_status_provider() -> Optional[Callable[[], bool]]:
    return _roadmap_worker_status_provider


def record_roadmap_worker_status(active: bool) -> None:
    ROADMAP_WORKER_UP.set(1 if active else 0)


def refresh_infrastructure_metrics(*, include_worker: bool = True) -> None:
    try:
        from app.core.database import update_database_pool_metrics

        update_database_pool_metrics()
    except Exception:
        logger.exception("Failed to refresh database pool metrics")

    domain_norm = (settings.service_domain or "").strip().lower()
    if not include_worker or domain_norm in _NON_WORKER_SERVICE_DOMAINS:
        # Non-worker APIs do not run an in-process worker; avoid false-down 0 gauges.
        ROADMAP_WORKER_UP.set(float("nan"))
        return

    if _roadmap_worker_status_provider is None:
        ROADMAP_WORKER_UP.set(float("nan"))
        return

    try:
        record_roadmap_worker_status(bool(_roadmap_worker_status_provider()))
    except Exception:
        logger.exception("Failed to refresh roadmap worker metrics")


async def update_redis_health(storage: Any = None) -> bool | None:
    if not settings.redis_url:
        REDIS_CONFIGURED.set(0)
        return None
    REDIS_CONFIGURED.set(1)
    try:
        if storage is None:
            from app.core.rate_limit import limiter

            storage = getattr(limiter, "_storage", None)
        check = getattr(storage, "check", None)
        if not callable(check):
            raise RuntimeError("Configured rate-limit storage has no health check")
        healthy = await asyncio.to_thread(check)
    except Exception:
        REDIS_HEALTH.set(0)
        logger.warning("Configured Redis rate-limit storage health check failed", exc_info=True)
        return False

    is_healthy = healthy is not False
    REDIS_HEALTH.set(1 if is_healthy else 0)
    return is_healthy


async def _redis_health_loop() -> None:
    while True:
        await update_redis_health()
        await asyncio.sleep(30)


def start_redis_health_monitor() -> None:
    global _redis_health_task
    if not settings.redis_url:
        REDIS_CONFIGURED.set(0)
        return
    REDIS_CONFIGURED.set(1)
    if _redis_health_task is None or _redis_health_task.done():
        _redis_health_task = asyncio.create_task(_redis_health_loop())


async def stop_redis_health_monitor() -> None:
    global _redis_health_task
    if _redis_health_task is None:
        return
    _redis_health_task.cancel()
    try:
        await _redis_health_task
    except asyncio.CancelledError:
        pass
    finally:
        _redis_health_task = None


def _method_label(method: object) -> str:
    if not isinstance(method, str):
        return "OTHER"
    normalized = method.upper()
    return normalized if normalized in _METHODS else "OTHER"


def _route_label(scope: dict[str, Any]) -> str:
    route = scope.get("route")
    template = getattr(route, "path_format", None)
    if isinstance(template, str) and _ROUTE_TEMPLATE_RE.fullmatch(template):
        return template
    return _UNKNOWN_ROUTE


def _status_label(status_code: object) -> str:
    if isinstance(status_code, int) and not isinstance(status_code, bool) and 100 <= status_code <= 599:
        return str(status_code)
    return "unknown"


class HttpMetricsMiddleware:
    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http" or scope.get("path") == "/metrics":
            await self.app(scope, receive, send)
            return

        method = _method_label(scope.get("method"))
        start_time = time.perf_counter()
        status_code: object = "unknown"
        HTTP_REQUESTS_IN_PROGRESS.labels(method=method).inc()

        async def send_with_metrics(message: dict[str, Any]) -> None:
            nonlocal status_code
            if message.get("type") == "http.response.start":
                status_code = message.get("status", "unknown")
            await send(message)

        try:
            await self.app(scope, receive, send_with_metrics)
        except Exception:
            if status_code == "unknown":
                status_code = 500
            raise
        finally:
            route = _route_label(scope)
            status = _status_label(status_code)
            elapsed = max(0.0, time.perf_counter() - start_time)
            HTTP_REQUESTS_TOTAL.labels(method=method, route=route, status=status).inc()
            HTTP_REQUEST_DURATION_SECONDS.labels(method=method, route=route).observe(elapsed)
            if status == "unknown" or int(status) >= 400:
                HTTP_ERRORS_TOTAL.labels(method=method, route=route, status=status).inc()
            HTTP_REQUESTS_IN_PROGRESS.labels(method=method).dec()


class _FilteredRegistry:
    """Prometheus registry proxy omitting non-applicable metrics on non-worker APIs."""

    def __init__(self, inner: CollectorRegistry, excluded_names: frozenset[str]) -> None:
        self._inner = inner
        self._excluded_names = excluded_names

    def collect(self):
        for metric in self._inner.collect():
            if metric.name not in self._excluded_names:
                yield metric


def configure_metrics(
    app: FastAPI,
    *,
    include_roadmap_worker_metrics: bool = False,
) -> None:
    if not settings.prometheus_metrics_enabled:
        return
    if not getattr(app, "_edunova_http_metrics_enabled", False):
        app.add_middleware(HttpMetricsMiddleware)
        app._edunova_http_metrics_enabled = True
    if getattr(app, "_edunova_metrics_route_registered", False):
        return

    @app.get("/metrics", include_in_schema=False)
    async def metrics_endpoint(request: Request) -> Response:
        if not settings.prometheus_metrics_enabled:
            return Response(status_code=404)

        configured_token = settings.metrics_auth_token
        if not configured_token:
            return Response(status_code=503)

        authorization = request.headers.get("authorization", "")
        scheme, separator, supplied_token = authorization.partition(" ")
        if not separator or scheme.casefold() != "bearer" or not supplied_token:
            return Response(status_code=401)
        if not hmac.compare_digest(
            supplied_token.encode("utf-8"),
            configured_token.encode("utf-8"),
        ):
            return Response(status_code=403)

        refresh_infrastructure_metrics(include_worker=include_roadmap_worker_metrics)
        target_registry: Any = (
            REGISTRY
            if include_roadmap_worker_metrics
            else _FilteredRegistry(REGISTRY, frozenset({"edunova_roadmap_job_worker_up"}))
        )
        return Response(
            content=generate_latest(target_registry),
            headers={"Content-Type": CONTENT_TYPE_LATEST},
        )

    app._edunova_metrics_route_registered = True
