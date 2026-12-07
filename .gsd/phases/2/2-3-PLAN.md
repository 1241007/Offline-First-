---
phase: 2
plan: 3
wave: 2
depends_on: ["2-1"]
files_modified:
  - backend/app/services/local_e5_service.py
  - backend/app/services/embedding_service.py
  - backend/app/services/supabase_retrieval_service.py
  - backend/app/api/routes/retrieve.py
autonomous: true
gap_closure: false
must_haves:
  truths:
    - "LocalE5EmbeddingService and EmbeddingService emit embedding spans that hide raw query/passage text when capture_content=False and summarize 384-dim vectors as dimension metadata"
    - "SupabaseRetrievalService emits hierarchical retriever, SQL hybrid search, RRF/evidence assessment, and cross-class search spans with latency, result counts, scores, and EvidenceOutcome without adding DB queries or altering RRF/threshold math"
    - "POST /api/v1/retrieve creates a single root EduNova AI Request span wrapping profile resolution and SupabaseRetrievalService.retrieve"
  artifacts:
    - "backend/app/services/local_e5_service.py"
    - "backend/app/services/embedding_service.py"
    - "backend/app/services/supabase_retrieval_service.py"
    - "backend/app/api/routes/retrieve.py"
  key_links:
    - "retrieve.retrieve_chunks establishes root trace and nests SupabaseRetrievalService.retrieve -> EmbeddingService -> LocalE5EmbeddingService"
---

# Plan 2.3: Embedding, Hybrid RAG Retrieval & `/api/v1/retrieve` Instrumentation

## Objective
Instrument `LocalE5EmbeddingService`, `EmbeddingService`, `SupabaseRetrievalService`, and `POST /api/v1/retrieve` with privacy-safe LangSmith tracing covering embedding generation, hybrid vector/keyword SQL lookup, RRF scoring, evidence assessment, and cross-class fallback while strictly preserving all calibrated thresholds, RRF math, query count, and curriculum isolation rules.

## Context
Load these files for context:
- `.gsd/SPEC.md`
- `.gsd/phases/2/RESEARCH.md`
- `backend/app/observability/tracing.py`
- `backend/app/services/local_e5_service.py`
- `backend/app/services/embedding_service.py`
- `backend/app/services/supabase_retrieval_service.py`
- `backend/app/api/routes/retrieve.py`
- `backend/tests/test_embedding_service.py`
- `backend/tests/test_phase4_retrieval_policy.py`

## Tasks

<task type="auto">
  <name>Instrument LocalE5EmbeddingService and EmbeddingService with content-redacted embedding spans</name>
  <files>
    backend/app/services/local_e5_service.py
    backend/app/services/embedding_service.py
  </files>
  <action>
    1. In `backend/app/services/local_e5_service.py`:
       - Import `safe_traceable`, `safe_get_current_run_tree`, `safe_update_run`, `traceable_redact_inputs`, `traceable_redact_outputs` from `app.observability.tracing`.
       - Decorate `embed_query`, `embed_passage`, and `embed_passages_batch` with `@safe_traceable(run_type="embedding", process_inputs=traceable_redact_inputs, process_outputs=traceable_redact_outputs)`.
       - Attach metadata (`provider="local_e5"`, `model=self.model_id`, `dimensions=EMBEDDING_DIM`, `pipeline_fingerprint=EMBEDDING_PIPELINE_FINGERPRINT[:12]`) onto `safe_get_current_run_tree()`.
       - Keep `_run_inference` (threadpool ONNX worker) and `ensure_quantized_model_cached` completely undecorated and unchanged.
    2. In `backend/app/services/embedding_service.py`:
       - Import `safe_traceable`, `safe_get_current_run_tree`, `safe_update_run`, `traceable_redact_inputs`, `traceable_redact_outputs` from `app.observability.tracing`.
       - Decorate `embed_query`, `embed_passage`, and `embed_passages_batch` with `@safe_traceable(run_type="embedding", process_inputs=traceable_redact_inputs, process_outputs=traceable_redact_outputs)` and attach metadata (`provider=self.provider`, `model=self.model`, `dimensions=self.dimensions`, `is_local=self.provider in ["local_e5", "onnx", "local"]`) onto `safe_get_current_run_tree()`.
       - Rely on `traceable_redact_inputs` (`text`/`texts` redacted when `capture_content=False`) and `traceable_redact_outputs` (384-dim float vector collapsed to `{"embedding_dim": ...}`).
    AVOID: Altering `query: ` / `passage: ` prefixes, `EmbeddingDimensionMismatchError` checks, `EmbeddingConfigurationError` checks, or `timeout_seconds` logic.
  </action>
  <verify>.\backend\.venv\Scripts\python.exe -m pytest backend/tests/test_embedding_service.py -v</verify>
  <done>`LocalE5EmbeddingService` and `EmbeddingService` emit privacy-safe `embedding` spans without raw 384-float payloads or leaked query text, and all embedding tests pass.</done>
