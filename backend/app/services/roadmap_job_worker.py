"""Durable Database-Backed Worker for Resumable Personalized Roadmap Generation"""

import asyncio
import logging
import os
import socket
import uuid
from datetime import datetime, timedelta, timezone
from typing import Optional, Dict, Any

from sqlalchemy import select, update, and_, or_
from sqlalchemy.ext.asyncio import AsyncSession

from app.contracts.internal_ai import AIGenerationRequest, AIGenerationStatus
from app.core.config import settings
from app.core.database import get_domain_session_factory
from app.core.errors import AuthException
from app.core.graph_config import build_graph_config
from app.graphs.learning_graph import run_learning_graph
from app.models import RoadmapGenerationJob, RoadmapAssessmentSession, Roadmap, RoadmapItem
from app.observability.langsmith_config import build_trace_metadata
from app.observability.metrics import (
    record_roadmap_worker_status,
    register_roadmap_worker_status_provider,
)
from app.observability.tracing import safe_trace, safe_update_run
from app.repositories.roadmap_assessment_repository import RoadmapAssessmentRepository
from app.repositories.roadmap_repository import RoadmapRepository
from app.services.curriculum_coverage_evaluator import classify_objective_scope
from app.services.roadmap_event_consumer import ensure_roadmap_account_active
from app.services.roadmap_internal_clients import (
    poll_internal_ai_generation_status,
    submit_internal_ai_generation,
)

logger = logging.getLogger(__name__)

DEFAULT_LEASE_SECONDS = 60
_PENDING_WORKER_TASKS: set[asyncio.Task[Any]] = set()


async def drain_roadmap_worker_tasks() -> None:
    """Await all background tasks spawned by async roadmap worker execution."""
    while _PENDING_WORKER_TASKS:
        pending = list(_PENDING_WORKER_TASKS)
        await asyncio.gather(*pending, return_exceptions=True)


class LeaseLostError(RuntimeError):
    """Raised when a worker loses its fenced lease on a generation job."""


def _is_lease_active(lease_expires_at: Optional[datetime], now: datetime) -> bool:
    if lease_expires_at is None:
        return False
    exp = lease_expires_at if lease_expires_at.tzinfo else lease_expires_at.replace(tzinfo=timezone.utc)
    return exp > now


