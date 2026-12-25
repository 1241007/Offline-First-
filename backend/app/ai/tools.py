"""Server-scoped LangChain @tool wrappers for EduNova retrieval, memory, and learner context."""

import inspect
from typing import Annotated, Any, Mapping, Optional

from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, InjectedToolArg, StructuredTool, tool

from sqlalchemy import select

from app.ai.retrievers import SupabaseRetriever
from app.models.learner_context_projection import LearnerContextProjection
from app.schemas.rag import AppMode, RAGRequestContext
from app.services.memory_service import MemoryService
from app.services.resource_retrieval_service import ResourceRetrievalService

__all__ = [
    "retrieve_curriculum_chunks",
    "retrieve_user_memories",
    "assemble_learner_context",
    "retrieve_learning_resources",
    "build_edunova_tools",
]


def _get_configurable(config: Optional[RunnableConfig]) -> dict[str, Any]:
    """Safely extract the configurable mapping from a RunnableConfig."""
    if isinstance(config, Mapping):
        cfg = config.get("configurable")
        if isinstance(cfg, Mapping):
            return dict(cfg)
    return {}


def _resolve_user_and_db(
    *,
    user_id: Optional[str],
    db: Optional[Any],
    config: Optional[RunnableConfig],
) -> tuple[str, Any]:
    """Resolve authenticated user_id and AsyncSession with strict server-config precedence."""
    cfg = _get_configurable(config)
    # Server-side RunnableConfig["configurable"]["user_id"] always wins when key is present.
    raw_user_id = cfg["user_id"] if "user_id" in cfg else user_id
    if not isinstance(raw_user_id, str) or not raw_user_id.strip():
        raise PermissionError(
            "Authenticated user_id is required in RunnableConfig['configurable']['user_id']."
        )

    effective_db = cfg.get("db") if cfg.get("db") is not None else db
    if effective_db is None:
        raise ValueError(
            "AsyncSession db is required in RunnableConfig['configurable']['db']."
        )

    return raw_user_id.strip(), effective_db


@tool
async def retrieve_curriculum_chunks(
    query: str,
    app_mode: str = "student",
    board: Optional[str] = None,
    class_grade: Optional[str] = None,
    subject: Optional[str] = None,
    selected_chapter: Optional[str] = None,
    top_k: int = 5,
    user_id: Annotated[Optional[str], InjectedToolArg] = None,
    db: Annotated[Optional[Any], InjectedToolArg] = None,
    config: RunnableConfig = None,
) -> dict[str, Any]:
    """Retrieve curriculum-isolated syllabus chunks via EduNova's hybrid SupabaseRetriever."""
    cfg = _get_configurable(config)
    effective_db = cfg.get("db") if cfg.get("db") is not None else db
    effective_service = cfg.get("retrieval_service")
    _ = cfg.get("user_id") if "user_id" in cfg and cfg["user_id"] is not None else user_id

    normalized_mode = (app_mode or "student").strip().lower()
    parsed_mode = (
        AppMode.GENERAL if normalized_mode == AppMode.GENERAL.value else AppMode.STUDENT
    )
    clamped_top_k = max(1, min(int(top_k), 20))

    ctx = RAGRequestContext(
        app_mode=parsed_mode,
        board=board,
        class_grade=class_grade,
        subject=subject,
        selected_chapter=selected_chapter,
    )
    retriever = SupabaseRetriever(
        db=effective_db,
        retrieval_service=effective_service,
        context=ctx,
        top_k=clamped_top_k,
    )
    docs, resp = await retriever.retrieve_with_response(
        query,
        context=ctx,
        top_k=clamped_top_k,
        db=effective_db,
        retrieval_service=effective_service,
        config=config,
    )

    return {
        "evidence_outcome": resp.evidence_outcome.value,
        "query_used": resp.query_used,
        "search_time_ms": resp.search_time_ms,
        "error_detail": resp.error_detail,
        "suggested_class": resp.suggested_class,
        "suggested_subject": resp.suggested_subject,
        "suggested_chapter": resp.suggested_chapter,
        "chunks": [
            {
                "chunk_id": doc.id or doc.metadata.get("chunk_id"),
                "content": doc.page_content,
                "metadata": dict(doc.metadata),
            }
            for doc in docs
        ],
    }


@tool
async def retrieve_user_memories(
    query: str,
    limit: int = 5,
    user_id: Annotated[Optional[str], InjectedToolArg] = None,
    db: Annotated[Optional[Any], InjectedToolArg] = None,
    config: RunnableConfig = None,
) -> dict[str, Any]:
    """Retrieve the authenticated learner's relevant long-term preferences and goals."""
    effective_user_id, effective_db = _resolve_user_and_db(
        user_id=user_id,
        db=db,
        config=config,
    )
    clamped_limit = max(1, min(int(limit), 20))
    memory_context = await MemoryService(effective_db).get_relevant_memory_context(
        user_id=effective_user_id,
        current_prompt=query,
        limit=clamped_limit,
    )
    return {
        "query": query,
        "limit": clamped_limit,
        "memory_context": memory_context,
        "has_memories": bool(memory_context.strip()),
    }


