"""Boundary-clean trigger client for dispatching Roadmap Worker job execution."""

from __future__ import annotations

import logging
from typing import Optional
import uuid

import httpx

from app.core.cloud_tasks import enqueue_cloud_tasks_http_task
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


async def dispatch_roadmap_job_trigger(
    job_id: str,
    *,
    http_client: Optional[httpx.AsyncClient] = None,
) -> bool:
    """
    Trigger finite single-job execution on the Roadmap Worker service without
    requiring an in-process worker polling loop in extracted API services.

    Precedence:
    1. When `settings.roadmap_worker_internal_url` is set:
       - If `settings.cloud_tasks_enabled` or `settings.outbox_dispatch_mode == "cloud_tasks"`,
         enqueue an asynchronous Cloud Task via GCP Cloud Tasks v2 REST API so callers
         such as `POST /generate` never block synchronously on `/execute`.
       - Otherwise (`http` / direct trigger mode), POST directly to
         `/internal/v1/worker/roadmap-jobs/execute`.
    2. In monolith `inprocess` mode only, invoke the registered in-process notifier
       (`roadmap_job_worker.notify`) if registered by `app.main`.
    3. Transient delivery failures log a warning and return False while leaving
       the committed `QUEUED` DB row authoritative for `/internal/v1/worker/roadmap-jobs/sweep`.
    """
    worker_url = (settings.roadmap_worker_internal_url or "").strip().rstrip("/")
    use_cloud_tasks = bool(
        settings.cloud_tasks_enabled or settings.outbox_dispatch_mode == "cloud_tasks"
    )

    if worker_url:
        token = settings.get_internal_service_token()
        if not token:
            logger.warning(
                "Skipping remote roadmap worker trigger for job_id=%s: missing internal service token",
                job_id,
            )
            return False

        target_url = f"{worker_url}/internal/v1/worker/roadmap-jobs/execute"
        headers = {
            "X-Internal-Service-Token": token,
            "X-Correlation-ID": correlation_id_var.get() or str(uuid.uuid4()),
        }

        if use_cloud_tasks:
            queue_path = (settings.cloud_tasks_queue_path or "").strip()
            if not queue_path:
                logger.warning(
                    "Cloud Tasks dispatch enabled for job_id=%s without cloud_tasks_queue_path; "
                    "leaving job QUEUED for recovery sweep",
                    job_id,
                )
                return False
            try:
                if http_client is not None:
                    await enqueue_cloud_tasks_http_task(
                        queue_path=queue_path,
                        target_url=target_url,
                        payload={"job_id": job_id},
                        headers=headers,
                        http_client=http_client,
                    )
                else:
                    async with httpx.AsyncClient(
                        timeout=settings.cloud_tasks_timeout_seconds
                    ) as client:
                        await enqueue_cloud_tasks_http_task(
                            queue_path=queue_path,
                            target_url=target_url,
                            payload={"job_id": job_id},
                            headers=headers,
                            http_client=client,
                        )
                return True
            except Exception as exc:
                logger.warning(
                    "Transient failure enqueuing Cloud Task for roadmap job_id=%s "
                    "(job remains QUEUED for recovery sweep): %s",
                    job_id,
                    exc,
                )
                return False

        try:
            if http_client is not None:
                resp = await http_client.post(
                    target_url,
                    json={"job_id": job_id},
                    headers=headers,
                )
                resp.raise_for_status()
            else:
                async with httpx.AsyncClient(
                    timeout=settings.internal_http_timeout_seconds
                ) as client:
                    resp = await client.post(
                        target_url,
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
