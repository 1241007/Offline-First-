"""Standalone finite Roadmap Worker ASGI entrypoint (Phase 6 extraction)."""

from typing import Callable, Optional

from app.api.routes.internal_events import router as internal_events_router
from app.api.routes.internal_roadmap_worker import router as internal_roadmap_worker_router
from app.core.outbox import register_domain_event_handler
from app.observability.metrics import (
    get_roadmap_worker_status_provider,
    record_roadmap_worker_status,
    register_roadmap_worker_status_provider,
)
from app.runtime.service_app import create_service_app
from app.services.roadmap_event_consumer import handle_roadmap_event

register_domain_event_handler("roadmap", handle_roadmap_event)

_prev_status_provider: Optional[Callable[[], bool]] = None


def _startup_worker_service() -> None:
    global _prev_status_provider
    _prev_status_provider = get_roadmap_worker_status_provider()
    register_roadmap_worker_status_provider(lambda: True)
    record_roadmap_worker_status(True)


def _shutdown_worker_service() -> None:
    register_roadmap_worker_status_provider(_prev_status_provider)
    record_roadmap_worker_status(False)


app = create_service_app(
    service_name="EduNova Roadmap Worker",
    title="EduNova Roadmap Worker Service",
    description=(
        "Extracted finite Roadmap Worker executing job claims by ID and bounded "
        "recovery sweeps without an infinite polling loop."
    ),
    routers=[internal_roadmap_worker_router, internal_events_router],
    db_domains=("roadmap",),
    on_startup=[_startup_worker_service],
    on_shutdown=[_shutdown_worker_service],
    extra_health_metadata={"worker_mode": "finite_http"},
    include_roadmap_worker_metrics=True,
    require_jwt_verification=False,
)
