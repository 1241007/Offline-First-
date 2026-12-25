"""Fail-closed AI learner context resolver (projection-first + bounded Learning fallback)."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from typing import Optional, Tuple

import httpx
from fastapi import status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.contracts.events import EventType, normalize_iso_language
from app.contracts.internal_learning import LearnerCurriculumContextResponse
from app.core.config import settings
from app.core.errors import (
    ACCOUNT_DISABLED,
    LEARNER_CONTEXT_UNAVAILABLE,
    PROFILE_CONTEXT_PENDING,
    AuthException,
)
from app.core.outbox import has_inbox_event_for_aggregate
from app.middleware.correlation import correlation_id_var
from app.models.learner_context_projection import LearnerContextProjection
from app.schemas.rag import AppMode, RAGRequestContext
from app.services.ai_event_consumer import upsert_learner_context_projection

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ResolvedLearnerContext:
    user_id: str
    context_version: int
    education_mode: str
    board: Optional[str]
    class_grade: Optional[str]
    subject: Optional[str]
    preferred_language: str
    account_status: str = "active"

    def resolve_stream_rag_params(
        self,
        *,
        requested_app_mode: Optional[str],
        board: Optional[str],
        class_grade: Optional[str],
        subject: Optional[str],
        language: Optional[str],
    ) -> Tuple[AppMode, Optional[str], Optional[str], Optional[str], str]:
        eff_mode_str = requested_app_mode or (
            "student" if self.education_mode == "school" else "general"
        )
        eff_app_mode = (
            AppMode.STUDENT
            if eff_mode_str.lower() in ("student", "school")
            else AppMode.GENERAL
        )
        if self.education_mode == "school":
            return (
                eff_app_mode,
                self.board,
                self.class_grade,
                self.subject or subject,
                self.preferred_language or language or "en",
            )
        return (
            eff_app_mode,
            board or self.board,
            class_grade or self.class_grade,
            subject or self.subject,
            language or self.preferred_language or "en",
        )

    def apply_to_retrieve_context(self, ctx: RAGRequestContext) -> None:
        if self.education_mode == "school":
            ctx.app_mode = AppMode.STUDENT
            ctx.board = self.board
            ctx.class_grade = self.class_grade
            ctx.subject = self.subject or ctx.subject
            ctx.language = self.preferred_language or ctx.language or "en"
        else:
            ctx.board = ctx.board or self.board
            ctx.class_grade = ctx.class_grade or self.class_grade
            ctx.subject = ctx.subject or self.subject
            ctx.language = ctx.language or self.preferred_language or "en"


class LearnerContextResolver:
    """Resolves trusted learner curriculum context without cross-domain DB access."""

    def __init__(self, db: AsyncSession, *, http_timeout_seconds: Optional[float] = None):
        self.db = db
        self.http_timeout_seconds = (
            http_timeout_seconds
            if http_timeout_seconds is not None
            else settings.internal_http_timeout_seconds
        )

    @staticmethod
    def _to_resolved(proj: LearnerContextProjection) -> ResolvedLearnerContext:
        return ResolvedLearnerContext(
            user_id=proj.user_id,
            context_version=int(proj.context_version or 1),
            education_mode=(proj.education_mode or "general").strip().lower() or "general",
            board=proj.board,
            class_grade=proj.class_grade,
            subject=proj.subject,
            preferred_language=normalize_iso_language(proj.preferred_language),
            account_status=(proj.account_status or "active").strip().lower() or "active",
        )

    async def _get_projection(self, user_id: str) -> Optional[LearnerContextProjection]:
        return await self.db.scalar(
            select(LearnerContextProjection)
            .where(LearnerContextProjection.user_id == user_id)
            .execution_options(populate_existing=True)
        )

    async def _ensure_not_deleted_or_disabled(
        self,
        user_id: str,
        projection: Optional[LearnerContextProjection],
    ) -> None:
        if projection is not None:
            if (projection.account_status or "active").strip().lower() != "active":
                raise AuthException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    code=ACCOUNT_DISABLED,
                    message="User account is inactive",
                )
            return

        if await has_inbox_event_for_aggregate(
            self.db,
            aggregate_id=user_id,
            event_type=EventType.IDENTITY_USER_DELETED.value,
        ) or await has_inbox_event_for_aggregate(
            self.db,
            aggregate_id=user_id,
            event_type=EventType.IDENTITY_USER_DISABLED.value,
        ):
            raise AuthException(
                status_code=status.HTTP_403_FORBIDDEN,
                code=ACCOUNT_DISABLED,
                message="User account is inactive",
            )

    async def _fetch_and_cache_from_learning(
        self, user_id: str
    ) -> ResolvedLearnerContext:
        base_url = (settings.learning_service_internal_url or "").strip().rstrip("/")
        if not base_url:
            raise AuthException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                code=LEARNER_CONTEXT_UNAVAILABLE,
                message="Learner curriculum context service is unavailable",
            )

        token = settings.get_internal_service_token()
        if not token:
            raise AuthException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                code=LEARNER_CONTEXT_UNAVAILABLE,
                message="Internal service authentication is unavailable",
            )

        cid = correlation_id_var.get() or str(uuid.uuid4())
        try:
            async with httpx.AsyncClient(timeout=self.http_timeout_seconds) as client:
                resp = await client.get(
                    f"{base_url}/internal/v1/learners/{user_id}/curriculum-context",
                    headers={
                        "X-Internal-Service-Token": token,
                        "X-Correlation-ID": cid,
                    },
                )
        except Exception as exc:
            logger.warning(
                "Learning curriculum-context lookup failed for user_id=%s: %s",
                user_id,
                exc,
            )
            raise AuthException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                code=LEARNER_CONTEXT_UNAVAILABLE,
                message="Learner curriculum context service is unavailable",
            ) from exc

        if resp.status_code == 202:
            raise AuthException(
                status_code=status.HTTP_409_CONFLICT,
                code=PROFILE_CONTEXT_PENDING,
                message="Learner profile provisioning is pending",
            )
        if resp.status_code in (403, 404):
            raise AuthException(
                status_code=status.HTTP_403_FORBIDDEN,
                code=ACCOUNT_DISABLED,
                message="User account is inactive",
            )
        if resp.status_code != 200:
            raise AuthException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                code=LEARNER_CONTEXT_UNAVAILABLE,
                message=f"Learner curriculum context lookup returned HTTP {resp.status_code}",
            )

        try:
            remote = LearnerCurriculumContextResponse.model_validate(resp.json())
        except Exception as exc:
            logger.error("Invalid curriculum-context payload from Learning: %s", exc)
            raise AuthException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                code=LEARNER_CONTEXT_UNAVAILABLE,
                message="Learner curriculum context response invalid",
            ) from exc

        await upsert_learner_context_projection(
            self.db,
            user_id=remote.user_id,
            context_version=remote.context_version,
            education_mode=remote.education_mode,
            board=remote.board,
            class_grade=remote.class_grade,
            subject=remote.subject,
            preferred_language=remote.preferred_language,
            account_status="active",
            updated_at=remote.updated_at,
        )
        await self.db.commit()

        refreshed = await self._get_projection(user_id)
        if refreshed is not None:
            await self._ensure_not_deleted_or_disabled(user_id, refreshed)
            return self._to_resolved(refreshed)

        return ResolvedLearnerContext(
            user_id=remote.user_id,
            context_version=int(remote.context_version or 1),
            education_mode=(remote.education_mode or "general").strip().lower() or "general",
            board=remote.board,
            class_grade=remote.class_grade,
            subject=remote.subject,
            preferred_language=normalize_iso_language(remote.preferred_language),
            account_status="active",
        )

    async def resolve_curriculum_context(self, user_id: str) -> ResolvedLearnerContext:
        """
        Fail-closed curriculum context resolution for syllabus sync, retrieve, and stream chat.
        Raises 403 ACCOUNT_DISABLED, 409 PROFILE_CONTEXT_PENDING, or 503 LEARNER_CONTEXT_UNAVAILABLE.
        """
        projection = await self._get_projection(user_id)
        await self._ensure_not_deleted_or_disabled(user_id, projection)
        if projection is not None:
            return self._to_resolved(projection)
        return await self._fetch_and_cache_from_learning(user_id)

    async def ensure_account_active(self, user_id: str) -> Optional[ResolvedLearnerContext]:
        """
        Enforce active account status on non-curriculum AI endpoints (chat CRUD/send/sync, memory).
        Raises 403 ACCOUNT_DISABLED for disabled/deleted users.
        """
        projection = await self._get_projection(user_id)
        await self._ensure_not_deleted_or_disabled(user_id, projection)
        if projection is not None:
            return self._to_resolved(projection)

        if (settings.learning_service_internal_url or "").strip():
            try:
                return await self._fetch_and_cache_from_learning(user_id)
            except AuthException as exc:
                if exc.code == ACCOUNT_DISABLED:
                    raise
                # Pending provisioning (409) or transient Learning outage on CRUD allows
                # local inbox/projection check to govern non-curriculum operations.
                return None
        return None
