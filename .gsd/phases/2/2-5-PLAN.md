---
phase: 2
plan: 5
wave: 4
depends_on: ["2-4"]
files_modified:
  - backend/tests/test_observability_tracing.py
autonomous: true
gap_closure: false
must_haves:
  truths:
    - "Real end-to-end LangSmith Client batch ingestion tests verify single root EduNova AI Request traces, parent_run_id hierarchy, and zero duplicate root traces for ChatService.send_message, ChatService.stream_message, and POST /api/v1/retrieve"
    - "Tests verify ExtractedUsageMetadata normalization, SSE terminal usage-only chunk parsing, fallback metadata, concurrency isolation across parallel streams, SSE client disconnect partial persistence without RuntimeError, redaction with capture_content=False, single-sampling, and fail-open behavior"
    - "All Phase 1, Phase 2, and existing OpenRouter, deterministic generation, routing, embedding, RAG policy, audit E2E, and health suites pass"
  artifacts:
    - "backend/tests/test_observability_tracing.py"
  key_links:
    - "test_observability_tracing exercises real langsmith.Client -> _RecordingLangSmithServer HTTP batch ingestion + real FastAPI AsyncClient + real SQLite db_session"
---

# Plan 2.5: Phase 2 End-to-End Observability Test Suite & Regression Verification

## Objective
Create `backend/tests/test_observability_tracing.py` to empirically verify every Phase 2 observability, streaming lifecycle, usage metadata, concurrency, privacy, sampling, and fail-open guarantee against real LangSmith `Client` batch ingestion and FastAPI/SQLite execution, and verify zero regressions across the full backend test suite.

## Context
Load these files for context:
- `.gsd/SPEC.md`
- `.gsd/phases/2/RESEARCH.md`
- `backend/app/observability/tracing.py`
- `backend/app/services/chat_service.py`
- `backend/app/services/openrouter_service.py`
- `backend/app/services/routing_service.py`
- `backend/app/services/supabase_retrieval_service.py`
- `backend/tests/conftest.py`
- `backend/tests/test_observability_foundation.py`

## Tasks

