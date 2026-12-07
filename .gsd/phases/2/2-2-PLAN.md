---
phase: 2
plan: 2
wave: 2
depends_on: ["2-1"]
files_modified:
  - backend/app/services/openrouter_service.py
  - backend/app/services/routing_service.py
autonomous: true
gap_closure: false
must_haves:
  truths:
    - "OpenRouterService.generate_response and generate_response_stream emit fail-open LangSmith llm spans with fallback, retry, provider, model, and ExtractedUsageMetadata telemetry"
    - "OpenRouterService SSE stream parser extracts usage, model, and provider even from terminal usage-only chunks where choices is empty"
    - "OpenRouterService tracks per-call telemetry in local variables and ContextVar slots rather than reading singleton self.last_* attributes"
    - "RoutingService emits redacted routing spans and consumes generate_response_stream inside contextlib.aclosing so early RouteHeaderParser stops close the LLM span immediately"
  artifacts:
    - "backend/app/services/openrouter_service.py"
    - "backend/app/services/routing_service.py"
  key_links:
    - "OpenRouterService records per-call usage/model/finish_reason via tracing.safe_set_usage_metadata and tracing.record_llm_call_telemetry"
    - "RoutingService._llm_route closes OpenRouterService.generate_response_stream deterministically with contextlib.aclosing"
---

# Plan 2.2: OpenRouter LLM & Routing Service Instrumentation

## Objective
Instrument `OpenRouterService` (sync, streaming, title generation, fallback/retry metadata, terminal SSE usage parsing, and `ExtractedUsageMetadata` mapping) and `RoutingService` (deterministic & LLM routing spans with `contextlib.aclosing` early-stop cleanup) while preserving fallback ordering, `_build_payload` contracts, error classification, and legacy attributes.

## Context
Load these files for context:
- `.gsd/SPEC.md`
- `.gsd/phases/2/RESEARCH.md`
- `backend/app/observability/tracing.py`
- `backend/app/services/openrouter_service.py`
- `backend/app/services/routing_service.py`
- `backend/tests/test_openrouter_service.py`
- `backend/tests/test_deterministic_generation.py`
- `backend/tests/test_routing_contract.py`

## Tasks

<task type="auto">
  <name>Instrument OpenRouterService sync, stream, title, fallback, and ExtractedUsageMetadata telemetry</name>
  <files>backend/app/services/openrouter_service.py</files>
  <action>
    Update `backend/app/services/openrouter_service.py` using helpers from `app.observability.tracing`:
    1. Decorate `generate_response` with `@safe_traceable(name="OpenRouterService.generate_response", run_type="llm", process_inputs=traceable_redact_inputs, process_outputs=traceable_redact_outputs)`:
       - Track call-local variables: `attempted_models: list[str] = []`, `retry_count = 0`, `error_codes: list[str] = []`, `call_model_used = self._model_name`, `call_provider = "Google"`, `call_finish_reason = "stop"`, `call_usage = None`.
       - Append each attempted `model_name`, increment `retry_count` on retry attempts, and record `getattr(parsed_err, "error_code", type(err).__name__)` in `error_codes`.
       - On HTTP 200: read `call_finish_reason`, `call_model_used = data.get("model", model_name)`, `call_provider = data.get("provider", "Google")`, `call_usage = data.get("usage")`. Continue updating `self.last_finish_reason`, `self.last_model_used`, and `self.last_provider` for backwards compatibility.
       - Call `safe_set_usage_metadata(run_tree, call_usage)`, `safe_update_run(run_tree, metadata={"ls_provider": "openrouter", "ls_model_name": call_model_used, "model_used": call_model_used, "provider": call_provider, "finish_reason": call_finish_reason, "attempted_models": attempted_models, "fallback_used": len(set(attempted_models)) > 1, "retry_count": retry_count, "error_codes": error_codes, "explanation_mode": explanation_mode})`, and `record_llm_call_telemetry(...)` (in `finally:` so both successes and exhausted failures populate per-call telemetry!).
    2. Instrument `generate_response_stream` with `async with safe_trace("OpenRouterService.generate_response_stream", run_type="llm", inputs={"messages": messages, "history": history, "explanation_mode": explanation_mode, "memory_context": memory_context, "temperature": temperature, "seed": seed, "max_tokens": max_tokens}, metadata={"explanation_mode": explanation_mode, "stream": True}, exceptions_to_handle=(GeneratorExit,)) as run_tree:`:
       - Track call-local variables (`attempted_models`, `retry_count`, `error_codes`, `call_model_used`, `call_provider`, `call_finish_reason`, `call_usage`, `accumulated_parts`, `accumulated_chars`, `chunk_count`, `ttft_ms`, `early_stopped = False`).
       - In the SSE JSON parser (`lines 640-661`), extract `chunk_data.get("model")`, `chunk_data.get("provider")`, and `chunk_data.get("usage")` **before/outside** `if choices:` so terminal usage-only chunks (`choices == []`, `"usage": {...}`) are captured alongside standard choice chunks! Handle missing `"usage"`, `"provider"`, or `"model"` gracefully for existing stream mocks.
       - Handle `GeneratorExit` cleanly (mark `early_stopped = True`, set `call_finish_reason` to `"early_stop"` if not finalized, re-raise `GeneratorExit`). In `finally:` inside `safe_trace`, invoke `safe_set_usage_metadata(run_tree, call_usage)`, `safe_update_run(run_tree, outputs="".join(accumulated_parts) if settings.langsmith_capture_content else f"[STREAMED chars={accumulated_chars} chunks={chunk_count}]", metadata={..., "early_stopped": early_stopped, "ttft_ms": ttft_ms, "chunk_count": chunk_count, "accumulated_chars": accumulated_chars}, end=True)`, and `record_llm_call_telemetry(...)`.
    3. Decorate `generate_title` with `@safe_traceable(name="OpenRouterService.generate_title", run_type="chain", process_inputs=traceable_redact_inputs, process_outputs=traceable_redact_outputs)`.
    AVOID: Modifying `_build_payload` keys, `parse_openrouter_error_payload`, retry sleep/backoff logic, fallback model order, or `OpenRouter*Error` exception classes.
    AVOID: Reading `self.last_*` to populate LangSmith metadata or `record_llm_call_telemetry`.
  </action>
  <verify>.\backend\.venv\Scripts\python.exe -m pytest backend/tests/test_openrouter_service.py backend/tests/test_deterministic_generation.py -v</verify>
  <done>`OpenRouterService` sync, streaming, and title calls emit redacted LLM spans with normalized `ExtractedUsageMetadata`, terminal SSE usage extraction, fallback/retry metadata, and isolated per-call telemetry; existing OpenRouter and deterministic generation suites pass.</done>
