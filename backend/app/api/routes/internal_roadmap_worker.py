"""Service-authenticated finite execution and sweep endpoints for the extracted Roadmap Worker."""

from __future__ import annotations

import contextlib

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from app.contracts.internal_worker import (
    RoadmapJobExecuteRequest,
    RoadmapJobExecuteResponse,
    RoadmapJobSweepRequest,
    RoadmapJobSweepResponse,
)
from app.core.config import settings
from app.core.database import (
    get_db,
    get_domain_session_factory,
    get_roadmap_db,
    open_domain_or_override_session,
)
from app.core.deps import require_internal_service_auth
from app.services.roadmap_job_worker import RoadmapJobWorker

router = APIRouter(
    prefix="/internal/v1/worker/roadmap-jobs",
    tags=["internal-roadmap-worker"],
    dependencies=[Depends(require_internal_service_auth)],
)


def _resolve_worker_session_factory(request: Request):
    overrides = getattr(request.app, "dependency_overrides", {}) or {}
    if overrides.get(get_roadmap_db) is not None or overrides.get(get_db) is not None:

        @contextlib.asynccontextmanager
        async def _override_factory():
            async with open_domain_or_override_session(request, "roadmap") as sess:
                yield sess

        return _override_factory

    return get_domain_session_factory("roadmap")


@router.post("/execute", response_model=RoadmapJobExecuteResponse)
async def execute_roadmap_job_endpoint(
    payload: RoadmapJobExecuteRequest,
    request: Request,
):
    """
    Claim (atomically) and execute a single roadmap generation job.
    When `ROADMAP_WORKER_ASYNC_EXECUTE` is enabled (e.g. Render), newly claimed jobs
    return `202 Accepted` immediately while execution continues asynchronously.
    """
    worker = RoadmapJobWorker(session_factory=_resolve_worker_session_factory(request))
    if settings.roadmap_worker_async_execute:
        result = await worker.schedule_job_by_id(payload.job_id)
        if result.get("claimed"):
            return JSONResponse(
                status_code=202,
                content=RoadmapJobExecuteResponse(**result).model_dump(),
            )
        return RoadmapJobExecuteResponse(**result)

    result = await worker.process_job_by_id(payload.job_id)
    return RoadmapJobExecuteResponse(**result)


@router.post("/sweep", response_model=RoadmapJobSweepResponse)
async def sweep_roadmap_jobs_endpoint(
    request: Request,
    payload: RoadmapJobSweepRequest = RoadmapJobSweepRequest(),
):
    """Finite recovery sweep for stale WAITING_FOR_AI, expired RUNNING leases, and missed QUEUED jobs."""
    worker = RoadmapJobWorker(session_factory=_resolve_worker_session_factory(request))
    result = await worker.sweep_recovery(
        limit=payload.limit,
        stale_waiting_seconds=payload.stale_waiting_seconds,
        dispatch_only=payload.dispatch_only,
    )
    return RoadmapJobSweepResponse(**result)
