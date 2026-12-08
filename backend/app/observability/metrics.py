"""Authenticated Prometheus exposition and bounded HTTP request metrics."""

import hmac
import re
import time
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import Response
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Gauge, Histogram, generate_latest

from app.core.config import settings

REGISTRY = CollectorRegistry(auto_describe=True)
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


def configure_metrics(app: FastAPI) -> None:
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

        return Response(
            content=generate_latest(REGISTRY),
            headers={"Content-Type": CONTENT_TYPE_LATEST},
        )

    app._edunova_metrics_route_registered = True
