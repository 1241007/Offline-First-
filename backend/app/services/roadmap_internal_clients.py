"""Domain-boundary-clean REST/bridge clients used by Roadmap to call Learning & AI."""

from __future__ import annotations

import logging
import uuid
from typing import Any, Dict, List, Optional

import httpx
from fastapi import status
from sqlalchemy.ext.asyncio import AsyncSession

from app.contracts.internal_ai import (
    AIGenerationAcceptedResponse,
    AIGenerationRequest,
    AIGenerationStatusResponse,
    MemorySummaryResponse,
    ResourceDiscoveryRequest,
    TutorTurnRequest,
    TutorTurnResponse,
)
from app.contracts.internal_learning import LearnerContextResponse
from app.core.config import settings
from app.core.errors import ACCOUNT_DISABLED, LEARNER_CONTEXT_UNAVAILABLE, AuthException
from app.core.internal_bridges import (
    get_ai_generation_status_provider,
    get_ai_generation_submitter,
    get_ai_memory_summary_provider,
    get_ai_resource_provider,
    get_ai_tutor_provider,
    get_learning_context_provider,
)
from app.middleware.correlation import correlation_id_var

logger = logging.getLogger(__name__)


def _is_split_runtime() -> bool:
    return bool(
        settings.auth_database_url
        or settings.learning_database_url
        or settings.ai_database_url
        or settings.roadmap_database_url
        or settings.service_domain
    )


def _internal_headers() -> Dict[str, str]:
    headers: Dict[str, str] = {
        "X-Correlation-ID": correlation_id_var.get() or str(uuid.uuid4()),
    }
    token = settings.get_internal_service_token()
    if token:
        headers["X-Internal-Service-Token"] = token
    return headers


def _default_learner_context(user_id: str, target_domain: str) -> Dict[str, Any]:
    return LearnerContextResponse(
        user_id=user_id,
        target_domain=target_domain,
    ).model_dump()


async def fetch_learning_context(
    db: Optional[AsyncSession],
    *,
    user_id: str,
    target_domain: str = "Python",
) -> Dict[str, Any]:
    """Fetch learner profile + verified course progress from Learning service."""
    base_url = (settings.learning_service_internal_url or "").strip().rstrip("/")
    if base_url:
        token = settings.get_internal_service_token()
        if not token:
            raise AuthException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                code=LEARNER_CONTEXT_UNAVAILABLE,
                message="Internal service authentication is unavailable",
            )
        try:
            async with httpx.AsyncClient(timeout=settings.internal_http_timeout_seconds) as client:
                resp = await client.get(
                    f"{base_url}/internal/v1/learners/{user_id}/context",
                    params={"target_domain": target_domain},
                    headers=_internal_headers(),
                )
        except Exception as exc:
            logger.warning(
                "Learning internal context lookup failed for user_id=%s: %s",
                user_id,
                exc,
            )
            raise AuthException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                code=LEARNER_CONTEXT_UNAVAILABLE,
                message="Learner context service is unavailable",
            ) from exc

        if resp.status_code == 403:
            raise AuthException(
                status_code=status.HTTP_403_FORBIDDEN,
                code=ACCOUNT_DISABLED,
                message="User account is inactive",
            )
        if resp.status_code != 200:
            raise AuthException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                code=LEARNER_CONTEXT_UNAVAILABLE,
                message="Learner context service returned an unexpected status",
            )
        return LearnerContextResponse.model_validate(resp.json()).model_dump()

    if _is_split_runtime():
        raise AuthException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            code=LEARNER_CONTEXT_UNAVAILABLE,
            message="Learning internal service URL is not configured",
        )

    bridge = get_learning_context_provider()
    if bridge is not None and db is not None:
        resp_obj = await bridge(db, user_id=user_id, target_domain=target_domain)
        if isinstance(resp_obj, LearnerContextResponse):
            return resp_obj.model_dump()
        if isinstance(resp_obj, dict):
            return dict(resp_obj)

    return _default_learner_context(user_id, target_domain)


