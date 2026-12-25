"""Transactional Outbox & Inbox ORM builder, post-commit relay, and bounded sweeper."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import uuid
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Sequence, Tuple, Type

import httpx
from sqlalchemy import (
    Column,
    DateTime,
    Index,
    Integer,
    JSON,
    MetaData,
    String,
    Table,
    Text,
    and_,
    insert,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.contracts.events import DomainEventEnvelope
from app.contracts.outbox import (
    EVENT_TARGET_DOMAINS,
    InboxStatus,
    OutboxStatus,
    OutboxSweepResponse,
)
from app.core.cloud_tasks import enqueue_cloud_tasks_http_task
from app.core.config import settings
from app.middleware.correlation import correlation_id_var

logger = logging.getLogger(__name__)

# Core tables usable cleanly across monolith and any domain AsyncSession
_CORE_META = MetaData()
_OUTBOX_TABLE = Table(
    "outbox_events",
    _CORE_META,
    Column("id", String(36), primary_key=True),
    Column("event_id", String(36), nullable=False, unique=True),
    Column("event_type", String(100), nullable=False),
    Column("schema_version", Integer, nullable=False),
    Column("aggregate_id", String(255), nullable=False),
    Column("correlation_id", String(64), nullable=False),
    Column("idempotency_key", String(255), nullable=True),
    Column("payload_json", JSONB().with_variant(JSON, "sqlite"), nullable=False),
    Column("status", String(32), nullable=False),
    Column("attempts", Integer, nullable=False),
    Column("next_attempt_at", DateTime(timezone=True), nullable=True),
    Column("lease_owner", String(128), nullable=True),
    Column("lease_expires_at", DateTime(timezone=True), nullable=True),
    Column("last_error", Text, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("published_at", DateTime(timezone=True), nullable=True),
)
_INBOX_TABLE = Table(
    "inbox_events",
    _CORE_META,
    Column("event_id", String(36), primary_key=True),
    Column("event_type", String(100), nullable=False),
    Column("aggregate_id", String(255), nullable=True),
    Column("correlation_id", String(64), nullable=True),
    Column("status", String(32), nullable=False),
    Column("received_at", DateTime(timezone=True), nullable=False),
    Column("processed_at", DateTime(timezone=True), nullable=True),
)

DomainEventHandler = Callable[[AsyncSession, Dict[str, Any]], Awaitable[bool]]
_DOMAIN_HANDLERS: Dict[str, DomainEventHandler] = {}


def make_outbox_inbox_models(
    base_cls: Type[Any],
    *,
    prefix: str = "",
) -> Tuple[Type[Any], Type[Any]]:
    """Create isolated OutboxEvent and InboxEvent ORM classes on a given DeclarativeBase."""
    cls_prefix = prefix or base_cls.__name__.replace("Base", "")

    class OutboxEvent(base_cls):
        __tablename__ = "outbox_events"
        __table_args__ = (
            Index("ix_outbox_events_status_next_attempt", "status", "next_attempt_at"),
            Index("ix_outbox_events_event_type_created", "event_type", "created_at"),
        )

        id: Mapped[str] = mapped_column(
            String(36), primary_key=True, default=lambda: str(uuid.uuid4())
        )
        event_id: Mapped[str] = mapped_column(String(36), unique=True, nullable=False)
        event_type: Mapped[str] = mapped_column(String(100), nullable=False)
        schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
        aggregate_id: Mapped[str] = mapped_column(String(255), nullable=False)
        correlation_id: Mapped[str] = mapped_column(String(64), nullable=False)
        idempotency_key: Mapped[Optional[str]] = mapped_column(
            String(255), nullable=True
        )
        payload_json: Mapped[dict] = mapped_column(
            JSONB().with_variant(JSON, "sqlite"), nullable=False
        )
        status: Mapped[str] = mapped_column(
            String(32), nullable=False, default=OutboxStatus.PENDING.value
        )
        attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
        next_attempt_at: Mapped[Optional[datetime]] = mapped_column(
            DateTime(timezone=True), nullable=True
        )
        lease_owner: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
        lease_expires_at: Mapped[Optional[datetime]] = mapped_column(
            DateTime(timezone=True), nullable=True
        )
        last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
        created_at: Mapped[datetime] = mapped_column(
            DateTime(timezone=True),
            default=lambda: datetime.now(timezone.utc),
            nullable=False,
        )
        published_at: Mapped[Optional[datetime]] = mapped_column(
            DateTime(timezone=True), nullable=True
        )

    class InboxEvent(base_cls):
        __tablename__ = "inbox_events"
        __table_args__ = (
            Index("ix_inbox_events_type_status", "event_type", "status"),
            Index("ix_inbox_events_aggregate_type", "aggregate_id", "event_type"),
        )

        event_id: Mapped[str] = mapped_column(String(36), primary_key=True)
        event_type: Mapped[str] = mapped_column(String(100), nullable=False)
        aggregate_id: Mapped[Optional[str]] = mapped_column(
            String(255), nullable=True
        )
        correlation_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
        status: Mapped[str] = mapped_column(
            String(32), nullable=False, default=InboxStatus.PROCESSED.value
        )
        received_at: Mapped[datetime] = mapped_column(
            DateTime(timezone=True),
            default=lambda: datetime.now(timezone.utc),
            nullable=False,
        )
        processed_at: Mapped[Optional[datetime]] = mapped_column(
            DateTime(timezone=True), nullable=True
        )

    OutboxEvent.__name__ = f"{cls_prefix}OutboxEvent"
    OutboxEvent.__qualname__ = OutboxEvent.__name__
    InboxEvent.__name__ = f"{cls_prefix}InboxEvent"
    InboxEvent.__qualname__ = InboxEvent.__name__
    return OutboxEvent, InboxEvent


def register_domain_event_handler(domain: str, handler: DomainEventHandler) -> None:
    """Register an async inbox handler for a target domain."""
    _DOMAIN_HANDLERS[domain.strip().lower()] = handler


def get_registered_domain_handlers() -> Dict[str, DomainEventHandler]:
    return dict(_DOMAIN_HANDLERS)


async def enqueue_outbox_event(
    db: AsyncSession,
    envelope: DomainEventEnvelope[Any],
) -> Dict[str, Any]:
    """Insert an outbox row within the caller's uncommitted transaction."""
    now = datetime.now(timezone.utc)
    cid = envelope.correlation_id or correlation_id_var.get() or str(uuid.uuid4())
    envelope_dict = envelope.model_copy(update={"correlation_id": cid}).model_dump(
        mode="json"
    )
    row_id = str(uuid.uuid4())
    values = {
        "id": row_id,
        "event_id": envelope_dict["event_id"],
        "event_type": envelope_dict["event_type"],
        "schema_version": envelope_dict["schema_version"],
        "aggregate_id": envelope_dict["aggregate_id"],
        "correlation_id": cid,
        "idempotency_key": envelope_dict.get("idempotency_key"),
        "payload_json": envelope_dict,
        "status": OutboxStatus.PENDING.value,
        "attempts": 0,
        "next_attempt_at": now,
        "lease_owner": None,
        "lease_expires_at": None,
        "last_error": None,
        "created_at": now,
        "published_at": None,
    }
    await db.execute(insert(_OUTBOX_TABLE).values(**values))
    return values


