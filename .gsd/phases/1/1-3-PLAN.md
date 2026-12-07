---
phase: 1
plan: 3
wave: 2
depends_on: [1.1, 1.2]
---

# Plan 1.3: Fail-Open LangSmith Integration, Lifespan Flush & Phase 1 Tests

## Objective
Implement the fail-open LangSmith client/tracing helper with sampling and redaction, wire initialization and safe shutdown/flush into FastAPI `lifespan`, and verify all Phase 1 guarantees with automated tests.

## Context
- `.gsd/SPEC.md`
- `backend/app/core/config.py`
- `backend/app/observability/redaction.py`
- `backend/app/main.py`

## Tasks

<task type="auto">
  <name>Implement fail-open LangSmith configuration and tracing helper</name>
  <files>backend/app/observability/langsmith_config.py, backend/app/main.py</files>
  <action>
    Create `backend/app/observability/langsmith_config.py` with:
    - `is_langsmith_enabled() -> bool`: returns True only if `settings.observability_enabled and settings.langsmith_tracing and bool(settings.langsmith_api_key)`.
    - `configure_langsmith() -> Optional[Client]`: configures `LANGSMITH_*` env vars only when enabled (never logs `langsmith_api_key`), initializes a bounded singleton `langsmith.Client` with `hide_inputs`/`hide_outputs` or custom redaction wrapper when `langsmith_capture_content=False`, and catches all initialization errors so missing/invalid config never crashes startup.
    - `should_sample_trace(correlation_id: Optional[str] = None) -> bool`: deterministic/probabilistic sampling honoring `settings.langsmith_sample_rate`.
    - `build_trace_metadata(...) -> dict`: standardizes `environment`, `application_version`, `correlation_id`, `request_id`, etc., passing through `redact_payload`.
    - `flush_langsmith(timeout_seconds: float = 2.0) -> None`: safely flushes pending traces on shutdown without raising.
    Wire `configure_langsmith()` and `flush_langsmith()` into `backend/app/main.py` `lifespan` (never exposing `langsmith_api_key` in `/api/v1/health`).
    AVOID: Blocking API startup or shutdown if `api.smith.langchain.com` is unreachable.
  </action>
  <verify>.\backend\.venv\Scripts\python.exe -c "import sys; sys.path.insert(0, 'backend'); from app.observability.langsmith_config import is_langsmith_enabled, flush_langsmith; flush_langsmith(); print('enabled=', is_langsmith_enabled())"</verify>
  <done>LangSmith initializes cleanly when configured, degrades gracefully when disabled or missing key, and flushes safely during shutdown.</done>
</task>

<task type="auto">
  <name>Add automated tests for Phase 1 observability foundation</name>
  <files>backend/tests/test_observability_foundation.py</files>
  <action>
    Create `backend/tests/test_observability_foundation.py` testing:
    1. Disabled tracing & missing API key: `is_langsmith_enabled()` is False, app `/api/v1/health` returns 200 without leaking secrets.
    2. Sampling behavior: `sample_rate=0.0` never samples; `sample_rate=1.0` always samples.
    3. Redaction: `redact_payload` strips JWTs, Bearer tokens, OpenRouter/LangSmith keys, emails, passwords, pseudonymizes `user_id`, and hides prompt text when `capture_content=False` while preserving RAG/routing metadata.
    4. Correlation ID propagation: `X-Correlation-ID` is preserved on valid requests, generated when absent, present on 401/422 error responses, and `CorrelationIdLogFilter` attaches it to log records without leaking across concurrent asyncio tasks.
    5. Export failure resilience: `flush_langsmith()` and `configure_langsmith()` never raise even if client transport fails.
    AVOID: Tautological mock-only assertions; test real FastAPI `AsyncClient` requests, real `redact_payload`, and real `asyncio.gather` concurrency.
  </action>
  <verify>.\backend\.venv\Scripts\python.exe -m pytest backend/tests/test_observability_foundation.py backend/tests/test_health.py -v</verify>
  <done>All Phase 1 foundation tests and `test_health.py` pass with 0 failures.</done>
</task>

## Success Criteria
- [ ] Application starts, serves requests, and shuts down cleanly with LangSmith disabled, misconfigured, or unreachable.
- [ ] `backend/tests/test_observability_foundation.py` passes all redaction, sampling, correlation ID, and fail-open tests.
- [ ] Existing `backend/tests/test_health.py` passes with no regressions.