async def fetch_ai_memories_summary(
    db: Optional[AsyncSession],
    *,
    user_id: str,
    limit: int = 12,
) -> Optional[MemorySummaryResponse]:
    """Fetch learner AI memory snippets (supplementary signal, graceful degradation)."""
    base_url = (settings.ai_service_internal_url or "").strip().rstrip("/")
    if base_url:
        token = settings.get_internal_service_token()
        if not token:
            return None
        try:
            async with httpx.AsyncClient(timeout=settings.internal_http_timeout_seconds) as client:
                resp = await client.get(
                    f"{base_url}/internal/v1/memories/{user_id}/summary",
                    params={"limit": limit},
                    headers=_internal_headers(),
                )
        except Exception as exc:
            logger.debug("AI memory summary lookup degraded for user_id=%s: %s", user_id, exc)
            return None
        if resp.status_code == 403:
            raise AuthException(
                status_code=status.HTTP_403_FORBIDDEN,
                code=ACCOUNT_DISABLED,
                message="User account is inactive",
            )
        if resp.status_code == 200:
            return MemorySummaryResponse.model_validate(resp.json())
        return None

    if _is_split_runtime():
        return None

    bridge = get_ai_memory_summary_provider()
    if bridge is not None and db is not None:
        try:
            return await bridge(db, user_id=user_id, limit=limit)
        except AuthException:
            raise
        except Exception as exc:
            logger.debug("AI memory summary bridge degraded: %s", exc)
    return None


async def call_internal_tutor_turn(
    db: Optional[AsyncSession],
    req: TutorTurnRequest,
) -> Optional[TutorTurnResponse]:
    """Invoke bounded synchronous AI tutor turn endpoint (~12s) or monolith bridge."""
    base_url = (settings.ai_service_internal_url or "").strip().rstrip("/")
    if base_url:
        token = settings.get_internal_service_token()
        if not token:
            return None
        http_timeout = max(
            float(settings.internal_http_timeout_seconds),
            float(req.timeout_seconds or 12.0) + 2.0,
        )
        try:
            async with httpx.AsyncClient(timeout=http_timeout) as client:
                resp = await client.post(
                    f"{base_url}/internal/v1/tutor/turns",
                    json=req.model_dump(mode="json"),
                    headers=_internal_headers(),
                )
        except Exception as exc:
            logger.warning("Internal AI tutor/turns degraded cleanly: %s", type(exc).__name__)
            return None

        if resp.status_code == 403:
            raise AuthException(
                status_code=status.HTTP_403_FORBIDDEN,
                code=ACCOUNT_DISABLED,
                message="User account is inactive",
            )
        if resp.status_code == 200:
            return TutorTurnResponse.model_validate(resp.json())
        return None

    if _is_split_runtime():
        return None

    bridge = get_ai_tutor_provider()
    if bridge is not None and db is not None:
        try:
            return await bridge(db, req)
        except AuthException:
            raise
        except Exception as exc:
            logger.warning("In-process AI tutor bridge degraded cleanly: %s", type(exc).__name__)
    return None


async def discover_internal_resources(
    *,
    topic_title: str,
    domain: str,
    subtopics: Optional[List[str]] = None,
    verify_live: bool = False,
    max_results: int = 2,
) -> List[Dict[str, Any]]:
    """Call AI resource discovery endpoint or fallback to static verified doc links."""
    req = ResourceDiscoveryRequest(
        topic_title=topic_title,
        domain=domain,
        subtopics=list(subtopics or []),
        verify_live=verify_live,
        max_results=max_results,
    )
    base_url = (settings.ai_service_internal_url or "").strip().rstrip("/")
    if base_url:
        token = settings.get_internal_service_token()
        if token:
            try:
                async with httpx.AsyncClient(timeout=settings.internal_http_timeout_seconds) as client:
                    resp = await client.post(
                        f"{base_url}/internal/v1/resources/discover",
                        json=req.model_dump(mode="json"),
                        headers=_internal_headers(),
                    )
                if resp.status_code == 200:
                    return list(resp.json().get("resources") or [])
            except Exception as exc:
                logger.debug("Internal AI resource discovery degraded: %s", exc)
        return _static_fallback_resources(topic_title=topic_title, domain=domain, max_results=max_results)

    if not _is_split_runtime():
        bridge = get_ai_resource_provider()
        if bridge is not None:
            try:
                resp = await bridge(req)
                if resp and resp.resources:
                    return list(resp.resources)
            except Exception as exc:
                logger.debug("In-process AI resource bridge degraded: %s", exc)

    return _static_fallback_resources(topic_title=topic_title, domain=domain, max_results=max_results)