async def claim_inbox_event(
    db: AsyncSession,
    envelope_dict: Dict[str, Any],
) -> bool:
    """
    Record an inbox event inside the consumer's uncommitted transaction.
    Returns True if newly claimed, False if already recorded (duplicate delivery).
    """
    event_id = str(envelope_dict["event_id"])
    event_type = str(envelope_dict["event_type"])
    aggregate_id = (
        str(envelope_dict.get("aggregate_id"))
        if envelope_dict.get("aggregate_id") is not None
        else None
    )
    correlation_id = (
        str(envelope_dict.get("correlation_id"))
        if envelope_dict.get("correlation_id") is not None
        else None
    )
    now = datetime.now(timezone.utc)

    existing = await db.scalar(
        select(_INBOX_TABLE.c.event_id).where(_INBOX_TABLE.c.event_id == event_id)
    )
    if existing:
        return False

    try:
        async with db.begin_nested():
            await db.execute(
                insert(_INBOX_TABLE).values(
                    event_id=event_id,
                    event_type=event_type,
                    aggregate_id=aggregate_id,
                    correlation_id=correlation_id,
                    status=InboxStatus.PROCESSED.value,
                    received_at=now,
                    processed_at=now,
                )
            )
        return True
    except IntegrityError:
        return False


async def has_inbox_event_for_aggregate(
    db: AsyncSession,
    *,
    aggregate_id: str,
    event_type: str,
) -> bool:
    row = await db.scalar(
        select(_INBOX_TABLE.c.event_id).where(
            _INBOX_TABLE.c.aggregate_id == aggregate_id,
            _INBOX_TABLE.c.event_type == event_type,
            _INBOX_TABLE.c.status == InboxStatus.PROCESSED.value,
        )
    )
    return row is not None


