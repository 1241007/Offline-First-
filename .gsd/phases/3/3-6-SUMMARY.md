---
phase: 3
plan: 6
completed_at: 2026-12-08T06:46:00Z
duration_minutes: 10
---

# Summary: Plan 3.6 — Gap Closure: `LocalE5EmbeddingService` Span Suppression Guard

## Results
- 2/2 tasks completed
- All task verifications and full Phase 3 Group 1 + Group 2 regression runs passed (`18 passed` Task 1, `40 passed` Task 2, `130 passed` Group 1, `66 passed` Group 2)
- Zero deviations outside plan scope

## Tasks Completed
| Task | Description | Commit | Status |
|------|-------------|--------|--------|
| 1 | Guard `LocalE5EmbeddingService._record_trace_metadata` against suppressed embedding traces | `655dcad` | ✅ |
| 2 | Add metadata isolation and direct embedding trace assertions to `backend/tests/test_langchain_adapters.py` | `760237b` | ✅ |

## Deviations Applied
None — executed as planned.

## Files Changed
- `backend/app/services/local_e5_service.py` — Imported `is_wrapped_service_trace_suppressed` from `app.observability.tracing` and added `if is_wrapped_service_trace_suppressed("embedding"): return` at the start of `LocalE5EmbeddingService._record_trace_metadata`, matching `EmbeddingService._record_trace_metadata`.
- `backend/tests/test_langchain_adapters.py` — Added `local_e5` / `intfloat/multilingual-e5-small` metadata isolation assertions and `ls_provider == "openrouter"` / suppressed `embed_query` assertions to Part B and Part C of `test_langsmith_prevents_bare_auto_attach_deduplicates_spans_and_redacts_documents`, plus `test_local_e5_direct_calls_record_metadata_when_unsuppressed` verifying direct `embed_query`, `embed_passage`, and `embed_passages_batch` calls outside suppression still record `local_e5` metadata on their own embedding spans.

## Must-Haves Verified
- `LocalE5EmbeddingService._record_trace_metadata` returns early when `is_wrapped_service_trace_suppressed("embedding")` is `True` (`backend/app/services/local_e5_service.py:233-234`).
- Invoking `SupabaseRetriever.ainvoke()` followed by `EduNovaChatModel.ainvoke()` inside `safe_trace("EduNova AI Request")` never leaks `provider="local_e5"` or `model="intfloat/multilingual-e5-small"` onto the root span, retriever span, or `EduNovaChatModel` LLM span (`ls_provider == "openrouter"`).
- Direct `LocalE5EmbeddingService.embed_query`, `embed_passage`, and `embed_passages_batch` calls outside `suppress_wrapped_service_trace` continue recording `provider="local_e5"`, `model="intfloat/multilingual-e5-small"`, and `batch_size` on their own embedding spans.

## Verification
- Task 1 (`.\backend\.venv\Scripts\python.exe -m pytest backend/tests/test_observability_tracing.py backend/tests/test_embedding_service.py -v`): ✅ `18 passed, 1 warning in 28.70s`
- Task 2 (`.\backend\.venv\Scripts\python.exe -m pytest backend/tests/test_langchain_adapters.py backend/tests/test_observability_foundation.py backend/tests/test_observability_tracing.py -v`): ✅ `40 passed, 1 warning in 38.24s`
- Post-edit Group 1 regression (`Push-Location backend; & "E:\Offline First\backend\.venv\Scripts\python.exe" -m pytest tests/test_langchain_adapters.py tests/test_observability_foundation.py tests/test_observability_tracing.py tests/test_prompt_construction.py tests/test_openrouter_service.py tests/test_deterministic_generation.py tests/test_chat.py tests/test_chat_stream.py tests/test_routing_contract.py tests/test_domain_policy_routing.py tests/test_rrf_scoring.py tests/test_phase4_retrieval_policy.py tests/test_restricted_document_isolation.py tests/test_syllabus_authorization_gating.py -v`): ✅ `130 passed, 1 warning in 58.13s`
- Post-edit Group 2 roadmap regression (`Push-Location backend; & "E:\Offline First\backend\.venv\Scripts\python.exe" -m pytest tests/test_langchain_adapters.py tests/test_personalized_roadmap.py tests/test_personalized_roadmap_pipeline.py tests/test_domain_adaptive_roadmap.py tests/test_roadmap_v2_comprehensive.py tests/test_roadmap_planner_dag.py tests/test_roadmap_quality_fixtures.py -v`): ✅ `66 passed, 1 warning in 66.31s`

## Deferred
- Pre-existing unrelated whitespace diff on `.gsd/SPEC.md` left untouched in working tree.
- Note on test environment: an initial root-CWD partial run of 11 RAG/routing/chat files (without `test_observability_tracing.py`) hit 2 pre-existing environment-dependent failures in `test_chat_stream.py` because local `backend/.env` configures `OPENROUTER_API_KEY` and cached local ONNX weights are present while `conftest.py` uses SQLite; running the full Group 1 suite from `backend/` passed `130/130`.
