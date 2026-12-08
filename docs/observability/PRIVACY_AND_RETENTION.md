# EduNova Observability Privacy & Data Retention Policy

## 1. Privacy-First Telemetry Architecture

EduNova enforces a centralized redaction layer in `backend/app/observability/redaction.py` before any trace payload, metadata, or error string leaves the backend.

- **Default Content Capture (`LANGSMITH_CAPTURE_CONTENT=false`)**:
  - Disabled by default in `backend/app/core/config.py`.
  - User prompts (`content`, `prompt`, `student_message`, `query`), assistant responses (`answer_text`, `new_token`), conversation `history`, `memory_context`, retrieved `Document.page_content` / `snippets`, and LangGraph state content fields are replaced with non-reversible length summaries (`"[REDACTED len=N]"`).
  - Disabling content capture **does not** disable execution traces: routing decisions, retrieval latencies, chunk IDs, RRF/evidence outcomes, model names, fallback counts, token usage, and `X-Correlation-ID` remain fully observable.

## 2. Fields Never Sent to LangSmith or OpenTelemetry

- Passwords, JWTs (`eyJ...`), refresh/access tokens, API keys (`sk-or-v1-*`, `lsv2_*`), and `Authorization` headers.
- Email addresses, phone numbers, and raw student identifiers (`user_id` / `student_id` are deterministically pseudonymized via `pseudonymize_id` before export).
- Unredacted learner profiles (`learner_profile` / `learnerProfile`, `assessmentSummary`, `curriculumRationale`).
- Raw HTTP query strings/headers in OpenTelemetry spans (stripped by `otel.py` request hooks).

## 3. Offline Android Boundary

- On-device inference (`llama.cpp`, Qwen GGUF, `E5EmbeddingService.kt`, `ChatCacheDatabase`) **never** sends offline conversations or prompts to LangSmith, LangChain, or OpenRouter automatically.
- Offline-created messages synced via `POST /api/v1/chat/sync` are persisted in PostgreSQL without triggering retroactive LangSmith traces.

## 4. Retention & Environment Separation

- Separate LangSmith projects isolate environments: `edunova-development`, `edunova-staging`, `edunova-production`.
- Production environments must keep `LANGSMITH_CAPTURE_CONTENT=false` and configure LangSmith workspace retention policies in accordance with institutional student data policies.
