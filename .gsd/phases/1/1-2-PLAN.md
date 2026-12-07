---
phase: 1
plan: 2
wave: 1
depends_on: []
---

# Plan 1.2: Telemetry Redaction & Correlation ID Log Propagation

## Objective
Implement the centralized PII/secret redaction layer and integrate `correlation_id_var` into structured logging and all FastAPI error responses so every log line and HTTP error response is traceable without exposing sensitive student or credential data.

## Context
- `.gsd/SPEC.md`
- `backend/app/middleware/correlation.py`
- `backend/app/main.py`

## Tasks

<task type="auto">
  <name>Create centralized telemetry redaction module</name>
  <files>backend/app/observability/__init__.py, backend/app/observability/redaction.py</files>
  <action>
    Create `backend/app/observability/redaction.py` providing:
    - `pseudonymize_id(raw_id: Optional[str]) -> Optional[str]`: deterministic HMAC/SHA-256 prefix hash (non-reversible) for user IDs.
    - `redact_secrets(text: str) -> str`: regex masking for Bearer tokens, JWTs (`eyJ...`), `sk-or-v1-...`, `lsv2_...`, email addresses, phone numbers, and password/secret key-value pairs.
    - `redact_payload(data: Any, capture_content: bool = False) -> Any`: recursive dict/list/string sanitizer that:
      - Always strips sensitive keys (`password`, `token`, `refresh_token`, `access_token`, `api_key`, `authorization`, `secret`, `email`, `phone`, `jwt`).
      - Pseudonymizes `user_id` / `student_id`.
      - When `capture_content=False`, replaces raw `content`, `prompt`, `messages`, `history`, `memory_context`, `document_text` with length/hash summaries (`"[REDACTED len=N]"`), while preserving non-sensitive metadata (`chunk_id`, `score`, `evidence_outcome`, `route_decision`, `model_name`, `latency_ms`).
    AVOID: Mutating caller-owned dictionaries in place (always return sanitized copies).
  </action>
  <verify>.\backend\.venv\Scripts\python.exe -c "import sys; sys.path.insert(0, 'backend'); from app.observability.redaction import redact_payload, pseudonymize_id; out = redact_payload({'user_id': 'u123', 'authorization': 'Bearer secret', 'prompt': 'my email is a@b.com', 'chunk_id': 'c1'}, capture_content=False); assert out['authorization'] == '[REDACTED]'; assert out['user_id'] != 'u123'; assert 'a@b.com' not in str(out['prompt']); assert out['chunk_id'] == 'c1'; print('OK')"</verify>
  <done>All sensitive keys, PII patterns, and uncaptured prompt/message contents are deterministically redacted while safe metadata is preserved.</done>
</task>

<task type="auto">
  <name>Add correlation ID logging filter and propagate X-Correlation-ID on all error handlers</name>
  <files>backend/app/observability/logging_config.py, backend/app/middleware/correlation.py, backend/app/main.py</files>
  <action>
    1. Create `backend/app/observability/logging_config.py` with `CorrelationIdLogFilter(logging.Filter)` that injects `record.correlation_id = correlation_id_var.get() or "-"` onto every log record, and `configure_logging()` formatting logs with `[%(correlation_id)s]`.
    2. In `backend/app/middleware/correlation.py`, ensure `correlation_id_var.reset(token)` is called in a `try ... finally` block around `await call_next(request)` to prevent asyncio context leakage across requests.
    3. In `backend/app/main.py`, call `configure_logging()` and ensure `RateLimitExceeded`, `AuthException`, and `RequestValidationError` handlers include `headers={"X-Correlation-ID": cid}` (reading `getattr(request.state, "correlation_id", None) or correlation_id_var.get()`).
    AVOID: Breaking existing JSON error body schemas (`code`, `message`) expected by Android clients and existing auth/chat tests.
  </action>
  <verify>.\backend\.venv\Scripts\python.exe -c "import sys, logging; sys.path.insert(0, 'backend'); from app.middleware.correlation import correlation_id_var; from app.observability.logging_config import CorrelationIdLogFilter; tok = correlation_id_var.set('cid-test-123'); rec = logging.LogRecord('t', logging.INFO, '', 0, 'hi', (), None); CorrelationIdLogFilter().filter(rec); assert rec.correlation_id == 'cid-test-123'; correlation_id_var.reset(tok); print('OK')"</verify>
  <done>Structured logs include correlation IDs, `correlation_id_var` resets cleanly after every request, and all exception handlers return `X-Correlation-ID`.</done>
</task>

## Success Criteria
- [ ] `redact_payload` and `redact_secrets` strip credentials, PII, and raw prompt content when `capture_content=False`.
- [ ] `CorrelationIdMiddleware` resets `ContextVar` tokens in `finally:` without context leakage.
- [ ] Log records and error responses consistently carry `X-Correlation-ID`.
