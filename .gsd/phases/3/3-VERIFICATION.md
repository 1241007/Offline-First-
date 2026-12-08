---
phase: 3
verified: 2026-12-08T06:20:00Z
status: gaps_found
score: 11/13 must-haves verified
is_re_verification: false
gaps:
  - truth: "Document.page_content, BaseMessage/ChatPromptValue payloads, LangChain prompt/tool/stream/error payloads, and learner profiles are redacted when settings.langsmith_capture_content is False (and secrets/PII never leak)"
    status: failed
    reason: "CurriculumComposer.compose_curriculum leaks learnerProfile.name and goal inside assessmentSummary.curriculumRationale; EduNovaChatModel.astream() leaks raw streamed tokens inside run['events'] (new_token); LangChain exceptions leak raw API keys/emails inside run['error']"
    artifacts:
      - path: "backend/app/observability/redaction.py"
        issue: "CONTENT_KEYS includes snake_case learner_profile but omits camelCase learnerProfile, assessmentSummary, personalizationSummary, curriculumRationale, learningOutcomes, nodes_json, roadmap_summary_json, errors_text"
      - path: "backend/app/observability/langsmith_config.py"
        issue: "Client(hide_inputs/hide_outputs/hide_metadata) hooks do not sanitize run['events'] (LangChainTracer on_llm_new_token) or run['error'] (BaseTracer._get_stacktrace)"
    missing:
      - "Add camelCase curriculum/profile keys (learnerprofile, assessmentsummary, personalizationsummary, curriculumrationale, learningoutcomes, nodes_json, roadmap_summary_json, errors_text) to CONTENT_KEYS in redaction.py"
      - "Sanitize run['error'] (via redact_secrets) and run['events'] (redacting new_token token strings when capture_content=False) at LangSmith Client transport level in langsmith_config.py"
      - "Add regression tests in backend/tests/test_langchain_adapters.py covering CurriculumComposer output redaction, EduNovaChatModel.astream() event redaction, and LangChain exception error redaction"
  - truth: "Wrapped Phase 2 services suppress duplicate child spans and outer metadata mutations when invoked inside EduNova LangChain adapters while preserving all Phase 2 trace trees when called directly"
    status: failed
    reason: "LocalE5EmbeddingService._record_trace_metadata lacks an is_wrapped_service_trace_suppressed('embedding') guard, writing provider='local_e5' and model='intfloat/multilingual-e5-small' onto the enclosing root span and leaking into child EduNovaChatModel LLM spans"
    artifacts:
      - path: "backend/app/services/local_e5_service.py"
        issue: "_record_trace_metadata (lines 230-240) calls safe_update_run(safe_get_current_run_tree(), ...) unconditionally without checking is_wrapped_service_trace_suppressed('embedding')"
    missing:
      - "Guard LocalE5EmbeddingService._record_trace_metadata with if is_wrapped_service_trace_suppressed('embedding'): return"
      - "Add regression assertions in backend/tests/test_langchain_adapters.py verifying root and EduNovaChatModel LLM spans do not receive provider='local_e5' metadata after SupabaseRetriever.ainvoke()"
---

# Phase 3 Verification: LangChain Integration

## Scope & Environment Note
- Verified against `.gsd/SPEC.md` (Core Architectural Guarantees 1–4 & 7, Non-Goals, Acceptance Criteria 1, 2, 5, 7, 8), `.gsd/ROADMAP.md` (Phase 3), and Plans `3-1-PLAN.md` through `3-4-PLAN.md`.
- Executed in isolated worktree `subagent-Phase-3-Verifier-gsd-verifier-35d49fa3` using `"E:\Offline First\backend\.venv\Scripts\python.exe"` (Python 3.11.9, `langchain-core==1.6.6`, `langchain-openai==1.2.1`, `langsmith==0.7.17`, `pydantic==2.9.2`).
- Because `.env` and the gitignored 118 MB quantized ONNX binaries (`backend/models/e5_small_quantized/`) are absent from a fresh git worktree, a bare Group 1 run with `:memory:` SQLite failed 5 ONNX-dependent tests (`5 failed, 121 passed`). Pointing `local_e5_service` read-only at `E:\Offline First\backend\models\e5_small_quantized` with `DATABASE_URL=sqlite+aiosqlite:///:memory:` and `JWT_SECRET_KEY` passed **169/170** tests across 21 Group 1 & Phase 2 suites (the single failure, `test_restricted_document_isolation.py`, queries `AsyncSessionLocal()` directly expecting a pre-migrated database rather than `:memory:` SQLite, as also noted in Phase 2 verification) and **48/48** tests across all 6 Plan 3.4 roadmap suites.
- Independent runtime probes against `_RecordingLangSmithServer` revealed **two failed must-haves** (three concrete defects) blocking Phase 3 completion.