</task>

<task type="auto">
  <name>Instrument RoutingService and wrap _llm_route stream consumption in contextlib.aclosing</name>
  <files>backend/app/services/routing_service.py</files>
  <action>
    Update `backend/app/services/routing_service.py`:
    1. Import `aclosing` from `contextlib`, and import `safe_traceable`, `safe_get_current_run_tree`, `safe_update_run`, `traceable_redact_inputs`, `traceable_redact_outputs` from `app.observability.tracing`.
    2. Decorate `evaluate_deterministic_route` with `@safe_traceable(name="RoutingService.evaluate_deterministic_route", run_type="chain", process_inputs=traceable_redact_inputs, process_outputs=traceable_redact_outputs)` and record local decision metadata (`route`, `rationale`, `app_mode`, `board`, `class_grade`, `subject`, `domain_intent`, `is_prohibited`) onto `safe_get_current_run_tree()` (derived from local variables/return value rather than reading shared `self.last_diagnostic` across concurrent tasks!).
    3. Decorate `route_query` with `@safe_traceable(name="RoutingService.route_query", run_type="chain", process_inputs=traceable_redact_inputs, process_outputs=traceable_redact_outputs)` and attach local routing outcome metadata (`route`, `app_mode`, `board`, `class_grade`, `subject`, `fallback_used`, `fallback_reason`) onto `safe_get_current_run_tree()`.
    4. Decorate `_llm_route` with `@safe_traceable(name="RoutingService._llm_route", run_type="chain", process_inputs=traceable_redact_inputs, process_outputs=traceable_redact_outputs)` and wrap `openrouter_service.generate_response_stream(...)` (`lines 257-265`) inside `async with aclosing(openrouter_service.generate_response_stream(...)) as stream:` so breaking when `parser.is_complete` immediately closes the inner LLM generator and its LangSmith span!
    AVOID: Altering `self.last_diagnostic` updates, `RouteHeaderParser` state machine rules, `settings.router_timeout_seconds` `wait_for`, or `get_fallback_route` rules.
  </action>
  <verify>.\backend\.venv\Scripts\python.exe -m pytest backend/tests/test_routing_contract.py backend/tests/test_domain_policy_routing.py -v</verify>
  <done>`RoutingService` emits redacted routing spans, closes early-break LLM streams immediately via `aclosing`, and passes all routing contract and domain policy tests.</done>
</task>

## Must-Haves
- [ ] `OpenRouterService` emits fail-open `llm` spans for sync & stream calls with `ExtractedUsageMetadata` normalization and fallback/retry metadata.
- [ ] `OpenRouterService.generate_response_stream` extracts `usage`, `model`, and `provider` from terminal usage-only SSE chunks (`choices == []`).
- [ ] Per-call LLM telemetry (`model_used`, `provider`, `finish_reason`, `usage_metadata`) is concurrency-safe via local variables + `ContextVar` slot.
- [ ] `RoutingService._llm_route` closes `generate_response_stream` immediately on `parser.is_complete` break via `contextlib.aclosing`.

## Success Criteria
- [ ] Existing `test_openrouter_service.py`, `test_deterministic_generation.py`, `test_routing_contract.py`, and `test_domain_policy_routing.py` pass with 0 failures.