@tool
async def assemble_learner_context(
    target_domain: str = "Python",
    user_id: Annotated[Optional[str], InjectedToolArg] = None,
    db: Annotated[Optional[Any], InjectedToolArg] = None,
    config: RunnableConfig = None,
) -> dict[str, Any]:
    """Assemble AI-owned learner projection and active memories without cross-domain DB access."""
    cfg = _get_configurable(config)
    preloaded = cfg.get("learner_context")
    if isinstance(preloaded, Mapping):
        return dict(preloaded)

    effective_user_id, effective_db = _resolve_user_and_db(
        user_id=user_id,
        db=db,
        config=config,
    )
    proj = await effective_db.scalar(
        select(LearnerContextProjection).where(
            LearnerContextProjection.user_id == effective_user_id
        )
    )
    memories = await MemoryService(effective_db).repo.list_memories(
        user_id=effective_user_id,
        active_only=True,
    )
    return {
        "user_id": effective_user_id,
        "target_domain": target_domain,
        "education_mode": proj.education_mode if proj else "general",
        "board": proj.board if proj else None,
        "class_grade": proj.class_grade if proj else None,
        "subject": proj.subject if proj else None,
        "preferred_language": proj.preferred_language if proj else "en",
        "memory_snippets": [m.content for m in memories[:8]],
        "verified_topic_mastery": [],
        "weak_or_revision_skills": [],
        "self_reported_skills": [],
    }


@tool
async def retrieve_learning_resources(
    topic_title: str,
    domain: str,
    subtopics: Optional[list[str]] = None,
    verify_live: bool = False,
    resource_service: Annotated[Optional[Any], InjectedToolArg] = None,
    config: RunnableConfig = None,
) -> dict[str, Any]:
    """Discover authoritative learning resources and optionally perform SSRF-safe live URL verification."""
    cfg = _get_configurable(config)
    svc = (
        cfg.get("resource_service")
        or resource_service
        or ResourceRetrievalService(enable_live_verification=verify_live)
    )

    candidates = svc.discover_candidates(
        topic_title=topic_title,
        domain=domain,
        subtopics=subtopics,
    )

    enriched: list[dict[str, Any]] = []
    max_checks = max(1, int(getattr(svc, "max_live_checks_per_run", 12) or 12))
    for idx, cand in enumerate(candidates):
        item = dict(cand)
        if verify_live and idx < max_checks and item.get("url"):
            verification = await svc.verify_url_live(
                url=item["url"],
                topic_title=topic_title,
                domain=domain,
                resource_title=item.get("title", ""),
            )
            item["live_verification"] = verification
            item["is_live_verified"] = bool(verification.get("is_live_verified", False))
            item["verification_status"] = verification.get(
                "verification_status", "unverified"
            )
        enriched.append(item)

    return {
        "topic_title": topic_title,
        "domain": domain,
        "verify_live": bool(verify_live),
        "candidates": enriched,
    }


def _bind_tool(
    base_tool: StructuredTool,
    *,
    bound_db: Optional[Any] = None,
    bound_user_id: Optional[str] = None,
    bound_resource_service: Optional[Any] = None,
) -> StructuredTool:
    """Wrap a StructuredTool with server-bound dependencies while preserving tool_call_schema."""
    orig_coro = base_tool.coroutine
    if orig_coro is None:
        raise ValueError(f"Tool '{base_tool.name}' must define an async coroutine.")
    sig_params = inspect.signature(orig_coro).parameters

    async def _bound_coroutine(
        *args: Any,
        config: RunnableConfig = None,
        **kwargs: Any,
    ) -> Any:
        cfg = _get_configurable(config)
        if "db" in sig_params and bound_db is not None and cfg.get("db") is None:
            kwargs["db"] = bound_db
        if "user_id" in sig_params and bound_user_id is not None and "user_id" not in cfg:
            kwargs["user_id"] = bound_user_id
        if (
            "resource_service" in sig_params
            and bound_resource_service is not None
            and cfg.get("resource_service") is None
        ):
            kwargs["resource_service"] = bound_resource_service
        if "config" in sig_params:
            kwargs["config"] = config
        return await orig_coro(*args, **kwargs)

    return StructuredTool.from_function(
        coroutine=_bound_coroutine,
        name=base_tool.name,
        description=base_tool.description,
        args_schema=base_tool.args_schema,
    )


def build_edunova_tools(
    *,
    db: Optional[Any] = None,
    user_id: Optional[str] = None,
    resource_service: Optional[Any] = None,
) -> list[BaseTool]:
    """Return EduNova LangChain tools with optional server-bound DB, user_id, and resource_service."""
    base_tools: list[StructuredTool] = [
        retrieve_curriculum_chunks,
        retrieve_user_memories,
        assemble_learner_context,
        retrieve_learning_resources,
    ]
    if db is None and user_id is None and resource_service is None:
        return list(base_tools)

    return [
        _bind_tool(
            tool_item,
            bound_db=db,
            bound_user_id=user_id,
            bound_resource_service=resource_service,
        )
        for tool_item in base_tools
    ]
