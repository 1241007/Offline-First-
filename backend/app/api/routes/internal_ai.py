"""Service-authenticated internal AI APIs (/internal/v1/*) + monolith bridges."""

from __future__ import annotations

import uuid
from typing import Optional

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.contracts.internal_ai import (
    AIGenerationAcceptedResponse,
    AIGenerationRequest,
    AIGenerationStatus,
    AIGenerationStatusResponse,
    MemorySummaryResponse,
    ResourceDiscoveryRequest,
    ResourceDiscoveryResponse,
    TutorTurnRequest,
    TutorTurnResponse,
)
from app.core.database import get_ai_db
from app.core.deps import require_internal_service_auth
from app.core.internal_bridges import (
    register_ai_generation_status_provider,
    register_ai_generation_submitter,
    register_ai_memory_summary_provider,
    register_ai_resource_provider,
    register_ai_tutor_provider,
)
from app.services.ai_curriculum_service import (
    ai_curriculum_service,
    get_ai_generation_status,
    schedule_ai_generation_job,
    session_factory_from_db,
    submit_ai_generation_job,
)

router = APIRouter(
    prefix="/internal/v1",
    tags=["internal-ai"],
    dependencies=[Depends(require_internal_service_auth)],
)


@router.post(
    "/generations",
    response_model=AIGenerationAcceptedResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def create_internal_generation(
    payload: AIGenerationRequest,
    idempotency_key: Optional[str] = Header(default=None, alias="Idempotency-Key"),
    db: AsyncSession = Depends(get_ai_db),
):
    """Queue an async AI curriculum capability job and immediately return 202 Accepted."""
    effective_key = (
        idempotency_key.strip()
        if idempotency_key and idempotency_key.strip()
        else f"{payload.capability_id}:{payload.roadmap_job_id or uuid.uuid4()}"
    )
    job, created = await submit_ai_generation_job(
        db,
        payload,
        idempotency_key=effective_key,
    )
    if created:
        schedule_ai_generation_job(
            job.id,
            session_factory=session_factory_from_db(db),
        )
    return AIGenerationAcceptedResponse(
        generation_id=job.id,
        status=AIGenerationStatus(job.status),
    )


@router.get(
    "/generations/{generation_id}",
    response_model=AIGenerationStatusResponse,
)
async def get_internal_generation_status(
    generation_id: str,
    db: AsyncSession = Depends(get_ai_db),
):
    """Bounded polling recovery endpoint for async AI generation jobs."""
    status_resp = await get_ai_generation_status(db, generation_id)
    if status_resp is None:
        raise HTTPException(status_code=404, detail="AI generation job not found")
    return status_resp


@router.post(
    "/tutor/turns",
    response_model=TutorTurnResponse,
)
async def run_internal_tutor_turn(
    payload: TutorTurnRequest,
    db: AsyncSession = Depends(get_ai_db),
):
    """Bounded synchronous internal endpoint for interactive tutor/assessment turns."""
    return await ai_curriculum_service.generate_tutor_turn(db, payload)


@router.post(
    "/resources/discover",
    response_model=ResourceDiscoveryResponse,
)
async def discover_internal_resources(
    payload: ResourceDiscoveryRequest,
):
    """SSRF-safe authoritative resource discovery endpoint."""
    return await ai_curriculum_service.discover_resources(payload)


@router.get(
    "/memories/{user_id}/summary",
    response_model=MemorySummaryResponse,
)
async def get_internal_memories_summary(
    user_id: str,
    limit: int = Query(default=12, ge=1, le=50),
    db: AsyncSession = Depends(get_ai_db),
):
    """Return active AI memory snippets for learner personalization."""
    return await ai_curriculum_service.get_memories_summary(
        db,
        user_id=user_id,
        limit=limit,
    )


async def _bridge_ai_memory_summary(
    db: AsyncSession,
    *,
    user_id: str,
    limit: int = 12,
) -> MemorySummaryResponse:
    return await ai_curriculum_service.get_memories_summary(db, user_id=user_id, limit=limit)


async def _bridge_ai_tutor_turn(
    db: AsyncSession,
    req: TutorTurnRequest,
) -> TutorTurnResponse:
    return await ai_curriculum_service.generate_tutor_turn(db, req)


async def _bridge_ai_resources(
    req: ResourceDiscoveryRequest,
) -> ResourceDiscoveryResponse:
    return await ai_curriculum_service.discover_resources(req)


async def _bridge_ai_generation_submit(
    db: AsyncSession,
    req: AIGenerationRequest,
    *,
    idempotency_key: str,
) -> AIGenerationAcceptedResponse:
    job, created = await submit_ai_generation_job(
        db,
        req,
        idempotency_key=idempotency_key,
    )
    if created:
        schedule_ai_generation_job(
            job.id,
            session_factory=session_factory_from_db(db),
        )
    return AIGenerationAcceptedResponse(
        generation_id=job.id,
        status=AIGenerationStatus(job.status),
    )


async def _bridge_ai_generation_status(
    db: AsyncSession,
    generation_id: str,
) -> Optional[AIGenerationStatusResponse]:
    return await get_ai_generation_status(db, generation_id)


register_ai_memory_summary_provider(_bridge_ai_memory_summary)
register_ai_tutor_provider(_bridge_ai_tutor_turn)
register_ai_resource_provider(_bridge_ai_resources)
register_ai_generation_submitter(_bridge_ai_generation_submit)
register_ai_generation_status_provider(_bridge_ai_generation_status)
