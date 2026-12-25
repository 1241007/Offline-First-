"""Domain-neutral optional in-process internal contract bridges.

These hooks allow the transitional monolith entrypoint (`app.main`) and
single-DB SQLite unit tests to route internal contract calls across domains
without cross-domain module imports.

In split microservice deployments (when internal service URLs or per-domain
database URLs / `service_domain` are configured), domain clients MUST use
authenticated HTTP transport instead of calling another domain's local DB
through an in-process bridge.
"""

from __future__ import annotations

from typing import Any, Awaitable, Callable, Optional

_LEARNING_CONTEXT_PROVIDER: Optional[Callable[..., Awaitable[Any]]] = None
_AI_MEMORY_SUMMARY_PROVIDER: Optional[Callable[..., Awaitable[Any]]] = None
_AI_TUTOR_PROVIDER: Optional[Callable[..., Awaitable[Any]]] = None
_AI_RESOURCE_PROVIDER: Optional[Callable[..., Awaitable[Any]]] = None
_AI_GENERATION_SUBMITTER: Optional[Callable[..., Awaitable[Any]]] = None
_AI_GENERATION_STATUS_PROVIDER: Optional[Callable[..., Awaitable[Any]]] = None
_ROADMAP_JOB_NOTIFIER: Optional[Callable[[], Any]] = None


def register_learning_context_provider(fn: Callable[..., Awaitable[Any]]) -> None:
    global _LEARNING_CONTEXT_PROVIDER
    _LEARNING_CONTEXT_PROVIDER = fn


def get_learning_context_provider() -> Optional[Callable[..., Awaitable[Any]]]:
    return _LEARNING_CONTEXT_PROVIDER


def register_ai_memory_summary_provider(fn: Callable[..., Awaitable[Any]]) -> None:
    global _AI_MEMORY_SUMMARY_PROVIDER
    _AI_MEMORY_SUMMARY_PROVIDER = fn


def get_ai_memory_summary_provider() -> Optional[Callable[..., Awaitable[Any]]]:
    return _AI_MEMORY_SUMMARY_PROVIDER


def register_ai_tutor_provider(fn: Callable[..., Awaitable[Any]]) -> None:
    global _AI_TUTOR_PROVIDER
    _AI_TUTOR_PROVIDER = fn


def get_ai_tutor_provider() -> Optional[Callable[..., Awaitable[Any]]]:
    return _AI_TUTOR_PROVIDER


def register_ai_resource_provider(fn: Callable[..., Awaitable[Any]]) -> None:
    global _AI_RESOURCE_PROVIDER
    _AI_RESOURCE_PROVIDER = fn


def get_ai_resource_provider() -> Optional[Callable[..., Awaitable[Any]]]:
    return _AI_RESOURCE_PROVIDER


def register_ai_generation_submitter(fn: Callable[..., Awaitable[Any]]) -> None:
    global _AI_GENERATION_SUBMITTER
    _AI_GENERATION_SUBMITTER = fn


def get_ai_generation_submitter() -> Optional[Callable[..., Awaitable[Any]]]:
    return _AI_GENERATION_SUBMITTER


def register_ai_generation_status_provider(fn: Callable[..., Awaitable[Any]]) -> None:
    global _AI_GENERATION_STATUS_PROVIDER
    _AI_GENERATION_STATUS_PROVIDER = fn


def get_ai_generation_status_provider() -> Optional[Callable[..., Awaitable[Any]]]:
    return _AI_GENERATION_STATUS_PROVIDER


def register_roadmap_job_notifier(fn: Optional[Callable[[], Any]]) -> None:
    global _ROADMAP_JOB_NOTIFIER
    _ROADMAP_JOB_NOTIFIER = fn


def get_roadmap_job_notifier() -> Optional[Callable[[], Any]]:
    return _ROADMAP_JOB_NOTIFIER
