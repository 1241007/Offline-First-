"""Shared Alembic DDL helpers for transactional Outbox & Inbox tables."""

from __future__ import annotations

from typing import Optional

from alembic import op
import sqlalchemy as sa
from sqlalchemy import text
from sqlalchemy.dialects import postgresql


def create_outbox_and_inbox_tables(runtime_role: Optional[str] = None) -> None:
    """Create outbox_events and inbox_events tables plus optional Postgres role grants."""
    op.create_table(
        "outbox_events",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("event_id", sa.String(length=36), nullable=False),
        sa.Column("event_type", sa.String(length=100), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("aggregate_id", sa.String(length=255), nullable=False),
        sa.Column("correlation_id", sa.String(length=64), nullable=False),
        sa.Column("idempotency_key", sa.String(length=255), nullable=True),
        sa.Column(
            "payload_json",
            postgresql.JSONB(astext_type=sa.Text()).with_variant(sa.JSON(), "sqlite"),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="PENDING"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_owner", sa.String(length=128), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("event_id", name="uq_outbox_events_event_id"),
    )
    op.create_index(
        "ix_outbox_events_status_next_attempt",
        "outbox_events",
        ["status", "next_attempt_at"],
        unique=False,
    )
    op.create_index(
        "ix_outbox_events_event_type_created",
        "outbox_events",
        ["event_type", "created_at"],
        unique=False,
    )

    op.create_table(
        "inbox_events",
        sa.Column("event_id", sa.String(length=36), nullable=False),
        sa.Column("event_type", sa.String(length=100), nullable=False),
        sa.Column("aggregate_id", sa.String(length=255), nullable=True),
        sa.Column("correlation_id", sa.String(length=64), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="PROCESSED"),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("event_id"),
    )
    op.create_index(
        "ix_inbox_events_type_status",
        "inbox_events",
        ["event_type", "status"],
        unique=False,
    )
    op.create_index(
        "ix_inbox_events_aggregate_type",
        "inbox_events",
        ["aggregate_id", "event_type"],
        unique=False,
    )

    if runtime_role:
        bind = op.get_bind()
        if bind.dialect.name == "postgresql":
            bind.execute(
                text(
                    f"""
                    DO $$
                    BEGIN
                        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{runtime_role}') THEN
                            GRANT SELECT, INSERT, UPDATE, DELETE
                            ON TABLE outbox_events, inbox_events
                            TO {runtime_role};
                        END IF;
                    END $$;
                    """
                )
            )


def drop_outbox_and_inbox_tables() -> None:
    op.drop_index("ix_inbox_events_aggregate_type", table_name="inbox_events")
    op.drop_index("ix_inbox_events_type_status", table_name="inbox_events")
    op.drop_table("inbox_events")

    op.drop_index("ix_outbox_events_event_type_created", table_name="outbox_events")
    op.drop_index("ix_outbox_events_status_next_attempt", table_name="outbox_events")
    op.drop_table("outbox_events")
