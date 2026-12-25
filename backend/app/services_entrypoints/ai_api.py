"""AI Service ASGI entrypoint (Chat, Retrieve, Memory, Syllabus + E5 ONNX)."""

import asyncio
import logging

from app.api.routes.chat import router as chat_router
from app.api.routes.internal_ai import router as internal_ai_router
from app.api.routes.internal_events import router as internal_events_router
from app.api.routes.memory import router as memory_router
from app.api.routes.retrieve import router as retrieve_router
from app.api.routes.syllabus_sync import router as syllabus_sync_router
from app.core.config import settings
from app.core.outbox import register_domain_event_handler
from app.runtime.service_app import create_service_app
from app.services.ai_event_consumer import handle_ai_event

register_domain_event_handler("ai", handle_ai_event)

logger = logging.getLogger(__name__)


async def _startup_ai() -> None:
    try:
        from app.services.local_e5_service import local_e5_service

        is_ready = await asyncio.to_thread(
            local_e5_service.ensure_quantized_model_cached, True
        )
        if not is_ready:
            logger.warning("E5 ONNX embedding model could not be verified at AI startup.")
    except Exception as exc:
        logger.error("Error during AI E5 ONNX readiness check: %s", exc)


async def _shutdown_ai() -> None:
    from app.services.openrouter_service import openrouter_service

    await openrouter_service.close()


async def _check_e5_ready() -> tuple[bool, str]:
    from app.services.local_e5_service import local_e5_service

    ready = await asyncio.to_thread(local_e5_service.ensure_quantized_model_cached, False)
    return (bool(ready), "cached" if ready else "missing_e5_artifact")


app = create_service_app(
    service_name="EduNova AI API",
    title="EduNova AI Service",
    description="EduNova AI Service — Chat SSE, Hybrid RAG, Memory, and Syllabus Sync.",
    routers=[
        chat_router,
        retrieve_router,
        memory_router,
        syllabus_sync_router,
        internal_ai_router,
        internal_events_router,
    ],
    db_domains=("ai",),
    on_startup=(_startup_ai,),
    on_shutdown=(_shutdown_ai,),
    extra_readiness_checks={"e5_onnx": _check_e5_ready},
    extra_health_metadata={
        "ai_provider": "openrouter",
        "openrouter_model": settings.openrouter_model,
        "openrouter_configured": bool(settings.openrouter_api_key),
    },
)
