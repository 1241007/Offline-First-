"""Transitional Core API entrypoint (Phase 1-6: Auth + Learning + Roadmap API)."""

from app.api.routes.auth import jwks_router, router as auth_router
from app.api.routes.courses import router as courses_router
from app.api.routes.internal_events import router as internal_events_router
from app.api.routes.internal_learning import router as internal_learning_router
from app.api.routes.learning import router as learning_router
from app.api.routes.profile import router as profile_router
from app.api.routes.roadmaps import router as roadmaps_router
from app.core.outbox import register_domain_event_handler
from app.runtime.service_app import create_service_app
from app.services.learning_event_consumer import handle_learning_event
from app.services.roadmap_event_consumer import handle_roadmap_event

register_domain_event_handler("learning", handle_learning_event)
register_domain_event_handler("roadmap", handle_roadmap_event)

app = create_service_app(
    service_name="EduNova Core API",
    title="EduNova Core API",
    description="Transitional Core API hosting Auth, Learning, and Roadmap routes.",
    routers=[
        auth_router,
        jwks_router,
        profile_router,
        courses_router,
        learning_router,
        roadmaps_router,
        internal_learning_router,
        internal_events_router,
    ],
    db_domains=("auth", "learning", "roadmap"),
)
