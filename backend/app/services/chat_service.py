import anyio
import asyncio
import hashlib
import os
import socket
import struct
import time
import uuid
import json
import logging
from contextlib import aclosing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Optional, AsyncIterator
from fastapi import HTTPException
from langgraph.errors import GraphRecursionError
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from app.core.database import get_domain_session_factory
from app.core.graph_config import build_graph_config
from app.graphs.chat_graph import chat_graph, run_chat_graph
from app.observability.langsmith_config import build_trace_metadata
from app.observability.redaction import redact_secrets
from app.observability.tracing import (
    safe_set_usage_metadata,
    safe_trace,
    safe_update_run,
)
from app.repositories.chat_repository import ChatRepository
from app.services.learner_context_resolver import LearnerContextResolver
from app.services.openrouter_service import (
    openrouter_service,
    clean_fallback_title,
    OpenRouterError,
    OpenRouterPaymentError,
    OpenRouterAuthError,
    OpenRouterRateLimitError,
)
from app.services.memory_service import MemoryService
from app.services.routing_service import routing_service
from app.services.domain_policy import domain_policy_service
from app.services.supabase_retrieval_service import (
    SupabaseRetrievalService,
    ClientEmbeddingPayload,
    _client_embedding_ctx,
    build_client_embedding_payload,
)
from app.schemas.rag import RAGRequestContext, RouteDecision, EvidenceOutcome, AppMode
from app.models.chat_generation_request import ChatGenerationRequest
from app.models.conversation import Conversation
from app.models.message import Message
from app.core.config import settings
from app.core.query_normalizer import normalize_query

logger = logging.getLogger(__name__)


async def _generate_title(first_message: str) -> str:
    """Generate meaningful conversation title using LLM with a bounded timeout and deterministic fallback."""
    try:
        return await asyncio.wait_for(
            openrouter_service.generate_title(first_message),
            timeout=2.0,
        )
    except Exception as e:
        logger.warning(f"Error generating title via LLM, falling back: {e}")
        return clean_fallback_title(first_message)



STREAM_LEASE_SECONDS = 30.0
STREAM_KEEPALIVE_SECONDS = 10.0
STREAM_POLL_MIN_SECONDS = 0.15
STREAM_POLL_MAX_SECONDS = 1.0
STREAM_FLUSH_CHAR_THRESHOLD = 256
STREAM_FLUSH_INTERVAL_SECONDS = 0.5

_IN_PROCESS_CLAIM_LOCKS: dict[tuple[str, str, str], asyncio.Lock] = {}


def _get_claim_lock(user_id: str, conversation_id: str, client_message_id: str) -> asyncio.Lock:
    key = (user_id, conversation_id, client_message_id)
    lock = _IN_PROCESS_CLAIM_LOCKS.get(key)
    if lock is None:
        if len(_IN_PROCESS_CLAIM_LOCKS) > 4096:
            _IN_PROCESS_CLAIM_LOCKS.clear()
        lock = asyncio.Lock()
        _IN_PROCESS_CLAIM_LOCKS[key] = lock
    return lock


def _ensure_utc(dt: Optional[datetime]) -> Optional[datetime]:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def compute_fp32_vector_digest(query_embedding: Optional[tuple[float, ...] | list[float]]) -> Optional[str]:
    """Deterministic SHA-256 digest of little-endian IEEE-754 FP32 vector bytes."""
    if not query_embedding:
        return None
    fp32_bytes = struct.pack(f"<{len(query_embedding)}f", *(float(v) for v in query_embedding))
    return hashlib.sha256(fp32_bytes).hexdigest()


