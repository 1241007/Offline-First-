"""Idempotent AI domain inbox consumer and monotonic projection upsert."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from sqlalchemy import case, delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.contracts.events import (
    EventType,
    IdentityUserDeletedPayload,
    IdentityUserDisabledPayload,
    LearnerProfileUpdatedPayload,
    normalize_iso_language,
)
from app.core.outbox import (
    claim_inbox_event,
    has_inbox_event_for_aggregate,
    register_domain_event_handler,
)
from app.models.ai_generation_job import AIGenerationJob
from app.models.chat_generation_request import ChatGenerationRequest
from app.models.conversation import Conversation
from app.models.learner_context_projection import LearnerContextProjection
from app.models.memory import UserMemory
from app.models.message import Message

logger = logging.getLogger(__name__)


def _coerce_utc_datetime(raw: Optional[datetime | str]) -> Optional[datetime]:
    """Parse ISO strings or naive datetimes into timezone-aware UTC datetimes."""
    if raw is None:
        return None
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return None
        try:
            raw = datetime.fromisoformat(stripped.replace("Z", "+00:00"))
        except ValueError:
            return None
    if raw.tzinfo is None:
        return raw.replace(tzinfo=timezone.utc)
    return raw


def _dialect_name(db: AsyncSession) -> str:
    try:
        bind = db.get_bind()
        return str(getattr(getattr(bind, "dialect", None), "name", "sqlite") or "sqlite")
    except Exception:
        return "sqlite"


async def upsert_learner_context_projection(
    db: AsyncSession,
    *,
    user_id: str,
    context_version: int,
    education_mode: str = "general",
    board: Optional[str] = None,
    class_grade: Optional[str] = None,
    subject: Optional[str] = None,
    preferred_language: Optional[str] = "en",
    account_status: str = "active",
    updated_at: Optional[datetime | str] = None,
) -> bool:
    """
    Monotonically upsert `learner_context_projections`.
    Returns True if inserted/updated, False if skipped as stale or tombstone-blocked.
    """
    if await has_inbox_event_for_aggregate(
        db,
        aggregate_id=user_id,
        event_type=EventType.IDENTITY_USER_DELETED.value,
    ):
        return False

    effective_status = (account_status or "active").strip().lower() or "active"
    if await has_inbox_event_for_aggregate(
        db,
        aggregate_id=user_id,
        event_type=EventType.IDENTITY_USER_DISABLED.value,
    ):
        effective_status = "disabled"

    norm_mode = (education_mode or "general").strip().lower() or "general"
    norm_lang = normalize_iso_language(preferred_language)
    now_utc = _coerce_utc_datetime(updated_at) or datetime.now(timezone.utc)

    insert_fn = pg_insert if _dialect_name(db) == "postgresql" else sqlite_insert
    stmt = insert_fn(LearnerContextProjection).values(
        user_id=user_id,
        context_version=int(context_version),
        education_mode=norm_mode,
        board=board,
        class_grade=class_grade,
        subject=subject,
        preferred_language=norm_lang,
        account_status=effective_status,
        updated_at=now_utc,
    )
    excluded = stmt.excluded
    stmt = stmt.on_conflict_do_update(
        index_elements=[LearnerContextProjection.user_id],
        set_={
            "context_version": excluded.context_version,
            "education_mode": excluded.education_mode,
            "board": excluded.board,
            "class_grade": excluded.class_grade,
            "subject": excluded.subject,
            "preferred_language": excluded.preferred_language,
            "account_status": case(
                (
                    LearnerContextProjection.account_status != "active",
                    LearnerContextProjection.account_status,
                ),
                else_=excluded.account_status,
            ),
            "updated_at": excluded.updated_at,
        },
        where=LearnerContextProjection.context_version < excluded.context_version,
    )
    result = await db.execute(stmt)
    return bool(getattr(result, "rowcount", 0))


async def handle_ai_event(
    db: AsyncSession,
    envelope_dict: Dict[str, Any],
) -> bool:
    """
    Process incoming Learning/Auth events idempotently inside the AI DB.
    Returns True if newly processed, False if duplicate event_id.
    """
    claimed = await claim_inbox_event(db, envelope_dict)
    if not claimed:
        return False

    event_type = str(envelope_dict.get("event_type") or "")
    payload = envelope_dict.get("payload") or {}
    now_utc = datetime.now(timezone.utc)

    if event_type == EventType.LEARNER_PROFILE_UPDATED.value:
        data = LearnerProfileUpdatedPayload.model_validate(payload)
        occurred_dt = _coerce_utc_datetime(envelope_dict.get("occurred_at"))

        await upsert_learner_context_projection(
            db,
            user_id=data.user_id,
            context_version=data.context_version,
            education_mode=data.education_mode,
            board=data.board,
            class_grade=data.class_grade,
            subject=data.subject,
            preferred_language=data.preferred_language,
            account_status="active",
            updated_at=occurred_dt or now_utc,
        )

    elif event_type == EventType.IDENTITY_USER_DISABLED.value:
        data = IdentityUserDisabledPayload.model_validate(payload)
        insert_fn = pg_insert if _dialect_name(db) == "postgresql" else sqlite_insert
        stmt = insert_fn(LearnerContextProjection).values(
            user_id=data.user_id,
            context_version=0,
            education_mode="general",
            board=None,
            class_grade=None,
            subject=None,
            preferred_language="en",
            account_status="disabled",
            updated_at=now_utc,
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=[LearnerContextProjection.user_id],
            set_={
                "account_status": "disabled",
                "updated_at": now_utc,
            },
        )
        await db.execute(stmt)

    elif event_type == EventType.IDENTITY_USER_DELETED.value:
        data = IdentityUserDeletedPayload.model_validate(payload)
        conv_ids = list(
            (
                await db.execute(
                    select(Conversation.id).where(Conversation.user_id == data.user_id)
                )
            )
            .scalars()
            .all()
        )
        if conv_ids:
            await db.execute(
                delete(ChatGenerationRequest).where(
                    (ChatGenerationRequest.user_id == data.user_id)
                    | (ChatGenerationRequest.conversation_id.in_(conv_ids))
                )
            )
            await db.execute(
                delete(Message).where(Message.conversation_id.in_(conv_ids))
            )
        else:
            await db.execute(
                delete(ChatGenerationRequest).where(
                    ChatGenerationRequest.user_id == data.user_id
                )
            )
        await db.execute(
            delete(Conversation).where(Conversation.user_id == data.user_id)
        )
        await db.execute(
            delete(UserMemory).where(UserMemory.user_id == data.user_id)
        )
        await db.execute(
            delete(LearnerContextProjection).where(
                LearnerContextProjection.user_id == data.user_id
            )
        )
        await db.execute(
            delete(AIGenerationJob).where(
                AIGenerationJob.requester_user_id == data.user_id
            )
        )

    elif event_type == EventType.LEARNING_PROGRESS_UPDATED.value:
        # AI currently consumes progress dynamically at generation time; acknowledge cleanly.
        logger.debug("AI inbox acknowledged LEARNING_PROGRESS_UPDATED")

    await db.commit()
    logger.info(
        "Processed AI inbox event: type=%s event_id=%s",
        event_type,
        envelope_dict.get("event_id") or str(uuid.uuid4()),
    )
    return True


register_domain_event_handler("ai", handle_ai_event)
