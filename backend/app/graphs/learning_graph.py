from __future__ import annotations

import inspect
import logging
from collections.abc import Mapping
from typing import Any, Optional

from langchain_core.runnables import RunnableConfig
from langgraph.errors import GraphRecursionError
from langgraph.graph import END, StateGraph

from app.core.graph_config import (
    build_graph_config,
    get_graph_configurable,
    resolve_recursion_limit,
)
from app.graphs.learning_state import LearningGraphState
from app.observability.redaction import redact_secrets
from app.services.curriculum_composer import CurriculumComposer, normalize_curriculum_domain
from app.services.roadmap_graph_validator import RoadmapGraphValidator
from app.services.curriculum_coverage_evaluator import classify_objective_scope

logger = logging.getLogger(__name__)


def _resolve_composer(config: Optional[RunnableConfig]) -> CurriculumComposer:
    cfg = get_graph_configurable(config)
    return cfg.get("composer") or CurriculumComposer()


def _resolve_learner_context(
    state: LearningGraphState,
) -> dict[str, Any]:
    learner_context = state.get("learner_context") or {}
    collected_profile = state.get("collected_profile") or {}
    verified_mastery = (
        learner_context.get("verified_topic_mastery") or []
    ) + (collected_profile.get("assessment_demonstrated_skills") or [])
    mastered_skills = [
        item.get("skill")
        for item in verified_mastery
        if isinstance(item, Mapping)
        and item.get("skill")
        and float(item.get("confidence", 0.0)) >= 0.85
        and not item.get("is_outdated", False)
    ] + list(collected_profile.get("verified_mastery") or [])
    weak_skills = [
        item.get("skill")
        for item in learner_context.get("weak_or_revision_skills") or []
        if isinstance(item, Mapping) and item.get("skill")
    ] + list(collected_profile.get("skill_gaps") or [])
    return {
        "learner_context": learner_context,
        "collected_profile": collected_profile,
        "mastered_skills": mastered_skills,
        "weak_skills": weak_skills,
    }


async def assemble_context_node(
    state: LearningGraphState,
    config: Optional[RunnableConfig] = None,
) -> dict[str, Any]:
    cfg = get_graph_configurable(config)
    learner_context = state.get("learner_context")
    if learner_context is None and callable(cfg.get("learner_context_loader")):
        learner_context = await cfg["learner_context_loader"](
            user_id=cfg.get("user_id"),
            target_domain=state.get("domain") or "Python",
        )
    assembled_state = {**state, "learner_context": learner_context or {}}
    context = _resolve_learner_context(assembled_state)
    return {
        "learner_context": context["learner_context"],
        "mastered_skills": context["mastered_skills"],
        "weak_skills": context["weak_skills"],
        "repair_attempts": int(state.get("repair_attempts") or 0),
    }


async def compose_roadmap_node(
    state: LearningGraphState,
    config: Optional[RunnableConfig] = None,
) -> dict[str, Any]:
    cfg = get_graph_configurable(config)
    composer = _resolve_composer(config)
    if not state.get("use_ai", True):
        return {"roadmap_struct": None, "ai_failed": False}

    checkpoint_data = dict(state.get("checkpoint_data") or {})
    if isinstance(cfg.get("precomputed_ai_candidate"), dict) and "ai_candidate" not in checkpoint_data:
        checkpoint_data["ai_candidate"] = dict(cfg["precomputed_ai_candidate"])
    on_checkpoint = cfg.get("on_checkpoint")
    norm_domain = normalize_curriculum_domain(state.get("domain") or "Python")
    try:
        roadmap = await composer._compose_ai_candidate(
            domain=norm_domain,
            goal=state.get("goal") or "",
            starting_level=state.get("starting_level") or "Beginner",
            weekly_hours=float(state.get("weekly_hours") or 6.0),
            scope=state.get("scope")
            or classify_objective_scope(norm_domain, state.get("goal") or ""),
            learner_context=state.get("learner_context") or {},
            collected_profile=state.get("collected_profile") or {},
            mastered_skills=list(state.get("mastered_skills") or []),
            weak_skills=list(state.get("weak_skills") or []),
            cp=dict(checkpoint_data),
            on_checkpoint=on_checkpoint,
        )
        return {"roadmap_struct": roadmap, "ai_failed": False}
    except Exception as exc:
        logger.warning("AI roadmap composition failed (%s)", type(exc).__name__)
        return {"roadmap_struct": None, "ai_failed": True}


