from __future__ import annotations

import logging
from typing import Any, Mapping, Optional

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.runnables import RunnableConfig
from langgraph.errors import GraphRecursionError
from langgraph.graph import END, StateGraph
from sqlalchemy import select

from app.ai.models import EduNovaChatModel
from app.ai.prompts import ADAPTIVE_ASSESSMENT_PROMPT
from app.ai.tools import build_edunova_tools
from app.contracts.json_utils import extract_json_dict
from app.core.graph_config import build_graph_config, get_graph_configurable
from app.graphs.ai_state import TutorGraphState
from app.models.learner_context_projection import LearnerContextProjection
from app.observability.redaction import redact_secrets
from app.services.memory_service import MemoryService
from app.services.openrouter_service import openrouter_service

logger = logging.getLogger(__name__)


def _assessment_engine(config: Optional[RunnableConfig]) -> Any:
    return get_graph_configurable(config).get("assessment_engine")


def _next_dimension(readiness: Mapping[str, Any]) -> str:
    missing = readiness.get("missing_dimensions") or []
    return str(missing[0]) if missing else "learning_constraints"


async def assemble_learner_state(
    state: TutorGraphState,
    config: Optional[RunnableConfig] = None,
) -> dict[str, Any]:
    cfg = get_graph_configurable(config)
    learner_context = state.get("learner_context")
    if learner_context is None and cfg.get("db") is not None and cfg.get("user_id"):
        db = cfg["db"]
        uid = cfg["user_id"]
        proj = await db.scalar(
            select(LearnerContextProjection).where(
                LearnerContextProjection.user_id == uid
            )
        )
        memories = await MemoryService(db).repo.list_memories(
            user_id=uid, active_only=True
        )
        learner_context = {
            "user_id": uid,
            "target_domain": state.get("domain") or "Python",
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
    learner_context = learner_context or {}

    collected_profile = state.get("collected_profile") or {}
    assessment_engine = _assessment_engine(config)
    readiness = state.get("readiness")
    if readiness is None:
        if assessment_engine is not None:
            readiness = assessment_engine.evaluate_readiness(
                collected_profile=collected_profile,
                goal=state.get("goal"),
                target_level=state.get("target_level"),
                weekly_hours=state.get("weekly_hours"),
                target_timeline=state.get("target_timeline"),
                domain=state.get("domain") or "Python",
            )
        else:
            missing = []
            covered = []
            for dim, val in (
                ("goal", state.get("goal") or collected_profile.get("goal")),
                ("baseline", state.get("target_level") or collected_profile.get("target_level")),
                ("availability", state.get("weekly_hours") or collected_profile.get("weekly_hours")),
                ("prerequisites", collected_profile.get("prerequisites_verified")),
            ):
                if val:
                    covered.append(dim)
                else:
                    missing.append(dim)
            readiness = {
                "score": round(len(covered) / 4.0, 2),
                "covered_dimensions": covered,
                "missing_dimensions": missing or ["learning_constraints"],
            }

    return {
        "learner_context": learner_context,
        "readiness": readiness,
        "tool_iterations": 0,
        "tool_results": list(state.get("tool_results") or []),
    }


async def plan_tutor_turn(
    state: TutorGraphState,
    config: Optional[RunnableConfig] = None,
) -> dict[str, Any]:
    cfg = get_graph_configurable(config)
    iterations = int(state.get("tool_iterations") or 0)
    requested_tools = state.get("requested_tools") or []
    max_tool_steps = max(0, int(state.get("max_tool_steps", 2)))

    if state.get("force_tool_loop"):
        pending = (
            requested_tools[iterations % len(requested_tools)]
            if requested_tools
            else {
                "name": "retrieve_learning_resources",
                "args": {
                    "topic_title": state.get("topic_title") or state.get("goal") or "Learning resources",
                    "domain": state.get("domain") or "Python",
                },
            }
        )
        return {"next_action": "use_tool", "pending_tool_call": pending}

    if iterations < len(requested_tools):
        if iterations < max_tool_steps:
            return {
                "next_action": "use_tool",
                "pending_tool_call": requested_tools[iterations],
            }
        return {
            "next_action": "fallback",
            "fallback_reason": "max_tool_steps_exceeded",
        }

    if (
        state.get("mode") == "topic_guidance"
        and iterations == 0
        and state.get("enable_auto_tools")
        and cfg.get("db") is not None
        and cfg.get("user_id")
    ):
        return {
            "next_action": "use_tool",
            "pending_tool_call": {
                "name": "retrieve_learning_resources",
                "args": {
                    "topic_title": state.get("topic_title") or state.get("goal") or "Learning resources",
                    "domain": state.get("domain") or "Python",
                },
            },
        }
    return {"next_action": "generate_turn"}


def _tool_result_summary(name: str, result: Any) -> dict[str, Any]:
    summary: dict[str, Any] = {"tool_name": name, "success": True}
    if isinstance(result, Mapping):
        if "candidates" in result:
            summary["candidate_count"] = len(result.get("candidates") or [])
        if "chunks" in result:
            summary["chunk_count"] = len(result.get("chunks") or [])
        if "evidence_outcome" in result:
            summary["evidence_outcome"] = str(result["evidence_outcome"])
        if "has_memories" in result:
            summary["has_memories"] = bool(result["has_memories"])
    return summary


async def execute_tutor_tool(
    state: TutorGraphState,
    config: Optional[RunnableConfig] = None,
) -> dict[str, Any]:
    cfg = get_graph_configurable(config)
    requested = state.get("pending_tool_call") or {}
    if not isinstance(requested, Mapping):
        requested = {}
    name = requested.get("name")
    args = requested.get("args")
    args = dict(args) if isinstance(args, Mapping) else {}
    for injected_name in ("user_id", "db", "resource_service", "config"):
        args.pop(injected_name, None)

    tools = cfg.get("tools") or build_edunova_tools(
        db=cfg.get("db"),
        user_id=cfg.get("user_id"),
        resource_service=cfg.get("resource_service"),
    )
    tool = next((candidate for candidate in tools if candidate.name == name), None)
    tool_config = {
        **(dict(config) if isinstance(config, Mapping) else {}),
        "configurable": cfg,
    }
    if tool is None:
        result_summary = {
            "tool_name": str(name or ""),
            "success": False,
            "error_type": "UnknownTool",
        }
    else:
        try:
            result = await tool.ainvoke(args, config=tool_config)
            result_summary = _tool_result_summary(tool.name, result)
        except Exception as exc:
            logger.warning("Tutor tool %s failed (%s)", tool.name, type(exc).__name__)
            result_summary = {
                "tool_name": tool.name,
                "success": False,
                "error_type": type(exc).__name__,
            }

    return {
        "tool_iterations": int(state.get("tool_iterations") or 0) + 1,
        "tool_results": [*(state.get("tool_results") or []), result_summary],
    }


async def synthesize_tutor_turn(
    state: TutorGraphState,
    config: Optional[RunnableConfig] = None,
) -> dict[str, Any]:
    if state.get("mode") == "topic_guidance":
        tool_results = list(state.get("tool_results") or [])
        if state.get("use_ai", True) and openrouter_service.is_configured:
            try:
                response = await EduNovaChatModel(temperature=0.3, max_tokens=900).ainvoke(
                    [
                        SystemMessage(
                            content=(
                                "You are EduNova's adaptive tutor. Give concise, age-appropriate, "
                                "actionable guidance for the learner's topic. Do not claim that "
                                "unverified information is grounded in sources."
                            )
                        ),
                        HumanMessage(
                            content=(
                                f"Domain: {state.get('domain') or 'Python'}\n"
                                f"Topic: {state.get('topic_title') or state.get('goal') or 'Learning topic'}\n"
                                f"Learner request: {state.get('student_message') or ''}\n"
                                f"Available tool result summaries: {tool_results}"
                            )
                        ),
                    ]
                )
                content = response.content
                if isinstance(content, list):
                    content = " ".join(
                        str(item.get("text", "")) if isinstance(item, Mapping) else str(item)
                        for item in content
                    )
                if isinstance(content, str) and content.strip():
                    return {
                        "tutor_turn": {
                            "mentor_message": content.strip(),
                            "dimension": "topic_guidance",
                            "quick_options": [],
                            "allow_free_text": True,
                            "diagnostic_quiz": None,
                        },
                        "used_fallback": False,
                    }
            except Exception as exc:
                logger.warning("AI topic guidance fell back (%s)", type(exc).__name__)

        topic = state.get("topic_title") or state.get("goal") or state.get("domain") or "this topic"
        return {
            "tutor_turn": {
                "mentor_message": (
                    f"Let’s make progress on {topic}. Start by identifying its core concepts, "
                    "then apply one of them in a small practical exercise. What part would you "
                    "like to explore first?"
                ),
                "dimension": "topic_guidance",
                "quick_options": [],
                "allow_free_text": True,
                "diagnostic_quiz": None,
            },
            "used_fallback": True,
        }

    engine = _assessment_engine(config)
    if engine is not None:
        turn = await engine.generate_next_dynamic_turn(
            domain=state.get("domain") or "Python",
            collected_profile=state.get("collected_profile") or {},
            messages=state.get("messages") or [],
            readiness=state.get("readiness") or {},
            learner_context=state.get("learner_context") or {},
            goal=state.get("goal"),
            target_level=state.get("target_level"),
            weekly_hours=state.get("weekly_hours"),
            target_timeline=state.get("target_timeline"),
            quiz_feedback_note=state.get("quiz_feedback_note") or "",
            use_ai=bool(state.get("use_ai", True)),
        )
        return {"tutor_turn": turn, "used_fallback": False}

    domain = state.get("domain") or "Python"
    readiness = state.get("readiness") or {}
    collected_profile = state.get("collected_profile") or {}
    learner_context = state.get("learner_context") or {}
    next_dim = _next_dimension(readiness)
    target_level = state.get("target_level")
    needs_diag = (
        next_dim == "prerequisites"
        and not collected_profile.get("prerequisites_verified")
        and (
            (target_level or "").lower() in ("intermediate", "advanced")
            or bool(learner_context.get("course_completion_evidence"))
        )
    )
    if state.get("use_ai", True) and openrouter_service.is_configured:
        try:
            transcript = "\n".join(
                f"{m.get('role', 'user').upper()}: {m.get('content', '')}"
                for m in (state.get("messages") or [])[-8:]
                if isinstance(m, Mapping)
            )
            prompt_messages = ADAPTIVE_ASSESSMENT_PROMPT.format_messages(
                domain=domain,
                goal=state.get("goal") or "Not yet specified",
                target_level=target_level or "Not yet confirmed",
                weekly_hours=state.get("weekly_hours") or "Not specified",
                target_timeline=state.get("target_timeline") or "Not specified",
                next_dim=next_dim,
                needs_diag=needs_diag,
                covered_dimensions=readiness.get("covered_dimensions") or [],
                missing_dimensions=readiness.get("missing_dimensions") or [],
                asked_sigs=collected_profile.get("asked_question_signatures") or [],
                course_completion_evidence=learner_context.get("course_completion_evidence") or [],
                verified_topic_mastery=learner_context.get("verified_topic_mastery") or [],
                weak_or_revision_skills=learner_context.get("weak_or_revision_skills") or [],
                transcript=transcript or "None yet.",
            )
            response = await EduNovaChatModel(
                temperature=0.35, max_tokens=900, timeout_seconds=10.0
            ).ainvoke(prompt_messages)
            parsed = extract_json_dict(
                response.content if isinstance(response.content, str) else ""
            )
            if isinstance(parsed, dict) and parsed.get("mentor_message"):
                note = state.get("quiz_feedback_note") or ""
                if note:
                    parsed["mentor_message"] = f"{note} {parsed['mentor_message']}".strip()
                parsed.setdefault("dimension", next_dim)
                parsed.setdefault("quick_options", [])
                parsed.setdefault("allow_free_text", True)
                parsed.setdefault("diagnostic_quiz", None)
                return {"tutor_turn": parsed, "used_fallback": False}
        except Exception as exc:
            logger.warning("AI tutor_graph synthesis fell back (%s)", type(exc).__name__)

    return await deterministic_tutor_fallback(state, config)


async def deterministic_tutor_fallback(
    state: TutorGraphState,
    config: Optional[RunnableConfig] = None,
) -> dict[str, Any]:
    engine = _assessment_engine(config)
    readiness = state.get("readiness") or {}
    collected_profile = state.get("collected_profile") or {}
    if engine is not None:
        turn = engine._contextual_fallback_turn(
            domain=state.get("domain") or "Python",
            next_dim=_next_dimension(readiness),
            goal=state.get("goal"),
            target_level=state.get("target_level"),
            learner_context=state.get("learner_context") or {},
            asked_sigs=set(collected_profile.get("asked_question_signatures") or []),
            asked_quiz_ids=list(collected_profile.get("asked_quiz_ids") or []),
            quiz_feedback_note=state.get("quiz_feedback_note") or "",
        )
    else:
        next_dim = _next_dimension(readiness)
        domain = state.get("domain") or "Python"
        note = state.get("quiz_feedback_note") or ""
        turn = {
            "mentor_message": (
                f"{note} To personalize your {domain} roadmap, tell me more about your {next_dim.replace('_', ' ')}."
            ).strip(),
            "dimension": next_dim,
            "quick_options": [],
            "allow_free_text": True,
            "diagnostic_quiz": None,
        }
    return {
        "tutor_turn": turn,
        "used_fallback": True,
        "fallback_reason": state.get("fallback_reason") or "deterministic_fallback",
    }


def decide_tutor_step(state: TutorGraphState) -> str:
    action = state.get("next_action")
    if action in {"use_tool", "generate_turn", "fallback"}:
        return action
    return "fallback"


def build_tutor_graph():
    graph = StateGraph(TutorGraphState)
    graph.add_node("assemble_learner_state", assemble_learner_state)
    graph.add_node("plan_tutor_turn", plan_tutor_turn)
    graph.add_node("execute_tutor_tool", execute_tutor_tool)
    graph.add_node("synthesize_tutor_turn", synthesize_tutor_turn)
    graph.add_node("deterministic_tutor_fallback", deterministic_tutor_fallback)
    graph.set_entry_point("assemble_learner_state")
    graph.add_edge("assemble_learner_state", "plan_tutor_turn")
    graph.add_conditional_edges(
        "plan_tutor_turn",
        decide_tutor_step,
        {
            "use_tool": "execute_tutor_tool",
            "generate_turn": "synthesize_tutor_turn",
            "fallback": "deterministic_tutor_fallback",
        },
    )
    graph.add_edge("execute_tutor_tool", "plan_tutor_turn")
    graph.add_edge("synthesize_tutor_turn", END)
    graph.add_edge("deterministic_tutor_fallback", END)
    return graph.compile(name="edunova_tutor_graph")


tutor_graph = build_tutor_graph()


async def run_tutor_graph(
    initial_state: TutorGraphState,
    config: Optional[RunnableConfig] = None,
) -> TutorGraphState:
    graph_config = build_graph_config(base_config=config)
    try:
        return await tutor_graph.ainvoke(initial_state, config=graph_config)
    except GraphRecursionError as rec_exc:
        cfg = get_graph_configurable(config)
        if cfg.get("raise_on_recursion_error"):
            raise
        logger.warning("Tutor graph recursion limit reached: %s", redact_secrets(str(rec_exc)))
        prepared = await assemble_learner_state(initial_state, config)
        fallback_state = {**initial_state, **prepared, "fallback_reason": "graph_recursion_limit"}
        return {**fallback_state, **await deterministic_tutor_fallback(fallback_state, config)}