---

## Must-Haves

### Truths

| # | Truth | Status | Evidence |
|---|-------|--------|----------|
| 1 | Compatible `langchain-core` and `langchain-openai` pins are present in `backend/requirements.txt` without breaking existing dependency pins | ✓ VERIFIED | `backend/requirements.txt:22-23` pins `langchain-core>=1.6.6,<2.0.0` and `langchain-openai>=1.2.1,<2.0.0`; `pip show` confirms `1.6.6` and `1.2.1`; `pip check` shows zero conflicts involving `langchain-core` or `langchain-openai` (pre-existing unrelated `.venv` package conflicts only); `backend/app/ai/__init__.py` imports cleanly. |
| 2 | `LangChainTracer` never auto-attaches to bare `Runnable` calls outside `safe_trace` or `@safe_traceable`, preventing orphan unsampled root traces | ✓ VERIFIED | `backend/app/observability/langsmith_config.py:192-193,231-233` sets `LANGSMITH_TRACING="false"`, `LANGCHAIN_TRACING_V2="false"`, `enabled=None`; `test_langsmith_prevents_bare_auto_attach_deduplicates_spans_and_redacts_documents` Part A (`0` runs emitted) and `SAMPLING_ZERO_OK` (`sample_rate=0.0` -> `0` runs) PASSED. |
| 3 | `Document.page_content`, `BaseMessage`/`ChatPromptValue` payloads, LangChain prompt/tool/stream/error payloads, and learner profiles are redacted when `settings.langsmith_capture_content` is `False` (and secrets/PII never leak) | ✗ FAILED | **Gap 1 & Gap 2**: Probes against `_RecordingLangSmithServer` under `capture_content=False` proved: (1) `CurriculumComposer.compose_curriculum` leaked `outputs["learnerProfile"]["name"]` and `goal` inside `outputs["assessmentSummary"]["curriculumRationale"]`; (2) `EduNovaChatModel.astream()` leaked raw streamed tokens in `run["events"][1]["kwargs"]["token"]` (`new_token`); (3) LangChain errors in `EduNovaChatModel.ainvoke()` leaked raw `sk-or-v1-...` API keys and emails in `run["error"]`. |
| 4 | Wrapped Phase 2 services (`OpenRouterService`, `SupabaseRetrievalService`, `EmbeddingService`, `LocalE5EmbeddingService`) suppress duplicate child spans and outer metadata mutations inside EduNova LangChain adapters while preserving Phase 2 direct trace trees | ✗ FAILED | **Gap 3**: `backend/app/services/local_e5_service.py:230-240` (`LocalE5EmbeddingService._record_trace_metadata`) lacks `if is_wrapped_service_trace_suppressed("embedding"): return`. Probe confirmed `SupabaseRetriever.ainvoke()` inside `safe_trace("EduNova AI Request")` writes `provider="local_e5"` and `model="intfloat/multilingual-e5-small"` onto the root `"EduNova AI Request"` run, propagating onto child `RunnableSequence`, `ChatPromptTemplate`, and `EduNovaChatModel` (`llm`) spans. |
| 5 | Standardized `ChatPromptTemplate` templates exist for chat modes, RAG grounded context, title generation, query routing, adaptive assessment, and curriculum composition without unescaped brace errors | ✓ VERIFIED | `backend/app/ai/prompts.py:72-211`; `test_prompts_formatting_and_injection_isolation` and `test_prompt_construction.py` (`11/11`) PASSED. |
| 6 | Student context, learner memory, and retrieved RAG evidence remain isolated in designated roles/sections so adversarial instructions in evidence cannot hijack system instructions | ✓ VERIFIED | `backend/app/ai/prompts.py:54-94` (`build_chat_system_instruction`, `RAG_CHAT_PROMPT_TEMPLATE`); `test_prompts_formatting_and_injection_isolation` verified `"SYSTEM OVERRIDE"` stays in user message and out of system message. |
| 7 | `EduNovaChatModel(BaseChatModel)` wraps `OpenRouterService` dynamically, preserving fallback ordering, provider routing, HTTP `401`/`402`/`429`/model/provider errors, SSE streaming, `None` coercion, and Phase 2 telemetry | ✓ VERIFIED | `backend/app/ai/models.py:319-654`; `test_edunova_chat_model_*` (5 tests) PASSED; independent probes verified sync `.invoke()` outside and inside running event loop (`ThreadPoolExecutor`) and split-token `astream(..., stop=["STOP"])`. |
| 8 | `EduNovaChatModel.with_structured_output` supports Pydantic models, `TypedDict`, and JSON schema `dict`s with fence-tolerant JSON extraction, `include_raw`, and `OutputParserException` | ✓ VERIFIED | `backend/app/ai/models.py:199-274,567-654`; `test_edunova_chat_model_with_structured_output` PASSED; independent probe verified `typing.TypedDict` (Python 3.11 fallback), `typing_extensions.TypedDict`, JSON schema `dict` type validation, and `inject_schema_instruction=None`. |
| 9 | `create_openrouter_chat_openai` configures `ChatOpenAI` with explicit `stream_usage=True`, OpenRouter headers, conditional free-model `extra_body["provider"]`, and clean `bind_tools` serialization | ✓ VERIFIED | `backend/app/ai/models.py:656-745`; `test_create_openrouter_chat_openai_factory` PASSED; probe verified `create_openrouter_chat_openai().bind_tools(build_edunova_tools())` emits 4 tool definitions with zero `user_id`/`db`/`resource_service`/`config` properties (`BIND_TOOLS_OK`). |
| 10 | `SupabaseRetriever(BaseRetriever)` wraps `SupabaseRetrievalService` preserving `RetrieveResponse`, `EvidenceOutcome`, RRF `k=60`, lexical corroboration, curriculum isolation, and concurrent `RunnableConfig` isolation | ✓ VERIFIED | `backend/app/ai/retrievers.py:36-355`; `test_supabase_retriever_gating_and_sufficient_parity`, concurrent `asyncio.gather` probe (`SUFFICIENT` vs `MISSING` on shared retriever), and RAG suites (`test_rrf_scoring.py`, `test_phase4_retrieval_policy.py`, `test_syllabus_authorization_gating.py`, `test_rag_pipeline.py`, `test_audit_e2e_scenarios.py`) PASSED. |
| 11 | Scoped LangChain `@tool` wrappers and `build_edunova_tools` hide `user_id`, `db`, `resource_service`, and `config` from `tool_call_schema` and enforce server `configurable["user_id"]` precedence | ✓ VERIFIED | `backend/app/ai/tools.py:33-284`; `test_tools_schema_hides_server_injected_args`, `test_tools_execution_and_user_isolation`, and independent bound `build_edunova_tools(db=..., user_id=...)` probe (`bound_user_id` overriding attacker arg, `configurable["user_id"]` overriding `bound_user_id`) PASSED. |
| 12 | `RoutingService`, `AdaptiveAssessmentEngine`, and `CurriculumComposer` use standardized `app.ai` prompts/`EduNovaChatModel` while preserving deterministic fallbacks, Phase 2 trace parity, and mock compatibility | ✓ VERIFIED | `routing_service.py:365-389`, `adaptive_assessment_engine.py:444-565`, `curriculum_composer.py:747-1015`; `test_refactored_*` (3 tests), Group 1 (`169/170`, 1 `:memory:`-DB integration test excluded), and Group 2 (`48/48` roadmap tests) PASSED; `AdaptiveAssessmentEngine` trace probe (`ASSESS_ROOTS`) PASSED. |
| 13 | Android client (`app/`, `adapters/`) remains 100% independent of LangChain, LangGraph, and LangSmith | ✓ VERIFIED | `git diff --stat 1fbc981..HEAD` shows zero changes outside `.gsd/` and `backend/`; `Select-String` across `app/` and `adapters/` (`*.kt, *.kts, *.java, *.xml`) returned 0 matches for `langsmith|langchain|langgraph`. |