def compute_stream_request_fingerprint(
    *,
    normalized_content: str,
    explanation_mode: str,
    parent_id: Optional[str],
    eff_app_mode: str,
    eff_board: Optional[str],
    eff_class: Optional[str],
    eff_subject: Optional[str],
    eff_language: Optional[str],
    selected_chapter: Optional[str],
    embedding_payload: Optional[ClientEmbeddingPayload],
) -> str:
    """Compute canonical SHA-256 fingerprint for idempotent stream generation requests."""
    payload = {
        "normalized_content": normalized_content,
        "explanation_mode": explanation_mode,
        "parent_id": parent_id,
        "app_mode": eff_app_mode,
        "board": eff_board,
        "class_grade": eff_class,
        "subject": eff_subject,
        "language": eff_language,
        "selected_chapter": selected_chapter,
        "embedding_query": embedding_payload.embedding_query if embedding_payload else None,
        "embedding_model_id": embedding_payload.embedding_model_id if embedding_payload else None,
        "embedding_version": embedding_payload.embedding_version if embedding_payload else None,
        "vector_sha256": compute_fp32_vector_digest(
            embedding_payload.query_embedding if embedding_payload else None
        ),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass
class PreparedStreamGeneration:
    generation_id: str
    conversation_id: str
    user_id: str
    client_message_id: str
    user_message_id: str
    assistant_message_id: str
    initial_title: str
    content: str
    normalized_content: str
    explanation_mode: str
    eff_app_mode: AppMode
    eff_board: Optional[str]
    eff_class: Optional[str]
    eff_subject: Optional[str]
    eff_language: Optional[str]
    selected_chapter: Optional[str]
    memory_context: str
    is_producer: bool
    lease_owner: Optional[str]
    attempt_count: int
    embedding_payload: Optional[ClientEmbeddingPayload]


class ChatService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.repo = ChatRepository(db)
        self.memory_service = MemoryService(db)
        self.context_resolver = LearnerContextResolver(db)

    async def create_conversation(
        self,
        user_id: str,
        title: str = "New Conversation",
        conversation_id: Optional[str] = None
    ) -> Conversation:
        await self.context_resolver.ensure_account_active(user_id)
        return await self.repo.create_conversation(
            user_id=user_id,
            title=title,
            conversation_id=conversation_id
        )

    async def list_conversations(
        self,
        user_id: str,
        limit: int = 20,
        cursor: Optional[str] = None,
        search: Optional[str] = None,
        include_archived: bool = False,
    ):
        await self.context_resolver.ensure_account_active(user_id)
        cursor_dt = None
        if cursor:
            try:
                cursor_dt = datetime.fromisoformat(cursor)
            except Exception:
                cursor_dt = None

        return await self.repo.list_conversations(
            user_id=user_id,
            limit=limit,
            cursor_updated_at=cursor_dt,
            search=search,
            include_archived=include_archived,
        )

    async def get_conversation(self, conversation_id: str, user_id: str) -> Conversation:
        await self.context_resolver.ensure_account_active(user_id)
        conv = await self.repo.get_conversation(conversation_id)
        if not conv:
            raise HTTPException(status_code=404, detail="Conversation not found")
        if conv.user_id is not None and conv.user_id != user_id:
            raise HTTPException(status_code=403, detail="Forbidden: conversation does not belong to user")
        return conv

    async def get_or_create_conversation(
        self,
        conversation_id: str,
        user_id: str,
        title: str = "New Conversation",
        *,
        verify_active: bool = True,
    ) -> Conversation:
        if verify_active:
            await self.context_resolver.ensure_account_active(user_id)
        conv = await self.repo.get_conversation(conversation_id)
        if not conv:
            return await self.repo.create_conversation(
                user_id=user_id, title=title, conversation_id=conversation_id
            )
        if conv.user_id is not None and conv.user_id != user_id:
            raise HTTPException(status_code=403, detail="Forbidden: conversation does not belong to user")
        return conv

    async def get_messages_paginated(
        self,
        conversation_id: str,
        user_id: str,
        limit: int = 30,
        before_timestamp: Optional[str] = None,
    ):
        await self.get_conversation(conversation_id, user_id)
        before_dt = None
        if before_timestamp:
            try:
                before_dt = datetime.fromisoformat(before_timestamp)
            except Exception:
                before_dt = None

        return await self.repo.get_messages_paginated(
            conversation_id=conversation_id,
            limit=limit,
            before_created_at=before_dt,
        )

    async def send_message(
        self,
        conversation_id: str,
        user_id: str,
        content: str,
        explanation_mode: str = "general",
        client_message_id: Optional[str] = None,
        parent_id: Optional[str] = None,
    ) -> tuple[Message, Message]:
        root_metadata = build_trace_metadata(
            user_id=user_id,
            surface="chat_send",
            route="DIRECT",
            extra={
                "conversation_id": conversation_id,
                "explanation_mode": explanation_mode,
            },
        )
        async with safe_trace(
            "EduNova AI Request",
            run_type="chain",
            inputs={
                "conversation_id": conversation_id,
                "user_id": user_id,
                "content": content,
                "explanation_mode": explanation_mode,
            },
            metadata=root_metadata,
        ) as root_run:
            conv = await self.get_conversation(conversation_id, user_id)

            async with safe_trace(
                "ChatService.context_and_memory",
                run_type="chain",
                inputs={
                    "conversation_id": conversation_id,
                    "user_id": user_id,
                    "content": content,
                },
                metadata={"surface": "chat_send"},
            ) as ctx_run:
                await self.memory_service.extract_and_save_memories(
                    user_id=user_id,
                    message_text=content,
                    conversation_id=conversation_id,
                )

                normalized_content = normalize_query(content)
                memory_context = await self.memory_service.get_relevant_memory_context(
                    user_id=user_id,
                    current_prompt=normalized_content,
                    limit=5,
                )
                user_msg = await self.repo.save_message(
                    conversation_id=conversation_id,
                    role="user",
                    content=content,
                    message_id=client_message_id,
                    parent_id=parent_id,
                )
                logger.info(f"Saved user message id={user_msg.id} to conv={conversation_id}")
                safe_update_run(
                    ctx_run,
                    outputs={
                        "user_message_id": user_msg.id,
                        "memory_found": bool(memory_context),
                    },
                    metadata={"memory_found": bool(memory_context)},
                    end=True,
                )

            recent = await self.repo.get_recent_messages(
                conversation_id=conversation_id,
                limit=settings.chat_context_messages,
            )
            history = []
            for msg in recent:
                role = "user" if msg.role == "user" else "model"
                history.append({"role": role, "parts": [msg.content]})

            telemetry_slot: dict[str, Any] = {}
            graph_config = build_graph_config(
                {
                    "db": self.db,
                    "repo": self.repo,
                    "telemetry_slot": telemetry_slot,
                    "raise_on_recursion_error": True,
                }
            )
            initial_state = {
                "mode": "send",
                "conversation_id": conversation_id,
                "student_message": content,
                "normalized_content": normalized_content,
                "memory_context": memory_context,
                "explanation_mode": explanation_mode,
                "history": history,
                "surface": "chat_send",
                "app_mode": "student",
            }
            try:
                result = await run_chat_graph(initial_state, config=graph_config)
            except OpenRouterPaymentError as pay_err:
                safe_update_run(
                    root_run,
                    metadata={
                        "route": "DIRECT",
                        "error_code": "PAYMENT_REQUIRED",
                        "model_used": telemetry_slot.get("model_used"),
                        "provider": telemetry_slot.get("provider"),
                        "fallback_used": telemetry_slot.get("fallback_used"),
                    },
                    end=False,
                )
                raise HTTPException(status_code=402, detail=str(pay_err)) from pay_err
            except OpenRouterAuthError as auth_err:
                safe_update_run(
                    root_run,
                    metadata={
                        "route": "DIRECT",
                        "error_code": "AUTH_FAILED",
                        "model_used": telemetry_slot.get("model_used"),
                        "provider": telemetry_slot.get("provider"),
                        "fallback_used": telemetry_slot.get("fallback_used"),
                    },
                    end=False,
                )
                raise HTTPException(
                    status_code=401,
                    detail="AI service authentication failed. Please check server configuration.",
                ) from auth_err
            except GraphRecursionError as exc:
                safe_update_run(
                    root_run,
                    metadata={
                        "route": "DIRECT",
                        "error_code": "GRAPH_RECURSION_LIMIT",
                        "model_used": telemetry_slot.get("model_used"),
                        "provider": telemetry_slot.get("provider"),
                        "fallback_used": telemetry_slot.get("fallback_used"),
                    },
                    end=False,
                )
                raise HTTPException(
                    status_code=502,
                    detail="AI service temporarily unavailable. Please try again.",
                ) from exc
            except Exception as exc:
                logger.error(
                    "Chat graph failed for conv=%s: %s",
                    conversation_id,
                    type(exc).__name__,
                )
                safe_update_run(
                    root_run,
                    metadata={
                        "route": "DIRECT",
                        "error_code": type(exc).__name__,
                        "model_used": telemetry_slot.get("model_used"),
                        "provider": telemetry_slot.get("provider"),
                        "fallback_used": telemetry_slot.get("fallback_used"),
                    },
                    end=False,
                )
                raise HTTPException(
                    status_code=502,
                    detail="AI service temporarily unavailable. Please try again.",
                ) from exc

            domain_intent = result.get("domain_intent")
            answer_text = result.get("answer_text", "")
            if result.get("short_circuited"):
                assistant_msg = await self.repo.save_message(
                    conversation_id=conversation_id,
                    role="assistant",
                    content=answer_text,
                    parent_id=user_msg.id,
                )
                safe_update_run(
                    root_run,
                    outputs={
                        "output": assistant_msg.content,
                        "assistant_message_id": assistant_msg.id,
                    },
                    metadata={
                        "route": "DIRECT",
                        "short_circuited": True,
                        "domain_intent": domain_intent,
                    },
                    end=True,
                )
                return user_msg, assistant_msg

            async with safe_trace(
                "ChatService.persistence",
                run_type="chain",
                inputs={
                    "conversation_id": conversation_id,
                    "user_message_id": user_msg.id,
                },
                metadata={"surface": "chat_send"},
            ) as persist_run:
                assistant_msg = await self.repo.save_message(
                    conversation_id=conversation_id,
                    role="assistant",
                    content=answer_text,
                    parent_id=user_msg.id,
                )
                logger.info(f"Saved assistant message id={assistant_msg.id}")

                is_first_message = (result.get("recent_count") or 0) <= 1
                new_title = None
                if conv.title == "New Conversation" and is_first_message:
                    new_title = await _generate_title(content)
                await self.repo.update_conversation(
                    conversation_id=conversation_id,
                    title=new_title,
                )
                safe_update_run(
                    persist_run,
                    outputs={
                        "assistant_message_id": assistant_msg.id,
                        "title_updated": bool(new_title),
                    },
                    metadata={
                        "is_first_message": is_first_message,
                        "title_updated": bool(new_title),
                    },
                    end=True,
                )

            safe_set_usage_metadata(root_run, telemetry_slot.get("usage_metadata"))
            safe_update_run(
                root_run,
                outputs={
                    "output": answer_text,
                    "assistant_message_id": assistant_msg.id,
                },
                metadata={
                    "route": "DIRECT",
                    "model_used": telemetry_slot.get("model_used"),
                    "provider": telemetry_slot.get("provider"),
                    "finish_reason": telemetry_slot.get("finish_reason"),
                    "fallback_used": telemetry_slot.get("fallback_used"),
                },
                end=True,
            )

            return user_msg, assistant_msg

    def _get_session_factory(self):
        bind = getattr(self.db, "bind", None)
        if isinstance(bind, AsyncEngine):
            return async_sessionmaker(bind, expire_on_commit=False)
        return get_domain_session_factory("ai")

    async def _fenced_generation_update(
        self,
        session: AsyncSession,
        *,
        generation_id: str,
        expected_lease_owner: str,
        expected_attempt_count: int,
        now: datetime,
        **values: Any,
    ) -> int:
        """Apply a lease- and attempt-fenced update to ChatGenerationRequest."""
        stmt = (
            update(ChatGenerationRequest)
            .where(
                ChatGenerationRequest.id == generation_id,
                ChatGenerationRequest.lease_owner == expected_lease_owner,
                ChatGenerationRequest.attempt_count == expected_attempt_count,
                ChatGenerationRequest.status == "IN_PROGRESS",
                ChatGenerationRequest.lease_expires_at > now,
            )
            .values(**values)
        )
        result = await session.execute(stmt)
        return int(result.rowcount or 0)

    async def prepare_stream_generation(
        self,
        *,
        conversation_id: str,
        user_id: str,
        content: str,
        explanation_mode: str = "general",
        client_message_id: str,
        parent_id: Optional[str] = None,
        app_mode: Optional[str] = None,
        board: Optional[str] = None,
        class_grade: Optional[str] = None,
        subject: Optional[str] = None,
        language: Optional[str] = "en",
        selected_chapter: Optional[str] = None,
        query_embedding: Optional[list[float]] = None,
        embedding_query: Optional[str] = None,
        embedding_model_id: Optional[str] = None,
        embedding_version: Optional[str] = None,
    ) -> PreparedStreamGeneration:
        """
        Resolve server-authoritative curriculum context, compute request fingerprint,
        and perform a short atomic claim/lookup on ChatGenerationRequest before SSE starts.
        Raises HTTP 409 if client_message_id is reused with a mismatched fingerprint.
        """
        resolved = await self.context_resolver.resolve_curriculum_context(user_id)
        conv = await self.get_or_create_conversation(
            conversation_id, user_id, verify_active=False
        )
        initial_title = conv.title

        (
            eff_app_mode,
            eff_board,
            eff_class,
            eff_subject,
            eff_language,
        ) = resolved.resolve_stream_rag_params(
            requested_app_mode=app_mode,
            board=board,
            class_grade=class_grade,
            subject=subject,
            language=language,
        )

        await self.memory_service.extract_and_save_memories(
            user_id=user_id,
            message_text=content,
            conversation_id=conversation_id,
        )

        normalized_content = normalize_query(content)
        memory_context = await self.memory_service.get_relevant_memory_context(
            user_id=user_id,
            current_prompt=normalized_content,
            limit=5,
        )

        raw_embedding_payload = build_client_embedding_payload(
            query_embedding,
            embedding_query,
            embedding_model_id,
            embedding_version,
        )
        fingerprint = compute_stream_request_fingerprint(
            normalized_content=normalized_content,
            explanation_mode=explanation_mode,
            parent_id=parent_id,
            eff_app_mode=eff_app_mode.value,
            eff_board=eff_board,
            eff_class=eff_class,
            eff_subject=eff_subject,
            eff_language=eff_language,
            selected_chapter=selected_chapter,
            embedding_payload=raw_embedding_payload,
        )
        # General Mode ignores client embeddings; Student Mode keeps payload for ContextVar
        scoped_embedding_payload = (
            raw_embedding_payload if eff_app_mode == AppMode.STUDENT else None
        )

        session_factory = self._get_session_factory()
        owner_id = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:12]}"
        now = datetime.now(timezone.utc)
        lease_expires_at = now + timedelta(seconds=STREAM_LEASE_SECONDS)

        new_gen_id = str(uuid.uuid4())
        new_user_msg_id = str(uuid.uuid4())
        new_assistant_msg_id = str(uuid.uuid4())

        is_producer = False
        active_owner: Optional[str] = None
        active_attempt = 1
        generation_id = new_gen_id
        user_msg_id = new_user_msg_id
        assistant_msg_id = new_assistant_msg_id

        claim_lock = _get_claim_lock(user_id, conversation_id, client_message_id)
        async with claim_lock, session_factory() as claim_db:
            try:
                claim_row = ChatGenerationRequest(
                    id=new_gen_id,
                    user_id=user_id,
                    conversation_id=conversation_id,
                    client_message_id=client_message_id,
                    user_message_id=new_user_msg_id,
                    assistant_message_id=new_assistant_msg_id,
                    request_fingerprint=fingerprint,
                    status="IN_PROGRESS",
                    lease_owner=owner_id,
                    lease_expires_at=lease_expires_at,
                    heartbeat_at=now,
                    attempt_count=1,
                    retryable=True,
                    progress_seq=0,
                    partial_content="",
                    created_at=now,
                    updated_at=now,
                )
                claim_db.add(claim_row)
                claim_db.add(
                    Message(
                        id=new_user_msg_id,
                        conversation_id=conversation_id,
                        role="user",
                        content=content,
                        parent_id=parent_id,
                        is_edited=False,
                        created_at=now,
                    )
                )
                await claim_db.commit()
                is_producer = True
                active_owner = owner_id
                active_attempt = 1
            except IntegrityError:
                await claim_db.rollback()
                existing = None
                for _ in range(5):
                    existing_res = await claim_db.execute(
                        select(ChatGenerationRequest).where(
                            ChatGenerationRequest.user_id == user_id,
                            ChatGenerationRequest.conversation_id == conversation_id,
                            ChatGenerationRequest.client_message_id == client_message_id,
                        )
                    )
                    existing = existing_res.scalar_one_or_none()
                    if existing is not None:
                        break
                    await asyncio.sleep(0.01)
                if existing is None:
                    raise HTTPException(
                        status_code=409,
                        detail="Concurrent generation claim in progress; please retry.",
                    )
                if existing.request_fingerprint != fingerprint:
                    raise HTTPException(
                        status_code=409,
                        detail="client_message_id already exists with a different request payload.",
                    )

                generation_id = existing.id
                user_msg_id = existing.user_message_id
                assistant_msg_id = existing.assistant_message_id
                prev_attempt = existing.attempt_count
                active_attempt = prev_attempt

                if existing.status == "IN_PROGRESS":
                    exp = _ensure_utc(existing.lease_expires_at)
                    if exp is None or exp <= now:
                        if existing.cancel_requested_at is not None:
                            await claim_db.execute(
                                update(ChatGenerationRequest)
                                .where(
                                    ChatGenerationRequest.id == existing.id,
                                    ChatGenerationRequest.status == "IN_PROGRESS",
                                    ChatGenerationRequest.cancel_requested_at.is_not(None),
                                    ChatGenerationRequest.attempt_count == prev_attempt,
                                )
                                .values(
                                    status="CANCELLED",
                                    lease_owner=None,
                                    lease_expires_at=None,
                                    updated_at=now,
                                )
                            )
                            await claim_db.commit()
                        else:
                            reclaim_res = await claim_db.execute(
                                update(ChatGenerationRequest)
                                .where(
                                    ChatGenerationRequest.id == existing.id,
                                    ChatGenerationRequest.status == "IN_PROGRESS",
                                    ChatGenerationRequest.cancel_requested_at.is_(None),
                                    ChatGenerationRequest.attempt_count == prev_attempt,
                                )
                                .values(
                                    lease_owner=owner_id,
                                    lease_expires_at=lease_expires_at,
                                    heartbeat_at=now,
                                    attempt_count=prev_attempt + 1,
                                    progress_seq=0,
                                    partial_content="",
                                    citations_payload=None,
                                    response_metadata=None,
                                    error_detail=None,
                                    updated_at=now,
                                )
                            )
                            await claim_db.commit()
                            if (reclaim_res.rowcount or 0) == 1:
                                is_producer = True
                                active_owner = owner_id
                                active_attempt = prev_attempt + 1
                elif existing.status == "FAILED" and existing.retryable:
                    reclaim_res = await claim_db.execute(
                        update(ChatGenerationRequest)
                        .where(
                            ChatGenerationRequest.id == existing.id,
                            ChatGenerationRequest.status == "FAILED",
                            ChatGenerationRequest.retryable.is_(True),
                            ChatGenerationRequest.attempt_count == prev_attempt,
                        )
                        .values(
                            status="IN_PROGRESS",
                            lease_owner=owner_id,
                            lease_expires_at=lease_expires_at,
                            heartbeat_at=now,
                            cancel_requested_at=None,
                            attempt_count=prev_attempt + 1,
                            progress_seq=0,
                            partial_content="",
                            citations_payload=None,
                            response_metadata=None,
                            error_detail=None,
                            updated_at=now,
                        )
                    )
                    await claim_db.commit()
                    if (reclaim_res.rowcount or 0) == 1:
                        is_producer = True
                        active_owner = owner_id
                        active_attempt = prev_attempt + 1

        return PreparedStreamGeneration(
            generation_id=generation_id,
            conversation_id=conversation_id,
            user_id=user_id,
            client_message_id=client_message_id,
            user_message_id=user_msg_id,
            assistant_message_id=assistant_msg_id,
            initial_title=initial_title,
            content=content,
            normalized_content=normalized_content,
            explanation_mode=explanation_mode,
            eff_app_mode=eff_app_mode,
            eff_board=eff_board,
            eff_class=eff_class,
            eff_subject=eff_subject,
            eff_language=eff_language,
            selected_chapter=selected_chapter,
            memory_context=memory_context,
            is_producer=is_producer,
            lease_owner=active_owner,
            attempt_count=active_attempt,
            embedding_payload=scoped_embedding_payload,
        )

    async def _run_generation_producer(
        self,
        prep: PreparedStreamGeneration,
        *,
        event_queue: Optional[asyncio.Queue[Optional[str]]] = None,
        disconnect_event: Optional[asyncio.Event] = None,
    ) -> None:
        """
        Request-lifetime SSE generation producer:
        - Sets _client_embedding_ctx inside the producer scope and resets in finally.
        - Streams route/citations/token SSE lines directly onto `event_queue` with zero DB polling.
        - Keeps short-lived session_factory() DB checkpoints (partial_content, progress_seq, lease renewal).
        - Detects stop requests (`cancel_requested_at`) and client disconnects immediately.
        - Commits terminal Message/status AND exits `safe_trace` (with `end=True` + metadata)
          BEFORE pushing terminal `done`/`error` SSE onto `event_queue`.
        """
        assert prep.lease_owner is not None
        session_factory = self._get_session_factory()
        ctx_token = _client_embedding_ctx.set(prep.embedding_payload)

        def _push_sse(payload: dict[str, Any]) -> None:
            if event_queue is not None:
                event_queue.put_nowait(f"data: {json.dumps(payload)}\n\n")

        root_metadata = build_trace_metadata(
            user_id=prep.user_id,
            surface="chat_stream",
            extra={
                "conversation_id": prep.conversation_id,
                "explanation_mode": prep.explanation_mode,
                "app_mode": prep.eff_app_mode.value,
                "board": prep.eff_board,
                "class_grade": prep.eff_class,
                "subject": prep.eff_subject,
                "attempt_count": prep.attempt_count,
            },
        )
        accumulated_chunks: list[str] = []
        progress_seq = 0
        first_token_flushed = False
        last_flush_time = time.monotonic()
        chars_since_flush = 0
        route_decision: Optional[RouteDecision] = None
        standalone_query: Optional[str] = None
        evidence_outcome: Optional[str] = None
        citations_data: Optional[dict[str, Any]] = None
        llm_telemetry: dict[str, Any] = {}
        cancelled_by_user = False
        client_disconnected = False
        fenced_out = False
        error_code: Optional[str] = None
        error_detail: Optional[str] = None
        retryable = True
        recent_count = 0
        terminal_event: Optional[dict[str, Any]] = None

        async def _check_cancel_and_flush(force: bool = False) -> bool:
            nonlocal progress_seq, last_flush_time, chars_since_flush, cancelled_by_user, fenced_out
            now_mono = time.monotonic()
            if (
                not force
                and chars_since_flush < STREAM_FLUSH_CHAR_THRESHOLD
                and (now_mono - last_flush_time) < STREAM_FLUSH_INTERVAL_SECONDS
            ):
                return True

            now_utc = datetime.now(timezone.utc)
            async with session_factory() as flush_db:
                cancel_res = await flush_db.execute(
                    select(ChatGenerationRequest.cancel_requested_at).where(
                        ChatGenerationRequest.id == prep.generation_id
                    )
                )
                if cancel_res.scalar_one_or_none() is not None:
                    cancelled_by_user = True
                    return False

                progress_seq += 1
                meta_patch: dict[str, Any] = {}
                if route_decision is not None:
                    meta_patch["route"] = getattr(route_decision, "value", route_decision)
                    meta_patch["standalone_query"] = standalone_query
                update_values: dict[str, Any] = {
                    "partial_content": "".join(accumulated_chunks),
                    "progress_seq": progress_seq,
                    "heartbeat_at": now_utc,
                    "lease_expires_at": now_utc + timedelta(seconds=STREAM_LEASE_SECONDS),
                    "updated_at": now_utc,
                }
                if citations_data is not None:
                    update_values["citations_payload"] = citations_data
                if meta_patch:
                    update_values["response_metadata"] = meta_patch

                updated = await self._fenced_generation_update(
                    flush_db,
                    generation_id=prep.generation_id,
                    expected_lease_owner=prep.lease_owner,
                    expected_attempt_count=prep.attempt_count,
                    now=now_utc,
                    **update_values,
                )
                if updated == 0:
                    await flush_db.rollback()
                    fenced_out = True
                    return False
                await flush_db.commit()

            last_flush_time = now_mono
            chars_since_flush = 0
            return True

        try:
            async with safe_trace(
                "EduNova AI Request",
                run_type="chain",
                inputs={
                    "conversation_id": prep.conversation_id,
                    "user_id": prep.user_id,
                    "content": prep.content,
                    "explanation_mode": prep.explanation_mode,
                    "app_mode": prep.eff_app_mode.value,
                    "board": prep.eff_board,
                    "class_grade": prep.eff_class,
                    "subject": prep.eff_subject,
                    "selected_chapter": prep.selected_chapter,
                },
                metadata=root_metadata,
            ) as root_run:
                async with session_factory() as graph_db:
                    graph_repo = ChatRepository(graph_db)
                    recent = await graph_repo.get_recent_messages(
                        conversation_id=prep.conversation_id,
                        limit=settings.chat_context_messages,
                    )
                    recent_count = len(recent)
                    history = []
                    for msg in recent:
                        role = "user" if msg.role == "user" else "model"
                        history.append({"role": role, "parts": [msg.content]})

                    rag_context = RAGRequestContext(
                        execution_mode="ONLINE",
                        app_mode=prep.eff_app_mode,
                        board=prep.eff_board,
                        class_grade=prep.eff_class,
                        subject=prep.eff_subject,
                        language=prep.eff_language,
                        explanation_mode=prep.explanation_mode,
                        selected_chapter=prep.selected_chapter,
                        conversation_history=history,
                    )
                    graph_config = build_graph_config(
                        {
                            "db": graph_db,
                            "repo": graph_repo,
                            "rag_context": rag_context,
                            "telemetry_slot": llm_telemetry,
                        }
                    )
                    initial_state = {
                        "mode": "stream",
                        "conversation_id": prep.conversation_id,
                        "student_message": prep.content,
                        "normalized_content": prep.normalized_content,
                        "memory_context": prep.memory_context,
                        "explanation_mode": prep.explanation_mode,
                        "history": history,
                        "app_mode": prep.eff_app_mode.value,
                        "board": prep.eff_board,
                        "class_grade": prep.eff_class,
                        "subject": prep.eff_subject,
                        "language": prep.eff_language,
                        "selected_chapter": prep.selected_chapter,
                        "surface": "chat_stream",
                    }

                    async def _drive_graph() -> None:
                        nonlocal route_decision, standalone_query, evidence_outcome, citations_data
                        nonlocal chars_since_flush, first_token_flushed
                        async with aclosing(
                            chat_graph.astream(
                                initial_state,
                                config=graph_config,
                                stream_mode=["custom", "updates"],
                            )
                        ) as graph_stream:
                            async for mode, chunk in graph_stream:
                                if disconnect_event is not None and disconnect_event.is_set():
                                    break
                                if mode == "custom" and isinstance(chunk, dict):
                                    ctype = chunk.get("type")
                                    if ctype == "route":
                                        raw_decision = chunk.get("decision")
                                        try:
                                            route_decision = RouteDecision(raw_decision)
                                        except (TypeError, ValueError):
                                            route_decision = raw_decision
                                        standalone_query = chunk.get("query")
                                        _push_sse(
                                            {
                                                "type": "route",
                                                "decision": getattr(
                                                    route_decision, "value", route_decision
                                                ),
                                                "query": standalone_query,
                                            }
                                        )
                                        if not await _check_cancel_and_flush(force=True):
                                            break
                                    elif ctype == "citations":
                                        evidence_outcome = chunk.get("outcome")
                                        cits = chunk.get("citations") or []
                                        citations_data = {
                                            "outcome": evidence_outcome,
                                            "citations": cits,
                                        }
                                        _push_sse(
                                            {
                                                "type": "citations",
                                                "outcome": evidence_outcome,
                                                "citations": cits,
                                                "attempt_count": prep.attempt_count,
                                            }
                                        )
                                        if not await _check_cancel_and_flush(force=True):
                                            break
                                    elif ctype == "token":
                                        tok = chunk.get("content", "")
                                        accumulated_chunks.append(tok)
                                        chars_since_flush += len(tok)
                                        flush_now = not first_token_flushed
                                        if not await _check_cancel_and_flush(force=flush_now):
                                            break
                                        if tok:
                                            _push_sse(
                                                {
                                                    "type": "token",
                                                    "content": tok,
                                                    "attempt_count": prep.attempt_count,
                                                    "progress_seq": progress_seq,
                                                }
                                            )
                                        if flush_now:
                                            first_token_flushed = True
                                elif mode == "updates" and isinstance(chunk, dict):
                                    for node_update in chunk.values():
                                        if not isinstance(node_update, dict):
                                            continue
                                        if "route_decision" in node_update:
                                            raw_decision = node_update["route_decision"]
                                            try:
                                                route_decision = RouteDecision(raw_decision)
                                            except (TypeError, ValueError):
                                                route_decision = raw_decision
                                        if "standalone_query" in node_update:
                                            standalone_query = node_update["standalone_query"]
                                        if "evidence_outcome" in node_update:
                                            evidence_outcome = node_update["evidence_outcome"]

                    try:
                        graph_task = asyncio.create_task(_drive_graph())
                        disconnect_wait = (
                            asyncio.create_task(disconnect_event.wait())
                            if disconnect_event is not None
                            else None
                        )
                        try:
                            while not graph_task.done():
                                wait_set: set[asyncio.Task[Any]] = {graph_task}
                                if disconnect_wait is not None:
                                    wait_set.add(disconnect_wait)
                                done_tasks, _ = await asyncio.wait(
                                    wait_set,
                                    timeout=1.5,
                                    return_when=asyncio.FIRST_COMPLETED,
                                )
                                if disconnect_wait is not None and disconnect_wait in done_tasks:
                                    client_disconnected = True
                                    graph_task.cancel()
                                    try:
                                        await graph_task
                                    except asyncio.CancelledError:
                                        pass
                                    break
                                if not graph_task.done():
                                    # Periodic stop-check even if the LLM stalls between chunks.
                                    async with session_factory() as poll_cancel_db:
                                        cancel_res = await poll_cancel_db.execute(
                                            select(ChatGenerationRequest.cancel_requested_at).where(
                                                ChatGenerationRequest.id == prep.generation_id
                                            )
                                        )
                                        if cancel_res.scalar_one_or_none() is not None:
                                            cancelled_by_user = True
                                            graph_task.cancel()
                                            try:
                                                await graph_task
                                            except asyncio.CancelledError:
                                                pass
                                            break
                            if not client_disconnected and not cancelled_by_user:
                                await graph_task
                        finally:
                            if disconnect_wait is not None and not disconnect_wait.done():
                                disconnect_wait.cancel()
                                try:
                                    await disconnect_wait
                                except asyncio.CancelledError:
                                    pass
                    except OpenRouterPaymentError as pay_err:
                        error_code = "PAYMENT_REQUIRED"
                        error_detail = str(pay_err)
                        retryable = False
                    except OpenRouterAuthError:
                        error_code = "AUTH_FAILED"
                        error_detail = "AI service authentication failed. Please check server configuration."
                        retryable = False
                    except OpenRouterRateLimitError:
                        error_code = "RATE_LIMIT_EXCEEDED"
                        error_detail = "AI service is temporarily rate limited. Please try again in a moment."
                    except GraphRecursionError:
                        error_code = "GRAPH_RECURSION_LIMIT"
                        error_detail = "AI service could not complete this response safely."
                    except asyncio.CancelledError:
                        client_disconnected = True
                    except Exception as exc:
                        error_code = "STREAM_ERROR"
                        error_detail = str(exc)

                if fenced_out:
                    return

                if client_disconnected and not cancelled_by_user and error_code is None:
                    error_code = "CLIENT_DISCONNECTED"
                    error_detail = "Client disconnected before stream completed."
                    retryable = True

                final_text = "".join(accumulated_chunks).strip()
                is_first_message = recent_count <= 1
                new_title: Optional[str] = None
                if (
                    not cancelled_by_user
                    and not client_disconnected
                    and error_code is None
                    and prep.initial_title == "New Conversation"
                    and is_first_message
                ):
                    new_title = await _generate_title(prep.content)

                now_utc = datetime.now(timezone.utc)
                async with session_factory() as final_db:
                    cancel_row = await final_db.execute(
                        select(ChatGenerationRequest.cancel_requested_at).where(
                            ChatGenerationRequest.id == prep.generation_id
                        )
                    )
                    if cancel_row.scalar_one_or_none() is not None:
                        cancelled_by_user = True
                        if error_code == "CLIENT_DISCONNECTED":
                            error_code = None
                            error_detail = None

                    if cancelled_by_user:
                        progress_seq += 1
                        updated = await self._fenced_generation_update(
                            final_db,
                            generation_id=prep.generation_id,
                            expected_lease_owner=prep.lease_owner,
                            expected_attempt_count=prep.attempt_count,
                            now=now_utc,
                            status="CANCELLED",
                            partial_content=final_text,
                            progress_seq=progress_seq,
                            lease_owner=None,
                            lease_expires_at=None,
                            updated_at=now_utc,
                        )
                        if updated == 0:
                            await final_db.rollback()
                            return
                        if final_text:
                            await ChatRepository(final_db).save_message(
                                conversation_id=prep.conversation_id,
                                role="assistant",
                                content=final_text,
                                message_id=prep.assistant_message_id,
                                parent_id=prep.user_message_id,
                            )
                        await final_db.commit()
                        terminal_event = {
                            "type": "done",
                            "assistant_message_id": prep.assistant_message_id,
                            "user_message_id": prep.user_message_id,
                            "title": prep.initial_title,
                            "finish_reason": "cancelled",
                            "truncated": True,
                            "attempt_count": prep.attempt_count,
                            "progress_seq": progress_seq,
                        }
                    elif error_code is not None:
                        progress_seq += 1
                        updated = await self._fenced_generation_update(
                            final_db,
                            generation_id=prep.generation_id,
                            expected_lease_owner=prep.lease_owner,
                            expected_attempt_count=prep.attempt_count,
                            now=now_utc,
                            status="FAILED",
                            partial_content=final_text,
                            progress_seq=progress_seq,
                            retryable=retryable,
                            error_detail=error_detail,
                            response_metadata={"error_code": error_code},
                            lease_owner=None,
                            lease_expires_at=None,
                            updated_at=now_utc,
                        )
                        if updated == 0:
                            await final_db.rollback()
                            return
                        if final_text:
                            await ChatRepository(final_db).save_message(
                                conversation_id=prep.conversation_id,
                                role="assistant",
                                content=final_text,
                                message_id=prep.assistant_message_id,
                                parent_id=prep.user_message_id,
                            )
                        await final_db.commit()
                        terminal_event = {
                            "type": "error",
                            "error_code": error_code,
                            "detail": error_detail or "AI generation failed.",
                            "attempt_count": prep.attempt_count,
                        }
                    else:
                        finish_reason = (
                            llm_telemetry.get("finish_reason")
                            or getattr(openrouter_service, "last_finish_reason", "stop")
                        )
                        is_truncated = finish_reason in ("length", "error")
                        progress_seq += 1
                        resp_meta = {
                            "route": getattr(route_decision, "value", route_decision)
                            if route_decision
                            else None,
                            "standalone_query": standalone_query,
                            "evidence_outcome": evidence_outcome,
                            "title": new_title or prep.initial_title,
                            "finish_reason": finish_reason,
                            "truncated": is_truncated,
                            "user_message_id": prep.user_message_id,
                            "assistant_message_id": prep.assistant_message_id,
                        }
                        updated = await self._fenced_generation_update(
                            final_db,
                            generation_id=prep.generation_id,
                            expected_lease_owner=prep.lease_owner,
                            expected_attempt_count=prep.attempt_count,
                            now=now_utc,
                            status="COMPLETED",
                            partial_content=final_text,
                            progress_seq=progress_seq,
                            citations_payload=citations_data,
                            response_metadata=resp_meta,
                            lease_owner=None,
                            lease_expires_at=None,
                            updated_at=now_utc,
                        )
                        if updated == 0:
                            await final_db.rollback()
                            return
                        if final_text:
                            existing_msg_res = await final_db.execute(
                                select(Message).where(Message.id == prep.assistant_message_id)
                            )
                            existing_msg = existing_msg_res.scalar_one_or_none()
                            if existing_msg:
                                existing_msg.content = final_text
                            else:
                                final_db.add(
                                    Message(
                                        id=prep.assistant_message_id,
                                        conversation_id=prep.conversation_id,
                                        role="assistant",
                                        content=final_text,
                                        parent_id=prep.user_message_id,
                                        is_edited=False,
                                        created_at=now_utc,
                                    )
                                )
                        if new_title:
                            await final_db.execute(
                                update(Conversation)
                                .where(Conversation.id == prep.conversation_id)
                                .values(title=new_title, updated_at=now_utc)
                            )
                        await final_db.commit()
                        terminal_event = {
                            "type": "done",
                            "assistant_message_id": prep.assistant_message_id,
                            "user_message_id": prep.user_message_id,
                            "title": new_title or prep.initial_title,
                            "finish_reason": finish_reason,
                            "truncated": is_truncated,
                            "attempt_count": prep.attempt_count,
                            "progress_seq": progress_seq,
                        }

                safe_set_usage_metadata(root_run, llm_telemetry.get("usage_metadata"))
                trace_finish_reason = llm_telemetry.get("finish_reason") or (
                    "client_disconnect"
                    if client_disconnected
                    else ("cancelled" if cancelled_by_user else ("error" if error_code else None))
                )
                safe_update_run(
                    root_run,
                    outputs={
                        "output": final_text,
                        "assistant_message_id": prep.assistant_message_id,
                    },
                    metadata={
                        "route": getattr(route_decision, "value", route_decision)
                        if route_decision
                        else None,
                        "evidence_outcome": evidence_outcome,
                        "citation_count": len((citations_data or {}).get("citations") or []),
                        "error_code": None if client_disconnected else error_code,
                        "cancelled": cancelled_by_user,
                        "client_disconnected": client_disconnected,
                        "model_used": llm_telemetry.get("model_used"),
                        "provider": llm_telemetry.get("provider"),
                        "finish_reason": trace_finish_reason,
                        "truncated": bool(error_code or client_disconnected or cancelled_by_user)
                        or llm_telemetry.get("finish_reason") in ("length", "error"),
                        "partial": bool(
                            final_text and (cancelled_by_user or client_disconnected or error_code is not None)
                        ),
                        "accumulated_chars": len(final_text),
                    },
                    error=(
                        redact_secrets(error_detail)
                        if (error_detail and not client_disconnected)
                        else None
                    ),
                    end=True,
                )

            # Yield terminal SSE ONLY after safe_trace exits so trace metadata is complete first.
            if terminal_event is not None and not client_disconnected:
                _push_sse(terminal_event)
        except asyncio.CancelledError:
            raise
        except Exception as outer_exc:
            logger.exception("Generation producer failed unexpectedly for %s: %s", prep.generation_id, outer_exc)
            try:
                now_utc = datetime.now(timezone.utc)
                async with session_factory() as err_db:
                    await self._fenced_generation_update(
                        err_db,
                        generation_id=prep.generation_id,
                        expected_lease_owner=prep.lease_owner,
                        expected_attempt_count=prep.attempt_count,
                        now=now_utc,
                        status="FAILED",
                        retryable=True,
                        error_detail=redact_secrets(str(outer_exc)) or "Internal generation error",
                        response_metadata={"error_code": "STREAM_ERROR"},
                        lease_owner=None,
                        lease_expires_at=None,
                        updated_at=now_utc,
                    )
                    await err_db.commit()
            except Exception:
                logger.exception("Failed to mark generation %s as FAILED after outer error", prep.generation_id)
            _push_sse(
                {
                    "type": "error",
                    "error_code": "STREAM_ERROR",
                    "detail": "Internal generation error",
                    "attempt_count": prep.attempt_count,
                }
            )
        finally:
            if event_queue is not None:
                event_queue.put_nowait(None)
            _client_embedding_ctx.reset(ctx_token)

    async def _tail_generation_events(
        self, prep: PreparedStreamGeneration
    ) -> AsyncIterator[str]:
        """
        Cross-instance DB-backed SSE subscriber.
        Polls ChatGenerationRequest with short-lived independent AsyncSessions,
        emits `reset` on attempt_count change, emits `: keepalive\n\n` every 10s,
        and replays COMPLETED citations/tokens/done without invoking LLM or retrieval.
        """
        session_factory = self._get_session_factory()
        yield f"data: {json.dumps({'type': 'metadata', 'user_message_id': prep.user_message_id, 'assistant_message_id': prep.assistant_message_id, 'attempt_count': prep.attempt_count})}\n\n"

        last_attempt: int = prep.attempt_count
        last_seq = 0
        last_len = 0
        emitted_route = False
        emitted_citations = False
        poll_interval = STREAM_POLL_MIN_SECONDS
        last_keepalive = time.monotonic()

        while True:
            async with session_factory() as poll_db:
                res = await poll_db.execute(
                    select(ChatGenerationRequest).where(
                        ChatGenerationRequest.id == prep.generation_id
                    )
                )
                row = res.scalar_one_or_none()

            if row is None:
                yield f"data: {json.dumps({'type': 'error', 'error_code': 'GENERATION_NOT_FOUND', 'detail': 'Generation record disappeared.'})}\n\n"
                return

            progressed = False

            if row.attempt_count != last_attempt:
                yield f"data: {json.dumps({'type': 'reset', 'attempt_count': row.attempt_count, 'assistant_message_id': row.assistant_message_id})}\n\n"
                last_attempt = row.attempt_count
                last_seq = 0
                last_len = 0
                emitted_route = False
                emitted_citations = False
                progressed = True

            meta = row.response_metadata if isinstance(row.response_metadata, dict) else {}
            if not emitted_route and meta.get("route") is not None:
                yield f"data: {json.dumps({'type': 'route', 'decision': meta.get('route'), 'query': meta.get('standalone_query')})}\n\n"
                emitted_route = True
                progressed = True

            if not emitted_citations and isinstance(row.citations_payload, dict):
                yield f"data: {json.dumps({'type': 'citations', 'outcome': row.citations_payload.get('outcome'), 'citations': row.citations_payload.get('citations') or [], 'attempt_count': row.attempt_count})}\n\n"
                emitted_citations = True
                progressed = True

            content_str = row.partial_content or ""
            if row.progress_seq > last_seq or len(content_str) > last_len:
                delta = content_str[last_len:]
                if delta:
                    yield f"data: {json.dumps({'type': 'token', 'content': delta, 'attempt_count': row.attempt_count, 'progress_seq': row.progress_seq})}\n\n"
                last_len = len(content_str)
                last_seq = row.progress_seq
                progressed = True

            if row.status == "COMPLETED":
                yield f"data: {json.dumps({'type': 'done', 'assistant_message_id': row.assistant_message_id, 'user_message_id': row.user_message_id, 'title': meta.get('title') or prep.initial_title, 'finish_reason': meta.get('finish_reason', 'stop'), 'truncated': meta.get('truncated', False), 'attempt_count': row.attempt_count, 'progress_seq': row.progress_seq})}\n\n"
                return

            if row.status == "FAILED":
                yield f"data: {json.dumps({'type': 'error', 'error_code': meta.get('error_code', 'STREAM_ERROR'), 'detail': row.error_detail or 'AI generation failed.', 'attempt_count': row.attempt_count})}\n\n"
                return

            if row.status == "CANCELLED":
                yield f"data: {json.dumps({'type': 'done', 'assistant_message_id': row.assistant_message_id, 'user_message_id': row.user_message_id, 'title': prep.initial_title, 'finish_reason': 'cancelled', 'truncated': True, 'attempt_count': row.attempt_count, 'progress_seq': row.progress_seq})}\n\n"
                return

            now_mono = time.monotonic()
            since_keepalive = now_mono - last_keepalive
            if since_keepalive >= STREAM_KEEPALIVE_SECONDS:
                yield ": keepalive\n\n"
                last_keepalive = now_mono

            poll_interval = (
                STREAM_POLL_MIN_SECONDS
                if progressed
                else min(STREAM_POLL_MAX_SECONDS, poll_interval * 1.5)
            )
            sleep_for = min(
                poll_interval,
                max(0.05, STREAM_KEEPALIVE_SECONDS - (time.monotonic() - last_keepalive)),
            )
            await asyncio.sleep(sleep_for)

    async def request_generation_stop(
        self,
        *,
        conversation_id: str,
        user_id: str,
        client_message_id: str,
    ) -> dict[str, Any]:
        """Durably request cancellation of an active generation across any server instance."""
        await self.get_conversation(conversation_id, user_id)
        session_factory = self._get_session_factory()
        now_utc = datetime.now(timezone.utc)
        async with session_factory() as stop_db:
            await stop_db.execute(
                update(ChatGenerationRequest)
                .where(
                    ChatGenerationRequest.user_id == user_id,
                    ChatGenerationRequest.conversation_id == conversation_id,
                    ChatGenerationRequest.client_message_id == client_message_id,
                    ChatGenerationRequest.status == "IN_PROGRESS",
                )
                .values(cancel_requested_at=now_utc, updated_at=now_utc)
            )
            await stop_db.commit()

            row_res = await stop_db.execute(
                select(ChatGenerationRequest).where(
                    ChatGenerationRequest.user_id == user_id,
                    ChatGenerationRequest.conversation_id == conversation_id,
                    ChatGenerationRequest.client_message_id == client_message_id,
                )
            )
            row = row_res.scalar_one_or_none()
            if row is None:
                raise HTTPException(status_code=404, detail="Generation request not found")

            return {
                "status": "cancelling" if row.status == "IN_PROGRESS" else row.status.lower(),
                "client_message_id": client_message_id,
                "cancel_requested": row.cancel_requested_at is not None,
                "assistant_message_id": row.assistant_message_id,
            }

    async def stream_prepared_generation(
        self, prep: PreparedStreamGeneration
    ) -> AsyncIterator[str]:
        """
        Execute request-lifetime SSE streaming directly on an in-memory asyncio.Queue
        when this instance owns the lease (`prep.is_producer`), or tail DB checkpoints
        when subscribing/replaying (`prep.is_producer == False`).
        """
        if not prep.is_producer:
            async for sse in self._tail_generation_events(prep):
                yield sse
            return

        yield f"data: {json.dumps({'type': 'metadata', 'user_message_id': prep.user_message_id, 'assistant_message_id': prep.assistant_message_id, 'attempt_count': prep.attempt_count})}\n\n"

        event_queue: asyncio.Queue[Optional[str]] = asyncio.Queue()
        disconnect_event = asyncio.Event()
        producer_task = asyncio.create_task(
            self._run_generation_producer(
                prep,
                event_queue=event_queue,
                disconnect_event=disconnect_event,
            )
        )
        last_keepalive = time.monotonic()

        try:
            while True:
                remaining_keepalive = max(
                    0.05, STREAM_KEEPALIVE_SECONDS - (time.monotonic() - last_keepalive)
                )
                try:
                    item = await asyncio.wait_for(
                        event_queue.get(), timeout=remaining_keepalive
                    )
                except asyncio.TimeoutError:
                    now_mono = time.monotonic()
                    if (now_mono - last_keepalive) >= STREAM_KEEPALIVE_SECONDS:
                        yield ": keepalive\n\n"
                        last_keepalive = now_mono
                    continue

                if item is None:
                    break
                last_keepalive = time.monotonic()
                yield item

            await producer_task
        finally:
            with anyio.CancelScope(shield=True):
                if not producer_task.done():
                    disconnect_event.set()
                    try:
                        await asyncio.wait_for(asyncio.shield(producer_task), timeout=5.0)
                    except BaseException:
                        pass

    async def stream_message(
        self,
        conversation_id: str,
        user_id: str,
        content: str,
        explanation_mode: str = "general",
        client_message_id: Optional[str] = None,
        parent_id: Optional[str] = None,
        app_mode: Optional[str] = None,
        board: Optional[str] = None,
        class_grade: Optional[str] = None,
        subject: Optional[str] = None,
        language: Optional[str] = "en",
        selected_chapter: Optional[str] = None,
        query_embedding: Optional[list[float]] = None,
        embedding_query: Optional[str] = None,
        embedding_model_id: Optional[str] = None,
        embedding_version: Optional[str] = None,
    ) -> AsyncIterator[str]:
        """
        Server-Sent Events (SSE) generator for streaming AI responses with durable idempotency.
        """
        prep = await self.prepare_stream_generation(
            conversation_id=conversation_id,
            user_id=user_id,
            content=content,
            explanation_mode=explanation_mode,
            client_message_id=client_message_id or str(uuid.uuid4()),
            parent_id=parent_id,
            app_mode=app_mode,
            board=board,
            class_grade=class_grade,
            subject=subject,
            language=language,
            selected_chapter=selected_chapter,
            query_embedding=query_embedding,
            embedding_query=embedding_query,
            embedding_model_id=embedding_model_id,
            embedding_version=embedding_version,
        )
        async with aclosing(self.stream_prepared_generation(prep)) as sse_stream:
            async for sse in sse_stream:
                yield sse

    async def update_conversation(
        self,
        conversation_id: str,
        user_id: str,
        title: Optional[str] = None,
        is_archived: Optional[bool] = None,
        is_pinned: Optional[bool] = None,
        draft_text: Optional[str] = None,
    ) -> None:
        await self.get_conversation(conversation_id, user_id)
        await self.repo.update_conversation(
            conversation_id=conversation_id,
            title=title,
            is_archived=is_archived,
            is_pinned=is_pinned,
            draft_text=draft_text,
        )

    async def delete_conversation(self, conversation_id: str, user_id: str) -> None:
        await self.context_resolver.ensure_account_active(user_id)
        deleted = await self.repo.delete_conversation(conversation_id, user_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Conversation not found")

    async def sync_messages(
        self,
        user_id: str,
        messages: list,
    ) -> list[str]:
        """
        Idempotent offline-first sync handler for batches of messages.
        Ensures local messages are safely committed remotely without duplicates.
        """
        await self.context_resolver.ensure_account_active(user_id)
        synced_ids = []
        for item in messages:
            try:
                # Ensure conversation exists
                await self.repo.create_conversation(
                    user_id=user_id,
                    conversation_id=item.conversation_id,
                )
                saved = await self.repo.save_message(
                    conversation_id=item.conversation_id,
                    role=item.role,
                    content=item.content,
                    message_id=item.id,
                    parent_id=item.parent_id,
                    created_at=item.created_at,
                )
                synced_ids.append(saved.id)
            except Exception as e:
                logger.error(f"Error syncing message {item.id}: {e}")

        return synced_ids
