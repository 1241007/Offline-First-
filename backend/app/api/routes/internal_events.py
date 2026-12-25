"""Service-authenticated internal domain event delivery and outbox sweep endpoints."""

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.contracts.outbox import (
    EVENT_TARGET_DOMAINS,
    EventDeliveryRequest,
    EventDeliveryResponse,
    OutboxSweepRequest,
    OutboxSweepResponse,
)
from app.core.database import get_db, open_domain_or_override_session
from app.core.deps import require_internal_service_auth
from app.core.outbox import (
    get_registered_domain_handlers,
    sweep_pending_outbox_events,
)

SUPPORTED_DOMAINS = ("auth", "learning", "ai", "roadmap")

router = APIRouter(
    prefix="/internal/v1",
    tags=["internal-events"],
    dependencies=[Depends(require_internal_service_auth)],
)


@router.post("/events/deliver", response_model=EventDeliveryResponse)
async def deliver_internal_event(
    payload: EventDeliveryRequest,
    request: Request,
):
    """Deliver a committed domain event to this service's domain DB & inbox consumer(s)."""
    envelope = payload.envelope or {}
    event_id = str(envelope.get("event_id") or "")
    event_type = str(envelope.get("event_type") or "")
    if not event_id or not event_type:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Event envelope requires event_id and event_type",
        )

    handlers = get_registered_domain_handlers()
    target_domain = (payload.target_domain or "").strip().lower() or None
    if not target_domain:
        candidates = EVENT_TARGET_DOMAINS.get(event_type, ())
        for dom in candidates:
            if dom in handlers:
                target_domain = dom
                break
    if not target_domain or target_domain not in handlers:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"No local consumer registered for domain={target_domain!r} event_type={event_type!r}",
        )

    async with open_domain_or_override_session(request, target_domain) as target_db:
        processed = await handlers[target_domain](target_db, envelope)

    return EventDeliveryResponse(
        event_id=event_id,
        event_type=event_type,
        target_domain=target_domain,
        processed=processed,
        duplicate=not processed,
        status="PROCESSED",
    )


@router.post("/outbox/sweep", response_model=OutboxSweepResponse)
async def sweep_internal_outbox(
    request: Request,
    payload: OutboxSweepRequest = OutboxSweepRequest(),
):
    """Bounded recovery sweep for pending outbox rows scoped to `payload.domain`."""
    domain = (payload.domain or "").strip().lower()
    if domain not in SUPPORTED_DOMAINS:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Unsupported domain {payload.domain!r}; expected one of {SUPPORTED_DOMAINS}",
        )

    overrides = getattr(request.app, "dependency_overrides", {}) or {}
    is_monolith_override = overrides.get(get_db) is not None
    async with open_domain_or_override_session(request, domain) as domain_db:
        return await sweep_pending_outbox_events(
            domain_db,
            domain=domain,
            limit=payload.limit,
            monolith_db=domain_db if is_monolith_override else None,
        )
