"""Reusable per-service FastAPI application builder (plumbing only, zero ORM/business logic)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import logging
from typing import Any, Awaitable, Callable, Iterable, Optional, Sequence
import uuid

from fastapi import APIRouter, FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from sqlalchemy import text

from app.core.config import settings
from app.core.database import dispose_all_domain_engines, get_domain_session_factory
from app.core.errors import AuthException
from app.core.rate_limit import limiter
from app.core.security import validate_jwt_configuration
from app.middleware.cache_guard import CacheControlSecurityMiddleware
from app.middleware.correlation import CorrelationIdMiddleware, correlation_id_var
from app.middleware.origin_auth import CloudRunOriginAuthMiddleware
from app.observability.langsmith_config import (
    configure_langsmith,
    flush_langsmith,
    is_langsmith_enabled,
)
from app.observability.logging_config import configure_logging
from app.observability.metrics import (
    configure_metrics,
    start_redis_health_monitor,
    stop_redis_health_monitor,
)
from app.observability.otel import configure_otel, shutdown_otel

configure_logging()
logger = logging.getLogger(__name__)

HookCallback = Callable[[], Awaitable[None] | None]
ReadinessCallback = Callable[[], Awaitable[tuple[bool, str]]]


def _get_correlation_id(request: Request) -> str:
    return (
        getattr(request.state, "correlation_id", None)
        or correlation_id_var.get()
        or str(uuid.uuid4())
    )


def create_service_app(
    *,
    service_name: str,
    title: str,
    description: str,
    routers: Sequence[APIRouter],
    db_domains: Iterable[str] = (),
    on_startup: Sequence[HookCallback] = (),
    on_shutdown: Sequence[HookCallback] = (),
    extra_readiness_checks: Optional[dict[str, ReadinessCallback]] = None,
    extra_health_metadata: Optional[dict[str, Any]] = None,
    include_roadmap_worker_metrics: bool = False,
    require_jwt_verification: bool = True,
) -> FastAPI:
    """Create a domain-scoped FastAPI application with standardized plumbing and health probes."""
    configured_domains = tuple(db_domains)
    readiness_callbacks = dict(extra_readiness_checks or {})

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        logger.info("%s started (env=%s)", service_name, settings.environment)
        requires_signing = "auth" in configured_domains
        if require_jwt_verification or requires_signing:
            validate_jwt_configuration(require_signing_key=requires_signing)
        configure_langsmith()
        configure_otel(app)
        start_redis_health_monitor()

        for hook in on_startup:
            maybe_coro = hook()
            if asyncio.iscoroutine(maybe_coro):
                await maybe_coro

        yield

        try:
            await stop_redis_health_monitor()
            for hook in on_shutdown:
                maybe_coro = hook()
                if asyncio.iscoroutine(maybe_coro):
                    await maybe_coro
            await dispose_all_domain_engines()
            await asyncio.to_thread(flush_langsmith, 2.0)
        finally:
            await asyncio.to_thread(shutdown_otel, 2.0)
        logger.info("%s shutdown completed", service_name)

    app = FastAPI(
        title=title,
        description=description,
        version=settings.app_version,
        lifespan=lifespan,
    )

    app.state.limiter = limiter
    app.add_middleware(SlowAPIMiddleware)
    app.add_middleware(CloudRunOriginAuthMiddleware)
    app.add_middleware(CacheControlSecurityMiddleware)
    app.add_middleware(CorrelationIdMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["Content-Type", "Accept", "Authorization", "X-Correlation-ID"],
    )

    @app.exception_handler(RateLimitExceeded)
    async def rate_limit_handler(request: Request, exc: RateLimitExceeded):
        cid = _get_correlation_id(request)
        return JSONResponse(
            status_code=429,
            content={"code": "RATE_LIMITED", "message": "Too many requests. Please try again later."},
            headers={"X-Correlation-ID": cid},
        )

    @app.exception_handler(AuthException)
    async def auth_exception_handler(request: Request, exc: AuthException):
        cid = _get_correlation_id(request)
        return JSONResponse(
            status_code=exc.status_code,
            content={"code": exc.code, "message": exc.auth_message},
            headers={"X-Correlation-ID": cid},
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError):
        messages = []
        for err in exc.errors():
            loc = " -> ".join(str(p) for p in err.get("loc", []) if p != "body")
            msg = err.get("msg", "Invalid value")
            messages.append(f"{loc}: {msg}" if loc else msg)
        cid = _get_correlation_id(request)
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            content={"code": "VALIDATION_ERROR", "message": "; ".join(messages)},
            headers={"X-Correlation-ID": cid},
        )

    @app.exception_handler(Exception)
    async def global_unhandled_exception_handler(request: Request, exc: Exception):
        cid = _get_correlation_id(request)
        if isinstance(exc, HTTPException):
            headers = dict(exc.headers) if exc.headers else {}
            headers.setdefault("X-Correlation-ID", cid)
            return JSONResponse(
                status_code=exc.status_code,
                content={"code": "HTTP_ERROR", "message": exc.detail},
                headers=headers,
            )
        logger.error(
            "Unhandled Server Error [Correlation-ID: %s] on %s %s: %s",
            cid,
            request.method,
            request.url.path,
            exc,
            exc_info=True,
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content={
                "code": "INTERNAL_SERVER_ERROR",
                "message": "An unexpected error occurred. Please try again later.",
                "correlationId": cid,
            },
            headers={"X-Correlation-ID": cid},
        )

    @app.get("/api/v1/health")
    async def health():
        payload = {
            "status": "ok",
            "service": service_name,
            "version": settings.app_version,
            "environment": settings.environment,
            "langsmith_enabled": is_langsmith_enabled(),
        }
        if extra_health_metadata:
            payload.update(extra_health_metadata)
        return payload

    @app.get("/api/v1/health/live")
    async def health_live():
        return {
            "status": "ok",
            "service": service_name,
            "version": settings.app_version,
        }

    @app.get("/api/v1/health/ready")
    async def health_ready():
        checks: dict[str, dict[str, Any]] = {}
        all_ok = True

        for domain in configured_domains:
            try:
                factory = get_domain_session_factory(domain)
                async with asyncio.timeout(3.0):
                    async with factory() as session:
                        await session.execute(text("SELECT 1"))
                checks[f"db:{domain}"] = {"ok": True}
            except Exception as exc:
                all_ok = False
                checks[f"db:{domain}"] = {"ok": False, "detail": type(exc).__name__}

        for check_name, callback in readiness_callbacks.items():
            try:
                ok, detail = await asyncio.wait_for(callback(), timeout=3.0)
                checks[check_name] = {"ok": bool(ok), "detail": detail}
                if not ok:
                    all_ok = False
            except Exception as exc:
                all_ok = False
                checks[check_name] = {"ok": False, "detail": type(exc).__name__}

        code = status.HTTP_200_OK if all_ok else status.HTTP_503_SERVICE_UNAVAILABLE
        return JSONResponse(
            status_code=code,
            content={
                "status": "ready" if all_ok else "not_ready",
                "service": service_name,
                "checks": checks,
            },
        )

    for router in routers:
        app.include_router(router)

    configure_metrics(
        app,
        include_roadmap_worker_metrics=include_roadmap_worker_metrics,
    )
    return app