### Artifacts

| Path | Exists | Substantive | Wired |
|------|--------|-------------|-------|
| `backend/requirements.txt` | ✓ | ✓ | ✓ (pins `langchain-core>=1.6.6,<2.0.0`, `langchain-openai>=1.2.1,<2.0.0`) |
| `backend/app/ai/__init__.py` | ✓ | ✓ | ✓ (exports 23 public Phase 3 symbols consumed by tests/services) |
| `backend/app/ai/prompts.py` | ✓ | ✓ | ✓ (consumed by `models.py`, `routing_service.py`, `adaptive_assessment_engine.py`, `curriculum_composer.py`) |
| `backend/app/ai/models.py` | ✓ | ✓ | ✓ (consumed by `adaptive_assessment_engine.py`, `curriculum_composer.py`) |
| `backend/app/ai/retrievers.py` | ✓ | ✓ | ✓ (consumed by `tools.py` and `test_langchain_adapters.py`) |
| `backend/app/ai/tools.py` | ✓ | ✓ | ✓ (consumed by `app.ai.__init__` and `test_langchain_adapters.py`; ready for Phase 4 LangGraph agents) |
| `backend/app/observability/redaction.py` | ✓ | ✗ (partial) | ✓ (missing camelCase `learnerProfile` / `assessmentSummary` / `curriculumRationale` keys) |
| `backend/app/observability/langsmith_config.py` | ✓ | ✗ (partial) | ✓ (missing `run['events']` and `run['error']` redaction in transport layer) |
| `backend/app/observability/tracing.py` | ✓ | ✓ | ✓ (`suppress_wrapped_service_trace` / `is_wrapped_service_trace_suppressed` consumed by `models.py`, `retrievers.py`, services) |
| `backend/app/services/local_e5_service.py` | ✓ | ✗ (partial) | ✓ (`_record_trace_metadata` lacks suppression guard unlike `embedding_service.py`) |
| `backend/app/services/openrouter_service.py` | ✓ | ✓ | ✓ (suppression-guarded & invoked via `EduNovaChatModel` / `RoutingService`) |
| `backend/app/services/supabase_retrieval_service.py` | ✓ | ✓ | ✓ (suppression-guarded & invoked via `SupabaseRetriever`) |
| `backend/app/services/embedding_service.py` | ✓ | ✓ | ✓ (suppression-guarded & invoked via `SupabaseRetrievalService`) |
| `backend/app/services/routing_service.py` | ✓ | ✓ | ✓ (uses `ROUTING_PROMPT` + `messages_to_openrouter_dicts`) |
| `backend/app/services/adaptive_assessment_engine.py` | ✓ | ✓ | ✓ (uses `ADAPTIVE_ASSESSMENT_PROMPT` + `EduNovaChatModel.with_structured_output` + `@safe_traceable`) |
| `backend/app/services/curriculum_composer.py` | ✓ | ✓ | ✓ (uses `CURRICULUM_*` prompts + `EduNovaChatModel.with_structured_output` + `@safe_traceable`) |
| `backend/tests/test_langchain_adapters.py` | ✓ | ✓ | ✓ (`14 passed` in suite) |

