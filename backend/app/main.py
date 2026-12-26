import asyncio
import logging
import uuid
from contextlib import asynccontextmanager
from fastapi import FastAPI, HTTPException, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.api.routes.auth import jwks_router, router as auth_router
from app.api.routes.chat import router as chat_router
from app.api.routes.courses import router as courses_router
from app.api.routes.internal_ai import router as internal_ai_router
from app.api.routes.internal_events import router as internal_events_router
from app.api.routes.internal_learning import router as internal_learning_router
from app.api.routes.internal_roadmap_worker import router as internal_roadmap_worker_router
from app.api.routes.roadmaps import router as roadmaps_router
from app.api.routes.learning import router as learning_router
from app.api.routes.profile import router as profile_router
from app.api.routes.memory import router as memory_router
from app.api.routes.retrieve import router as retrieve_router
from app.api.routes.syllabus_sync import router as syllabus_sync_router
from app.core.config import settings
from app.core.errors import AuthException
from app.core.internal_bridges import register_roadmap_job_notifier
from app.core.outbox import register_domain_event_handler
from app.services.ai_event_consumer import handle_ai_event
from app.services.learning_event_consumer import handle_learning_event
from app.services.roadmap_event_consumer import handle_roadmap_event

register_domain_event_handler("learning", handle_learning_event)
register_domain_event_handler("ai", handle_ai_event)
register_domain_event_handler("roadmap", handle_roadmap_event)
from app.core.rate_limit import limiter
from app.core.security import validate_jwt_configuration
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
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


def _get_correlation_id(request: Request) -> str:
    return (
        getattr(request.state, "correlation_id", None)
        or correlation_id_var.get()
        or str(uuid.uuid4())
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("EduNova Backend API started")
    logger.info(f"Environment: {settings.environment}")
    validate_jwt_configuration(require_signing_key=True)
    if settings.allow_dev_user_id:
        logger.warning("⚠️  DEVELOPMENT MODE: user_id query parameter is ENABLED")
        logger.warning("⚠️  This is INSECURE and should NEVER be used in production!")

    # Initialize fail-open LangSmith observability (never blocks startup)
    configure_langsmith()
    configure_otel(app)

    # Note: Database schema migrations are managed authoritatively via Alembic (`alembic upgrade head`).
    # Do not run competing create_all / ALTER TABLE DDL across application workers at startup.

    # Pre-cache or verify local E5 ONNX model for online RAG retrieval
    try:
        from app.services.local_e5_service import local_e5_service
        logger.info("Verifying local E5 ONNX embedding model readiness...")
        is_ready = await asyncio.to_thread(local_e5_service.ensure_quantized_model_cached, True)
        if is_ready:
            logger.info("✅ E5 ONNX embedding model verified and ready for online RAG retrieval.")
        else:
            logger.warning("⚠️ E5 ONNX embedding model could not be verified.")
    except Exception as e:
        logger.error(f"Error during E5 ONNX readiness check: {e}")

    # Start durable DB-backed personalized roadmap job worker
    from app.services.roadmap_job_worker import roadmap_job_worker
    register_roadmap_job_notifier(roadmap_job_worker.notify)
    roadmap_job_worker.start()
    start_redis_health_monitor()

    yield
    try:
        await stop_redis_health_monitor()
        register_roadmap_job_notifier(None)
        await roadmap_job_worker.stop()
        from app.services.openrouter_service import openrouter_service
        await openrouter_service.close()
        await asyncio.to_thread(flush_langsmith, 2.0)
    finally:
        await asyncio.to_thread(shutdown_otel, 2.0)
    logger.info("EduNova Backend API shutdown completed")


app = FastAPI(
    title="EduNova Backend API",
    description="Backend for EduNova — Courses, Roadmaps, Learning Progress, AI Chat",
    version="2.0.0",
    lifespan=lifespan,
)

# Attach rate-limiter to app state and add middleware
app.state.limiter = limiter
app.add_middleware(SlowAPIMiddleware)
app.add_middleware(CloudRunOriginAuthMiddleware)
app.add_middleware(CacheControlSecurityMiddleware)
app.add_middleware(CorrelationIdMiddleware)


@app.exception_handler(RateLimitExceeded)
async def rate_limit_handler(request: Request, exc: RateLimitExceeded):
    cid = _get_correlation_id(request)
    return JSONResponse(
        status_code=429,
        content={"code": "RATE_LIMITED", "message": "Too many requests. Please try again later."},
        headers={"X-Correlation-ID": cid},
    )

# CORS — loaded from settings so production origins are configurable via env var
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["Content-Type", "Accept", "Authorization", "X-Correlation-ID"],
)


# ── Exception handlers ────────────────────────────────────────────────────────

@app.exception_handler(AuthException)
async def auth_exception_handler(request: Request, exc: AuthException):
    """Return structured auth errors."""
    cid = _get_correlation_id(request)
    return JSONResponse(
        status_code=exc.status_code,
        content={"code": exc.code, "message": exc.auth_message},
        headers={"X-Correlation-ID": cid},
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    """Return structured validation errors without raw Pydantic internals."""
    errors = exc.errors()
    # Produce a single readable message from all field errors
    messages = []
    for err in errors:
        loc = " → ".join(str(p) for p in err.get("loc", []) if p != "body")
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
    """Log server-side traceback with correlation ID and return safe, sanitized error response."""
    # If it is an HTTPException, let FastAPI's default handling or re-wrap safely
    from fastapi import HTTPException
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
        f"Unhandled Server Error [Correlation-ID: {cid}] on {request.method} {request.url.path}: {exc}",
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


# ── Endpoints ─────────────────────────────────────────────────────────────────

@app.get("/api/v1/health")
async def health():
    return {
        "status": "ok",
        "service": "EduNova Backend API",
        "version": "2.0.0",
        "environment": settings.environment,
        "ai_provider": "openrouter",
        "openrouter_model": settings.openrouter_model,
        "openrouter_base_url": settings.openrouter_base_url,
        "openrouter_configured": bool(settings.openrouter_api_key),
        "langsmith_enabled": is_langsmith_enabled(),
    }


# ── Routers ───────────────────────────────────────────────────────────────────

app.include_router(auth_router)
app.include_router(jwks_router)
app.include_router(chat_router)
app.include_router(courses_router)
app.include_router(roadmaps_router)
app.include_router(learning_router)
app.include_router(profile_router)
app.include_router(memory_router)
app.include_router(retrieve_router)
app.include_router(syllabus_sync_router)
app.include_router(internal_learning_router)
app.include_router(internal_ai_router)
app.include_router(internal_roadmap_worker_router)
app.include_router(internal_events_router)

configure_metrics(app, include_roadmap_worker_metrics=True)