def _resolve_target_url(domain: str) -> Optional[str]:
    mapping = {
        "learning": settings.learning_service_internal_url,
        "ai": settings.ai_service_internal_url,
        "roadmap": settings.roadmap_service_internal_url,
    }
    raw = mapping.get(domain)
    return raw.rstrip("/") if raw and raw.strip() else None


def _domains_for_event(event_type: str) -> Tuple[str, ...]:
    return EVENT_TARGET_DOMAINS.get(event_type, ())


async def _deliver_to_single_domain(
    target_domain: str,
    envelope_dict: Dict[str, Any],
    *,
    monolith_db: Optional[AsyncSession] = None,
) -> bool:
    """Deliver one committed envelope to one target domain via registered handler, HTTP, or Cloud Tasks."""
    base_url = _resolve_target_url(target_domain)
    prefer_remote = bool(
        base_url
        and (
            settings.outbox_dispatch_mode == "cloud_tasks"
            or (
                settings.outbox_dispatch_mode == "http"
                and (
                    (settings.service_domain or "").strip().lower() != target_domain
                    or monolith_db is None
                )
            )
        )
    )
    handler = _DOMAIN_HANDLERS.get(target_domain)
    if handler is not None and not prefer_remote:
        target_url = str(getattr(settings, f"{target_domain}_database_url", None) or "").strip()
        has_split_db = bool(target_url)
        monolith_dialect = (
            getattr(getattr(monolith_db.get_bind(), "dialect", None), "name", None)
            if monolith_db is not None
            else None
        )
        use_monolith = monolith_db is not None and (
            not has_split_db
            or (monolith_dialect == "sqlite" and not target_url.startswith("sqlite"))
        )
        if use_monolith:
            await handler(monolith_db, envelope_dict)
            return True

        from app.core.database import get_domain_session_factory

        factory = get_domain_session_factory(target_domain)
        async with factory() as target_session:
            await handler(target_session, envelope_dict)
        return True

    if not base_url:
        if settings.outbox_dispatch_mode in ("http", "cloud_tasks"):
            raise RuntimeError(
                f"No internal delivery URL or local handler configured for target domain {target_domain!r}"
            )
        logger.debug(
            "Skipping inprocess delivery for unmounted domain %r in mode=%s",
            target_domain,
            settings.outbox_dispatch_mode,
        )
        return True

    token = settings.get_internal_service_token()
    if not token:
        raise RuntimeError(
            "Internal service token not configured for cross-service outbox HTTP delivery"
        )

    delivery_headers = {
        "X-Internal-Service-Token": token,
        "X-Correlation-ID": str(envelope_dict.get("correlation_id") or ""),
    }
    delivery_payload = {
        "target_domain": target_domain,
        "envelope": envelope_dict,
    }
    delivery_url = f"{base_url}/internal/v1/events/deliver"

    if settings.outbox_dispatch_mode == "cloud_tasks" or (
        settings.cloud_tasks_enabled and settings.cloud_tasks_queue_path
    ):
        queue_path = (settings.cloud_tasks_queue_path or "").strip()
        if not queue_path:
            raise RuntimeError(
                "cloud_tasks_queue_path must be configured when outbox_dispatch_mode='cloud_tasks'"
            )
        async with httpx.AsyncClient(timeout=settings.cloud_tasks_timeout_seconds) as client:
            await enqueue_cloud_tasks_http_task(
                queue_path=queue_path,
                target_url=delivery_url,
                payload=delivery_payload,
                headers=delivery_headers,
                task_id=f"outbox-{target_domain}-{envelope_dict.get('event_id')}",
                http_client=client,
            )
        return True

    async with httpx.AsyncClient(timeout=settings.internal_http_timeout_seconds) as client:
        resp = await client.post(
            delivery_url,
            json=delivery_payload,
            headers=delivery_headers,
        )
        resp.raise_for_status()
    return True


