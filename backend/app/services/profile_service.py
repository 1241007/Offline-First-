"""User profile service for Core Learning business logic (zero Auth DB coupling)."""

import uuid
from typing import Optional

from fastapi import HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.contracts.events import (
    DomainEventEnvelope,
    EventType,
    LearnerProfileUpdatedPayload,
    normalize_iso_language,
)
from app.core.errors import ACCOUNT_DISABLED, AuthException
from app.core.outbox import (
    dispatch_after_commit,
    enqueue_outbox_event,
    has_inbox_event_for_aggregate,
)
from app.middleware.correlation import correlation_id_var
from app.repositories.profile_repository import ProfileRepository
from app.schemas.profile import ProfileResponse, ProfileUpdateRequest

# Re-exported from app.contracts.events for backwards compatibility


async def ensure_learner_account_active(
    db: AsyncSession,
    user_id: str,
    *,
    profile: Optional[object] = None,
) -> None:
    """Reject disabled or deleted learner accounts consistently across Learning routes."""
    if profile is None:
        profile = await ProfileRepository(db).get_by_user_id(user_id)
    if profile is not None:
        if getattr(profile, "account_status", "active") != "active":
            raise AuthException(
                status_code=status.HTTP_403_FORBIDDEN,
                code=ACCOUNT_DISABLED,
                message="User account is inactive",
            )
        return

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


class ProfileService:
    """Service for Core Learning profile management and context events."""

    def __init__(self, db: AsyncSession):
        self.db = db
        self.repo = ProfileRepository(db)

    @staticmethod
    def _to_response(profile) -> ProfileResponse:
        return ProfileResponse(
            full_name=profile.full_name,
            email=profile.email,
            mobile=profile.mobile,
            interests=profile.interests,
            level=profile.level,
            education_mode=profile.education_mode,
            board=profile.board,
            class_grade=profile.class_grade,
            subject=profile.subject,
            preferred_language=profile.preferred_language or "en",
        )

    async def get_profile(self, user_id: str) -> Optional[ProfileResponse]:
        """Get user profile if provisioned; return None while eventually-consistent provisioning is pending."""
        profile = await self.repo.get_by_user_id(user_id)

        if profile:
            if getattr(profile, "account_status", "active") != "active":
                raise AuthException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    code=ACCOUNT_DISABLED,
                    message="User account is inactive",
                )
            return self._to_response(profile)

        # Distinguish deleted or disabled accounts from fresh pending provisioning
        if await has_inbox_event_for_aggregate(
            self.db,
            aggregate_id=user_id,
            event_type=EventType.IDENTITY_USER_DELETED.value,
        ):
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Profile not found",
            )
        if await has_inbox_event_for_aggregate(
            self.db,
            aggregate_id=user_id,
            event_type=EventType.IDENTITY_USER_DISABLED.value,
        ):
            raise AuthException(
                status_code=status.HTTP_403_FORBIDDEN,
                code=ACCOUNT_DISABLED,
                message="User account is inactive",
            )

        return None

    async def update_profile(
        self,
        user_id: str,
        data: ProfileUpdateRequest,
    ) -> ProfileResponse:
        """Update or create user profile in Learning DB and emit LEARNER_PROFILE_UPDATED."""
        existing = await self.repo.get_by_user_id(user_id)
        if existing and getattr(existing, "account_status", "active") != "active":
            raise AuthException(
                status_code=status.HTTP_403_FORBIDDEN,
                code=ACCOUNT_DISABLED,
                message="User account is inactive",
            )

        iso_lang = normalize_iso_language(data.preferred_language)
        if existing:
            profile = await self.repo.update_profile(
                user_id=user_id,
                full_name=data.full_name,
                email=data.email,
                mobile=data.mobile,
                interests=data.interests,
                level=data.level,
                education_mode=data.education_mode,
                board=data.board,
                class_grade=data.class_grade,
                subject=data.subject,
                preferred_language=iso_lang,
                increment_version=True,
            )
        else:
            if await has_inbox_event_for_aggregate(
                self.db,
                aggregate_id=user_id,
                event_type=EventType.IDENTITY_USER_DISABLED.value,
            ):
                raise AuthException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    code=ACCOUNT_DISABLED,
                    message="User account is inactive",
                )
            profile = await self.repo.create_profile(
                user_id=user_id,
                full_name=data.full_name,
                email=data.email,
                mobile=data.mobile,
                interests=data.interests,
                level=data.level,
                education_mode=data.education_mode,
                board=data.board,
                class_grade=data.class_grade,
                subject=data.subject,
                preferred_language=iso_lang,
                context_version=1,
            )

        cid = correlation_id_var.get() or str(uuid.uuid4())
        version = int(getattr(profile, "context_version", 1) or 1)
        envelope = DomainEventEnvelope(
            event_type=EventType.LEARNER_PROFILE_UPDATED,
            schema_version=1,
            aggregate_id=user_id,
            correlation_id=cid,
            idempotency_key=f"profile-updated:{user_id}:{version}",
            payload=LearnerProfileUpdatedPayload(
                user_id=user_id,
                context_version=version,
                education_mode=profile.education_mode,
                board=profile.board,
                class_grade=profile.class_grade,
                subject=profile.subject,
                preferred_language=iso_lang,
            ),
        )
        outbox_row = await enqueue_outbox_event(self.db, envelope)
        await self.db.commit()
        await dispatch_after_commit(self.db, [outbox_row], monolith_db=self.db)

        return self._to_response(profile)
