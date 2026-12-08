from __future__ import annotations

from typing import Any, Literal, Mapping, Optional, TypedDict, Union

from langchain_core.runnables import RunnableConfig

from app.core.config import settings

JSONValue = Union[
    None,
    bool,
    int,
    float,
    str,
    list["JSONValue"],
    dict[str, "JSONValue"],
]
JSONDict = dict[str, JSONValue]

DEFAULT_LANGGRAPH_RECURSION_LIMIT = 12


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


class LearningGraphState(TypedDict, total=False):
    domain: str
    goal: str
    starting_level: str
    weekly_hours: float
    scope: str
    use_ai: bool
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


def get_graph_configurable(
    config: Optional[RunnableConfig],
) -> dict[str, Any]:
    if not isinstance(config, Mapping):
        return {}
    configurable = config.get("configurable")
    if not isinstance(configurable, Mapping):
        return {}
    return dict(configurable)


def resolve_recursion_limit(
    config: Optional[RunnableConfig] = None,
    default: Optional[int] = None,
) -> int:
    config_limit = config.get("recursion_limit") if isinstance(config, Mapping) else None
    if isinstance(config_limit, int) and not isinstance(config_limit, bool) and config_limit > 0:
        return max(config_limit, 2)

    fallback = default if default is not None else settings.langgraph_recursion_limit
    if not isinstance(fallback, int) or isinstance(fallback, bool):
        fallback = DEFAULT_LANGGRAPH_RECURSION_LIMIT
    return max(fallback, 2)


def build_graph_config(
    configurable: Optional[Mapping[str, Any]] = None,
    *,
    base_config: Optional[RunnableConfig] = None,
    recursion_limit: Optional[int] = None,
) -> dict[str, Any]:
    graph_config = dict(base_config) if isinstance(base_config, Mapping) else {}
    merged_configurable = get_graph_configurable(base_config)
    if configurable is not None:
        merged_configurable.update(configurable)
    graph_config["configurable"] = merged_configurable

    recursion_config: Optional[RunnableConfig]
    if recursion_limit is None:
        recursion_config = base_config
    else:
        recursion_config = {"recursion_limit": recursion_limit}
    graph_config["recursion_limit"] = resolve_recursion_limit(recursion_config)
    return graph_config
