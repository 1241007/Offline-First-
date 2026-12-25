"""Roadmap/Learning-domain LangGraph state TypedDict definitions."""

from __future__ import annotations

from typing import TypedDict

from app.core.graph_config import (
    DEFAULT_LANGGRAPH_RECURSION_LIMIT,
    JSONDict,
    JSONValue,
    build_graph_config,
    get_graph_configurable,
    resolve_recursion_limit,
)


class LearningGraphState(TypedDict, total=False):
    domain: str
    goal: str
    starting_level: str
    weekly_hours: float
    scope: str
    use_ai: bool
    ai_repair_available: bool
    max_repair_attempts: int
    force_repair_loop: bool
    collected_profile: JSONDict
    learner_context: JSONValue
    checkpoint_data: JSONValue
    mastered_skills: list[str]
    weak_skills: list[str]
    repair_attempts: int
    roadmap_struct: JSONDict
    validation_metadata: JSONDict
    validation_errors: list[str]
    publishable: bool
    used_fallback: bool
    fallback_reason: str
    ai_failed: bool


__all__ = [
    "JSONValue",
    "JSONDict",
    "DEFAULT_LANGGRAPH_RECURSION_LIMIT",
    "LearningGraphState",
    "get_graph_configurable",
    "resolve_recursion_limit",
    "build_graph_config",
]
