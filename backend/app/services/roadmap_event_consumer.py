"""Idempotent Roadmap domain inbox consumer and account status enforcement (Phase 4)."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import status
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.contracts.events import (
    AIGenerationCompletedPayload,
    AIGenerationFailedPayload,
    EventType,
    IdentityUserDeletedPayload,
    IdentityUserDisabledPayload,
)
from app.core.errors import ACCOUNT_DISABLED, AuthException
from app.core.outbox import (
    claim_inbox_event,
    has_inbox_event_for_aggregate,
    register_domain_event_handler,
)
from app.models.roadmap import Roadmap, RoadmapItem, UserSavedRoadmap
from app.models.roadmap_assessment import RoadmapAssessmentSession
from app.models.roadmap_generation_job import RoadmapGenerationJob

logger = logging.getLogger(__name__)


async def ensure_roadmap_account_active(db: AsyncSession, user_id: str) -> None:
    """Reject requests for users disabled or deleted in Roadmap's inbox tombstones."""
    if await has_inbox_event_for_aggregate(
        db,
        aggregate_id=user_id,
        event_type=EventType.IDENTITY_USER_DELETED.value,
    ) or await has_inbox_event_for_aggregate(
        db,
        aggregate_id=user_id,
        event_type=EventType.IDENTITY_USER_DISABLED.value,
    ):
        raise AuthException(
            status_code=status.HTTP_403_FORBIDDEN,
            code=ACCOUNT_DISABLED,
            message="User account is inactive",
        )


async def _find_target_roadmap_job(
    db: AsyncSession,
    *,
    roadmap_job_id: Optional[str],
    generation_id: str,
) -> Optional[RoadmapGenerationJob]:
    if roadmap_job_id:
        job = await db.get(RoadmapGenerationJob, roadmap_job_id)
        if job is not None:
            return job
    waiting_jobs = list(
        (
            await db.execute(
                select(RoadmapGenerationJob).where(
                    RoadmapGenerationJob.status == "WAITING_FOR_AI"
                )
            )
        )
        .scalars()
        .all()
    )
    for cand in waiting_jobs:
        cp = cand.checkpoint_data if isinstance(cand.checkpoint_data, dict) else {}
        if cp.get("ai_generation_id") == generation_id:
            return cand
    return None


async def handle_roadmap_event(
    db: AsyncSession,
    envelope_dict: Dict[str, Any],
) -> bool:
    """
    Process incoming AI/Auth/Learning events idempotently inside the Roadmap DB.
    Returns True if newly processed, False if duplicate event_id.
    """
    claimed = await claim_inbox_event(db, envelope_dict)
    if not claimed:
        return False

    event_type = str(envelope_dict.get("event_type") or "")
    payload = envelope_dict.get("payload") or {}
    now_utc = datetime.now(timezone.utc)
    trigger_job_id: Optional[str] = None

    if event_type == EventType.AI_GENERATION_COMPLETED.value:
        data = AIGenerationCompletedPayload.model_validate(payload)
        job = await _find_target_roadmap_job(
            db,
            roadmap_job_id=data.roadmap_job_id,
            generation_id=data.generation_id,
        )
        if job is not None and job.status not in ("COMPLETED", "CANCELLED"):
            cp = dict(job.checkpoint_data or {})
            cp["ai_generation_id"] = data.generation_id
            cp["ai_status"] = "COMPLETED"
            cp["ai_capability_id"] = data.capability_id
            cp["ai_result"] = dict(data.result or {})
            if isinstance((data.result or {}).get("blueprint"), dict):
                cp["ai_candidate"] = dict(data.result["blueprint"])
            elif isinstance(data.result, dict) and data.result.get("nodes"):
                cp["ai_candidate"] = dict(data.result)
            cp.pop("ai_error", None)
            job.checkpoint_data = cp
            if job.status in ("WAITING_FOR_AI", "QUEUED"):
                job.status = "QUEUED"
                job.stage = "AI_READY"
                job.stage_label = "AI curriculum candidate ready; validating and finalizing..."
                job.progress_pct = max(int(job.progress_pct or 0), 70)
                job.worker_id = None
                job.lease_expires_at = None
            job.updated_at = now_utc
            trigger_job_id = job.id

    elif event_type == EventType.AI_GENERATION_FAILED.value:
        data = AIGenerationFailedPayload.model_validate(payload)
        job = await _find_target_roadmap_job(
            db,
            roadmap_job_id=data.roadmap_job_id,
            generation_id=data.generation_id,
        )
        if job is not None and job.status not in ("COMPLETED", "CANCELLED"):
            cp = dict(job.checkpoint_data or {})
            cp["ai_generation_id"] = data.generation_id
            cp["ai_status"] = "FAILED"
            cp["ai_error"] = {
                "error_code": data.error_code,
                "error_message": data.error_message,
                "is_retryable": data.is_retryable,
            }
            job.checkpoint_data = cp
            if job.status in ("WAITING_FOR_AI", "QUEUED"):
                job.status = "QUEUED"
                job.stage = "FALLBACK_COMPOSING"
                job.stage_label = "Switching to curated offline curriculum modules..."
                job.progress_pct = max(int(job.progress_pct or 0), 65)
                job.worker_id = None
                job.lease_expires_at = None
            job.updated_at = now_utc
            trigger_job_id = job.id

    elif event_type == EventType.IDENTITY_USER_DISABLED.value:
        IdentityUserDisabledPayload.model_validate(payload)
        # Active-account enforcement checks the persisted IDENTITY_USER_DISABLED tombstone.

    elif event_type == EventType.IDENTITY_USER_DELETED.value:
        data = IdentityUserDeletedPayload.model_validate(payload)
        user_roadmap_ids = list(
            (
                await db.execute(
                    select(Roadmap.id).where(
                        Roadmap.user_id == data.user_id,
                        Roadmap.is_system == False,  # noqa: E712
                    )
                )
            )
            .scalars()
            .all()
        )
        await db.execute(
            delete(RoadmapGenerationJob).where(
                RoadmapGenerationJob.user_id == data.user_id
            )
        )
        await db.execute(
            delete(RoadmapAssessmentSession).where(
                RoadmapAssessmentSession.user_id == data.user_id
            )
        )
        await db.execute(
            delete(UserSavedRoadmap).where(UserSavedRoadmap.user_id == data.user_id)
        )
        if user_roadmap_ids:
            await db.execute(
                delete(UserSavedRoadmap).where(
                    UserSavedRoadmap.roadmap_id.in_(user_roadmap_ids)
                )
            )
            await db.execute(
                delete(RoadmapItem).where(RoadmapItem.roadmap_id.in_(user_roadmap_ids))
            )
            await db.execute(
                delete(Roadmap).where(Roadmap.id.in_(user_roadmap_ids))
            )

    elif event_type == EventType.LEARNING_PROGRESS_UPDATED.value:
        # Roadmap refreshes learner context on session/generation boundaries; acknowledge idempotently.
        logger.debug("Roadmap inbox acknowledged LEARNING_PROGRESS_UPDATED")

    await db.commit()
    if trigger_job_id:
        try:
            from app.services.roadmap_worker_dispatcher import dispatch_roadmap_job_trigger

            await dispatch_roadmap_job_trigger(trigger_job_id)
        except Exception:
            pass

    logger.info(
        "Processed Roadmap inbox event: type=%s event_id=%s",
        event_type,
        envelope_dict.get("event_id") or str(uuid.uuid4()),
    )
    return True


register_domain_event_handler("roadmap", handle_roadmap_event)
