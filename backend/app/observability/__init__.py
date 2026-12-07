"""Observability helpers for telemetry redaction, correlation logging, and fail-open tracing."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from app.observability.redaction import (
    pseudonymize_id,
    redact_payload,
    redact_secrets,
)

if TYPE_CHECKING:
    from app.observability.tracing import (
        get_llm_call_telemetry,
        is_request_tracing_active,
        llm_call_telemetry_scope,
        normalize_openrouter_usage,
        record_llm_call_telemetry,
        resolve_trace_client,
        safe_get_current_run_tree,
        safe_set_usage_metadata,
        safe_trace,
        safe_traceable,
        safe_update_run,
        traceable_redact_inputs,
        traceable_redact_outputs,
    )

_TRACING_EXPORTS = frozenset({
    "get_llm_call_telemetry",
    "is_request_tracing_active",
    "llm_call_telemetry_scope",
    "normalize_openrouter_usage",
    "record_llm_call_telemetry",
    "resolve_trace_client",
    "safe_get_current_run_tree",
    "safe_set_usage_metadata",
    "safe_trace",
    "safe_traceable",
    "safe_update_run",
    "traceable_redact_inputs",
    "traceable_redact_outputs",
})

__all__ = [
    "get_llm_call_telemetry",
    "is_request_tracing_active",
    "llm_call_telemetry_scope",
    "normalize_openrouter_usage",
    "pseudonymize_id",
    "record_llm_call_telemetry",
    "redact_payload",
    "redact_secrets",
    "resolve_trace_client",
    "safe_get_current_run_tree",
    "safe_set_usage_metadata",
    "safe_trace",
    "safe_traceable",
    "safe_update_run",
    "traceable_redact_inputs",
    "traceable_redact_outputs",
]


def __getattr__(name: str) -> Any:
    if name in _TRACING_EXPORTS:
        from app.observability import tracing

        value = getattr(tracing, name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(__all__)
