"""Framework-neutral DTOs for extracted Roadmap Worker execution & sweep contracts."""

from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, Field


class RoadmapJobExecuteRequest(BaseModel):
    job_id: str = Field(..., min_length=1, max_length=64)


class RoadmapJobExecuteResponse(BaseModel):
    job_id: str
    claimed: bool
    status: str
    roadmap_id: Optional[str] = None
    detail: Optional[str] = None


class RoadmapJobSweepRequest(BaseModel):
    limit: int = Field(default=10, ge=1, le=100)
    stale_waiting_seconds: float = Field(default=45.0, ge=5.0, le=3600.0)
    dispatch_only: Optional[bool] = None


class RoadmapJobSweepResponse(BaseModel):
    recovered_waiting: int
    failed_exhausted: int
    reclaimed_or_queued_triggered: int
    triggered_job_ids: List[str] = Field(default_factory=list)
    dispatch_mode: str = "inline"
