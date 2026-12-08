---
phase: 3
plan: 5
wave: 1
depends_on: []
files_modified:
  - backend/app/observability/redaction.py
  - backend/app/observability/langsmith_config.py
  - backend/tests/test_langchain_adapters.py
autonomous: true
gap_closure: true

must_haves:
  truths:
    - "CurriculumComposer.compose_curriculum outputs never leak unredacted learnerProfile (name) or goal inside assessmentSummary.curriculumRationale when settings.langsmith_capture_content is False"
    - "EduNovaChatModel.astream() runs never leak raw streamed tokens inside LangSmith run['events'] (new_token) when settings.langsmith_capture_content is False, and always redact secrets/PII in events"
    - "LangChain runnable exceptions never leak raw API keys, Bearer tokens, JWTs, emails, or phone numbers inside LangSmith run['error']"
  artifacts:
    - "backend/app/observability/redaction.py expands CONTENT_KEYS with camelCase curriculum/profile keys (learnerprofile, assessmentsummary, personalizationsummary, curriculumrationale, learningoutcomes, nodes_json, roadmap_summary_json, errors_text)"
    - "backend/app/observability/langsmith_config.py sanitizes run['events'] and run['error'] at Client transport level while remaining fail-open and test-mock compatible"
    - "backend/tests/test_langchain_adapters.py verifies CurriculumComposer output redaction, EduNovaChatModel.astream() event redaction, and LangChain error redaction"
  key_links:
    - "configure_langsmith() wraps Client._create_run/_update_run (when Client is a class) to apply redact_secrets to run['error'] and redact_payload/summarization to run['events'] without breaking existing Client monkeypatches"
---

# Plan 3.5: Gap Closure — LangSmith Profile, Stream Event, and Error Redaction

## Objective
Close the three telemetry privacy leaks discovered during Phase 3 verification under `LANGSMITH_CAPTURE_CONTENT=false`: unredacted `learnerProfile` and `assessmentSummary` fields in `CurriculumComposer.compose_curriculum` trace outputs, raw streamed tokens logged in `LangChainTracer` `run["events"]` (`new_token`) during `EduNovaChatModel.astream()`, and unredacted secrets/PII in `run["error"]` raised by LangChain runnables.

## Context
Load these files for context:
- .gsd/SPEC.md
- .gsd/phases/3/3-VERIFICATION.md
- backend/app/observability/redaction.py
- backend/app/observability/langsmith_config.py
- backend/app/services/curriculum_composer.py
- backend/tests/test_langchain_adapters.py
- backend/tests/test_observability_foundation.py

## Tasks

<task type="auto">
  <name>Expand CONTENT_KEYS in redaction.py to cover camelCase learner profiles and curriculum rationale outputs</name>
  <files>
    backend/app/observability/redaction.py
  </files>
  <action>
    Update `CONTENT_KEYS` in `backend/app/observability/redaction.py`:
    1. Add lowercase forms (matching `key_lower = str(key).lower().strip()` in `redact_payload`) for camelCase roadmap/profile and curriculum prompt payload keys:
       - `"learnerprofile"` (catches `learnerProfile` containing student `name`)
       - `"assessmentsummary"` (catches `assessmentSummary` containing `curriculumRationale` / `skillGapBreakdown`)
       - `"personalizationsummary"` (catches `personalizationSummary`)
       - `"curriculumrationale"` (catches `curriculumRationale`)
       - `"learningoutcomes"` (catches `learningOutcomes`)
       - `"nodes_json"`
       - `"roadmap_summary_json"`
       - `"errors_text"`
    2. Preserve all scalar diagnostic keys (`"generationMode"`, `"isFallback"`, `"repairAttempts"`, `"validationMetadata"`, `"evidence_outcome"`, `"route"`, `"rationale"`, `"board"`, `"class_grade"`, `"subject"`).

    AVOID: Adding `"rationale"` or `"metadata"` or `"validationMetadata"` to `CONTENT_KEYS`, which would break Phase 1/2/3 diagnostic scalar checks.
    USE: Existing `redact_payload` lowercasing so both snake_case and camelCase keys are masked with length/hash summaries when `capture_content=False`.
  </action>
  <verify>
    `.\backend\.venv\Scripts\python.exe -c "from app.observability.redaction import redact_payload; out = redact_payload({'generationMode': 'ai_personalized', 'learnerProfile': {'name': 'SECRET_STUDENT'}, 'assessmentSummary': {'curriculumRationale': 'For SECRET_GOAL'}}, capture_content=False); s = str(out); assert 'SECRET_STUDENT' not in s and 'SECRET_GOAL' not in s; assert out['generationMode'] == 'ai_personalized'; print('CAMEL_REDACT_OK')"`
  </verify>
  <done>
    `redact_payload` masks `learnerProfile`, `assessmentSummary`, `personalizationSummary`, `curriculumRationale`, `learningOutcomes`, `nodes_json`, `roadmap_summary_json`, and `errors_text` when `capture_content=False` while keeping diagnostic scalars readable.
  </done>
</task>