</task>

<task type="auto">
  <name>Instrument SupabaseRetrievalService stages without altering RRF math, thresholds, or DB calls</name>
  <files>backend/app/services/supabase_retrieval_service.py</files>
  <action>
    Update `backend/app/services/supabase_retrieval_service.py`:
    1. Import `safe_trace`, `safe_traceable`, `safe_get_current_run_tree`, `safe_update_run`, `traceable_redact_inputs`, `traceable_redact_outputs` from `app.observability.tracing`.
    2. Decorate `retrieve` with `@safe_traceable(name="SupabaseRetrievalService.retrieve", run_type="retriever", process_inputs=traceable_redact_inputs, process_outputs=traceable_redact_outputs)` and record final `RetrieveResponse` scalar RAG metadata on `safe_get_current_run_tree()` (`evidence_outcome=resp.evidence_outcome.value`, `result_count=len(resp.chunks)`, `search_time_ms=resp.search_time_ms`, `top_normalized_score`, `top_similarity_score`, `board=context.board`, `class_grade=context.class_grade`, `subject=context.subject`, `suggested_class=resp.suggested_class`, `suggested_subject=resp.suggested_subject`, `app_mode=context.app_mode.value`).
    3. Inside `_execute_hybrid_retrieval` (preserving its exact signature for `test_phase4_retrieval_policy.py` patching!):
       - Wrap `await self.db.execute(text(sql), params)` (`lines 409-410`) in `async with safe_trace("SupabaseRetrievalService.hybrid_sql_search", run_type="retriever", metadata={"mode": "degraded_keyword" if is_degraded_keyword else "hybrid_vector_keyword", "board": norm_board, "class_grade": norm_class, "subject": norm_subject}) as sql_run:`, computing `vector_match_count` and `keyword_match_count` purely from the already-fetched `rows` and recording them on `sql_run`.
       - Wrap RRF scoring + manifest filtering + deterministic sorting + `assess_evidence_outcome` in `async with safe_trace("SupabaseRetrievalService.rrf_and_evidence_assessment", run_type="chain", metadata={"rrf_k": RRF_K, "sufficient_threshold": SUFFICIENT_NORMALIZED_THRESHOLD, "dense_only_threshold": DENSE_ONLY_SUFFICIENT_NORMALIZED_THRESHOLD, "uncertain_threshold": UNCERTAIN_NORMALIZED_THRESHOLD}) as rrf_run:`, recording `candidate_count=len(rows)`, `authorized_count=len(scored_chunks)`, `returned_count=len(returned_chunks)`, `evidence_outcome=outcome.value`, `top_raw_rrf`, `top_normalized_score`, `top_similarity_score`, and `is_degraded_keyword`.
    4. Decorate `_execute_cross_class_search` with `@safe_traceable(name="SupabaseRetrievalService.cross_class_search", run_type="retriever", process_inputs=traceable_redact_inputs, process_outputs=traceable_redact_outputs)` recording `suggested_class` / `suggested_subject` when found.
    AVOID: Adding ANY extra `self.db.execute(...)` SQL queries (breaks `mock_db.execute.side_effect` in `test_phase4_retrieval_policy.py`).
    AVOID: Modifying `compute_rrf_score`, `assess_evidence_outcome`, `check_lexical_corroboration`, `DENSE_MAX_COSINE_DISTANCE`, `MIN_CONTENT_LENGTH_BYTES`, or curriculum isolation checks.
  </action>
  <verify>.\backend\.venv\Scripts\python.exe -m pytest backend/tests/test_phase4_retrieval_policy.py backend/tests/test_rag_pipeline.py backend/tests/test_audit_e2e_scenarios.py -v</verify>
  <done>`SupabaseRetrievalService` records nested SQL, embedding, RRF, evidence assessment, and cross-class spans with full RAG metrics and zero changes to thresholds, RRF math, or DB execution count.</done>