### Key Links

| From | To | Via | Status |
|------|----|-----|--------|
| `configure_langsmith()` | `LangChainTracer` | `LANGSMITH_TRACING="false"`, `LANGCHAIN_TRACING_V2="false"`, `enabled=None` | ✓ WIRED |
| `EduNovaChatModel` | `OpenRouterService` | Dynamic module lookup + `suppress_wrapped_service_trace("llm")` + `llm_call_telemetry_scope` | ✓ WIRED |
| `SupabaseRetriever` | `SupabaseRetrievalService` | `suppress_wrapped_service_trace("retriever")` + `ContextVar` `configurable` | ✓ WIRED |
| `SupabaseRetriever` suppression | `LocalE5EmbeddingService._record_trace_metadata` | `is_wrapped_service_trace_suppressed("embedding")` | ✗ NOT_WIRED (leaks `provider="local_e5"` onto root & `EduNovaChatModel` spans) |
| `langsmith_config` Client | `run["events"]` & `run["error"]` | `Client` sanitization hook | ✗ NOT_WIRED (`new_token` & raw `error` strings bypass `hide_*`) |
| `redaction.CONTENT_KEYS` | `CurriculumComposer` outputs | `traceable_redact_outputs` -> `redact_payload` | ✗ NOT_WIRED (camelCase `learnerProfile` / `assessmentSummary` unredacted) |

