"""Service-authenticated internal domain event delivery and outbox sweep endpoints."""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.contracts.outbox import (
    EVENT_TARGET_DOMAINS,
    EventDeliveryRequest,
    EventDeliveryResponse,
    OutboxSweepRequest,
    OutboxSweepResponse,
)
from app.core.database import get_db
from app.core.deps import require_internal_service_auth
from app.core.outbox import (
    get_registered_domain_handlers,
    sweep_pending_outbox_events,
)

router = APIRouter(
    prefix="/internal/v1",
    tags=["internal-events"],
    dependencies=[Depends(require_internal_service_auth)],
)


@router.post("/events/deliver", response_model=EventDeliveryResponse)
async def deliver_internal_event(
    payload: EventDeliveryRequest,
    db: AsyncSession = Depends(get_db),
):
    """Deliver a committed domain event to this service's inbox consumer(s)."""
    envelope = payload.envelope or {}
    event_id = str(envelope.get("event_id") or "")
    event_type = str(envelope.get("event_type") or "")
    if not event_id or not event_type:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Event envelope requires event_id and event_type",
        )

    handlers = get_registered_domain_handlers()
    target_domain = payload.target_domain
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

    processed = await handlers[target_domain](db, envelope)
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
    payload: OutboxSweepRequest = OutboxSweepRequest(),
    db: AsyncSession = Depends(get_db),
):
    """Bounded recovery sweep for pending outbox rows (15-60m Cloud Scheduler trigger)."""
    return await sweep_pending_outbox_events(
        db,
        domain=payload.domain,
        limit=payload.limit,
        monolith_db=db,
    )
