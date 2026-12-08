---
phase: 2
plan: 2
completed_at: 2026-12-08T04:20:00Z
---

# Summary: Plan 2.2 — OpenRouter LLM & Routing Service Instrumentation

## Results
- 2/2 tasks completed and atomically committed
- All verifications passed (`16 passed` in Task 1 suite, `27 passed` in Task 2 suite, `60 passed` in combined regression suite)

## Tasks Completed
| Task | Description | Commit | Status |
|------|-------------|--------|--------|
| 1 | Instrument `OpenRouterService` sync, stream, title, fallback, and `ExtractedUsageMetadata` telemetry | `1a3eba9` | ✅ |
| 2 | Instrument `RoutingService` and wrap `_llm_route` stream consumption in `contextlib.aclosing` | `e37d3b7` | ✅ |

## Deviations Applied
- **[Rule 1 - Bug] Preserve trace error capture in `generate_response_stream` on unhandled exceptions** (`1a3eba9`): Passing `end=True` unconditionally in `finally:` would mark `run_tree.end_time` before `safe_trace.__aexit__` inspects `already_ended`, skipping `run_tree.end(error=sanitized_error)` on real failures. Updated `generate_response_stream` to pass `end=(stream_error is None)` so normal completions and handled `GeneratorExit` early stops close immediately with `end=True` and `error=None`, while real exceptions preserve `outputs`/`metadata`/`usage_metadata` and let `safe_trace` record the redacted error traceback.
- **[Rule 2 - Missing Critical] Propagate `openrouter_not_configured` fallback outcome from `_llm_route` to `route_query` via `ContextVar`** (`e37d3b7`): Added `_route_outcome_var` in `backend/app/services/routing_service.py` so when `_llm_route` returns a deterministic fallback because `not openrouter_service.is_configured`, `route_query` accurately records `fallback_used=True` and `fallback_reason="openrouter_not_configured"` without changing `_llm_route`'s return type or reading shared `self.last_diagnostic`.

## Files Changed
- `backend/app/services/openrouter_service.py` — Decorated `generate_response` (`run_type="llm"`) and `generate_title` (`run_type="chain"`) with `@safe_traceable` using `traceable_redact_inputs` / `traceable_redact_outputs`; instrumented `generate_response_stream` with `safe_trace(..., run_type="llm", exceptions_to_handle=(GeneratorExit,))`; parsed `model`, `provider`, and `usage` outside `if choices:` to capture terminal usage-only SSE chunks; tracked per-call `attempted_models`, `retry_count`, `error_codes`, `ttft_ms`, `chunk_count`, `accumulated_chars`, `early_stopped`, and `ExtractedUsageMetadata` locally via `safe_set_usage_metadata`, `safe_update_run`, and `record_llm_call_telemetry` while keeping `self.last_*`, `_build_payload`, fallback ordering, retry/backoff rules, and exception classes intact.
- `backend/app/services/routing_service.py` — Decorated `evaluate_deterministic_route`, `route_query`, and `_llm_route` with `@safe_traceable(..., run_type="chain")` and recorded local decision/outcome metadata (`route`, `rationale`, `app_mode`, `board`, `class_grade`, `subject`, `domain_intent`, `is_prohibited`, `fallback_used`, `fallback_reason`) onto `safe_get_current_run_tree()` without reading shared `self.last_diagnostic`; wrapped `openrouter_service.generate_response_stream(...)` in `contextlib.aclosing(...)` inside `_llm_route` so `RouteHeaderParser.is_complete` breaks close the inner LLM span immediately.

## Verification
- Task 1 pytest (`& "E:\Offline First\backend\.venv\Scripts\python.exe" -m pytest backend/tests/test_openrouter_service.py backend/tests/test_deterministic_generation.py -v`): ✅ Passed (`16 passed, 1 warning in 3.20s`)
- Task 1 empirical probe (`probe_openrouter.py`): ✅ Passed (`OPENROUTER_PROBE_OK` — verified sync retry/fallback/`error_codes`/`ExtractedUsageMetadata`, stream terminal usage-only chunk extraction, `aclosing` `GeneratorExit` early-stop telemetry, concurrent `llm_call_telemetry_scope` isolation, fail-open LangSmith client resilience, `generate_title` parent-child tracing, and stream auth error reporting)
- Task 2 pytest (`& "E:\Offline First\backend\.venv\Scripts\python.exe" -m pytest backend/tests/test_routing_contract.py backend/tests/test_domain_policy_routing.py -v`): ✅ Passed (`27 passed, 1 warning in 0.55s`)
- Task 2 empirical probe (`probe_routing.py`): ✅ Passed (`ROUTING_PROBE_OK` — verified `route_query` -> `evaluate_deterministic_route` redacted span hierarchy, `_llm_route` + `aclosing` closing the inner LLM span before `_llm_route` finishes with `early_stopped=True` and `finish_reason="early_stop"`, `openrouter_not_configured` fallback reporting, concurrent routing task metadata isolation, and fail-open LangSmith resilience)
- Combined regression verification (`backend/tests/test_openrouter_service.py`, `test_deterministic_generation.py`, `test_routing_contract.py`, `test_domain_policy_routing.py`, `test_observability_foundation.py`, `test_chat_stream.py`): ✅ Passed (`60 passed, 1 warning in 4.28s`)

## Deferred
- None.