async def validate_roadmap_node(
    state: LearningGraphState,
    config: Optional[RunnableConfig] = None,
) -> dict[str, Any]:
    cfg = get_graph_configurable(config)
    composer = _resolve_composer(config)
    validator = cfg.get("validator") or RoadmapGraphValidator()
    roadmap = state.get("roadmap_struct") or {}
    collected_profile = state.get("collected_profile") or {}
    edu_ctx = collected_profile.get("education_context") or {}
    edu_mode = (
        edu_ctx.get("app_mode")
        or edu_ctx.get("education_mode")
        or collected_profile.get("app_mode")
        or collected_profile.get("education_mode")
        or (state.get("learner_context") or {}).get("education_mode")
        or "general"
    ).lower()
    is_student_mode = edu_mode in ("student", "school")
    sig_params = inspect.signature(validator.evaluate_publishability).parameters
    if "enforce_coverage_gate" in sig_params:
        verdict = validator.evaluate_publishability(
            roadmap,
            enforce_coverage_gate=not is_student_mode,
        )
    else:
        verdict = validator.evaluate_publishability(roadmap)
    if verdict.get("publishable"):
        roadmap["validationMetadata"] = verdict.get("metadata") or {}
    repair_available = state.get("ai_repair_available")
    if repair_available is None and hasattr(composer, "is_ai_repair_available"):
        repair_available = bool(composer.is_ai_repair_available())
    elif repair_available is None:
        repair_available = True
    return {
        "roadmap_struct": roadmap,
        "publishable": bool(verdict.get("publishable")),
        "validation_metadata": verdict.get("metadata") or {},
        "validation_errors": list(verdict.get("errors") or []),
        "ai_repair_available": bool(repair_available),
    }


async def repair_roadmap_node(
    state: LearningGraphState,
    config: Optional[RunnableConfig] = None,
) -> dict[str, Any]:
    cfg = get_graph_configurable(config)
    composer = _resolve_composer(config)
    checkpoint = dict(state.get("checkpoint_data") or {})
    on_checkpoint = cfg.get("on_checkpoint")
    attempts = int(state.get("repair_attempts") or 0) + 1
    if on_checkpoint:
        await on_checkpoint(
            "REPAIRING",
            checkpoint,
            88,
            f"Repairing roadmap structure (attempt {attempts})...",
        )
    roadmap = state.get("roadmap_struct") or {}
    repaired = await composer._attempt_ai_repair(
        roadmap,
        list(state.get("validation_errors") or []),
    )
    if repaired:
        repaired["repairAttempts"] = attempts
    return {
        "roadmap_struct": repaired or roadmap,
        "repair_attempts": attempts,
    }


async def fallback_compose_node(
    state: LearningGraphState,
    config: Optional[RunnableConfig] = None,
) -> dict[str, Any]:
    cfg = get_graph_configurable(config)
    composer = _resolve_composer(config)
    checkpoint = dict(state.get("checkpoint_data") or {})
    on_checkpoint = cfg.get("on_checkpoint")
    if on_checkpoint:
        await on_checkpoint(
            "FALLBACK_COMPOSING",
            checkpoint,
            75,
            "Composing curriculum from verified domain modules...",
        )

    norm_domain = normalize_curriculum_domain(state.get("domain") or "Python")
    roadmap = await composer.compose_context_aware_fallback(
        domain=norm_domain,
        goal=state.get("goal") or "",
        starting_level=state.get("starting_level") or "Beginner",
        weekly_hours=float(state.get("weekly_hours") or 6.0),
        learner_context=state.get("learner_context") or {},
        collected_profile=state.get("collected_profile") or {},
        mastered_skills=list(state.get("mastered_skills") or []),
        weak_skills=list(state.get("weak_skills") or []),
    )
    collected_profile = state.get("collected_profile") or {}
    edu_ctx = collected_profile.get("education_context") or {}
    edu_mode = (
        edu_ctx.get("app_mode")
        or edu_ctx.get("education_mode")
        or collected_profile.get("app_mode")
        or collected_profile.get("education_mode")
        or (state.get("learner_context") or {}).get("education_mode")
        or "general"
    ).lower()
    is_student_mode = edu_mode in ("student", "school")
    if is_student_mode:
        verdict = composer.validator.evaluate_publishability(
            roadmap,
            enforce_coverage_gate=False,
        )
    else:
        verdict = composer.validator.evaluate_publishability(roadmap)
    return {
        "roadmap_struct": roadmap,
        "publishable": bool(verdict.get("publishable")),
        "validation_metadata": verdict.get("metadata") or {},
        "validation_errors": list(verdict.get("errors") or []),
        "used_fallback": True,
    }


