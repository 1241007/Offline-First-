"""Domain-neutral LangGraph configuration helpers."""

from __future__ import annotations

from typing import Any, Mapping, Optional, Union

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


def get_graph_configurable(
    config: Optional[RunnableConfig],
) -> dict[str, Any]:
    """Return a mutable shallow copy of LangGraph's configurable dict."""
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
    """Resolve effective LangGraph recursion_limit with minimum safety bound of 2."""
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
    """Construct a LangGraph RunnableConfig dictionary with merged configurable."""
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
