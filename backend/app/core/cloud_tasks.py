"""Async GCP Cloud Tasks v2 REST API client via httpx with injectable token/client hooks."""

from __future__ import annotations

import base64
import inspect
import json
import re
from typing import Any, Awaitable, Callable, Dict, Optional

import httpx

from app.core.config import settings

CloudTasksTokenProvider = Callable[[], Awaitable[str] | str]
_CLOUD_TASKS_TOKEN_PROVIDER: Optional[CloudTasksTokenProvider] = None
_TASK_ID_RE = re.compile(r"[^A-Za-z0-9_-]")
_METADATA_TOKEN_URL = (
    "http://metadata.google.internal/computeMetadata/v1/"
    "instance/service-accounts/default/token"
)


def register_cloud_tasks_token_provider(
    provider: Optional[CloudTasksTokenProvider],
) -> None:
    """Register a custom OAuth access-token provider for Cloud Tasks REST calls."""
    global _CLOUD_TASKS_TOKEN_PROVIDER
    _CLOUD_TASKS_TOKEN_PROVIDER = provider


def get_cloud_tasks_token_provider() -> Optional[CloudTasksTokenProvider]:
    return _CLOUD_TASKS_TOKEN_PROVIDER


async def resolve_cloud_tasks_access_token(
    *,
    http_client: Optional[httpx.AsyncClient] = None,
) -> str:
    """Resolve a GCP OAuth access token for Cloud Tasks REST API requests."""
    if _CLOUD_TASKS_TOKEN_PROVIDER is not None:
        val = _CLOUD_TASKS_TOKEN_PROVIDER()
        if inspect.isawaitable(val):
            val = await val
        token = str(val or "").strip()
        if token:
            return token

    if settings.cloud_tasks_bearer_token and settings.cloud_tasks_bearer_token.strip():
        return settings.cloud_tasks_bearer_token.strip()

    try:
        if http_client is not None:
            resp = await http_client.get(
                _METADATA_TOKEN_URL,
                headers={"Metadata-Flavor": "Google"},
            )
            resp.raise_for_status()
            token = str(resp.json().get("access_token") or "").strip()
            if token:
                return token
        else:
            async with httpx.AsyncClient(timeout=2.0) as client:
                resp = await client.get(
                    _METADATA_TOKEN_URL,
                    headers={"Metadata-Flavor": "Google"},
                )
                resp.raise_for_status()
                token = str(resp.json().get("access_token") or "").strip()
                if token:
                    return token
    except Exception as exc:
        raise RuntimeError(
            "Unable to acquire GCP access token for Cloud Tasks REST API"
        ) from exc

    raise RuntimeError("GCP metadata server returned an empty Cloud Tasks access token")


def build_cloud_tasks_request_body(
    *,
    queue_path: str,
    target_url: str,
    payload: Dict[str, Any],
    headers: Optional[Dict[str, str]] = None,
    task_id: Optional[str] = None,
    oidc_audience: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a Cloud Tasks v2 `CreateTaskRequest` JSON payload."""
    merged_headers: Dict[str, str] = {"Content-Type": "application/json"}
    if headers:
        for k, v in headers.items():
            if v is not None:
                merged_headers[str(k)] = str(v)

    body_bytes = json.dumps(
        payload,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    http_request: Dict[str, Any] = {
        "httpMethod": "POST",
        "url": target_url,
        "headers": merged_headers,
        "body": base64.b64encode(body_bytes).decode("ascii"),
    }

    sa_email = (settings.cloud_tasks_service_account_email or "").strip()
    if sa_email:
        http_request["oidcToken"] = {
            "serviceAccountEmail": sa_email,
            "audience": (
                oidc_audience or settings.internal_oidc_audience or target_url
            ).strip(),
        }

    task_obj: Dict[str, Any] = {"httpRequest": http_request}
    if task_id:
        safe_id = _TASK_ID_RE.sub("-", task_id)[:250].strip("-")
        if safe_id:
            task_obj["name"] = f"{queue_path.strip('/')}/tasks/{safe_id}"

    return {"task": task_obj}


async def enqueue_cloud_tasks_http_task(
    *,
    queue_path: str,
    target_url: str,
    payload: Dict[str, Any],
    headers: Optional[Dict[str, str]] = None,
    task_id: Optional[str] = None,
    oidc_audience: Optional[str] = None,
    http_client: Optional[httpx.AsyncClient] = None,
) -> Dict[str, Any]:
    """
    Create an asynchronous HTTP Cloud Task via GCP Cloud Tasks v2 REST API.
    Treats HTTP 409 ALREADY_EXISTS (named task deduplication) as idempotent success.
    """
    clean_queue = queue_path.strip().strip("/")
    if not clean_queue:
        raise RuntimeError("cloud_tasks_queue_path must be set for Cloud Tasks dispatch")

    api_base = (
        settings.cloud_tasks_api_base_url or "https://cloudtasks.googleapis.com/v2"
    ).strip().rstrip("/")
    create_url = f"{api_base}/{clean_queue}/tasks"
    request_body = build_cloud_tasks_request_body(
        queue_path=clean_queue,
        target_url=target_url,
        payload=payload,
        headers=headers,
        task_id=task_id,
        oidc_audience=oidc_audience,
    )

    async def _send(client: httpx.AsyncClient) -> Dict[str, Any]:
        access_token = await resolve_cloud_tasks_access_token(http_client=client)
        resp = await client.post(
            create_url,
            json=request_body,
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json",
            },
        )
        if resp.status_code == 409:
            return {
                "deduplicated": True,
                "name": request_body["task"].get("name"),
            }
        resp.raise_for_status()
        try:
            return resp.json()
        except Exception:
            return {"status_code": resp.status_code}

    if http_client is not None:
        return await _send(http_client)

    async with httpx.AsyncClient(timeout=settings.cloud_tasks_timeout_seconds) as client:
        return await _send(client)