</task>

<task type="auto">
  <name>Add single root EduNova AI Request span to POST /api/v1/retrieve</name>
  <files>backend/app/api/routes/retrieve.py</files>
  <action>
    Update `backend/app/api/routes/retrieve.py` (`retrieve_chunks`):
    1. Import `safe_trace` and `safe_update_run` from `app.observability.tracing`.
    2. After the empty-query `400` check, wrap profile resolution and `await service.retrieve(...)` inside:
       `async with safe_trace("EduNova AI Request", run_type="chain", inputs={"query": request.query.strip(), "top_k": request.top_k, "app_mode": request.context.app_mode.value, "board": request.context.board, "class_grade": request.context.class_grade, "subject": request.context.subject}, user_id=user_id, surface="retrieve_api", metadata={"app_mode": request.context.app_mode.value, "corpus_scope": request.context.corpus_scope.value, "board": request.context.board, "class_grade": request.context.class_grade, "subject": request.context.subject}) as root_run:`
    3. After `resp = await service.retrieve(...)`, call `safe_update_run(root_run, outputs=resp, metadata={"evidence_outcome": resp.evidence_outcome.value, "result_count": len(resp.chunks), "search_time_ms": resp.search_time_ms, "board": request.context.board, "class_grade": request.context.class_grade, "subject": request.context.subject}, end=True)` before returning `resp`.
    AVOID: Altering `/api/v1/retrieve` authentication (`get_current_user_id`), profile fallback precedence, or `RetrieveResponse` schema.
  </action>
  <verify>.\backend\.venv\Scripts\python.exe -c "import asyncio, sys; sys.path.insert(0, 'backend'); from unittest.mock import AsyncMock, MagicMock; from httpx import AsyncClient, ASGITransport; from app.main import app; from app.core.deps import get_current_user_id, get_db;\nasync def main():\n  mock_db = AsyncMock(); res = MagicMock(); res.scalar_one_or_none.return_value = None; mock_db.execute.return_value = res;\n  app.dependency_overrides[get_current_user_id] = lambda: 'u-verify';\n  app.dependency_overrides[get_db] = lambda: mock_db;\n  async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as c:\n    r = await c.post('/api/v1/retrieve', json={'query': 'Explain Docker', 'context': {'app_mode': 'general'}}, headers={'X-Correlation-ID': 'cid-ret-1'});\n    assert r.status_code == 200 and r.json()['evidence_outcome'] == 'CORPUS_NOT_CONFIGURED' and r.headers['X-Correlation-ID'] == 'cid-ret-1'\n  app.dependency_overrides.clear()\nasyncio.run(main()); print('OK')" && .\backend\.venv\Scripts\python.exe -m pytest backend/tests/test_routing_contract.py -k "route_011" -v</verify>
  <done>`POST /api/v1/retrieve` emits a single root `"EduNova AI Request"` trace nesting `SupabaseRetrievalService.retrieve` and `EmbeddingService`, preserving auth and response contracts.</done>
</task>

## Must-Haves
- [ ] `LocalE5EmbeddingService` and `EmbeddingService` trace embedding calls without exposing raw text (when `capture_content=False`) or 384-dim float arrays.
- [ ] `SupabaseRetrievalService` records nested hybrid SQL, RRF, evidence assessment, and cross-class spans with latency, result count, scores, and `EvidenceOutcome` without extra DB queries or threshold changes.
- [ ] `POST /api/v1/retrieve` produces a single root `"EduNova AI Request"` trace without duplicate root spans.

## Success Criteria
- [ ] Existing `test_embedding_service.py`, `test_phase4_retrieval_policy.py`, `test_rag_pipeline.py`, `test_audit_e2e_scenarios.py`, and `test_routing_contract.py` pass with 0 failures.
