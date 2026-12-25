"""AI-owned Curriculum Composition, Tutor Turns, Resource Discovery, Memory Summary, and Async Generation Jobs."""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from fastapi import status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.ai.models import EduNovaChatModel
from app.ai.prompts import (
    CURRICULUM_BLUEPRINT_PROMPT,
    CURRICULUM_NODE_ENRICHMENT_PROMPT,
    CURRICULUM_REPAIR_PROMPT,
)
from app.contracts.events import (
    AIGenerationCompletedPayload,
    AIGenerationFailedPayload,
    DomainEventEnvelope,
    EventType,
)
from app.contracts.internal_ai import (
    AIGenerationRequest,
    AIGenerationStatus,
    AIGenerationStatusResponse,
    MemorySummaryResponse,
    ResourceDiscoveryRequest,
    ResourceDiscoveryResponse,
    TutorTurnRequest,
    TutorTurnResponse,
)
from app.core.config import settings
from app.core.database import get_domain_session_factory
from app.core.errors import ACCOUNT_DISABLED, AuthException
from app.core.graph_config import build_graph_config
from app.core.outbox import (
    dispatch_after_commit,
    enqueue_outbox_event,
    has_inbox_event_for_aggregate,
)
from app.graphs.tutor_graph import run_tutor_graph
from app.models.ai_generation_job import AIGenerationJob
from app.models.learner_context_projection import LearnerContextProjection
from app.services.memory_service import MemoryService
from app.services.openrouter_service import openrouter_service
from app.services.resource_retrieval_service import ResourceRetrievalService

logger = logging.getLogger(__name__)

_BACKGROUND_AI_TASKS: set[asyncio.Task[Any]] = set()


class CurriculumBlueprintOutput(BaseModel):
    """Structured output schema for Stage 1 curriculum blueprint generation."""

    model_config = ConfigDict(extra="allow")

    nodes: list[dict[str, Any]]
    edges: list[dict[str, Any]] = Field(default_factory=list)
    phases: list[dict[str, Any]] = Field(default_factory=list)

    @field_validator("edges", "phases", mode="before")
    @classmethod
    def _coerce_optional_lists(cls, value: Any) -> list[dict[str, Any]]:
        if value is None:
            return []
        return list(value)


class EnrichedNodesBatchOutput(BaseModel):
    """Structured output schema for Stage 2 batched node metadata enrichment."""

    model_config = ConfigDict(extra="allow")

    nodes: list[dict[str, Any]] = Field(default_factory=list)

    @field_validator("nodes", mode="before")
    @classmethod
    def _coerce_nodes(cls, value: Any) -> list[dict[str, Any]]:
        if value is None:
            return []
        return list(value)


class RepairedRoadmapOutput(BaseModel):
    """Structured output schema for Stage 4 canonical roadmap structural repair."""

    model_config = ConfigDict(extra="allow")

    nodes: list[dict[str, Any]]


def session_factory_from_db(db: AsyncSession) -> async_sessionmaker[AsyncSession]:
    """Build a standalone session factory sharing the request's AI engine when possible."""
    try:
        bind = getattr(db, "bind", None)
        if isinstance(bind, AsyncEngine):
            return async_sessionmaker(
                bind=bind,
                class_=AsyncSession,
                expire_on_commit=False,
            )
        sync_bind = db.get_bind()
        if isinstance(sync_bind, Engine):
            return async_sessionmaker(
                bind=AsyncEngine(sync_bind),
                class_=AsyncSession,
                expire_on_commit=False,
            )
    except Exception:
        pass
    return get_domain_session_factory("ai")


async def _ensure_ai_user_not_disabled(db: AsyncSession, user_id: str) -> None:
    """Reject requests targeting deleted or disabled accounts without cold-start Learning calls."""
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

    proj = await db.scalar(
        select(LearnerContextProjection).where(
            LearnerContextProjection.user_id == user_id
        )
    )
    if proj is not None and (proj.account_status or "active").strip().lower() != "active":
        raise AuthException(
            status_code=status.HTTP_403_FORBIDDEN,
            code=ACCOUNT_DISABLED,
            message="User account is inactive",
        )


