---
phase: 2
plan: 3
completed_at: 2026-12-08T04:18:54Z
---

# Summary: Plan 2.3 — Embedding, Hybrid RAG Retrieval & `/api/v1/retrieve` Instrumentation

## Results
- 3/3 tasks completed and atomically committed
- All verifications passed (`81 passed, 1 warning in 3.73s` across embedding, retrieval policy, RAG pipeline, E2E scenarios, routing contract, observability foundation, syllabus authorization, and RRF scoring test suites)

## Tasks Completed
| Task | Description | Commit | Status |
|------|-------------|--------|--------|
| 1 | Instrument LocalE5EmbeddingService and EmbeddingService with content-redacted embedding spans | `88aed07` | ✅ |
| 2 | Instrument SupabaseRetrievalService stages without altering RRF math, thresholds, or DB calls | `5edc19b` | ✅ |
| 3 | Add single root EduNova AI Request span to POST /api/v1/retrieve | `d099967` | ✅ |

## Deviations Applied
- **[Rule 2 - Missing Critical] Summarized `query_embedding` vector in `_execute_cross_class_search` inputs** (`5edc19b`): `traceable_redact_inputs` does not automatically collapse 384-float lists nested inside input dicts. Added `_summarize_cross_class_inputs` in `backend/app/services/supabase_retrieval_service.py` so `query_embedding` is replaced with `{"embedding_dim": len(vec)}` before `traceable_redact_inputs` runs.
- **[Rule 3 - Blocking] Routed `user_id` and `surface` through `build_trace_metadata` in `retrieve.py`** (`d099967`): `safe_trace()` in `backend/app/observability/tracing.py` does not accept `user_id` or `surface` keyword arguments directly. Built `root_metadata` via `build_trace_metadata(user_id=user_id, surface="retrieve_api", extra=...)` in `backend/app/api/routes/retrieve.py` and passed it via `safe_trace(..., metadata=root_metadata)`.

## Files Changed
- `backend/app/services/local_e5_service.py` — Decorated `embed_query`, `embed_passage`, and `embed_passages_batch` with `@safe_traceable(run_type="embedding", process_inputs=traceable_redact_inputs, process_outputs=traceable_redact_outputs)` and added `_record_trace_metadata` attaching `provider`, `model`, `dimensions`, `pipeline_fingerprint`, and optional `batch_size` while leaving `_run_inference` and `ensure_quantized_model_cached` untouched.
- `backend/app/services/embedding_service.py` — Decorated `embed_query`, `embed_passage`, and `embed_passages_batch` with `@safe_traceable(run_type="embedding", ...)` and added `_record_trace_metadata` attaching `provider`, `model`, `dimensions`, `is_local`, and optional `batch_size` while preserving prefixes, dimension checks, and timeout behavior.
- `backend/app/services/supabase_retrieval_service.py` — Decorated `retrieve` (`SupabaseRetrievalService.retrieve`) and `_execute_cross_class_search` (`SupabaseRetrievalService.cross_class_search`), added `_finalize_retrieve_response` scalar metadata recording, wrapped `self.db.execute` in `SupabaseRetrievalService.hybrid_sql_search`, and wrapped RRF/manifest filtering/sorting/`assess_evidence_outcome` in `SupabaseRetrievalService.rrf_and_evidence_assessment` without adding DB queries or changing RRF/threshold logic.
- `backend/app/api/routes/retrieve.py` — Wrapped profile resolution and `SupabaseRetrievalService.retrieve` inside a single root `safe_trace("EduNova AI Request", run_type="chain", ...)` span with `build_trace_metadata` (`surface="retrieve_api"`, pseudonymized `user_id`, correlation ID) and finalized run outputs/metadata via `safe_update_run(..., end=True)`.

## Verification
- Task 1 `test_embedding_service.py` (`11 passed`) + embedding span redaction probe (`PROBE_OK`): ✅ Passed
- Task 2 retrieval suite (`test_phase4_retrieval_policy.py`, `test_rag_pipeline.py`, `test_audit_e2e_scenarios.py`, `test_syllabus_authorization_gating.py`, `test_rrf_scoring.py`: `38 passed`) + hierarchical RAG/cross-class trace probes (`RAG_PROBE_OK`, `CROSS_OK`): ✅ Passed
- Task 3 `/api/v1/retrieve` HTTP contract probe (`OK`), `test_routing_contract.py -k "route_011"` (`1 passed, 16 deselected`), and end-to-end `/api/v1/retrieve` root-trace probe (`E2E_RETRIEVE_OK`): ✅ Passed
- Final post-edit regression suite (`test_embedding_service.py`, `test_phase4_retrieval_policy.py`, `test_rag_pipeline.py`, `test_audit_e2e_scenarios.py`, `test_routing_contract.py`, `test_observability_foundation.py`, `test_syllabus_authorization_gating.py`, `test_rrf_scoring.py`): ✅ Passed (`81 passed, 1 warning in 3.73s`; run with isolated worktree copy of cached `e5_small_quantized` model files and test `DATABASE_URL`/`JWT_SECRET_KEY` env vars)

## Deferred
- None.
