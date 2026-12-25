from __future__ import annotations

import importlib
import sys
import types
from typing import Any

from app.core.graph_config import (
    DEFAULT_LANGGRAPH_RECURSION_LIMIT,
    build_graph_config,
    get_graph_configurable,
    resolve_recursion_limit,
)

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "ChatGraphState": ("app.graphs.ai_state", "ChatGraphState"),
    "RAGGraphState": ("app.graphs.ai_state", "RAGGraphState"),
    "TutorGraphState": ("app.graphs.ai_state", "TutorGraphState"),
    "LearningGraphState": ("app.graphs.learning_state", "LearningGraphState"),
    "build_rag_graph": ("app.graphs.rag_graph", "build_rag_graph"),
    "rag_graph": ("app.graphs.rag_graph", "rag_graph"),
    "run_rag_graph": ("app.graphs.rag_graph", "run_rag_graph"),
    "build_chat_graph": ("app.graphs.chat_graph", "build_chat_graph"),
    "chat_graph": ("app.graphs.chat_graph", "chat_graph"),
    "run_chat_graph": ("app.graphs.chat_graph", "run_chat_graph"),
    "build_tutor_graph": ("app.graphs.tutor_graph", "build_tutor_graph"),
    "tutor_graph": ("app.graphs.tutor_graph", "tutor_graph"),
    "run_tutor_graph": ("app.graphs.tutor_graph", "run_tutor_graph"),
    "build_learning_graph": ("app.graphs.learning_graph", "build_learning_graph"),
    "learning_graph": ("app.graphs.learning_graph", "learning_graph"),
    "run_learning_graph": ("app.graphs.learning_graph", "run_learning_graph"),
}


def _resolve_lazy_export(name: str) -> Any:
    module_name, attr_name = _LAZY_EXPORTS[name]
    module = importlib.import_module(module_name)
    return getattr(module, attr_name)


class _LazyGraphsModule(types.ModuleType):
    """Ensure `from app.graphs import chat_graph` returns the graph, not submodule."""

    def __getattribute__(self, name: str) -> Any:
        if name in _LAZY_EXPORTS:
            ns = super().__getattribute__("__dict__")
            current = ns.get(name)
            if current is None or isinstance(current, types.ModuleType):
                value = _resolve_lazy_export(name)
                ns[name] = value
                return value
            return current
        return super().__getattribute__(name)


def __getattr__(name: str) -> Any:
    """Lazily resolve graph symbols so roadmap services avoid importing AI-only deps."""
    if name not in _LAZY_EXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = _resolve_lazy_export(name)
    globals()[name] = value
    return value


sys.modules[__name__].__class__ = _LazyGraphsModule


__all__ = [
    "DEFAULT_LANGGRAPH_RECURSION_LIMIT",
    "RAGGraphState",
    "ChatGraphState",
    "TutorGraphState",
    "LearningGraphState",
    "get_graph_configurable",
    "resolve_recursion_limit",
    "build_graph_config",
    "build_rag_graph",
    "rag_graph",
    "run_rag_graph",
    "build_chat_graph",
    "chat_graph",
    "run_chat_graph",
    "build_tutor_graph",
    "tutor_graph",
    "run_tutor_graph",
    "build_learning_graph",
    "learning_graph",
    "run_learning_graph",
]