<task type="auto">
  <name>Sanitize LangSmith run events and error tracebacks in backend/app/observability/langsmith_config.py</name>
  <files>
    backend/app/observability/langsmith_config.py
  </files>
  <action>
    Ensure `langsmith.Client` instances created by `configure_langsmith()` sanitize `run["events"]` (including `LangChainTracer.on_llm_new_token` `new_token` payloads) and `run["error"]` before queuing/sending to LangSmith:
    1. In `backend/app/observability/langsmith_config.py`, import `_summarize_content` from `app.observability.redaction` (or add a clean helper `sanitize_run_events(events, capture_content)` / `sanitize_run_error(error)` in `redaction.py` and call it from `langsmith_config.py`).
    2. Implement `_sanitize_run_transport_payload(run_payload: dict[str, Any]) -> dict[str, Any]`:
       - Copy shallowly only when modifying `error` or `events`.
       - If `"error"` is a `str` (non-empty): set `run_payload["error"] = redact_secrets(run_payload["error"])`.
       - If `"events"` is a non-empty list/sequence: sanitize each event dict:
         - Copy event dict and its `"kwargs"` dict if present.
         - When `not bool(settings.langsmith_capture_content)` and `event.get("name") == "new_token"` (or `"token"` is in `kwargs`): summarize `kwargs["token"]` using `_summarize_content` (if `token` is `None`, keep `None`).
         - Otherwise redact any remaining fields in `event` via `redact_payload(event, capture_content=bool(settings.langsmith_capture_content))` (note: be careful that `"token"` in `SENSITIVE_KEYS` does not corrupt `"name": "new_token"` — `redact_payload` only checks *keys*, so when `capture_content=True`, `"token"` key in `kwargs` would become `"[REDACTED]"` if passed blindly! For `capture_content=True`, call `redact_secrets` on `kwargs["token"]` string/items instead of `SENSITIVE_KEYS` replacement, and redact other keys normally; for `capture_content=False`, summarize `kwargs["token"]` with `_summarize_content`).
    3. In `configure_langsmith()`:
       - When `isinstance(Client, type)`: instantiate a thin subclass `_RedactingLangSmithClient(Client)` (defined at module or helper scope inheriting from `Client`) that overrides `_create_run(self, run_create, **kwargs)` and `_update_run(self, run_update, **kwargs)` to pass `run_create`/`run_update` through `_sanitize_run_transport_payload(...)` before calling `super()._create_run(...)` / `super()._update_run(...)`.
       - When `Client` has been monkeypatched to a non-type callable in unit tests (e.g., `_boom_client`), invoke `Client(**client_kwargs)` directly so existing fail-open tests continue working unchanged.

    AVOID: Breaking `isinstance(client, Client)`, breaking `Client(**kwargs)` monkeypatches in `test_observability_foundation.py`, or turning `new_token` into `"[REDACTED]"` when `capture_content=True`.
    USE: Subclassing `Client` conditionally when `isinstance(Client, type)` and sanitizing `run_create`/`run_update` in `_create_run` and `_update_run` so both batched (`tracing_queue`) and non-batched (`_create_run_non_batch`/`_update_run_non_batch`) LangSmith ingest paths receive sanitized `events` and `error`.
  </action>
  <verify>
    `.\backend\.venv\Scripts\python.exe -m pytest backend/tests/test_observability_foundation.py backend/tests/test_observability_tracing.py -v`
  </verify>
  <done>
    All Phase 1/2 observability tests pass, `run["events"]` never leaks raw streamed tokens under `capture_content=False`, and `run["error"]` masks `sk-*` keys, Bearer tokens, JWTs, emails, and phone numbers.
  </done>
</task>

<task type="auto">
  <name>Add Phase 3 privacy regression tests to backend/tests/test_langchain_adapters.py</name>
  <files>
    backend/tests/test_langchain_adapters.py
  </files>
  <action>
    In `backend/tests/test_langchain_adapters.py`, add tests using `_RecordingLangSmithServer`:
    1. Test `CurriculumComposer.compose_curriculum` with `LANGSMITH_CAPTURE_CONTENT=False` and canary strings for student `name` (`learner_context["name"]`) and `goal` (`goal=...`) — assert neither canary string appears anywhere in recorded LangSmith runs (`learnerProfile` and `assessmentSummary` redacted), while `generationMode` and `validationMetadata.publishable` remain readable.
    2. Test `EduNovaChatModel.astream()` inside `safe_trace("EduNova AI Request")` with `LANGSMITH_CAPTURE_CONTENT=False` and a canary streamed token — assert the canary token is absent from ALL recorded runs including `run["events"]` (`new_token`), and assert `new_token` text IS preserved when `LANGSMITH_CAPTURE_CONTENT=True` (with any embedded secret/email still masked).
    3. Test `EduNovaChatModel.ainvoke()` raising a `RuntimeError` containing a fake `sk-or-v1-...` API key and email address inside `safe_trace("EduNova AI Request")` — assert neither the raw API key nor email appears in `run["error"]` across ALL recorded runs.

    AVOID: Relaxing any existing assertions in `test_langchain_adapters.py`.
    USE: Real `_RecordingLangSmithServer` batch HTTP capture verification.
  </action>
  <verify>
    `.\backend\.venv\Scripts\python.exe -m pytest backend/tests/test_langchain_adapters.py -v`
  </verify>
  <done>
    All tests in `backend/tests/test_langchain_adapters.py` pass, proving end-to-end redaction of `CurriculumComposer` profiles/rationales, `EduNovaChatModel.astream()` `events`, and LangChain `error` traces.
  </done>
</task>

## Must-Haves
After all tasks complete, verify:
- [ ] `CurriculumComposer.compose_curriculum` trace outputs redact `learnerProfile`, `assessmentSummary`, and `curriculumRationale` under `LANGSMITH_CAPTURE_CONTENT=False`.
- [ ] `EduNovaChatModel.astream()` does not leak streamed tokens via `run["events"]` (`new_token`) under `LANGSMITH_CAPTURE_CONTENT=False`.
- [ ] LangChain exception `run["error"]` payloads redact API keys, JWTs, Bearer tokens, emails, and phones.

## Success Criteria
- [ ] All tasks verified passing
- [ ] Must-haves confirmed
- [ ] Zero regressions in `test_observability_foundation.py`, `test_observability_tracing.py`, and `test_langchain_adapters.py`