async def deliver_outbox_record(
    source_db: AsyncSession,
    outbox_row: Dict[str, Any],
    *,
    monolith_db: Optional[AsyncSession] = None,
) -> bool:
    """Deliver a single outbox record and mark it PUBLISHED or schedule retry."""
    now = datetime.now(timezone.utc)
    envelope = outbox_row["payload_json"]
    event_type = str(outbox_row["event_type"])
    targets = _domains_for_event(event_type)
    row_id = str(outbox_row["id"])

    try:
        for domain in targets:
            await _deliver_to_single_domain(
                domain, envelope, monolith_db=monolith_db
            )
        await source_db.execute(
            update(_OUTBOX_TABLE)
            .where(_OUTBOX_TABLE.c.id == row_id)
            .values(
                status=OutboxStatus.PUBLISHED.value,
                published_at=now,
                lease_owner=None,
                lease_expires_at=None,
                last_error=None,
            )
        )
        await source_db.commit()
        return True
    except Exception as exc:
        logger.warning(
            "Outbox delivery failed for id=%s type=%s: %s",
            row_id,
            event_type,
            exc,
        )
        next_attempts = int(outbox_row.get("attempts") or 0) + 1
        max_attempts = settings.outbox_max_attempts
        new_status = (
            OutboxStatus.DEAD_LETTER.value
            if next_attempts >= max_attempts
            else OutboxStatus.PENDING.value
        )
        backoff_sec = min(3600, 15 * (2 ** min(8, next_attempts)))
        await source_db.execute(
            update(_OUTBOX_TABLE)
            .where(_OUTBOX_TABLE.c.id == row_id)
            .values(
                status=new_status,
                attempts=next_attempts,
                next_attempt_at=now + timedelta(seconds=backoff_sec),
                lease_owner=None,
                lease_expires_at=None,
                last_error=str(exc)[:1000],
            )
        )
        await source_db.commit()
        return False


async def dispatch_after_commit(
    source_db: AsyncSession,
    outbox_rows: Sequence[Dict[str, Any]],
    *,
    monolith_db: Optional[AsyncSession] = None,
) -> None:
    """
    Post-commit hook that performs prompt local/HTTP dispatch when enabled,
    while always leaving the outbox table authoritative if disabled or on transient error.
    """
    if not outbox_rows:
        return
    if not settings.outbox_inline_dispatch:
        return
    if settings.outbox_dispatch_mode == "deferred":
        return

    for row in outbox_rows:
        try:
            await deliver_outbox_record(
                source_db, row, monolith_db=monolith_db
            )
        except Exception as exc:
            logger.warning("Post-commit outbox dispatch deferred: %s", exc)


async def sweep_pending_outbox_events(
    source_db: AsyncSession,
    *,
    domain: str,
    limit: int = 50,
    monolith_db: Optional[AsyncSession] = None,
) -> OutboxSweepResponse:
    """Claim and deliver due PENDING outbox events (15-60m safety sweeper)."""
    now = datetime.now(timezone.utc)
    worker_id = f"sweeper-{uuid.uuid4().hex[:8]}"
    lease_until = now + timedelta(seconds=60)

    due_stmt = (
        select(_OUTBOX_TABLE)
        .where(
            _OUTBOX_TABLE.c.status == OutboxStatus.PENDING.value,
            or_(
                _OUTBOX_TABLE.c.next_attempt_at.is_(None),
                _OUTBOX_TABLE.c.next_attempt_at <= now,
            ),
            or_(
                _OUTBOX_TABLE.c.lease_expires_at.is_(None),
                _OUTBOX_TABLE.c.lease_expires_at <= now,
            ),
        )
        .order_by(_OUTBOX_TABLE.c.created_at.asc())
        .limit(limit)
    )
    rows = [dict(r._mapping) for r in (await source_db.execute(due_stmt)).fetchall()]

    attempted = 0
    published = 0
    failed = 0
    dead_lettered = 0
    errors: List[str] = []

    for row in rows:
        claim_stmt = (
            update(_OUTBOX_TABLE)
            .where(
                and_(
                    _OUTBOX_TABLE.c.id == row["id"],
                    _OUTBOX_TABLE.c.status == OutboxStatus.PENDING.value,
                    or_(
                        _OUTBOX_TABLE.c.lease_expires_at.is_(None),
                        _OUTBOX_TABLE.c.lease_expires_at <= now,
                    ),
                )
            )
            .values(lease_owner=worker_id, lease_expires_at=lease_until)
        )
        claim_res = await source_db.execute(claim_stmt)
        await source_db.commit()
        if (claim_res.rowcount or 0) == 0:
            continue

        attempted += 1
        ok = await deliver_outbox_record(
            source_db, row, monolith_db=monolith_db
        )
        if ok:
            published += 1
        else:
            failed += 1
            refreshed = (
                await source_db.execute(
                    select(_OUTBOX_TABLE.c.status, _OUTBOX_TABLE.c.last_error).where(
                        _OUTBOX_TABLE.c.id == row["id"]
                    )
                )
            ).fetchone()
            if refreshed and refreshed[0] == OutboxStatus.DEAD_LETTER.value:
                dead_lettered += 1
            if refreshed and refreshed[1]:
                errors.append(str(refreshed[1]))

    return OutboxSweepResponse(
        domain=domain,
        attempted=attempted,
        published=published,
        failed=failed,
        dead_lettered=dead_lettered,
        errors=errors,
    )
