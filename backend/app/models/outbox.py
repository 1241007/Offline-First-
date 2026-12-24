"""Monolith ORM bindings for transactional Outbox & Inbox tables."""

from app.core.database import Base
from app.core.outbox import make_outbox_inbox_models

OutboxEvent, InboxEvent = make_outbox_inbox_models(Base)

__all__ = ["OutboxEvent", "InboxEvent"]