class RoadmapJobWorker:
    """
    Durable DB-backed job executor with:
      - Atomic job claiming & worker leases
      - Heartbeats & stale-running-job detection/reclamation
      - Resumable checkpoint recovery across worker restarts
      - Idempotent roadmap finalization (never duplicates roadmaps)
    """

    def __init__(
        self,
        worker_id: Optional[str] = None,
        lease_seconds: int = DEFAULT_LEASE_SECONDS,
        poll_interval_seconds: float = 1.0,
        session_factory=None,
    ):
        self.worker_id = worker_id or f"worker-{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self.lease_seconds = lease_seconds
        self.poll_interval_seconds = poll_interval_seconds
        self._session_factory = session_factory
        self._wakeup_event = asyncio.Event()
        self._stop_event = asyncio.Event()
        self._task: Optional[asyncio.Task] = None

    def _get_factory(self):
        return self._session_factory or get_domain_session_factory("roadmap")

    def notify(self) -> None:
        """Wakes up the background worker immediately when a job is queued."""
        self._wakeup_event.set()

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop_event.clear()
            self._task = asyncio.create_task(self.run_forever(), name=f"roadmap-job-worker-{self.worker_id}")
            record_roadmap_worker_status(True)
            logger.info("Started durable RoadmapJobWorker (%s)", self.worker_id)

    async def stop(self) -> None:
        self._stop_event.set()
        self._wakeup_event.set()
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        record_roadmap_worker_status(False)
        logger.info("Stopped RoadmapJobWorker (%s)", self.worker_id)

    async def run_forever(self) -> None:
        while not self._stop_event.is_set():
            try:
                processed = await self.process_next_available_job()
                if processed:
                    continue
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.error("Error in RoadmapJobWorker loop: %s", exc, exc_info=True)

            self._wakeup_event.clear()
            try:
                await asyncio.wait_for(self._wakeup_event.wait(), timeout=self.poll_interval_seconds)
            except asyncio.TimeoutError:
                pass

    async def fail_exhausted_stale_jobs(self, db: AsyncSession) -> int:
        """Marks expired RUNNING jobs that exhausted max_attempts as FAILED (retryable)."""
        now = datetime.now(timezone.utc)
        stmt = (
            update(RoadmapGenerationJob)
            .where(
                RoadmapGenerationJob.status == "RUNNING",
                RoadmapGenerationJob.lease_expires_at < now,
                RoadmapGenerationJob.attempt_count >= RoadmapGenerationJob.max_attempts,
            )
            .values(
                status="FAILED",
                error_code="WORKER_LEASE_EXPIRED",
                error_message="Generation worker interrupted repeatedly; click retry to resume from last checkpoint.",
                is_retryable=True,
                worker_id=None,
                lease_expires_at=None,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        res = await db.execute(stmt)
        await db.commit()
        return int(res.rowcount or 0)

    async def recover_stale_waiting_jobs(
        self, db: AsyncSession, *, stale_seconds: float = 45.0
    ) -> int:
        """Bounded recovery via GET /internal/v1/generations/{id} when WAITING_FOR_AI stalls."""
        now = datetime.now(timezone.utc)
        cutoff = now - timedelta(seconds=stale_seconds)
        waiting_rows = list(
            (
                await db.execute(
                    select(RoadmapGenerationJob)
                    .where(
                        RoadmapGenerationJob.status == "WAITING_FOR_AI",
                        RoadmapGenerationJob.updated_at < cutoff,
                    )
                    .limit(5)
                )
            )
            .scalars()
            .all()
        )
        recovered = 0
        for job in waiting_rows:
            cp = dict(job.checkpoint_data or {})
            gen_id = cp.get("ai_generation_id")
            status_resp = (
                await poll_internal_ai_generation_status(db, str(gen_id))
                if gen_id
                else None
            )
            if status_resp is not None and status_resp.status == AIGenerationStatus.COMPLETED:
                res = dict(status_resp.result or {})
                cp["ai_status"] = "COMPLETED"
                cp["ai_result"] = res
                if isinstance(res.get("blueprint"), dict):
                    cp["ai_candidate"] = dict(res["blueprint"])
                elif res.get("nodes"):
                    cp["ai_candidate"] = dict(res)
                cp.pop("ai_error", None)
                job.checkpoint_data = cp
                job.status = "QUEUED"
                job.stage = "AI_READY"
                job.stage_label = "Recovered AI curriculum candidate; validating..."
                job.progress_pct = max(int(job.progress_pct or 0), 70)
                job.worker_id = None
                job.lease_expires_at = None
                job.updated_at = now
                recovered += 1
            elif status_resp is not None and status_resp.status in (
                AIGenerationStatus.FAILED,
                AIGenerationStatus.CANCELLED,
            ):
                cp["ai_status"] = status_resp.status.value
                cp["ai_error"] = {
                    "error_code": status_resp.error_code or "AI_FAILED",
                    "error_message": status_resp.error_message or "AI generation failed",
                }
                job.checkpoint_data = cp
                job.status = "QUEUED"
                job.stage = "FALLBACK_COMPOSING"
                job.stage_label = "Switching to curated offline curriculum modules..."
                job.progress_pct = max(int(job.progress_pct or 0), 65)
                job.worker_id = None
                job.lease_expires_at = None
                job.updated_at = now
                recovered += 1
            else:
                upd = (
                    job.updated_at
                    if (job.updated_at is None or job.updated_at.tzinfo)
                    else job.updated_at.replace(tzinfo=timezone.utc)
                )
                if upd is not None and upd < now - timedelta(seconds=stale_seconds * 4):
                    cp["ai_status"] = "TIMEOUT"
                    cp["ai_error"] = {"error_code": "AI_POLL_TIMEOUT"}
                    job.checkpoint_data = cp
                    job.status = "QUEUED"
                    job.stage = "FALLBACK_COMPOSING"
                    job.stage_label = "AI request timed out; switching to curated curriculum..."
                    job.progress_pct = max(int(job.progress_pct or 0), 65)
                    job.worker_id = None
                    job.lease_expires_at = None
                    job.updated_at = now
                    recovered += 1
        if recovered:
            await db.commit()
        return recovered

    async def _atomic_claim_job_row(
        self,
        db: AsyncSession,
        job_id: str,
        *,
        now: Optional[datetime] = None,
    ) -> bool:
        """Atomically claim `job_id` when QUEUED or expired-RUNNING with remaining attempts."""
        claim_now = now or datetime.now(timezone.utc)
        lease_until = claim_now + timedelta(seconds=self.lease_seconds)
        claim_stmt = (
            update(RoadmapGenerationJob)
            .where(
                RoadmapGenerationJob.id == job_id,
                or_(
                    RoadmapGenerationJob.status == "QUEUED",
                    and_(
                        RoadmapGenerationJob.status == "RUNNING",
                        RoadmapGenerationJob.lease_expires_at < claim_now,
                    ),
                ),
                RoadmapGenerationJob.attempt_count < RoadmapGenerationJob.max_attempts,
            )
            .values(
                status="RUNNING",
                worker_id=self.worker_id,
                lease_expires_at=lease_until,
                heartbeat_at=claim_now,
                attempt_count=RoadmapGenerationJob.attempt_count + 1,
                updated_at=claim_now,
            )
            .execution_options(synchronize_session=False)
        )
        res = await db.execute(claim_stmt)
        await db.commit()
        if (res.rowcount or 0) == 1:
            logger.info("Worker %s claimed generation job %s", self.worker_id, job_id)
            return True
        return False

    async def claim_job_by_id(self, db: AsyncSession, job_id: str) -> bool:
        """
        Atomically claim a specific generation job by ID (targeted Cloud Task / HTTP trigger).
        Never clobbers active leases or re-runs terminal/waiting jobs.
        """
        now = datetime.now(timezone.utc)
        exhausted_stmt = (
            update(RoadmapGenerationJob)
            .where(
                RoadmapGenerationJob.id == job_id,
                RoadmapGenerationJob.status == "RUNNING",
                RoadmapGenerationJob.lease_expires_at < now,
                RoadmapGenerationJob.attempt_count >= RoadmapGenerationJob.max_attempts,
            )
            .values(
                status="FAILED",
                error_code="WORKER_LEASE_EXPIRED",
                error_message="Generation worker interrupted repeatedly; click retry to resume from last checkpoint.",
                is_retryable=True,
                worker_id=None,
                lease_expires_at=None,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        ex_res = await db.execute(exhausted_stmt)
        if (ex_res.rowcount or 0) > 0:
            await db.commit()
            return False

        return await self._atomic_claim_job_row(db, job_id, now=now)

    async def claim_next_job(self, db: AsyncSession) -> Optional[str]:
        """
        Atomically claims the oldest QUEUED job or stale RUNNING job (lease expired)
        with attempt_count < max_attempts. Returns claimed job_id or None.
        """
        await self.recover_stale_waiting_jobs(db)
        await self.fail_exhausted_stale_jobs(db)
        now = datetime.now(timezone.utc)

        candidate_q = (
            select(RoadmapGenerationJob)
            .where(
                or_(
                    RoadmapGenerationJob.status == "QUEUED",
                    and_(
                        RoadmapGenerationJob.status == "RUNNING",
                        RoadmapGenerationJob.lease_expires_at < now,
                    ),
                ),
                RoadmapGenerationJob.attempt_count < RoadmapGenerationJob.max_attempts,
            )
            .order_by(RoadmapGenerationJob.created_at.asc())
            .limit(5)
        )
        candidates = list((await db.execute(candidate_q)).scalars().all())

        for cand in candidates:
            if await self._atomic_claim_job_row(db, cand.id, now=now):
                return cand.id

        return None

    async def process_job_by_id(
        self, job_id: str, *, use_ai: bool = True
    ) -> Dict[str, Any]:
        """Claim a single job by ID and execute it cleanly to checkpoint/completion."""
        factory = self._get_factory()
        async with factory() as db:
            claimed = await self.claim_job_by_id(db, job_id)
            if not claimed:
                row = (
                    await db.execute(
                        select(RoadmapGenerationJob).where(
                            RoadmapGenerationJob.id == job_id
                        )
                    )
                ).scalar_one_or_none()
                if row is None:
                    return {
                        "job_id": job_id,
                        "claimed": False,
                        "status": "NOT_FOUND",
                        "roadmap_id": None,
                        "detail": "Generation job not found",
                    }
                status_val = (
                    "ALREADY_RUNNING" if row.status == "RUNNING" else row.status
                )
                return {
                    "job_id": job_id,
                    "claimed": False,
                    "status": status_val,
                    "roadmap_id": row.roadmap_id,
                    "detail": (
                        f"Active lease held by {row.worker_id}"
                        if row.status == "RUNNING"
                        else f"Job in status {row.status}"
                    ),
                }

        await self.execute_job(job_id, use_ai=use_ai)

        async with factory() as read_db:
            final_row = (
                await read_db.execute(
                    select(RoadmapGenerationJob)
                    .where(RoadmapGenerationJob.id == job_id)
                    .execution_options(populate_existing=True)
                )
            ).scalar_one_or_none()
            if final_row is None:
                return {
                    "job_id": job_id,
                    "claimed": True,
                    "status": "NOT_FOUND",
                    "roadmap_id": None,
                    "detail": None,
                }
            return {
                "job_id": job_id,
                "claimed": True,
                "status": final_row.status,
                "roadmap_id": final_row.roadmap_id,
                "detail": final_row.error_code,
            }

    async def schedule_job_by_id(
        self, job_id: str, *, use_ai: bool = True
    ) -> Dict[str, Any]:
        """Claim a job atomically and run execution asynchronously in the background."""
        factory = self._get_factory()
        async with factory() as db:
            claimed = await self.claim_job_by_id(db, job_id)
            if not claimed:
                row = (
                    await db.execute(
                        select(RoadmapGenerationJob).where(
                            RoadmapGenerationJob.id == job_id
                        )
                    )
                ).scalar_one_or_none()
                if row is None:
                    return {
                        "job_id": job_id,
                        "claimed": False,
                        "status": "NOT_FOUND",
                        "roadmap_id": None,
                        "detail": "Generation job not found",
                    }
                status_val = (
                    "ALREADY_RUNNING" if row.status == "RUNNING" else row.status
                )
                return {
                    "job_id": job_id,
                    "claimed": False,
                    "status": status_val,
                    "roadmap_id": row.roadmap_id,
                    "detail": (
                        f"Active lease held by {row.worker_id}"
                        if row.status == "RUNNING"
                        else f"Job in status {row.status}"
                    ),
                }

        async def _runner() -> None:
            try:
                await self.execute_job(job_id, use_ai=use_ai)
            except Exception as exc:
                logger.exception("Async roadmap job execution failed for job_id=%s: %s", job_id, exc)

        task = asyncio.create_task(_runner())
        _PENDING_WORKER_TASKS.add(task)
        task.add_done_callback(_PENDING_WORKER_TASKS.discard)
        return {
            "job_id": job_id,
            "claimed": True,
            "status": "RUNNING",
            "roadmap_id": None,
            "detail": "ASYNCHRONOUSLY_SCHEDULED",
        }

    async def sweep_recovery(
        self,
        *,
        limit: int = 10,
        stale_waiting_seconds: float = 45.0,
        use_ai: bool = True,
        dispatch_only: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """
        Bounded recovery sweep for WAITING_FOR_AI, expired RUNNING leases, and missed QUEUED jobs.
        When `dispatch_only=True` (or automatic Cloud Tasks / async worker mode), enqueues triggers
        asynchronously without blocking the sweep request synchronously on job execution.
        """
        factory = self._get_factory()
        now = datetime.now(timezone.utc)
        async with factory() as db:
            recovered_waiting = await self.recover_stale_waiting_jobs(
                db, stale_seconds=stale_waiting_seconds
            )
            failed_exhausted = await self.fail_exhausted_stale_jobs(db)
            candidate_q = (
                select(RoadmapGenerationJob.id)
                .where(
                    or_(
                        RoadmapGenerationJob.status == "QUEUED",
                        and_(
                            RoadmapGenerationJob.status == "RUNNING",
                            RoadmapGenerationJob.lease_expires_at < now,
                        ),
                    ),
                    RoadmapGenerationJob.attempt_count < RoadmapGenerationJob.max_attempts,
                )
                .order_by(RoadmapGenerationJob.created_at.asc())
                .limit(limit)
            )
            candidate_ids = list((await db.execute(candidate_q)).scalars().all())

        use_cloud_tasks = bool(
            settings.cloud_tasks_enabled
            and settings.cloud_tasks_queue_path
            and settings.roadmap_worker_internal_url
        )
        use_async_http = bool(
            settings.roadmap_worker_async_execute
            and settings.roadmap_worker_internal_url
        )
        should_dispatch_only = (
            bool(dispatch_only)
            if dispatch_only is not None
            else (use_cloud_tasks or use_async_http)
        )

        triggered_ids: list[str] = []
        if should_dispatch_only:
            from app.services.roadmap_worker_dispatcher import dispatch_roadmap_job_trigger

            for cand_id in candidate_ids:
                if await dispatch_roadmap_job_trigger(cand_id):
                    triggered_ids.append(cand_id)
            return {
                "recovered_waiting": recovered_waiting,
                "failed_exhausted": failed_exhausted,
                "reclaimed_or_queued_triggered": len(triggered_ids),
                "triggered_job_ids": triggered_ids,
                "dispatch_mode": "cloud_tasks" if use_cloud_tasks else "async_http",
            }

        if settings.roadmap_worker_async_execute:
            for cand_id in candidate_ids:
                res = await self.schedule_job_by_id(cand_id, use_ai=use_ai)
                if res.get("claimed"):
                    triggered_ids.append(cand_id)
            return {
                "recovered_waiting": recovered_waiting,
                "failed_exhausted": failed_exhausted,
                "reclaimed_or_queued_triggered": len(triggered_ids),
                "triggered_job_ids": triggered_ids,
                "dispatch_mode": "async_local",
            }

        for cand_id in candidate_ids:
            res = await self.process_job_by_id(cand_id, use_ai=use_ai)
            if res.get("claimed"):
                triggered_ids.append(cand_id)

        return {
            "recovered_waiting": recovered_waiting,
            "failed_exhausted": failed_exhausted,
            "reclaimed_or_queued_triggered": len(triggered_ids),
            "triggered_job_ids": triggered_ids,
            "dispatch_mode": "inline",
        }

    async def process_next_available_job(self, use_ai: bool = True) -> Optional[str]:
        factory = self._get_factory()
        async with factory() as db:
            job_id = await self.claim_next_job(db)
        if not job_id:
            return None
        await self.execute_job(job_id, use_ai=use_ai)
        return job_id

    async def execute_job(self, job_id: str, use_ai: bool = True) -> None:
        factory = self._get_factory()
        async with factory() as db:
            job_res = await db.execute(
                select(RoadmapGenerationJob)
                .where(RoadmapGenerationJob.id == job_id)
                .execution_options(populate_existing=True)
            )
            job = job_res.scalar_one_or_none()
            if not job:
                return
            if job.status == "WAITING_FOR_AI":
                return
            if job.status == "COMPLETED" and job.roadmap_id:
                return
            if job.worker_id and job.worker_id != self.worker_id:
                # Lost lease to another worker
                return
            if not job.worker_id:
                now = datetime.now(timezone.utc)
                lease_until = now + timedelta(seconds=self.lease_seconds)
                claim_stmt = (
                    update(RoadmapGenerationJob)
                    .where(
                        RoadmapGenerationJob.id == job_id,
                        or_(
                            RoadmapGenerationJob.worker_id.is_(None),
                            RoadmapGenerationJob.worker_id == self.worker_id,
                        ),
                    )
                    .values(
                        status="RUNNING",
                        worker_id=self.worker_id,
                        lease_expires_at=lease_until,
                        heartbeat_at=now,
                        attempt_count=(job.attempt_count or 0) + 1,
                        updated_at=now,
                    )
                    .execution_options(synchronize_session=False)
                )
                res = await db.execute(claim_stmt)
                await db.commit()
                if (res.rowcount or 0) == 0:
                    return
                await db.refresh(job)

            session_repo = RoadmapAssessmentRepository(db)
            roadmap_repo = RoadmapRepository(db)
            session = await session_repo.get_session_by_id(job.session_id, job.user_id)
            if not session:
                await self._mark_failed(
                    db, job_id, "SESSION_NOT_FOUND", "Assessment session not found.", is_retryable=False
                )
                return

            # Idempotency check: if session or job already has a persisted roadmap, complete cleanly
            existing_roadmap_id = job.roadmap_id or session.roadmap_id
            if existing_roadmap_id:
                existing_rm = await roadmap_repo.get_roadmap_by_id_and_user(existing_roadmap_id, job.user_id)
                if existing_rm and existing_rm.structure:
                    await self._mark_completed(db, job_id, existing_rm.id)
                    return

            # Validate immutable context_snapshot (schema_version == 1)
            snapshot = job.context_snapshot
            if not isinstance(snapshot, dict) or snapshot.get("schema_version") != 1:
                await self._mark_failed(
                    db,
                    job_id,
                    "INVALID_CONTEXT_SNAPSHOT",
                    "Job context_snapshot is missing or has an unsupported schema_version.",
                    is_retryable=False,
                )
                return

            user_id = str(snapshot.get("user_id") or job.user_id)
            try:
                await ensure_roadmap_account_active(db, user_id)
            except AuthException as auth_exc:
                await self._mark_failed(
                    db,
                    job_id,
                    auth_exc.code,
                    auth_exc.auth_message,
                    is_retryable=False,
                )
                return

            session_id = str(job.session_id)
            initial_checkpoint_data = dict(job.checkpoint_data or {})
            domain = str(snapshot.get("domain") or "Python")
            goal = str(snapshot.get("goal") or f"Master {domain}")
            weekly_hours = float(snapshot.get("weekly_hours") or 6.0)
            learner_context = dict(snapshot.get("learner_context") or {})
            collected = dict(snapshot.get("collected_profile") or {})
            edu_ctx = dict(snapshot.get("education_context") or {})
            if edu_ctx:
                collected["education_context"] = edu_ctx
                for k in ("app_mode", "education_mode", "board", "class_grade", "subject"):
                    if edu_ctx.get(k) is not None:
                        collected[k] = edu_ctx[k]

            starting_level = str(
                snapshot.get("target_level")
                or learner_context.get("stated_level")
                or "Beginner"
            )
            if starting_level not in ("Beginner", "Intermediate", "Advanced", "All Levels"):
                starting_level = "Beginner"

            has_ai_result = bool(
                initial_checkpoint_data.get("ai_candidate")
                or initial_checkpoint_data.get("ai_result")
                or initial_checkpoint_data.get("ai_error")
            )
            if (
                use_ai
                and not has_ai_result
                and (
                    settings.ai_service_internal_url
                    or settings.roadmap_database_url
                    or settings.service_domain
                )
            ):
                scope = classify_objective_scope(domain, goal)
                mastered_skills = [
                    m["skill"]
                    for m in (
                        learner_context.get("verified_topic_mastery", [])
                        + collected.get("assessment_demonstrated_skills", [])
                    )
                    if isinstance(m, dict)
                    and m.get("skill")
                    and float(m.get("confidence", 0.0)) >= 0.85
                    and not m.get("is_outdated", False)
                ] + list(collected.get("verified_mastery") or [])
                weak_skills = [
                    w["skill"]
                    for w in learner_context.get("weak_or_revision_skills", [])
                    if isinstance(w, dict) and w.get("skill")
                ] + list(collected.get("skill_gaps") or [])

                ai_req = AIGenerationRequest(
                    requester_service="roadmap",
                    requester_user_id=user_id,
                    roadmap_job_id=job_id,
                    capability_id="curriculum_full_compose",
                    payload={
                        "domain": domain,
                        "goal": goal,
                        "starting_level": starting_level,
                        "weekly_hours": weekly_hours,
                        "scope": scope,
                        "learner_context": learner_context,
                        "collected_profile": collected,
                        "mastered_skills": mastered_skills,
                        "weak_skills": weak_skills,
                    },
                )
                try:
                    accepted = await submit_internal_ai_generation(
                        db,
                        ai_req,
                        idempotency_key=f"roadmap-job:{job_id}:v1",
                    )
                except AuthException as auth_exc:
                    await self._mark_failed(
                        db,
                        job_id,
                        auth_exc.code,
                        auth_exc.auth_message,
                        is_retryable=False,
                    )
                    return

                if accepted is not None:
                    now_wait = datetime.now(timezone.utc)
                    cp_wait = dict(initial_checkpoint_data)
                    cp_wait["ai_generation_id"] = accepted.generation_id
                    cp_wait["ai_status"] = accepted.status.value
                    cp_wait["waiting_since"] = now_wait.isoformat()
                    wait_stmt = (
                        update(RoadmapGenerationJob)
                        .where(
                            RoadmapGenerationJob.id == job_id,
                            RoadmapGenerationJob.worker_id == self.worker_id,
                            RoadmapGenerationJob.status == "RUNNING",
                        )
                        .values(
                            status="WAITING_FOR_AI",
                            stage="WAITING_FOR_AI",
                            stage_label="Generating curriculum with AI service...",
                            progress_pct=max(int(job.progress_pct or 0), 30),
                            checkpoint_stage="WAITING_FOR_AI",
                            checkpoint_data=cp_wait,
                            worker_id=None,
                            lease_expires_at=None,
                            updated_at=now_wait,
                        )
                        .execution_options(synchronize_session=False)
                    )
                    await db.execute(wait_stmt)
                    await db.commit()
                    return

            effective_use_ai = bool(
                use_ai and not initial_checkpoint_data.get("ai_error")
            )

            async def _checkpoint_cb(stage: str, cp_data: Dict[str, Any], pct: int, label: str) -> None:
                await self._update_checkpoint(
                    db=db,
                    job_id=job_id,
                    stage=stage,
                    checkpoint_data=cp_data,
                    progress_pct=pct,
                    stage_label=label,
                )

            lease_lost_event = asyncio.Event()

            async def _run_generation() -> Dict[str, Any]:
                async with safe_trace(
                    "EduNova AI Request",
                    run_type="chain",
                    inputs={
                        "job_id": job_id,
                        "session_id": session_id,
                        "domain": domain,
                        "goal": goal,
                        "use_ai": effective_use_ai,
                    },
                    metadata=build_trace_metadata(
                        user_id=user_id,
                        surface="roadmap_generation",
                        extra={"job_id": job_id, "domain": domain},
                    ),
                ) as job_root:
                    await _checkpoint_cb(
                        "ANALYZING_CONTEXT",
                        dict(initial_checkpoint_data),
                        10,
                        "Analyzing learner history and skill evidence...",
                    )
                    graph_result = await run_learning_graph(
                        {
                            "domain": domain,
                            "goal": goal,
                            "starting_level": starting_level,
                            "weekly_hours": weekly_hours,
                            "learner_context": learner_context,
                            "collected_profile": collected,
                            "checkpoint_data": dict(initial_checkpoint_data),
                            "use_ai": effective_use_ai,
                        },
                        config=build_graph_config(
                            {
                                "db": db,
                                "user_id": user_id,
                                "on_checkpoint": _checkpoint_cb,
                            }
                        ),
                    )
                    trace_metadata = {
                        "publishable": bool(graph_result.get("publishable")),
                        "used_fallback": bool(graph_result.get("used_fallback")),
                        "repair_attempts": int(graph_result.get("repair_attempts") or 0),
                    }
                    safe_update_run(
                        job_root,
                        outputs=trace_metadata,
                        metadata=trace_metadata,
                        end=True,
                    )
                    return graph_result

            generation_task = asyncio.create_task(_run_generation())
            heartbeat_task = asyncio.create_task(
                self._heartbeat_loop(job_id, generation_task, lease_lost_event)
            )
            try:
                graph_result = await generation_task
                roadmap_struct = graph_result["roadmap_struct"]

                await _checkpoint_cb(
                    "FINALIZING",
                    dict(initial_checkpoint_data),
                    95,
                    "Persisting validated roadmap...",
                )

                await self._finalize_job_transactionally(
                    job_id=job_id,
                    user_id=user_id,
                    domain=domain,
                    starting_level=starting_level,
                    roadmap_struct=roadmap_struct,
                )

            except asyncio.CancelledError:
                if lease_lost_event.is_set():
                    logger.warning("Worker %s cancelled generation for job %s after losing lease", self.worker_id, job_id)
                    return
                raise
            except LeaseLostError:
                logger.warning("Worker %s lost lease during job %s; aborting cleanly", self.worker_id, job_id)
                return
            except ValueError as val_err:
                if lease_lost_event.is_set():
                    return
                msg = str(val_err)
                code = "CURRICULUM_COVERAGE_INSUFFICIENT" if "CURRICULUM_COVERAGE_INSUFFICIENT" in msg else "VALIDATION_FAILED"
                await self._mark_failed(db, job_id, code, msg, is_retryable=True)
            except Exception as exc:
                if lease_lost_event.is_set():
                    return
                logger.error("Job %s failed unexpectedly: %s", job_id, exc, exc_info=True)
                await self._mark_failed(db, job_id, "GENERATION_ERROR", str(exc), is_retryable=True)
            finally:
                if not heartbeat_task.done():
                    heartbeat_task.cancel()
                try:
                    await heartbeat_task
                except asyncio.CancelledError:
                    pass

    async def _heartbeat_loop(
        self,
        job_id: str,
        generation_task: asyncio.Task,
        lease_lost_event: asyncio.Event,
    ) -> None:
        interval = max(0.05, float(self.lease_seconds) / 3.0)
        factory = self._get_factory()
        try:
            while not generation_task.done():
                await asyncio.sleep(interval)
                if generation_task.done():
                    break
                now = datetime.now(timezone.utc)
                lease_until = now + timedelta(seconds=self.lease_seconds)
                async with factory() as hb_db:
                    stmt = (
                        update(RoadmapGenerationJob)
                        .where(
                            RoadmapGenerationJob.id == job_id,
                            RoadmapGenerationJob.worker_id == self.worker_id,
                            RoadmapGenerationJob.status == "RUNNING",
                            RoadmapGenerationJob.lease_expires_at > now,
                        )
                        .values(
                            heartbeat_at=now,
                            lease_expires_at=lease_until,
                            updated_at=now,
                        )
                        .execution_options(synchronize_session=False)
                    )
                    res = await hb_db.execute(stmt)
                    await hb_db.commit()
                if (res.rowcount or 0) == 0:
                    lease_lost_event.set()
                    if not generation_task.done():
                        generation_task.cancel()
                    return
        except asyncio.CancelledError:
            raise

    async def _finalize_job_transactionally(
        self,
        job_id: str,
        user_id: str,
        domain: str,
        starting_level: str,
        roadmap_struct: Dict[str, Any],
    ) -> Optional[str]:
        """
        Bounded single-transaction SELECT ... FOR UPDATE finalization.
        No LLM or network calls occur inside the lock.
        """
        factory = self._get_factory()
        now = datetime.now(timezone.utc)
        async with factory() as fin_db:
            try:
                locked_job = (
                    await fin_db.execute(
                        select(RoadmapGenerationJob)
                        .where(RoadmapGenerationJob.id == job_id)
                        .with_for_update()
                    )
                ).scalar_one_or_none()
                if (
                    not locked_job
                    or locked_job.status != "RUNNING"
                    or locked_job.worker_id != self.worker_id
                    or not _is_lease_active(locked_job.lease_expires_at, now)
                    or locked_job.roadmap_id is not None
                ):
                    await fin_db.rollback()
                    raise LeaseLostError(f"Worker {self.worker_id} lost lease before finalizing job {job_id}")

                locked_session = (
                    await fin_db.execute(
                        select(RoadmapAssessmentSession)
                        .where(RoadmapAssessmentSession.id == locked_job.session_id)
                        .with_for_update()
                    )
                ).scalar_one_or_none()

                if locked_session and locked_session.roadmap_id:
                    final_roadmap_id = locked_session.roadmap_id
                else:
                    nodes_by_id = {str(n["id"]): n for n in roadmap_struct.get("nodes", [])}
                    items = []
                    for phase in roadmap_struct.get("phases", []):
                        p_titles = [
                            nodes_by_id[nid]["title"]
                            for nid in (phase.get("nodeIds") or [])
                            if nid in nodes_by_id
                        ][:10]
                        items.append({
                            "title": phase["title"],
                            "description": phase.get("objective"),
                            "skills": p_titles,
                            "duration": f"{phase.get('durationWeeks', 2)} weeks",
                            "course_id": None,
                        })

                    slug = f"personalized-{uuid.uuid4().hex[:8]}"
                    created_rm = Roadmap(
                        user_id=user_id,
                        is_system=False,
                        title=roadmap_struct["title"],
                        slug=slug,
                        category=roadmap_struct.get("category", domain),
                        description=roadmap_struct["goal"],
                        level=starting_level,
                        duration=roadmap_struct.get("estimatedDuration", "8 weeks"),
                        icon="school",
                        accent_theme="primary",
                        structure=roadmap_struct,
                    )
                    fin_db.add(created_rm)
                    await fin_db.flush()

                    for idx, item_data in enumerate(items):
                        fin_db.add(
                            RoadmapItem(
                                roadmap_id=created_rm.id,
                                course_id=item_data.get("course_id"),
                                title=item_data["title"],
                                description=item_data.get("description"),
                                skills=item_data.get("skills", []),
                                duration=item_data.get("duration"),
                                display_order=idx + 1,
                            )
                        )
                    final_roadmap_id = created_rm.id

                    if locked_session:
                        locked_session.state = "COMPLETED"
                        locked_session.roadmap_id = final_roadmap_id
                        locked_session.updated_at = now

                locked_job.status = "COMPLETED"
                locked_job.stage = "FINALIZING"
                locked_job.stage_label = "Personalized roadmap ready"
                locked_job.progress_pct = 100
                locked_job.roadmap_id = final_roadmap_id
                locked_job.worker_id = None
                locked_job.lease_expires_at = None
                locked_job.error_code = None
                locked_job.error_message = None
                locked_job.updated_at = now

                await fin_db.commit()
                return final_roadmap_id
            except Exception:
                await fin_db.rollback()
                raise

    async def _update_checkpoint(
        self,
        db: AsyncSession,
        job_id: str,
        stage: str,
        checkpoint_data: Dict[str, Any],
        progress_pct: int,
        stage_label: str,
    ) -> None:
        now = datetime.now(timezone.utc)
        lease_until = now + timedelta(seconds=self.lease_seconds)
        stmt = (
            update(RoadmapGenerationJob)
            .where(
                RoadmapGenerationJob.id == job_id,
                RoadmapGenerationJob.worker_id == self.worker_id,
                RoadmapGenerationJob.status == "RUNNING",
                RoadmapGenerationJob.lease_expires_at > now,
            )
            .values(
                stage=stage,
                stage_label=stage_label[:255],
                progress_pct=min(99, max(0, progress_pct)),
                checkpoint_stage=stage,
                checkpoint_data=checkpoint_data,
                heartbeat_at=now,
                lease_expires_at=lease_until,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        res = await db.execute(stmt)
        await db.commit()
        db.expire_all()
        if (res.rowcount or 0) == 0:
            raise LeaseLostError(f"Worker {self.worker_id} lost lease on job {job_id}")

    async def _mark_completed(self, db: AsyncSession, job_id: str, roadmap_id: str) -> None:
        now = datetime.now(timezone.utc)
        stmt = (
            update(RoadmapGenerationJob)
            .where(
                RoadmapGenerationJob.id == job_id,
                RoadmapGenerationJob.worker_id == self.worker_id,
                RoadmapGenerationJob.status == "RUNNING",
                RoadmapGenerationJob.lease_expires_at > now,
            )
            .values(
                status="COMPLETED",
                stage="FINALIZING",
                stage_label="Personalized roadmap ready",
                progress_pct=100,
                roadmap_id=roadmap_id,
                worker_id=None,
                lease_expires_at=None,
                error_code=None,
                error_message=None,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        res = await db.execute(stmt)
        await db.commit()
        db.expire_all()
        if (res.rowcount or 0) == 0:
            raise LeaseLostError(f"Worker {self.worker_id} lost lease before _mark_completed on job {job_id}")

    async def _mark_failed(
        self,
        db: AsyncSession,
        job_id: str,
        error_code: str,
        error_message: str,
        is_retryable: bool = True,
    ) -> None:
        now = datetime.now(timezone.utc)
        stmt = (
            update(RoadmapGenerationJob)
            .where(
                RoadmapGenerationJob.id == job_id,
                RoadmapGenerationJob.worker_id == self.worker_id,
                RoadmapGenerationJob.status == "RUNNING",
                RoadmapGenerationJob.lease_expires_at > now,
            )
            .values(
                status="FAILED",
                error_code=error_code[:64],
                error_message=error_message,
                is_retryable=is_retryable,
                worker_id=None,
                lease_expires_at=None,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
        res = await db.execute(stmt)
        await db.commit()
        db.expire_all()
        if (res.rowcount or 0) == 0:
            logger.warning("Worker %s skipped _mark_failed on job %s: lease no longer owned", self.worker_id, job_id)


# Global worker singleton used by monolith FastAPI lifespan and worker status checks
roadmap_job_worker = RoadmapJobWorker()
register_roadmap_worker_status_provider(
    lambda: roadmap_job_worker._task is not None and not roadmap_job_worker._task.done()
)


async def _main_cli() -> None:
    logging.basicConfig(level=logging.INFO)
    worker = RoadmapJobWorker()
    await worker.run_forever()


if __name__ == "__main__":
    asyncio.run(_main_cli())