<task type="auto">
  <name>Create comprehensive Phase 2 LangSmith tracing, SSE lifecycle, concurrency, and privacy test suite</name>
  <files>backend/tests/test_observability_tracing.py</files>
  <action>
    Create `backend/tests/test_observability_tracing.py` with an ephemeral local HTTP recording server (`_RecordingLangSmithServer` handling `GET /info`, `POST /runs/batch` with `gzip`/JSON decoding, `POST /runs`, `PATCH /runs/...`, and `POST /runs/multipart` if invoked — so real `configure_langsmith()` + `langsmith.Client` batching, `_hide_run_*` hooks, `ExtractedUsageMetadata` validation, and `flush_langsmith()` execute end-to-end without external network calls!) plus isolated observability state fixture (`reset_langsmith_state()` before/after).

    Include real behavior tests covering ALL of the following:
    1. **Single root trace & hierarchical tree (`ChatService.stream_message` RAG path, `ChatService.send_message`, `POST /api/v1/retrieve`)**:
       - Assert exactly 1 root run (`name == "EduNova AI Request"`, `parent_run_id is None`) per request (zero duplicate root traces).
       - Assert child runs (`context_and_memory`, `RoutingService.route_query`, `SupabaseRetrievalService.retrieve`, `EmbeddingService.embed_query` / `LocalE5EmbeddingService.embed_query`, `hybrid_sql_search`, `rrf_and_evidence_assessment`, `context_construction`, `OpenRouterService.generate_response_stream` / `generate_response`, `OpenRouterService.generate_title`, `persistence`) share the root `trace_id` and link via `parent_run_id`.
       - Assert RAG trace metadata records `evidence_outcome`, `result_count`, `search_time_ms`, `top_normalized_score`, `citation_count`, and skips LLM generation when `evidence_outcome == MISSING`.
    2. **OpenRouter sync + SSE terminal usage & fallback/retry telemetry**:
       - Test sync `generate_response` and streaming `generate_response_stream` with a mock upstream HTTP response containing a fallback after 503 and a terminal SSE chunk with `choices: []` and `"usage": {"prompt_tokens": 25, "completion_tokens": 12, "total_tokens": 37, "cost": 0.00042, "prompt_tokens_details": {"cached_tokens": 5}, "completion_tokens_details": {"reasoning_tokens": 4}}`.
       - Assert recorded LangSmith run has `extra.metadata.usage_metadata` matching `ExtractedUsageMetadata` (`input_tokens=25`, `output_tokens=12`, `total_tokens=37`, `total_cost=0.00042`, `input_token_details={"cache_read": 5}`, `output_token_details={"reasoning": 4}`), plus `fallback_used=True`, `attempted_models`, `retry_count`, `model_used`, `provider`.
    3. **Complete SSE trace lifecycle (normal, upstream error, client disconnect `aclose`, early router break)**:
       - Normal stream: verifies SSE events (`metadata`, `route`, `citations`/`token`, `done`) and finalized root trace with `end_time`.
       - Upstream error (`OpenRouterRateLimitError` / mid-stream error): verifies SSE `error` + `done(finish_reason="error", truncated=True)`, partial persistence, and root trace error metadata.
       - Client disconnect (`await gen.aclose()` mid-stream after partial tokens): verifies NO `RuntimeError: async generator ignored GeneratorExit`, partial assistant message saved in SQLite `Message`, NO `done` SSE event yielded, and root trace finalized with `client_disconnected=True`, `partial=True`, `accumulated_chars > 0`.
       - `RoutingService._llm_route` early break on `ROUTE: RAG\nQUERY: ...`: verifies inner `OpenRouterService.generate_response_stream` closes immediately via `aclosing` with no `GeneratorExit` error on the LLM child span.
    4. **Concurrent isolation (`asyncio.gather` across parallel HTTP/stream requests)**:
       - Run >= 4 concurrent requests through FastAPI `AsyncClient` / `ChatService.stream_message` with distinct `X-Correlation-ID` headers, user IDs, and per-call OpenRouter `finish_reason` (`stop` vs `length`) / models; assert zero `correlation_id` cross-contamination, distinct `trace_id`s, matching `correlation_id` in run metadata and response headers, and per-call `finish_reason` isolation (ignoring singleton `openrouter_service.last_finish_reason` races).
    5. **Privacy redaction & single-rate deterministic sampling**:
       - With `langsmith_capture_content=False`: assert raw prompts, LLM responses, queries, memory context, embedding inputs, and 384-dim vectors NEVER appear in any recorded LangSmith run (`inputs`, `outputs`, `metadata`), while `inputs["user_id"] == metadata["user_id"]` (`uid_...`, no double-hash) and RAG scalar metrics remain present.
       - With `langsmith_sample_rate=0.5`: verify requests across deterministic correlation IDs are sampled strictly once (`should_sample_trace`), and unsampled requests emit 0 runs.
    6. **Fail-open resilience**:
       - When LangSmith endpoint returns HTTP 500 or `Client.create_run`/`update_run` raises `RuntimeError`, or when `settings.langsmith_tracing=False`: `ChatService.stream_message`, `ChatService.send_message`, `RoutingService.route_query`, `SupabaseRetrievalService.retrieve`, `EmbeddingService.embed_query`, and `OpenRouterService.generate_response` complete normally without exceptions.
    AVOID: Tautological mock-only tests; assert on real serialized LangSmith runs, real SQLite `Message` rows, real ASGI HTTP responses, and real `asyncio.gather` concurrency.
  </action>
  <verify>.\backend\.venv\Scripts\python.exe -m pytest backend/tests/test_observability_tracing.py -v</verify>
  <done>All tests in `backend/tests/test_observability_tracing.py` pass with 0 failures.</done>
</task>

<task type="auto">
  <name>Run complete backend regression suite across Phase 1, Phase 2, and core AI/RAG/routing tests</name>
  <files>backend/tests/test_observability_tracing.py</files>
  <action>
    Run the full backend verification suite covering health, Phase 1 foundation, Phase 2 tracing, OpenRouter contracts, deterministic generation, routing contracts, domain policy, embedding parity, RAG retrieval policy, and E2E audit scenarios using `.\backend\.venv\Scripts\python.exe`. Inspect results and resolve any issues discovered without relaxing assertions.
    AVOID: Skipping tests or ignoring warnings/errors caused by Phase 2 instrumentation.
  </action>
  <verify>.\backend\.venv\Scripts\python.exe -m pytest backend/tests/test_health.py backend/tests/test_observability_foundation.py backend/tests/test_observability_tracing.py backend/tests/test_openrouter_service.py backend/tests/test_deterministic_generation.py backend/tests/test_routing_contract.py backend/tests/test_domain_policy_routing.py backend/tests/test_embedding_service.py backend/tests/test_rag_pipeline.py backend/tests/test_phase4_retrieval_policy.py backend/tests/test_audit_e2e_scenarios.py -v</verify>
  <done>All 11 test suites pass with 0 failures and 0 regressions.</done>
</task>

## Must-Haves
- [ ] End-to-end tests capture real LangSmith `Client` batched runs and confirm single root `"EduNova AI Request"` traces with nested routing, RAG, embedding, LLM, and persistence children.
- [ ] Tests prove concurrency isolation, `ExtractedUsageMetadata` schema validity, SSE `GeneratorExit` partial persistence, privacy redaction (`capture_content=False`, idempotent `user_id`), single-sampling, and fail-open behavior.
- [ ] All 11 regression test suites pass cleanly via `.\backend\.venv\Scripts\python.exe`.

## Success Criteria
- [ ] `backend/tests/test_observability_tracing.py` and the full regression suite pass with 0 failures.
