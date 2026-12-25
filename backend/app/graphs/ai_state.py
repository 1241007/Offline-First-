"""AI-domain LangGraph state TypedDict definitions."""

from __future__ import annotations

from typing import Literal, TypedDict, Union

from app.core.graph_config import (
    DEFAULT_LANGGRAPH_RECURSION_LIMIT,
    JSONDict,
    JSONValue,
    build_graph_config,
    get_graph_configurable,
    resolve_recursion_limit,
)


class RAGGraphState(TypedDict, total=False):
    student_message: str
    normalized_content: str
    standalone_query: str
    retrieval_query: str
    memory_context: str
    explanation_mode: str
    history: list[JSONDict]
    app_mode: str
    board: str
    class_grade: Union[int, str]
    subject: str
    language: str
    selected_chapter: str
    top_k: int
    generate_answer: bool
    stream_tokens: bool
    surface: str
    evidence_outcome: str
    error_detail: str
    suggested_class: str
    suggested_subject: str
    suggested_chapter: str
    search_time_ms: float
    retrieved_chunks: list[JSONDict]
    citations: list[JSONDict]
    citation_count: int
    grounded_context: str
    combined_memory: str
    abstained: bool
    abstention_message: str
    disclaimer_text: str
    answer_text: str


class ChatGraphState(TypedDict, total=False):
    mode: Literal["send", "stream"]
    conversation_id: str
    student_message: str
    normalized_content: str
    memory_context: str
    explanation_mode: str
    history: list[JSONDict]
    app_mode: str
    board: str
    class_grade: Union[int, str]
    subject: str
    language: str
    selected_chapter: str
    surface: str
    route_decision: str
    standalone_query: str
    domain_intent: str
    is_prohibited: bool
    prohibited_category: str
    refusal_message: str
    clarification_prompt: str
    declined_subquery: str
    educational_subquery: str
    mixed_notice: str
    short_circuited: bool
    retrieval_query: str
    evidence_outcome: str
    error_detail: str
    suggested_class: str
    suggested_subject: str
    suggested_chapter: str
    search_time_ms: float
    retrieved_chunks: list[JSONDict]
    citations: list[JSONDict]
    citation_count: int
    grounded_context: str
    combined_memory: str
    abstained: bool
    abstention_message: str
    disclaimer_text: str
    answer_text: str
    recent_count: int
    finish_reason: str


class TutorGraphState(TypedDict, total=False):
    mode: Literal["assessment_turn", "topic_guidance"]
    domain: str
    goal: str
    target_level: str
    weekly_hours: float
    target_timeline: str
    collected_profile: JSONDict
    messages: list[JSONDict]
    readiness: JSONValue
    learner_context: JSONValue
    quiz_feedback_note: str
    use_ai: bool
    max_tool_steps: int
    requested_tools: list[str]
    enable_auto_tools: bool
    force_tool_loop: bool
    topic_id: str
    topic_title: str
    student_message: str
    tool_iterations: int
    tool_results: list[JSONValue]
    pending_tool_call: JSONValue
    next_action: str
    tutor_turn: JSONValue
    used_fallback: bool
    fallback_reason: str


__all__ = [
    "JSONValue",
    "JSONDict",
    "DEFAULT_LANGGRAPH_RECURSION_LIMIT",
    "RAGGraphState",
    "ChatGraphState",
    "TutorGraphState",
    "get_graph_configurable",
    "resolve_recursion_limit",
    "build_graph_config",
]
