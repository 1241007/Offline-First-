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

from app.graphs import build_graph_config, run_learning_graph
from app.core.database import get_session_factory
from app.models import RoadmapGenerationJob, RoadmapAssessmentSession, Roadmap
from app.observability.langsmith_config import build_trace_metadata
from app.observability.metrics import record_roadmap_worker_status
from app.observability.tracing import safe_trace, safe_update_run
from app.repositories.roadmap_assessment_repository import RoadmapAssessmentRepository
from app.repositories.roadmap_repository import RoadmapRepository
from app.services.learner_context_assembler import LearnerContextAssembler

logger = logging.getLogger(__name__)

DEFAULT_LEASE_SECONDS = 60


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
        return self._session_factory or get_session_factory()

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
        )
        res = await db.execute(stmt)
        await db.commit()
        return int(res.rowcount or 0)

    async def claim_next_job(self, db: AsyncSession) -> Optional[str]:
        """
        Atomically claims the oldest QUEUED job or stale RUNNING job (lease expired)
        with attempt_count < max_attempts. Returns claimed job_id or None.
        """
        await self.fail_exhausted_stale_jobs(db)
        now = datetime.now(timezone.utc)
        lease_until = now + timedelta(seconds=self.lease_seconds)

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
            claim_stmt = (
                update(RoadmapGenerationJob)
                .where(
                    RoadmapGenerationJob.id == cand.id,
                    or_(
                        RoadmapGenerationJob.status == "QUEUED",
                        and_(
                            RoadmapGenerationJob.status == "RUNNING",
                            RoadmapGenerationJob.lease_expires_at < now,
                        ),
                    ),
                )
                .values(
                    status="RUNNING",
                    worker_id=self.worker_id,
                    lease_expires_at=lease_until,
                    heartbeat_at=now,
                    attempt_count=RoadmapGenerationJob.attempt_count + 1,
                    updated_at=now,
                )
            )
            res = await db.execute(claim_stmt)
            await db.commit()
            if (res.rowcount or 0) == 1:
                logger.info("Worker %s claimed generation job %s", self.worker_id, cand.id)
                return cand.id

        return None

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
            job = await db.get(RoadmapGenerationJob, job_id)
            if not job:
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

            user_id = job.user_id
            domain = getattr(session, "domain", None) or (session.collected_profile or {}).get("domain") or "Python"
            collected = dict(session.collected_profile or {})

            async def _checkpoint_cb(stage: str, cp_data: Dict[str, Any], pct: int, label: str) -> None:
                await self._update_checkpoint(
                    db=db,
                    job_id=job_id,
                    stage=stage,
                    checkpoint_data=cp_data,
                    progress_pct=pct,
                    stage_label=label,
                )

            try:
                goal = session.goal or f"Master {domain}"
                weekly_hours = float(session.weekly_hours or 6.0)

                async with safe_trace(
                    "EduNova AI Request",
                    run_type="chain",
                    inputs={
                        "job_id": job_id,
                        "session_id": job.session_id,
                        "domain": domain,
                        "goal": goal,
                        "use_ai": use_ai,
                    },
                    metadata=build_trace_metadata(
                        user_id=user_id,
                        surface="roadmap_generation",
                        extra={"job_id": job_id, "domain": domain},
                    ),
                ) as job_root:
                    await _checkpoint_cb(
                        "ANALYZING_CONTEXT",
                        dict(job.checkpoint_data or {}),
                        10,
                        "Analyzing learner history and skill evidence...",
                    )
                    learner_context = await LearnerContextAssembler(db).assemble_context(
                        user_id=user_id,
                        target_domain=domain,
                    )
                    starting_level = (
                        session.target_level
                        or learner_context.get("stated_level")
                        or "Beginner"
                    )
                    if starting_level not in (
                        "Beginner",
                        "Intermediate",
                        "Advanced",
                        "All Levels",
                    ):
                        starting_level = "Beginner"
                    graph_result = await run_learning_graph(
                        {
                            "domain": domain,
                            "goal": goal,
                            "starting_level": starting_level,
                            "weekly_hours": weekly_hours,
                            "learner_context": learner_context,
                            "collected_profile": collected,
                            "checkpoint_data": dict(job.checkpoint_data or {}),
                            "use_ai": use_ai,
                        },
                        config=build_graph_config(
                            {
                                "db": db,
                                "user_id": user_id,
                                "on_checkpoint": _checkpoint_cb,
                            }
                        ),
                    )
                    roadmap_struct = graph_result["roadmap_struct"]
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

                await _checkpoint_cb("FINALIZING", dict(job.checkpoint_data or {}), 95, "Persisting validated roadmap...")

                # Double-check inside transaction that another concurrent path didn't create a roadmap
                await db.refresh(session)
                if session.roadmap_id:
                    await self._mark_completed(db, job_id, session.roadmap_id)
                    return

                # Build summary items for RoadmapItem rows (non-duplicated phase overview)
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
                created_rm = await roadmap_repo.create_personalized_roadmap(
                    user_id=user_id,
                    title=roadmap_struct["title"],
                    slug=slug,
                    category=roadmap_struct.get("category", domain),
                    description=roadmap_struct["goal"],
                    level=starting_level,
                    duration=roadmap_struct.get("estimatedDuration", "8 weeks"),
                    icon="school",
                    accent_theme="primary",
                    structure=roadmap_struct,
                    items=items,
                )

                await session_repo.update_session(
                    session=session,
                    state="COMPLETED",
                    roadmap_id=created_rm.id,
                )
                await self._mark_completed(db, job_id, created_rm.id)

            except ValueError as val_err:
                msg = str(val_err)
                code = "CURRICULUM_COVERAGE_INSUFFICIENT" if "CURRICULUM_COVERAGE_INSUFFICIENT" in msg else "VALIDATION_FAILED"
                await self._mark_failed(db, job_id, code, msg, is_retryable=True)
            except Exception as exc:
                logger.error("Job %s failed unexpectedly: %s", job_id, exc, exc_info=True)
                await self._mark_failed(db, job_id, "GENERATION_ERROR", str(exc), is_retryable=True)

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
        )
        res = await db.execute(stmt)
        await db.commit()
        if (res.rowcount or 0) == 0:
            raise RuntimeError(f"Worker {self.worker_id} lost lease on job {job_id}")

    async def _mark_completed(self, db: AsyncSession, job_id: str, roadmap_id: str) -> None:
        now = datetime.now(timezone.utc)
        stmt = (
            update(RoadmapGenerationJob)
            .where(RoadmapGenerationJob.id == job_id)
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
        )
        await db.execute(stmt)
        await db.commit()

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
            .where(RoadmapGenerationJob.id == job_id)
            .values(
                status="FAILED",
                error_code=error_code[:64],
                error_message=error_message,
                is_retryable=is_retryable,
                worker_id=None,
                lease_expires_at=None,
                updated_at=now,
            )
        )
        await db.execute(stmt)
        await db.commit()


# Global worker singleton used by FastAPI lifespan and API notification
roadmap_job_worker = RoadmapJobWorker()


async def _main_cli() -> None:
    logging.basicConfig(level=logging.INFO)
    worker = RoadmapJobWorker()
    await worker.run_forever()


if __name__ == "__main__":
    asyncio.run(_main_cli())
