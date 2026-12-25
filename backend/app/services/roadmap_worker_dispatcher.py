"""Boundary-clean trigger client for dispatching Roadmap Worker job execution."""

from __future__ import annotations

import logging
import uuid

import httpx

from app.core.config import settings
from app.core.internal_bridges import get_roadmap_job_notifier
from app.middleware.correlation import correlation_id_var

logger = logging.getLogger(__name__)


def _is_extracted_worker_mode() -> bool:
    return bool(
        settings.roadmap_worker_internal_url
        or settings.service_domain
        or settings.roadmap_database_url
        or settings.outbox_dispatch_mode in ("http", "cloud_tasks")
        or settings.cloud_tasks_enabled
    )


async def dispatch_roadmap_job_trigger(job_id: str) -> bool:
    """
    Trigger finite single-job execution on the Roadmap Worker service without
    requiring an in-process worker polling loop in extracted API services.

    Precedence:
    1. If `settings.roadmap_worker_internal_url` is set, send an authenticated HTTP
       POST to `/internal/v1/worker/roadmap-jobs/execute` (compatible with direct
       internal Cloud Run invocations and Cloud Tasks HTTP target delivery).
    2. In monolith `inprocess` mode only, call the registered in-process notifier
       (`roadmap_job_worker.notify`) if registered by `app.main`.
    3. Transient delivery failures log a warning and return False while leaving
       the committed `QUEUED` DB row authoritative for the bounded sweep endpoint.
    """
    worker_url = (settings.roadmap_worker_internal_url or "").strip().rstrip("/")
    if worker_url:
        token = settings.get_internal_service_token()
        if not token:
            logger.warning(
                "Skipping remote roadmap worker trigger for job_id=%s: missing internal service token",
                job_id,
            )
            return False

        headers = {
            "X-Internal-Service-Token": token,
            "X-Correlation-ID": correlation_id_var.get() or str(uuid.uuid4()),
        }
        if settings.cloud_tasks_enabled and settings.cloud_tasks_queue_path:
            headers["X-CloudTasks-QueueName"] = str(settings.cloud_tasks_queue_path)

        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.post(
                    f"{worker_url}/internal/v1/worker/roadmap-jobs/execute",
                    json={"job_id": job_id},
                    headers=headers,
                )
                resp.raise_for_status()
            return True
        except Exception as exc:
            logger.warning(
                "Transient failure dispatching roadmap worker trigger for job_id=%s "
                "(job remains QUEUED for recovery sweep): %s",
                job_id,
                exc,
            )
            return False

    if _is_extracted_worker_mode():
        logger.debug(
            "Roadmap worker internal URL unset in extracted mode for job_id=%s; "
            "leaving committed QUEUED job for bounded worker sweep",
            job_id,
        )
        return False

    notifier = get_roadmap_job_notifier()
    if notifier is not None:
        notifier()
        return True

    return False
