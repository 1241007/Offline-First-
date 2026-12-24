"""Final Auth Service ASGI entrypoint (used standalone after Phase 7 extraction)."""

from app.api.routes.auth import jwks_router, router as auth_router
from app.api.routes.internal_events import router as internal_events_router
from app.runtime.service_app import create_service_app

app = create_service_app(
    service_name="EduNova Auth API",
    title="EduNova Auth Service",
    description="EduNova Auth Service — identity, sessions, tokens, JWKS.",
    routers=[auth_router, jwks_router, internal_events_router],
    db_domains=("auth",),
)