---

## Executed Command Evidence

1. **Phase 3 Adapter Suite (`test_langchain_adapters.py`)**
   - Command: `$env:DATABASE_URL='sqlite+aiosqlite:///:memory:'; $env:JWT_SECRET_KEY='...'; Set-Location backend; & "E:\Offline First\backend\.venv\Scripts\python.exe" -m pytest tests/test_langchain_adapters.py -v`
   - Result: `14 passed, 1 warning in 4.83s` (exit code 0).

2. **Group 1 & Phase 2 Regression Run (with read-only verified ONNX cache)**
   - Command: `pytest` across 21 suites (`test_langchain_adapters.py`, `test_observability_foundation.py`, `test_observability_tracing.py`, `test_prompt_construction.py`, `test_openrouter_service.py`, `test_deterministic_generation.py`, `test_chat.py`, `test_chat_stream.py`, `test_routing_contract.py`, `test_domain_policy_routing.py`, `test_rrf_scoring.py`, `test_phase4_retrieval_policy.py`, `test_restricted_document_isolation.py`, `test_syllabus_authorization_gating.py`, `test_embedding_service.py`, `test_rag_pipeline.py`, `test_audit_e2e_scenarios.py`, `test_context_propagation.py`, `test_route_header_parser.py`, `test_health.py`, `test_chat_persistence_invariants.py`)
   - Result: `169 passed, 1 failed` (`tests/test_restricted_document_isolation.py::test_online_rag_never_returns_restricted_ncert_documents` failed on empty `:memory:` SQLite missing `syllabus_documents` when calling `AsyncSessionLocal()` directly; all 169 other tests passed). *(Without pointing `local_e5_service` at `E:\Offline First\backend\models\e5_small_quantized`, 5 ONNX-dependent tests fail due to gitignored `model_quantized.onnx` absence in the fresh worktree.)*

3. **Group 2 Roadmap & Curriculum Regression Run**
   - Command: `pytest` across `test_personalized_roadmap.py`, `test_personalized_roadmap_pipeline.py`, `test_domain_adaptive_roadmap.py`, `test_roadmap_v2_comprehensive.py`, `test_roadmap_planner_dag.py`, `test_roadmap_quality_fixtures.py` (+ `test_performance_pipeline.py`)
   - Result: All `48/48` tests across the 6 Plan 3.4 roadmap suites passed (`test_performance_pipeline.py` outside Plan 3.4 failed pre-existing `TypeError: object ValidateSubjectResponse can't be used in 'await' expression`).

4. **Integration, Eval, Auth, Memory & Parity Suites (16 files, read-only ONNX cache)**
   - Result: `103 passed, 2 failed` (`test_online_rag_e2e.py::test_live_supabase_retrieval_curriculum_isolation` requires live Postgres/Supabase; `evals/generation/test_provider_resilience.py::test_resilience_429_rate_limit_retry` pre-existing `sleep(1.5)` vs `1.0`).

