import asyncio
import uuid
import json
import logging
from contextlib import aclosing
from datetime import datetime, timezone
from typing import Any, Optional, AsyncIterator
from fastapi import HTTPException
from langgraph.errors import GraphRecursionError
from sqlalchemy.ext.asyncio import AsyncSession
from app.graphs import build_graph_config, chat_graph, run_chat_graph
from app.observability.langsmith_config import build_trace_metadata
from app.observability.redaction import redact_secrets
from app.observability.tracing import (
    safe_set_usage_metadata,
    safe_trace,
    safe_update_run,
)
from app.repositories.chat_repository import ChatRepository
from app.repositories.profile_repository import ProfileRepository
from app.services.openrouter_service import (
    openrouter_service,
    clean_fallback_title,
    OpenRouterError,
    OpenRouterPaymentError,
    OpenRouterAuthError,
    OpenRouterRateLimitError,
)
gemini_service = openrouter_service  # Backwards compatibility alias
from app.services.memory_service import MemoryService
from app.services.routing_service import routing_service
from app.services.domain_policy import domain_policy_service
from app.services.supabase_retrieval_service import SupabaseRetrievalService
from app.schemas.rag import RAGRequestContext, RouteDecision, EvidenceOutcome, AppMode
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



class ChatService:
    def __init__(self, db: AsyncSession):
        self.db = db
        self.repo = ChatRepository(db)
        self.memory_service = MemoryService(db)

    async def create_conversation(
        self,
        user_id: str,
        title: str = "New Conversation",
        conversation_id: Optional[str] = None
    ) -> Conversation:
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
        conv = await self.repo.get_conversation(conversation_id)
        if not conv:
            raise HTTPException(status_code=404, detail="Conversation not found")
        if conv.user_id is not None and conv.user_id != user_id:
            raise HTTPException(status_code=403, detail="Forbidden: conversation does not belong to user")
        return conv

    async def get_or_create_conversation(
        self, conversation_id: str, user_id: str, title: str = "New Conversation"
    ) -> Conversation:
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
    ) -> AsyncIterator[str]:
        """
        Server-Sent Events (SSE) generator for streaming AI responses with intelligent RAG routing.
        Handles client disconnection / Stop generation gracefully by saving partial text.
        """
        root_metadata = build_trace_metadata(
            user_id=user_id,
            surface="chat_stream",
            extra={
                "conversation_id": conversation_id,
                "explanation_mode": explanation_mode,
                "app_mode": app_mode,
                "board": board,
                "class_grade": class_grade,
                "subject": subject,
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
                "app_mode": app_mode,
                "board": board,
                "class_grade": class_grade,
                "subject": subject,
                "selected_chapter": selected_chapter,
            },
            metadata=root_metadata,
            exceptions_to_handle=(GeneratorExit,),
        ) as root_run:
            conv = await self.get_or_create_conversation(conversation_id, user_id)
            initial_title = conv.title

            # 1-4. Profile resolution, memory extraction/retrieval, normalization, and user message save
            async with safe_trace(
                "ChatService.context_and_memory",
                run_type="chain",
                inputs={
                    "conversation_id": conversation_id,
                    "user_id": user_id,
                    "content": content,
                },
                metadata={"surface": "chat_stream"},
            ) as ctx_run:
                profile_repo = ProfileRepository(self.db)
                profile = await profile_repo.get_by_user_id(user_id)

                eff_mode_str = app_mode or (
                    "student" if profile and profile.education_mode == "school" else "general"
                )
                eff_app_mode = (
                    AppMode.STUDENT
                    if eff_mode_str.lower() in ("student", "school")
                    else AppMode.GENERAL
                )
                if profile and profile.education_mode == "school":
                    # In school mode, trusted profile curriculum takes strict precedence over untrusted client parameters
                    eff_board = profile.board or board
                    eff_class = profile.class_grade or class_grade
                    eff_subject = profile.subject or subject
                    eff_language = profile.preferred_language or language or "en"
                else:
                    eff_board = board or (profile.board if profile else None)
                    eff_class = class_grade or (profile.class_grade if profile else None)
                    eff_subject = subject or (profile.subject if profile else None)
                    eff_language = language or (profile.preferred_language if profile else "en")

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
                user_msg_id = user_msg.id

                safe_update_run(
                    ctx_run,
                    outputs={
                        "user_message_id": user_msg_id,
                        "eff_app_mode": eff_app_mode.value,
                        "board": eff_board,
                        "class_grade": eff_class,
                        "subject": eff_subject,
                        "memory_found": bool(memory_context),
                    },
                    metadata={
                        "eff_app_mode": eff_app_mode.value,
                        "board": eff_board,
                        "class_grade": eff_class,
                        "subject": eff_subject,
                        "memory_found": bool(memory_context),
                    },
                    end=True,
                )

            # Reserve assistant message ID up front and initialize stream lifecycle state before yielding
            assistant_id = str(uuid.uuid4())
            accumulated_chunks: list[str] = []
            stream_interrupted = False
            client_disconnected = False
            disconnect_reason: Optional[str] = None
            error_code: Optional[str] = None
            error_summary: Optional[str] = None
            recent: list[Message] = []
            route_decision: Optional[RouteDecision] = None
            standalone_query: Optional[str] = None
            evidence_outcome: Optional[str] = None
            citation_count = 0
            llm_telemetry: dict[str, Any] = {}
            new_title: Optional[str] = None

            try:
                try:
                    # Yield initial metadata
                    yield f"data: {json.dumps({'type': 'metadata', 'user_message_id': user_msg_id, 'assistant_message_id': assistant_id})}\n\n"

                    # 5. Build recent conversation history
                    recent = await self.repo.get_recent_messages(
                        conversation_id=conversation_id,
                        limit=settings.chat_context_messages,
                    )
                    history = []
                    for msg in recent:
                        role = "user" if msg.role == "user" else "model"
                        history.append({"role": role, "parts": [msg.content]})

                    # 6. Build RAG Request Context
                    rag_context = RAGRequestContext(
                        execution_mode="ONLINE",
                        app_mode=eff_app_mode,
                        board=eff_board,
                        class_grade=eff_class,
                        subject=eff_subject,
                        language=eff_language,
                        explanation_mode=explanation_mode,
                        selected_chapter=selected_chapter,
                        conversation_history=history,
                    )

                    llm_telemetry = {}
                    graph_config = build_graph_config(
                        {
                            "db": self.db,
                            "repo": self.repo,
                            "rag_context": rag_context,
                            "telemetry_slot": llm_telemetry,
                        }
                    )
                    initial_state = {
                        "mode": "stream",
                        "conversation_id": conversation_id,
                        "student_message": content,
                        "normalized_content": normalized_content,
                        "memory_context": memory_context,
                        "explanation_mode": explanation_mode,
                        "history": history,
                        "app_mode": eff_app_mode.value,
                        "board": eff_board,
                        "class_grade": eff_class,
                        "subject": eff_subject,
                        "language": eff_language,
                        "selected_chapter": selected_chapter,
                        "surface": "chat_stream",
                    }
                    async with aclosing(
                        chat_graph.astream(
                            initial_state,
                            config=graph_config,
                            stream_mode=["custom", "updates"],
                        )
                    ) as graph_stream:
                        async for mode, chunk in graph_stream:
                            if mode == "custom" and isinstance(chunk, dict):
                                if chunk.get("type") == "route":
                                    raw_decision = chunk.get("decision")
                                    try:
                                        route_decision = RouteDecision(raw_decision)
                                    except (TypeError, ValueError):
                                        route_decision = raw_decision
                                    standalone_query = chunk.get("query")
                                elif chunk.get("type") == "citations":
                                    evidence_outcome = chunk.get("outcome")
                                    citation_count = len(chunk.get("citations") or [])
                                elif chunk.get("type") == "token":
                                    accumulated_chunks.append(chunk.get("content", ""))
                                yield f"data: {json.dumps(chunk)}\n\n"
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
                                    if "citation_count" in node_update:
                                        citation_count = node_update["citation_count"]
                except OpenRouterPaymentError as pay_err:
                    stream_interrupted = True
                    error_code = "PAYMENT_REQUIRED"
                    error_summary = redact_secrets(str(pay_err))
                    logger.error(f"OpenRouter payment error in stream conv={conversation_id}: {pay_err}")
                    yield f"data: {json.dumps({'type': 'error', 'error_code': 'PAYMENT_REQUIRED', 'limit_source': pay_err.limit_source, 'reason': pay_err.reason, 'detail': str(pay_err)})}\n\n"
                except OpenRouterAuthError as auth_err:
                    stream_interrupted = True
                    error_code = "AUTH_FAILED"
                    error_summary = redact_secrets(str(auth_err))
                    logger.error(f"OpenRouter auth error in stream conv={conversation_id}: {auth_err}")
                    yield f"data: {json.dumps({'type': 'error', 'error_code': 'AUTH_FAILED', 'detail': 'AI service authentication failed. Please verify API configuration.'})}\n\n"
                except OpenRouterRateLimitError as rate_err:
                    stream_interrupted = True
                    error_code = "RATE_LIMIT_EXCEEDED"
                    error_summary = redact_secrets(str(rate_err))
                    logger.warning(f"OpenRouter rate limit in stream conv={conversation_id}: {rate_err}")
                    yield f"data: {json.dumps({'type': 'error', 'error_code': 'RATE_LIMIT_EXCEEDED', 'detail': 'AI service is temporarily rate limited. Please try again in a moment.'})}\n\n"
                except GraphRecursionError as exc:
                    stream_interrupted = True
                    error_code = "GRAPH_RECURSION_LIMIT"
                    error_summary = redact_secrets(f"{type(exc).__name__}: {exc}")
                    yield f"data: {json.dumps({'type': 'error', 'error_code': 'GRAPH_RECURSION_LIMIT', 'detail': 'AI service could not complete this response safely.'})}\n\n"
                except (GeneratorExit, asyncio.CancelledError):
                    raise
                except Exception as exc:
                    stream_interrupted = True
                    error_code = "STREAM_ERROR"
                    error_summary = redact_secrets(f"{type(exc).__name__}: {exc}")
                    logger.warning(f"Stream interrupted or cancelled for conv={conversation_id}: {exc}")
                    yield f"data: {json.dumps({'type': 'error', 'error_code': 'STREAM_ERROR', 'detail': str(exc)})}\n\n"
            except (GeneratorExit, asyncio.CancelledError) as cancel_exc:
                stream_interrupted = True
                client_disconnected = True
                disconnect_reason = (
                    "client_disconnect"
                    if isinstance(cancel_exc, GeneratorExit)
                    else "cancelled"
                )
                logger.info(
                    f"Stream disconnected ({disconnect_reason}) for conv={conversation_id}"
                )
                raise
            finally:
                # End-to-end Stop generation / disconnect handling: persist accumulated content (even if partial)
                final_text = "".join(accumulated_chunks).strip()
                is_first_message = len(recent) <= 1

                if client_disconnected:
                    if user_msg_id and final_text:
                        try:
                            await asyncio.shield(
                                self.repo.save_message(
                                    conversation_id=conversation_id,
                                    role="assistant",
                                    content=final_text,
                                    message_id=assistant_id,
                                    parent_id=user_msg_id,
                                )
                            )
                        except (Exception, asyncio.CancelledError) as save_exc:
                            logger.warning(
                                f"Failed to persist partial assistant message on disconnect for conv={conversation_id}: {save_exc}"
                            )

                    if initial_title == "New Conversation" and is_first_message:
                        new_title = clean_fallback_title(content)

                    if final_text:
                        try:
                            await asyncio.shield(
                                self.repo.update_conversation(
                                    conversation_id=conversation_id,
                                    title=new_title,
                                )
                            )
                        except (Exception, asyncio.CancelledError) as upd_exc:
                            logger.warning(
                                f"Failed to update conversation on disconnect for conv={conversation_id}: {upd_exc}"
                            )
                else:
                    async with safe_trace(
                        "ChatService.persistence",
                        run_type="chain",
                        inputs={
                            "conversation_id": conversation_id,
                            "assistant_message_id": assistant_id,
                            "has_final_text": bool(final_text),
                        },
                        metadata={"surface": "chat_stream"},
                    ) as persist_run:
                        if user_msg_id and final_text:
                            await self.repo.save_message(
                                conversation_id=conversation_id,
                                role="assistant",
                                content=final_text,
                                message_id=assistant_id,
                                parent_id=user_msg_id,
                            )

                        if initial_title == "New Conversation" and is_first_message:
                            new_title = await _generate_title(content)
                        await self.repo.update_conversation(
                            conversation_id=conversation_id,
                            title=new_title,
                        )
                        safe_update_run(
                            persist_run,
                            outputs={
                                "assistant_message_id": assistant_id,
                                "saved_message": bool(user_msg_id and final_text),
                                "title_updated": bool(new_title),
                            },
                            metadata={
                                "is_first_message": is_first_message,
                                "title_updated": bool(new_title),
                            },
                            end=True,
                        )

                await self.db.refresh(conv, attribute_names=["messages"])

                if stream_interrupted and not client_disconnected:
                    finish_reason = "error"
                elif client_disconnected:
                    finish_reason = "client_disconnect"
                else:
                    finish_reason = (
                        llm_telemetry.get("finish_reason")
                        or getattr(openrouter_service, "last_finish_reason", "stop")
                    )

                is_truncated = (
                    finish_reason in ("length", "error", "client_disconnect")
                    or stream_interrupted
                )

                safe_set_usage_metadata(root_run, llm_telemetry.get("usage_metadata"))
                safe_update_run(
                    root_run,
                    outputs={
                        "output": final_text,
                        "assistant_message_id": assistant_id,
                    },
                    metadata={
                        "route": (
                            getattr(route_decision, "value", route_decision)
                            if route_decision
                            else None
                        ),
                        "evidence_outcome": evidence_outcome,
                        "citation_count": citation_count,
                        "finish_reason": finish_reason,
                        "truncated": is_truncated,
                        "stream_interrupted": stream_interrupted,
                        "client_disconnected": client_disconnected,
                        "disconnect_reason": disconnect_reason,
                        "partial": bool(client_disconnected or stream_interrupted),
                        "accumulated_chars": len(final_text),
                        "error_code": error_code,
                        "model_used": llm_telemetry.get("model_used"),
                        "provider": llm_telemetry.get("provider"),
                        "fallback_used": llm_telemetry.get("fallback_used"),
                    },
                    error=error_summary if (stream_interrupted and not client_disconnected) else None,
                    end=True,
                )

                if not client_disconnected:
                    yield f"data: {json.dumps({'type': 'done', 'assistant_message_id': assistant_id, 'title': new_title or initial_title, 'finish_reason': finish_reason, 'truncated': is_truncated})}\n\n"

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
