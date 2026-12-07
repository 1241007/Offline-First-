---
phase: 2
plan: 1
completed_at: 2026-12-07T15:58:00Z
---

# Summary: Plan 2.1 — Fail-Open Tracing Primitives, Redaction Fixes & Single-Sampling Alignment

## Results
- 3/3 tasks completed and atomically committed
- All verifications passed (`16 passed` in `test_observability_foundation.py` and `test_health.py`)

## Tasks Completed
| Task | Description | Commit | Status |
|------|-------------|--------|--------|
| 1 | Fix telemetry redaction gaps and eliminate double-sampling in LangSmith config | `c3bd887` | ✅ |
| 2 | Create fail-open tracing helpers, ExtractedUsageMetadata mapper, and per-call LLM telemetry scope | `dba8e95` | ✅ |
| 3 | Add Phase 1 foundation regression tests for idempotent pseudonymization, expanded CONTENT_KEYS, and single-sampling | `62d34a1` | ✅ |

## Deviations Applied
- **[Rule 1 - Bug] Cleared `langsmith.utils.get_env_var` LRU cache on sampling env cleanup** (`c3bd887`): `langsmith.utils.get_env_var` uses `@functools.lru_cache(maxsize=100)`, so popping `LANGSMITH_TRACING_SAMPLING_RATE` without clearing the cache caused `Client(..., tracing_sampling_rate=None)` to retain a previously cached rate. Added `_clear_langsmith_env_cache()` in `backend/app/observability/langsmith_config.py`.
- **[Rule 1 - Bug] Reset LangSmith `enabled` context to `None` instead of sticky `False` in `_disable_langsmith_locked()`** (`62d34a1`): Calling `langsmith_configure(enabled=False)` pinned `_context._TRACING_ENABLED` to `False` across `reset_langsmith_state()`, overriding subsequent dynamic `settings` toggles in tests. Updated `_disable_langsmith_locked()` to call `langsmith_configure(enabled=None, client=None, project_name=None, tags=None, metadata=None)` while preserving `LANGSMITH_TRACING="false"`, `LANGCHAIN_TRACING_V2="false"`, and popping `LANGSMITH_TRACING_V2` so `utils.tracing_is_enabled()` remains `False` when disabled.
- **[Rule 2 - Missing Critical] Preserved settings-free importability of `redaction.py` via PEP 562 `__getattr__`** (`dba8e95`): Used lazy `__getattr__` re-exports in `backend/app/observability/__init__.py` so importing `app.observability.redaction` does not eagerly import `app.core.config.settings` (`DATABASE_URL`, `JWT_SECRET_KEY`).

## Files Changed
- `backend/app/observability/redaction.py` — Added `_PSEUDONYM_RE` idempotency guard to `pseudonymize_id` and expanded `CONTENT_KEYS` with `output`, `query`, `query_used`, `text`, `texts`, `first_message`, `standalone_query`, `response`, `chunk`, `grounded_context`, and `combined_memory` while keeping diagnostic scalars unmasked.
- `backend/app/observability/langsmith_config.py` — Removed `LANGSMITH_TRACING_SAMPLING_RATE` from `env_updates`, popped it on disable/configure, cleared LangSmith's env cache, set `tracing_sampling_rate=None` on `Client`, and cleared sticky context flags on reset.
- `backend/app/observability/tracing.py` — Implemented fail-open `resolve_trace_client`, `safe_get_current_run_tree`, `is_request_tracing_active`, `traceable_redact_inputs`, `traceable_redact_outputs`, `normalize_openrouter_usage`, `safe_set_usage_metadata`, `safe_update_run`, `safe_trace`, `safe_traceable`, `llm_call_telemetry_scope`, `record_llm_call_telemetry`, and `get_llm_call_telemetry`.
- `backend/app/observability/__init__.py` — Re-exported tracing helpers lazily via `__getattr__` and `__all__`.
- `backend/tests/test_observability_foundation.py` — Added regression tests for idempotent `pseudonymize_id` across `build_trace_metadata` and `Client._hide_run_metadata`, expanded `CONTENT_KEYS` masking, single-sampling verification, and `tracing.py` fail-open/usage/concurrency behavior without altering existing tests.

## Verification
- Task 1 redaction & idempotency probe (`.\backend\.venv\Scripts\python.exe -c ...`): ✅ Passed (`OK`)
- Task 1 `configure_langsmith()` single-sampling probe (`tracing_sample_rate is None`, `LANGSMITH_TRACING_SAMPLING_RATE` absent): ✅ Passed (`CONFIG_OK`)
- Task 2 `safe_trace`, `normalize_openrouter_usage`, `traceable_redact_outputs`, and `llm_call_telemetry_scope` probe (`settings.langsmith_tracing = False`): ✅ Passed (`OK`)
- Task 2 edge-case suite (fail-open `Client`, `GeneratorExit` partial output preservation, `RetrieveResponse` output redaction, dynamic `safe_traceable` toggling, concurrent `llm_call_telemetry_scope` isolation): ✅ Passed (`ALL_EDGE_CASES_OK`)
- Task 2 lazy package export check (`app.observability.redaction` leaves `app.core.config` unimported): ✅ Passed (`LAZY_INIT_OK`)
- Task 3 pytest run (`.\backend\.venv\Scripts\python.exe -m pytest backend/tests/test_observability_foundation.py backend/tests/test_health.py -v`): ✅ Passed (`16 passed, 1 warning in 1.36s`)
