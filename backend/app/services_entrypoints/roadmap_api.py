"""Final Roadmap API ASGI entrypoint (used standalone after Phase 7 extraction)."""

from app.api.routes.internal_events import router as internal_events_router
from app.api.routes.roadmaps import router as roadmaps_router
from app.runtime.service_app import create_service_app

app = create_service_app(
    service_name="EduNova Roadmap API",
    title="EduNova Roadmap Service",
    description="EduNova Roadmap API — system & personalized roadmaps, assessments, and jobs.",
    routers=[roadmaps_router, internal_events_router],
    db_domains=("roadmap",),
)
