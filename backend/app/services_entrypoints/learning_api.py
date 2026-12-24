"""Final Core Learning Service ASGI entrypoint (used standalone after Phase 7 extraction)."""

from app.api.routes.courses import router as courses_router
from app.api.routes.internal_events import router as internal_events_router
from app.api.routes.internal_learning import router as internal_learning_router
from app.api.routes.learning import router as learning_router
from app.api.routes.profile import router as profile_router
from app.runtime.service_app import create_service_app

app = create_service_app(
    service_name="EduNova Learning API",
    title="EduNova Core Learning Service",
    description="EduNova Core Learning Service — profiles, courses, lessons, and progress.",
    routers=[
        profile_router,
        courses_router,
        learning_router,
        internal_learning_router,
        internal_events_router,
    ],
    db_domains=("learning",),
)
