"""AI domain SQLAlchemy models (zero cross-DB FKs)."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, List, Optional

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from app.core.outbox import make_outbox_inbox_models

DEFAULT_EMBEDDING_MODEL = "intfloat/multilingual-e5-small"
DEFAULT_EMBEDDING_VERSION = "1.0"


class AIBase(DeclarativeBase):
    pass


class Conversation(AIBase):
    __tablename__ = "conversations"
    __table_args__ = (Index("ix_conversations_user_id", "user_id"),)

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    user_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    title: Mapped[str] = mapped_column(String(255), default="New Conversation")
    is_archived: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_pinned: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    draft_text: Mapped[Optional[str]] = mapped_column(
        String(4000), default="", nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )

    messages: Mapped[list["Message"]] = relationship(
        "Message",
        back_populates="conversation",
        cascade="all, delete-orphan",
        order_by="Message.created_at",
    )


class Message(AIBase):
    __tablename__ = "messages"
    __table_args__ = (
        Index("ix_messages_conversation_id", "conversation_id"),
        Index("ix_messages_conversation_created", "conversation_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    parent_id: Mapped[Optional[str]] = mapped_column(
        String(36), nullable=True, default=None
    )
    is_edited: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )

    conversation: Mapped["Conversation"] = relationship(
        "Conversation", back_populates="messages"
    )


class UserMemory(AIBase):
    __tablename__ = "user_memories"
    __table_args__ = (
        Index("ix_user_memories_user_id", "user_id"),
        Index("ix_user_memories_user_active", "user_id", "active"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    category: Mapped[str] = mapped_column(String(50), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    importance: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)
    confidence: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)
    source_conversation_id: Mapped[Optional[str]] = mapped_column(
        String(36), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    last_used_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class ChatGenerationRequest(AIBase):
    """Durable idempotency, lease-fencing, and SSE state for chat streaming."""

    __tablename__ = "chat_generation_requests"
    __table_args__ = (
        UniqueConstraint(
            "user_id",
            "conversation_id",
            "client_message_id",
            name="uq_chat_gen_user_conv_client_msg",
        ),
        Index("ix_chat_gen_status_lease", "status", "lease_expires_at"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    # Opaque Auth subject identity (no cross-database foreign key)
    user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    conversation_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    client_message_id: Mapped[str] = mapped_column(String(128), nullable=False)
    user_message_id: Mapped[str] = mapped_column(String(36), nullable=False)
    assistant_message_id: Mapped[str] = mapped_column(String(36), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)

    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="IN_PROGRESS"
    )
    lease_owner: Mapped[Optional[str]] = mapped_column(String(128), nullable=True)
    lease_expires_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    heartbeat_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    cancel_requested_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    retryable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    progress_seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    partial_content: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    citations_payload: Mapped[Optional[Any]] = mapped_column(
        JSONB().with_variant(JSON, "sqlite"), nullable=True
    )
    response_metadata: Mapped[Optional[Any]] = mapped_column(
        JSONB().with_variant(JSON, "sqlite"), nullable=True
    )
    error_detail: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )


class SyllabusDocument(AIBase):
    __tablename__ = "syllabus_documents"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    source: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    board: Mapped[str] = mapped_column(String(50), nullable=False)
    class_grade: Mapped[str] = mapped_column(String(20), nullable=False)
    subject: Mapped[str] = mapped_column(String(100), nullable=False)
    language: Mapped[str] = mapped_column(String(20), default="en")
    chapter: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    source_url: Mapped[Optional[str]] = mapped_column(String(1000), nullable=True)
    content_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    corpus_version: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    ingestion_status: Mapped[str] = mapped_column(String(20), default="pending")
    chunk_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    chunks: Mapped[List["SyllabusChunk"]] = relationship(
        "SyllabusChunk", back_populates="document", cascade="all, delete-orphan"
    )


class SyllabusChunk(AIBase):
    __tablename__ = "syllabus_chunks"
    __table_args__ = (
        UniqueConstraint(
            "class_grade",
            "document_id",
            "chunk_index",
            name="uq_sc_class_doc_chunk_idx",
        ),
        Index("idx_sc_board_class_subject", "board", "class_grade", "subject"),
        Index("idx_sc_document_id", "document_id"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    document_id: Mapped[Optional[str]] = mapped_column(
        String(36),
        ForeignKey("syllabus_documents.id", ondelete="CASCADE"),
        nullable=True,
    )
    content: Mapped[str] = mapped_column(Text, nullable=False)
    chunk_index: Mapped[int] = mapped_column(Integer, default=0)
    board: Mapped[str] = mapped_column(String(50), nullable=False)
    class_grade: Mapped[str] = mapped_column(
        String(20), primary_key=True, nullable=False
    )
    subject: Mapped[str] = mapped_column(String(100), nullable=False)
    chapter: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    section: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    language: Mapped[str] = mapped_column(String(20), default="en")
    textbook_title: Mapped[Optional[str]] = mapped_column(String(500), nullable=True)
    page_reference: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    source_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    corpus_version: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    content_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    embedding_model: Mapped[str] = mapped_column(
        String(100), default=DEFAULT_EMBEDDING_MODEL
    )
    embedding_version: Mapped[str] = mapped_column(
        String(50), default=DEFAULT_EMBEDDING_VERSION
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    document: Mapped[Optional["SyllabusDocument"]] = relationship(
        "SyllabusDocument", back_populates="chunks"
    )


class LearnerContextProjection(AIBase):
    """AI-owned cached projection of learner curriculum context."""

    __tablename__ = "learner_context_projections"
    __table_args__ = (
        Index("ix_learner_ctx_proj_account_status", "account_status"),
    )

    user_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    context_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    education_mode: Mapped[str] = mapped_column(
        String(20), nullable=False, default="general", server_default="general"
    )
    board: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    class_grade: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)
    subject: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    preferred_language: Mapped[str] = mapped_column(
        String(20), nullable=False, default="en", server_default="en"
    )
    account_status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="active", server_default="active"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )


class AIGenerationJob(AIBase):
    """Durable async generation job owned exclusively by the AI domain."""

    __tablename__ = "ai_generation_jobs"
    __table_args__ = (
        UniqueConstraint(
            "requester_service",
            "idempotency_key",
            name="uq_ai_gen_jobs_req_svc_idem",
        ),
        Index("ix_ai_gen_jobs_requester_user_id", "requester_user_id"),
        Index("ix_ai_gen_jobs_roadmap_job_id", "roadmap_job_id"),
        Index("ix_ai_gen_jobs_status_created", "status", "created_at"),
    )

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid.uuid4())
    )
    requester_service: Mapped[str] = mapped_column(
        String(50), nullable=False, default="roadmap"
    )
    requester_user_id: Mapped[str] = mapped_column(String(36), nullable=False)
    roadmap_job_id: Mapped[Optional[str]] = mapped_column(String(36), nullable=True)
    capability_id: Mapped[str] = mapped_column(String(80), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    input_schema_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default="1"
    )
    request_payload: Mapped[dict[str, Any]] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=False, default=dict
    )
    result_payload: Mapped[Optional[dict[str, Any]]] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=True
    )
    usage_metadata: Mapped[dict[str, Any]] = mapped_column(
        JSON().with_variant(JSONB, "postgresql"), nullable=False, default=dict
    )
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="QUEUED", server_default="QUEUED"
    )
    max_tokens: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    timeout_seconds: Mapped[float] = mapped_column(
        Float, nullable=False, default=45.0, server_default="45.0"
    )
    error_code: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    error_message: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )
    completed_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


AIOutboxEvent, AIInboxEvent = make_outbox_inbox_models(AIBase)
