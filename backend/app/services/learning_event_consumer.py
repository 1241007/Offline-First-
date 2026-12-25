"""Idempotent Core Learning inbox consumer for Auth domain events."""

from __future__ import annotations

import logging
import uuid
from typing import Any, Dict

from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.contracts.events import (
    DomainEventEnvelope,
    EventType,
    IdentityUserCreatedPayload,
    IdentityUserDeletedPayload,
    IdentityUserDisabledPayload,
    LearnerProfileUpdatedPayload,
)
from app.core.outbox import (
    claim_inbox_event,
    dispatch_after_commit,
    enqueue_outbox_event,
    has_inbox_event_for_aggregate,
    register_domain_event_handler,
)
from app.models import (
    UserCourseProgress,
    UserLessonProgress,
    UserProfile,
    UserRevisionItem,
    UserSavedCourse,
)
from app.repositories.profile_repository import ProfileRepository

logger = logging.getLogger(__name__)


async def handle_learning_event(
    db: AsyncSession,
    envelope_dict: Dict[str, Any],
) -> bool:
    """
    Process Auth->Learning events idempotently inside Learning DB.
    Returns True if newly processed, False if duplicate event_id.
    """
    claimed = await claim_inbox_event(db, envelope_dict)
    if not claimed:
        return False

    event_type = str(envelope_dict.get("event_type") or "")
    payload = envelope_dict.get("payload") or {}
    correlation_id = str(envelope_dict.get("correlation_id") or uuid.uuid4())
    outbox_rows = []

    if event_type == EventType.IDENTITY_USER_CREATED.value:
        data = IdentityUserCreatedPayload.model_validate(payload)
        already_deleted = await has_inbox_event_for_aggregate(
            db,
            aggregate_id=data.user_id,
            event_type=EventType.IDENTITY_USER_DELETED.value,
        )
        if not already_deleted:
            already_disabled = await has_inbox_event_for_aggregate(
                db,
                aggregate_id=data.user_id,
                event_type=EventType.IDENTITY_USER_DISABLED.value,
            )
            repo = ProfileRepository(db)
            existing = await repo.get_by_user_id(data.user_id)
            if existing is None:
                profile = await repo.create_profile(
                    user_id=data.user_id,
                    full_name=data.display_name or data.email.split("@")[0],
                    email=data.email,
                    mobile=data.mobile,
                    interests=None,
                    level="Beginner",
                    education_mode="general",
                    preferred_language="en",
                    context_version=1,
                    account_status="disabled" if already_disabled else "active",
                )
            else:
                profile = existing
                if already_disabled:
                    profile.account_status = "disabled"

            version = int(getattr(profile, "context_version", 1) or 1)
            out_env = DomainEventEnvelope(
                event_type=EventType.LEARNER_PROFILE_UPDATED,
                schema_version=1,
                aggregate_id=data.user_id,
                correlation_id=correlation_id,
                idempotency_key=f"profile-updated:{data.user_id}:{version}",
                payload=LearnerProfileUpdatedPayload(
                    user_id=data.user_id,
                    context_version=version,
                    education_mode=profile.education_mode,
                    board=profile.board,
                    class_grade=profile.class_grade,
                    subject=profile.subject,
                    preferred_language=profile.preferred_language or "en",
                ),
            )
            outbox_rows.append(await enqueue_outbox_event(db, out_env))

    elif event_type == EventType.IDENTITY_USER_DISABLED.value:
        data = IdentityUserDisabledPayload.model_validate(payload)
        await db.execute(
            update(UserProfile)
            .where(UserProfile.user_id == data.user_id)
            .values(account_status="disabled")
        )

    elif event_type == EventType.IDENTITY_USER_DELETED.value:
        data = IdentityUserDeletedPayload.model_validate(payload)
        await db.execute(
            delete(UserRevisionItem).where(UserRevisionItem.user_id == data.user_id)
        )
        await db.execute(
            delete(UserLessonProgress).where(UserLessonProgress.user_id == data.user_id)
        )
        await db.execute(
            delete(UserCourseProgress).where(UserCourseProgress.user_id == data.user_id)
        )
        await db.execute(
            delete(UserSavedCourse).where(UserSavedCourse.user_id == data.user_id)
        )
        await db.execute(
            delete(UserProfile).where(UserProfile.user_id == data.user_id)
        )

    await db.commit()
    if outbox_rows:
        await dispatch_after_commit(db, outbox_rows, monolith_db=db)
    logger.info("Processed Learning inbox event: type=%s event_id=%s", event_type, envelope_dict.get("event_id"))
    return True


register_domain_event_handler("learning", handle_learning_event)
