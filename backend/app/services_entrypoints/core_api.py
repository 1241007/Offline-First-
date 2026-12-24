"""Transitional Core API entrypoint (Phase 1-6: Auth + Learning + Roadmap API)."""

from app.api.routes.auth import router as auth_router
from app.api.routes.courses import router as courses_router
from app.api.routes.learning import router as learning_router
from app.api.routes.profile import router as profile_router
from app.api.routes.roadmaps import router as roadmaps_router
from app.runtime.service_app import create_service_app

app = create_service_app(
    service_name="EduNova Core API",
    title="EduNova Core API",
    description="Transitional Core API hosting Auth, Learning, and Roadmap routes.",
    routers=[
        auth_router,
        profile_router,
        courses_router,
        learning_router,
        roadmaps_router,
    ],
    db_domains=("auth", "learning", "roadmap"),
)