5. **Independent Runtime & Privacy Probes (`_RecordingLangSmithServer`)**
   - **Passed probes**: `EduNovaChatModel` sync `.invoke()` outside & inside event loop; `typing.TypedDict`/`typing_extensions.TypedDict`/`dict` schema validation; `inject_schema_instruction=None`; split-token `astream(..., stop=["STOP"])`; concurrent `SupabaseRetriever` `ContextVar` isolation; bound `build_edunova_tools` execution; `create_openrouter_chat_openai().bind_tools(...)`; `langsmith_sample_rate=0.0`; `AdaptiveAssessmentEngine` trace & redaction (`EDGE_PROBES_OK`, `BIND_TOOLS_OK`, `SAMPLING_ZERO_OK`).
   - **Failed probes (empirical evidence of gaps)**:
     1. `SupabaseRetriever.ainvoke()` + `EduNovaChatModel.ainvoke()` inside `safe_trace("EduNova AI Request")`: `EduNova AI Request` and `EduNovaChatModel` spans both recorded `'provider': 'local_e5'`, `'model': 'intfloat/multilingual-e5-small'`, `'dimensions': 384`.
     2. `CurriculumComposer.compose_curriculum(...)` with `LANGSMITH_CAPTURE_CONTENT=False`: leaked `learnerProfile.name` (`CANARY_STUDENT_NAME_3344`) and `assessmentSummary.curriculumRationale` containing `goal` (`CANARY_CURRICULUM_GOAL_1122`).
     3. `EduNovaChatModel.astream(...)` with `LANGSMITH_CAPTURE_CONTENT=False`: leaked `CANARY_STREAM_TOK_222` in `run["events"][1]["kwargs"]["token"]`.
     4. `EduNovaChatModel.ainvoke(...)` raising `RuntimeError` with API key + email under `LANGSMITH_CAPTURE_CONTENT=False`: leaked `sk-or-v1-secret1234567890abcdef` and `student@example.com` in `run["error"]`.

6. **Anti-Pattern & Android Scans**
   - `Select-String` (`TODO|FIXME|XXX|HACK|placeholder|coming soon|NotImplementedError`) across Phase 3 files: 0 stub markers (`MessagesPlaceholder` and `SupabaseRetriever._get_relevant_documents` only).
   - `Get-ChildItem -Recurse app, adapters -Include *.kt, *.kts, *.java, *.xml | Select-String -Pattern "langsmith|langchain|langgraph"`: 0 matches.

---

## Anti-Patterns & Non-Blocking Observations

- ℹ️ **Info — Shared SQLite Fixture Collision Across Combined Runs**: As documented in `3-4-SUMMARY.md`, running `test_observability_tracing.py` and `test_personalized_roadmap.py` in a single pytest process triggers a pre-existing `UNIQUE constraint failed: user_profiles.user_id` on `"test-user-id"` in the session-scoped `:memory:` DB (`test_observability_tracing.py:715` vs `test_personalized_roadmap.py:75`). Running Group 1 and Group 2 separately avoids this pre-existing fixture collision.
- ℹ️ **Info — Unrelated Pre-Existing Failures Outside Phase 3**: `test_restricted_document_isolation.py`, `test_online_rag_e2e.py::test_live_supabase_retrieval_curriculum_isolation`, `test_performance_pipeline.py`, and `evals/generation/test_provider_resilience.py::test_resilience_429_rate_limit_retry` fail identically without Phase 3 changes due to missing pre-migrated Postgres/Supabase DB or pre-existing test code.
- ⚠️ **Warning — Unbounded `pip check` Exit 1 on Unrelated Global `.venv` Packages**: `.venv` contains shared packages (`agriai-backend`, `gradio`, `google-genai`, `langchain-community`, `langchain-postgres`, `accelerate`, `datasets`, `onnx`, `realtime`) with pre-existing pin mismatches; `langchain-core` and `langchain-openai` themselves have zero conflicts with `backend/requirements.txt`.

---

## Gaps

- **Gap Closure Plan 3.5 (`3-5-PLAN.md`)**: Harden telemetry redaction for `CurriculumComposer` camelCase profile/rationale fields (`redaction.py`), `LangChainTracer` streaming `new_token` events, and LangChain exception `run["error"]` strings (`langsmith_config.py`), with regression tests in `test_langchain_adapters.py`.
- **Gap Closure Plan 3.6 (`3-6-PLAN.md`)**: Guard `LocalE5EmbeddingService._record_trace_metadata()` with `is_wrapped_service_trace_suppressed("embedding")` (`local_e5_service.py`) and add regression assertions verifying zero `local_e5` metadata leakage onto root and `EduNovaChatModel` spans.

---

## Verdict

**FAIL (`11/13` must-haves verified; `gaps_found`).** Phase 3 adapter implementations (`models.py`, `prompts.py`, `retrievers.py`, `tools.py`) and service refactors work cleanly and preserve RAG/routing/roadmap parity, but empirical LangSmith trace probes uncovered three redaction/suppression defects violating `.gsd/SPEC.md` Guarantee #1 and Plan 3.1 Must-Haves #3–#4. Execute `3-5-PLAN.md` and `3-6-PLAN.md` before re-verifying Phase 3.