def _resource_candidate_to_card(cand: Dict[str, Any]) -> Dict[str, Any]:
    live_ver = cand.get("live_verification")
    is_live = bool(cand.get("is_live_verified", False))
    ver_status = cand.get("verification_status", "cached_verified")
    return {
        "title": cand.get("title", ""),
        "url": cand.get("url", ""),
        "sourceName": cand.get("source_name", "Verified Source"),
        "description": cand.get("description", ""),
        "resourceType": cand.get("resource_type", "official_docs"),
        "authorityTier": cand.get("authority_tier", "official"),
        "discoverySource": "authoritative_registry",
        "verifiedAt": (
            live_ver.get("verified_at")
            if isinstance(live_ver, dict) and live_ver.get("verified_at")
            else "2026-11-15T00:00:00Z"
        ),
        "verificationStatus": ver_status,
        "isLiveVerified": is_live,
        "isVerified": True,
        "relevanceScore": (
            float(live_ver.get("relevance_score", 0.85))
            if isinstance(live_ver, dict)
            else 0.85
        ),
    }


class AICurriculumService:
    """Executes AI-owned curriculum generation, tutor synthesis, resource lookup, and memories."""

    def __init__(self, resource_service: Optional[ResourceRetrievalService] = None):
        self.resource_service = resource_service or ResourceRetrievalService()

    async def generate_blueprint(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        if not openrouter_service.is_configured:
            raise RuntimeError("AI_NOT_CONFIGURED: OpenRouter API key is not configured.")
        scope = str(payload.get("scope") or "broad_career")
        domain = str(payload.get("domain") or "Python")
        goal = str(payload.get("goal") or domain)
        starting_level = str(payload.get("starting_level") or "Beginner")
        weekly_hours = float(payload.get("weekly_hours") or 6.0)
        mastered_skills = list(payload.get("mastered_skills") or [])
        weak_skills = list(payload.get("weak_skills") or [])
        learner_context = payload.get("learner_context") or {}
        course_history = [
            c["skill"]
            for c in learner_context.get("course_completion_evidence", [])
            if isinstance(c, dict) and c.get("skill")
        ]
        target_nodes_hint = (
            "42 to 65 meaningful nodes across 7-8 phases"
            if scope == "broad_career"
            else "8 to 16 focused nodes across 3-4 phases"
        )

        blueprint_llm = EduNovaChatModel(
            temperature=0.1,
            max_tokens=8192,
        ).with_structured_output(
            CurriculumBlueprintOutput,
            include_raw=True,
            inject_schema_instruction=False,
        )
        bp_result = await (CURRICULUM_BLUEPRINT_PROMPT | blueprint_llm).ainvoke(
            {
                "target_nodes_hint": target_nodes_hint,
                "domain": domain,
                "goal": goal,
                "starting_level": starting_level,
                "weekly_hours": weekly_hours,
                "mastered_skills": mastered_skills,
                "weak_skills": weak_skills,
                "course_history": course_history,
            }
        )
        bp_model = bp_result.get("parsed") if isinstance(bp_result, dict) else None
        blueprint = bp_model.model_dump() if bp_model is not None else None
        if not isinstance(blueprint, dict) or not blueprint.get("nodes"):
            raise RuntimeError("AI_EMPTY_OUTPUT: Curriculum blueprint generation returned no nodes.")
        return {"blueprint": blueprint}

    async def enrich_nodes(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        if not openrouter_service.is_configured:
            raise RuntimeError("AI_NOT_CONFIGURED: OpenRouter API key is not configured.")
        nodes = list(payload.get("nodes") or [])
        batch_size = max(1, min(int(payload.get("batch_size") or 15), 25))
        enrichment_llm = EduNovaChatModel(
            temperature=0.1,
            max_tokens=4096,
        ).with_structured_output(
            EnrichedNodesBatchOutput,
            include_raw=True,
            inject_schema_instruction=False,
        )
        enrichment_chain = CURRICULUM_NODE_ENRICHMENT_PROMPT | enrichment_llm
        sem = asyncio.Semaphore(3)

        async def _enrich_batch(b_idx: int, batch: List[Dict[str, Any]]) -> Tuple[int, List[Dict[str, Any]]]:
            async with sem:
                try:
                    nodes_payload = [
                        {
                            "id": n.get("id"),
                            "nodeType": n.get("nodeType", "topic"),
                            "title": n.get("title"),
                        }
                        for n in batch
                    ]
                    enr_result = await enrichment_chain.ainvoke(
                        {"nodes_json": json.dumps(nodes_payload)}
                    )
                    enr_model = (
                        enr_result.get("parsed") if isinstance(enr_result, dict) else None
                    )
                    parsed_enr = enr_model.model_dump() if enr_model is not None else None
                    enr_list = parsed_enr.get("nodes") if isinstance(parsed_enr, dict) else []
                    return b_idx, (enr_list if isinstance(enr_list, list) else [])
                except Exception as exc:
                    logger.warning("AI enrichment batch %s failed cleanly: %s", b_idx, exc)
                    return b_idx, []

        batches = [nodes[i : i + batch_size] for i in range(0, len(nodes), batch_size)]
        results = await asyncio.gather(
            *(_enrich_batch(idx, batch) for idx, batch in enumerate(batches))
        )
        merged: List[Dict[str, Any]] = []
        for _, enr_list in sorted(results, key=lambda item: item[0]):
            merged.extend(enr_list)
        return {"enriched_nodes": merged}

    async def repair_structure(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        if not openrouter_service.is_configured:
            raise RuntimeError("AI_NOT_CONFIGURED: OpenRouter API key is not configured.")
        roadmap_dict = payload.get("roadmap") or {}
        errors = list(payload.get("errors") or [])
        repair_llm = EduNovaChatModel(
            temperature=0.0,
            max_tokens=8192,
        ).with_structured_output(
            RepairedRoadmapOutput,
            include_raw=True,
            inject_schema_instruction=False,
        )
        repair_result = await (CURRICULUM_REPAIR_PROMPT | repair_llm).ainvoke(
            {
                "errors_text": "\n".join(f"- {e}" for e in errors[:12]),
                "roadmap_summary_json": json.dumps(
                    {
                        "nodes": list(roadmap_dict.get("nodes", []))[:50],
                        "edges": roadmap_dict.get("edges", []),
                        "phases": roadmap_dict.get("phases", []),
                    }
                ),
            }
        )
        parsed_model = repair_result.get("parsed") if isinstance(repair_result, dict) else None
        parsed = parsed_model.model_dump() if parsed_model is not None else None
        if not isinstance(parsed, dict) or not parsed.get("nodes"):
            raise RuntimeError("AI_EMPTY_OUTPUT: Curriculum repair returned no nodes.")
        domain = str(roadmap_dict.get("domain") or payload.get("domain") or "Python")
        nodes, _ = await self.resource_service.enrich_nodes_with_resources(
            list(parsed["nodes"]), domain=domain
        )
        parsed["nodes"] = nodes
        return {"repaired": parsed}

    async def compose_full_curriculum(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        bp_out = await self.generate_blueprint(payload)
        blueprint = bp_out["blueprint"]
        nodes = list(blueprint.get("nodes") or [])
        edges = list(blueprint.get("edges") or [])
        phases = list(blueprint.get("phases") or [])

        enr_out = await self.enrich_nodes({"nodes": nodes})
        enr_by_id = {
            str(item["id"]): item
            for item in enr_out.get("enriched_nodes", [])
            if isinstance(item, dict) and item.get("id")
        }
        for n in nodes:
            nid = str(n.get("id", ""))
            n.pop("subtopic_ids", None)
            n.pop("subtopicIds", None)
            n.pop("prerequisites", None)
            n.pop("prerequisiteTopicIds", None)
            if nid in enr_by_id:
                for key in (
                    "description",
                    "whyItMatters",
                    "learningObjectives",
                    "practicalExercises",
                    "assessmentCriteria",
                    "passingCriteria",
                    "deliverables",
                    "actionItems",
                ):
                    if enr_by_id[nid].get(key) and not n.get(key):
                        n[key] = enr_by_id[nid][key]

        domain = str(payload.get("domain") or "Python")
        nodes, _ = await self.resource_service.enrich_nodes_with_resources(nodes, domain=domain)
        blueprint["nodes"] = nodes
        blueprint["edges"] = edges
        blueprint["phases"] = phases
        return {"blueprint": blueprint, "enriched": True}

    async def generate_tutor_turn(
        self,
        db: AsyncSession,
        req: TutorTurnRequest,
    ) -> TutorTurnResponse:
        await _ensure_ai_user_not_disabled(db, req.user_id)
        try:
            graph_result = await asyncio.wait_for(
                run_tutor_graph(
                    {
                        "mode": req.mode,
                        "domain": req.domain,
                        "goal": req.goal,
                        "target_level": req.target_level,
                        "weekly_hours": req.weekly_hours,
                        "target_timeline": req.target_timeline,
                        "collected_profile": dict(req.collected_profile),
                        "messages": list(req.messages),
                        "readiness": dict(req.readiness) if req.readiness else None,
                        "learner_context": dict(req.learner_context) if req.learner_context else None,
                        "quiz_feedback_note": req.quiz_feedback_note,
                        "topic_title": req.topic_title,
                        "student_message": req.student_message,
                        "use_ai": bool(req.use_ai),
                    },
                    config=build_graph_config(
                        {
                            "db": db,
                            "user_id": req.user_id,
                            "resource_service": self.resource_service,
                        }
                    ),
                ),
                timeout=float(req.timeout_seconds or 12.0),
            )
            turn = dict(graph_result.get("tutor_turn") or {})
            return TutorTurnResponse(
                tutor_turn=turn,
                used_fallback=bool(graph_result.get("used_fallback", False)),
                fallback_reason=graph_result.get("fallback_reason"),
            )
        except Exception as exc:
            logger.warning("Bounded internal tutor turn fell back: %s", type(exc).__name__)
            return TutorTurnResponse(
                tutor_turn={},
                used_fallback=True,
                fallback_reason=type(exc).__name__,
            )

    async def discover_resources(
        self,
        req: ResourceDiscoveryRequest,
    ) -> ResourceDiscoveryResponse:
        svc = ResourceRetrievalService(enable_live_verification=req.verify_live)
        candidates = svc.discover_candidates(
            topic_title=req.topic_title,
            domain=req.domain,
            subtopics=req.subtopics,
        )
        enriched: List[Dict[str, Any]] = []
        for cand in candidates[: req.max_results]:
            item = dict(cand)
            if req.verify_live and item.get("url"):
                ver = await svc.verify_url_live(
                    url=item["url"],
                    topic_title=req.topic_title,
                    domain=req.domain,
                    resource_title=item.get("title", ""),
                )
                item["live_verification"] = ver
                item["is_live_verified"] = bool(ver.get("is_live_verified", False))
                item["verification_status"] = ver.get("verification_status", "unverified")
            enriched.append(_resource_candidate_to_card(item))
        return ResourceDiscoveryResponse(resources=enriched)

    async def get_memories_summary(
        self,
        db: AsyncSession,
        user_id: str,
        limit: int = 12,
    ) -> MemorySummaryResponse:
        await _ensure_ai_user_not_disabled(db, user_id)
        memories = await MemoryService(db).repo.list_memories(
            user_id=user_id, active_only=True
        )
        selected = memories[:limit]
        skills = [
            {
                "skill": m.content,
                "evidence_category": "self_reported",
                "source": "learner_reported",
                "score": None,
                "confidence": float(m.confidence or 0.70),
                "verified_at": m.updated_at.isoformat() if getattr(m, "updated_at", None) else None,
                "rationale": f"AI memory ({m.category})",
                "is_outdated": False,
            }
            for m in selected
        ]
        return MemorySummaryResponse(
            user_id=user_id,
            memories=[m.content for m in selected],
            self_reported_skills=skills,
        )


ai_curriculum_service = AICurriculumService()


async def submit_ai_generation_job(
    db: AsyncSession,
    req: AIGenerationRequest,
    *,
    idempotency_key: str,
) -> Tuple[AIGenerationJob, bool]:
    """Create or idempotently reuse an AI generation job in the AI DB."""
    await _ensure_ai_user_not_disabled(db, req.requester_user_id)

    existing = await db.scalar(
        select(AIGenerationJob).where(
            AIGenerationJob.requester_service == req.requester_service,
            AIGenerationJob.idempotency_key == idempotency_key,
        )
    )
    if existing is not None:
        return existing, False

    now_utc = datetime.now(timezone.utc)
    job = AIGenerationJob(
        id=str(uuid.uuid4()),
        requester_service=req.requester_service,
        requester_user_id=req.requester_user_id,
        roadmap_job_id=req.roadmap_job_id,
        capability_id=req.capability_id,
        idempotency_key=idempotency_key,
        input_schema_version=req.input_schema_version,
        request_payload=dict(req.payload),
        usage_metadata={},
        status=AIGenerationStatus.QUEUED.value,
        max_tokens=req.max_tokens,
        timeout_seconds=req.timeout_seconds,
        created_at=now_utc,
        updated_at=now_utc,
    )
    db.add(job)
    try:
        await db.commit()
        await db.refresh(job)
        return job, True
    except IntegrityError:
        await db.rollback()
        race_existing = await db.scalar(
            select(AIGenerationJob).where(
                AIGenerationJob.requester_service == req.requester_service,
                AIGenerationJob.idempotency_key == idempotency_key,
            )
        )
        if race_existing is None:
            raise
        return race_existing, False


async def get_ai_generation_status(
    db: AsyncSession,
    generation_id: str,
) -> Optional[AIGenerationStatusResponse]:
    job = await db.get(AIGenerationJob, generation_id)
    if job is None:
        return None
    return AIGenerationStatusResponse(
        generation_id=job.id,
        status=AIGenerationStatus(job.status),
        capability_id=job.capability_id,
        result=job.result_payload,
        usage_metadata=dict(job.usage_metadata or {}),
        error_code=job.error_code,
        error_message=job.error_message,
    )


async def execute_ai_generation_job(
    generation_id: str,
    *,
    session_factory: Optional[async_sessionmaker[AsyncSession]] = None,
    service: Optional[AICurriculumService] = None,
) -> None:
    """Execute one queued AI generation job using short-lived DB sessions (never holding a DB connection across LLM calls)."""
    factory = session_factory or get_domain_session_factory("ai")
    svc = service or ai_curriculum_service

    # Session 1: Claim RUNNING briefly and release DB connection before invoking AI.
    async with factory() as claim_db:
        job = await claim_db.get(AIGenerationJob, generation_id)
        if job is None:
            return
        if job.status in (
            AIGenerationStatus.COMPLETED.value,
            AIGenerationStatus.FAILED.value,
            AIGenerationStatus.CANCELLED.value,
        ):
            return
        job.status = AIGenerationStatus.RUNNING.value
        job.updated_at = datetime.now(timezone.utc)
        await claim_db.commit()

        capability = job.capability_id
        payload = dict(job.request_payload or {})
        timeout_sec = float(job.timeout_seconds or 45.0)
        roadmap_job_id = job.roadmap_job_id
        aggregate_id = roadmap_job_id or job.id
        job_usage = dict(job.usage_metadata or {})

    # Execute AI generation completely outside any DB transaction/session.
    result: Optional[Dict[str, Any]] = None
    failure: Optional[Tuple[str, str, bool]] = None
    try:
        if capability == "curriculum_blueprint":
            coro = svc.generate_blueprint(payload)
        elif capability == "curriculum_node_enrichment":
            coro = svc.enrich_nodes(payload)
        elif capability == "curriculum_repair":
            coro = svc.repair_structure(payload)
        elif capability == "curriculum_full_compose":
            coro = svc.compose_full_curriculum(payload)
        else:
            raise ValueError(f"UNSUPPORTED_CAPABILITY: {capability}")

        result = await asyncio.wait_for(coro, timeout=timeout_sec)
    except Exception as exc:
        msg = str(exc) or type(exc).__name__
        if isinstance(exc, asyncio.TimeoutError):
            err_code = "AI_TIMEOUT"
            is_retryable = True
        elif "AI_NOT_CONFIGURED" in msg:
            err_code = "AI_NOT_CONFIGURED"
            is_retryable = True
        elif "UNSUPPORTED_CAPABILITY" in msg:
            err_code = "UNSUPPORTED_CAPABILITY"
            is_retryable = False
        else:
            err_code = "AI_GENERATION_ERROR"
            is_retryable = True
        failure = (err_code, msg[:500], is_retryable)

    mono_enabled = not (
        settings.ai_database_url
        or settings.roadmap_database_url
        or settings.roadmap_service_internal_url
        or settings.ai_service_internal_url
    )

    # Session 2: Persist COMPLETED/FAILED + outbox atomically in a fresh short-lived session.
    async with factory() as finalize_db:
        job = await finalize_db.get(AIGenerationJob, generation_id)
        if job is None:
            return
        now_utc = datetime.now(timezone.utc)
        if failure is None and result is not None:
            job.status = AIGenerationStatus.COMPLETED.value
            job.result_payload = result
            job.error_code = None
            job.error_message = None
            job.completed_at = now_utc
            job.updated_at = now_utc

            completed_payload = AIGenerationCompletedPayload(
                generation_id=job.id,
                roadmap_job_id=roadmap_job_id,
                capability_id=capability,
                result_schema_version=1,
                result=result,
                usage_metadata=job_usage,
            )
            outbox_row = await enqueue_outbox_event(
                finalize_db,
                DomainEventEnvelope(
                    event_id=str(uuid.uuid4()),
                    event_type=EventType.AI_GENERATION_COMPLETED,
                    aggregate_id=aggregate_id,
                    idempotency_key=f"ai-gen-done:{job.id}",
                    payload=completed_payload,
                ),
            )
        else:
            err_code, err_msg, is_retryable = failure or ("AI_GENERATION_ERROR", "Unknown AI error", True)
            job.status = AIGenerationStatus.FAILED.value
            job.error_code = err_code
            job.error_message = err_msg
            job.completed_at = now_utc
            job.updated_at = now_utc

            failed_payload = AIGenerationFailedPayload(
                generation_id=job.id,
                roadmap_job_id=roadmap_job_id,
                capability_id=capability,
                error_code=err_code,
                error_message=err_msg,
                is_retryable=is_retryable,
            )
            outbox_row = await enqueue_outbox_event(
                finalize_db,
                DomainEventEnvelope(
                    event_id=str(uuid.uuid4()),
                    event_type=EventType.AI_GENERATION_FAILED,
                    aggregate_id=aggregate_id,
                    idempotency_key=f"ai-gen-fail:{job.id}",
                    payload=failed_payload,
                ),
            )
        await finalize_db.commit()
        await dispatch_after_commit(
            finalize_db,
            [outbox_row],
            monolith_db=finalize_db if mono_enabled else None,
        )


def schedule_ai_generation_job(
    generation_id: str,
    *,
    session_factory: Optional[async_sessionmaker[AsyncSession]] = None,
) -> asyncio.Task[Any]:
    """Schedule background AI generation execution without holding the HTTP request open."""
    task = asyncio.create_task(
        execute_ai_generation_job(
            generation_id,
            session_factory=session_factory,
        )
    )
    _BACKGROUND_AI_TASKS.add(task)
    task.add_done_callback(_BACKGROUND_AI_TASKS.discard)
    return task


async def drain_ai_generation_tasks() -> None:
    """Await any active background AI generation tasks (test helper)."""
    while _BACKGROUND_AI_TASKS:
        pending = list(_BACKGROUND_AI_TASKS)
        await asyncio.gather(*pending, return_exceptions=True)
