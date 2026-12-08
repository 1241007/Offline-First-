---
phase: 3
plan: 5
completed_at: 2026-12-08T06:36:00Z
duration_minutes: 13
---

# Summary: Plan 3.5 — Gap Closure: LangSmith Profile, Stream Event, and Error Redaction

## Results
- 3/3 tasks completed
- All task verifications and combined Phase 1–3 regression checks passed (`39 passed` across `test_observability_foundation.py`, `test_observability_tracing.py`, and `test_langchain_adapters.py`)
- Zero deviations outside plan scope

## Tasks Completed
| Task | Description | Commit | Status |
|------|-------------|--------|--------|
| 1 | Expand `CONTENT_KEYS` in `redaction.py` to cover camelCase learner profiles and curriculum rationale outputs | `9062f89` | ✅ |
| 2 | Sanitize LangSmith run events and error tracebacks in `backend/app/observability/langsmith_config.py` | `48c297f` | ✅ |
| 3 | Add Phase 3 privacy regression tests to `backend/tests/test_langchain_adapters.py` | `f1d845c` | ✅ |

## Deviations Applied
None — executed as planned.

## Files Changed
- `backend/app/observability/redaction.py` — Added lowercase camelCase/snake_case curriculum & profile keys (`learnerprofile`, `assessmentsummary`, `personalizationsummary`, `curriculumrationale`, `learningoutcomes`, `nodes_json`, `roadmap_summary_json`, `errors_text`) to `CONTENT_KEYS` while preserving diagnostic scalars (`generationMode`, `isFallback`, `repairAttempts`, `validationMetadata`, `evidence_outcome`, `route`, `rationale`, `board`, `class_grade`, `subject`).
- `backend/app/observability/langsmith_config.py` — Added `_sanitize_stream_token_value`, `_sanitize_run_event`, `_sanitize_run_transport_payload`, `_RedactingClientMixin`, `_RedactingLangSmithClient`, and `_instantiate_langsmith_client` to sanitize `run["error"]` (via `redact_secrets`) and `run["events"]` (summarizing `new_token` tokens via `_summarize_content` when `langsmith_capture_content=False`, preserving streamed text with embedded secret/PII masking when `langsmith_capture_content=True`) inside `_create_run` and `_update_run` without breaking `isinstance(client, Client)` or non-type `Client` monkeypatches.
- `backend/tests/test_langchain_adapters.py` — Added `_RecordingLangSmithServer` end-to-end regression tests `test_langsmith_curriculum_composer_redacts_profile_and_rationale`, `test_langsmith_astream_redacts_new_token_events_and_preserves_when_enabled`, and `test_langsmith_error_payload_redacts_secrets_and_pii`.

## Must-Haves Verified
- `CurriculumComposer.compose_curriculum` trace outputs redact `learnerProfile`, `assessmentSummary`, `personalizationSummary`, `learningOutcomes`, and `curriculumRationale` under `LANGSMITH_CAPTURE_CONTENT=False` while keeping `generationMode`, `isFallback`, `repairAttempts`, and `validationMetadata.publishable` readable.
- `EduNovaChatModel.astream()` never leaks streamed tokens via `run["events"]` (`new_token`) under `LANGSMITH_CAPTURE_CONTENT=False`, and preserves streamed token text (while masking secrets/emails) when `LANGSMITH_CAPTURE_CONTENT=True`.
- LangChain runnable and root `safe_trace` exception `run["error"]` payloads redact `sk-*` API keys, JWTs, Bearer tokens, emails, and phone numbers.

## Verification
- Task 1 python probe (`CAMEL_REDACT_OK`): ✅ Passed
- Task 2 observability suites (`pytest tests/test_observability_foundation.py tests/test_observability_tracing.py -v`): ✅ `22 passed` in 17.73s
- Task 3 adapter suite (`pytest tests/test_langchain_adapters.py -v`): ✅ `17 passed` in 29.63s
- Combined post-edit regression suite (`pytest tests/test_observability_foundation.py tests/test_observability_tracing.py tests/test_langchain_adapters.py -v`): ✅ `39 passed` in 42.55s

## Deferred
- Gap Closure Plan `3-6-PLAN.md` (Wave 2): Guard `LocalE5EmbeddingService._record_trace_metadata()` with `is_wrapped_service_trace_suppressed("embedding")` (outside Plan 3.5 scope).
- Pre-existing unrelated whitespace diff on `.gsd/SPEC.md` left untouched in working tree.