def route_after_compose(state: LearningGraphState) -> str:
    return "validate" if state.get("roadmap_struct") else "fallback"


def decide_publish_or_repair(state: LearningGraphState) -> str:
    if state.get("publishable"):
        return "publish"
    if state.get("force_repair_loop"):
        return "repair"
    max_attempts_value = state.get("max_repair_attempts")
    max_attempts = int(max_attempts_value if max_attempts_value is not None else 2)
    if (
        state.get("use_ai", True)
        and state.get("ai_repair_available", False)
        and int(state.get("repair_attempts") or 0) < max_attempts
    ):
        return "repair"
    return "fallback"


def build_learning_graph():
    graph = StateGraph(LearningGraphState)
    graph.add_node("assemble_context", assemble_context_node)
    graph.add_node("compose_roadmap", compose_roadmap_node)
    graph.add_node("validate_roadmap", validate_roadmap_node)
    graph.add_node("repair_roadmap", repair_roadmap_node)
    graph.add_node("fallback_compose", fallback_compose_node)
    graph.set_entry_point("assemble_context")
    graph.add_edge("assemble_context", "compose_roadmap")
    graph.add_conditional_edges(
        "compose_roadmap",
        route_after_compose,
        {"validate": "validate_roadmap", "fallback": "fallback_compose"},
    )
    graph.add_conditional_edges(
        "validate_roadmap",
        decide_publish_or_repair,
        {
            "publish": END,
            "repair": "repair_roadmap",
            "fallback": "fallback_compose",
        },
    )
    graph.add_edge("repair_roadmap", "validate_roadmap")
    graph.add_edge("fallback_compose", END)
    return graph.compile(name="edunova_learning_graph")


learning_graph = build_learning_graph()


async def _fallback_after_graph_error(
    initial_state: LearningGraphState,
    config: Optional[RunnableConfig],
    reason: str,
) -> LearningGraphState:
    context_state = dict(initial_state)
    if context_state.get("learner_context") is None:
        context_state.update(await assemble_context_node(context_state, config))
    else:
        context_state.update(
            {
                key: value
                for key, value in _resolve_learner_context(context_state).items()
                if key in {"mastered_skills", "weak_skills"}
            }
        )
    fallback = await fallback_compose_node(context_state, config)
    return {
        **context_state,
        **fallback,
        "used_fallback": True,
        "fallback_reason": reason,
    }


async def run_learning_graph(
    initial_state: LearningGraphState,
    config: Optional[RunnableConfig] = None,
) -> LearningGraphState:
    recursion_limit = resolve_recursion_limit(config)
    graph_config = build_graph_config(base_config=config, recursion_limit=recursion_limit)
    try:
        return await learning_graph.ainvoke(initial_state, config=graph_config)
    except GraphRecursionError as rec_exc:
        cfg = get_graph_configurable(config)
        if cfg.get("raise_on_recursion_error"):
            raise
        logger.warning("Learning graph recursion limit reached: %s", redact_secrets(str(rec_exc)))
        return await _fallback_after_graph_error(
            initial_state,
            config,
            "graph_recursion_limit",
        )
    except Exception as exc:
        if isinstance(exc, ValueError) and str(exc).startswith("CURRICULUM_COVERAGE_INSUFFICIENT:"):
            raise
        cfg = get_graph_configurable(config)
        if cfg.get("raise_on_graph_error"):
            raise
        logger.warning("Learning graph failed; using deterministic fallback (%s)", type(exc).__name__)
        return await _fallback_after_graph_error(
            initial_state,
            config,
            "graph_execution_error",
        )