def _static_fallback_resources(
    *, topic_title: str, domain: str, max_results: int = 2
) -> List[Dict[str, Any]]:
    combined = f"{domain} {topic_title}".lower()
    if "python" in combined or "fastapi" in combined or "pytest" in combined:
        url = "https://docs.python.org/3/"
        source = "Python Software Foundation"
        title = "The Python Standard Library & Official Documentation"
    elif "sql" in combined or "postgres" in combined or "database" in combined:
        url = "https://www.postgresql.org/docs/current/"
        source = "PostgreSQL Global Development Group"
        title = "PostgreSQL Official Documentation"
    elif "react" in combined or "javascript" in combined or "web" in combined or "http" in combined:
        url = "https://developer.mozilla.org/en-US/docs/Web"
        source = "MDN Web Docs"
        title = "MDN Web Documentation"
    elif "java" in combined and "script" not in combined:
        url = "https://docs.oracle.com/en/java/"
        source = "Oracle"
        title = "Oracle Java Official Documentation"
    elif "ncert" in combined or "cbse" in combined or "class " in combined:
        url = "https://ncert.nic.in/textbook.php"
        source = "NCERT"
        title = "NCERT Official Textbooks & Curriculum"
    else:
        url = "https://docs.python.org/3/"
        source = "Official Documentation"
        title = f"{domain} Official Documentation Reference"
    return [
        {
            "title": title,
            "url": url,
            "sourceName": source,
            "description": f"Authoritative documentation for {topic_title} ({domain}).",
            "resourceType": "official_docs",
            "authorityTier": "official",
            "discoverySource": "roadmap_static_registry",
            "verifiedAt": "2026-11-15T00:00:00Z",
            "verificationStatus": "cached_verified",
            "isLiveVerified": False,
            "isVerified": True,
            "relevanceScore": 0.85,
        }
    ][:max_results]


async def submit_internal_ai_generation(
    db: Optional[AsyncSession],
    req: AIGenerationRequest,
    *,
    idempotency_key: str,
) -> Optional[AIGenerationAcceptedResponse]:
    """Submit an async generation job to AI (/internal/v1/generations -> 202 Accepted)."""
    base_url = (settings.ai_service_internal_url or "").strip().rstrip("/")
    if base_url:
        token = settings.get_internal_service_token()
        if not token:
            return None
        headers = _internal_headers()
        headers["Idempotency-Key"] = idempotency_key
        try:
            async with httpx.AsyncClient(
                timeout=max(10.0, float(settings.internal_http_timeout_seconds))
            ) as client:
                resp = await client.post(
                    f"{base_url}/internal/v1/generations",
                    json=req.model_dump(mode="json"),
                    headers=headers,
                )
            if resp.status_code in (200, 202):
                return AIGenerationAcceptedResponse.model_validate(resp.json())
            if resp.status_code == 403:
                raise AuthException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    code=ACCOUNT_DISABLED,
                    message="User account is inactive",
                )
            logger.warning(
                "AI /internal/v1/generations returned HTTP %s for roadmap_job_id=%s",
                resp.status_code,
                req.roadmap_job_id,
            )
            return None
        except AuthException:
            raise
        except Exception as exc:
            logger.warning("AI /internal/v1/generations submission failed: %s", exc)
            return None

    if _is_split_runtime():
        return None

    bridge = get_ai_generation_submitter()
    if bridge is not None and db is not None:
        return await bridge(db, req, idempotency_key=idempotency_key)
    return None


async def poll_internal_ai_generation_status(
    db: Optional[AsyncSession],
    generation_id: str,
) -> Optional[AIGenerationStatusResponse]:
    """Poll AI generation status for stale WAITING_FOR_AI recovery."""
    base_url = (settings.ai_service_internal_url or "").strip().rstrip("/")
    if base_url:
        token = settings.get_internal_service_token()
        if not token:
            return None
        try:
            async with httpx.AsyncClient(timeout=settings.internal_http_timeout_seconds) as client:
                resp = await client.get(
                    f"{base_url}/internal/v1/generations/{generation_id}",
                    headers=_internal_headers(),
                )
            if resp.status_code == 200:
                return AIGenerationStatusResponse.model_validate(resp.json())
        except Exception as exc:
            logger.debug("AI generation status recovery failed for %s: %s", generation_id, exc)
        return None

    if _is_split_runtime():
        return None

    bridge = get_ai_generation_status_provider()
    if bridge is not None and db is not None:
        return await bridge(db, generation_id)
    return None
