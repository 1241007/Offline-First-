# Phase 6 Research: Evaluation & Production Readiness

## 1. Existing Evaluation Harness
- **RAG Retrieval & Answer Metrics**:
  - `backend/evals/rag/retrieval_metrics.py`: `compute_recall_at_k`, `compute_mrr_at_k`, `compute_ndcg_at_k`, `compute_curriculum_correctness`, `compute_cross_curriculum_leakage`, `evaluate_empty_result_correctness`, `aggregate_retrieval_metrics`.
  - `backend/evals/rag/answer_metrics.py`: `compute_citation_correctness`, `compute_citation_coverage`, `evaluate_answer_abstention`, `compute_fact_overlap`.
  - Dataset: `backend/evals/rag/golden_set.jsonl` + `backend/evals/rag/authorized_cbse_chunks.json`.
- **Generation Quality Metrics**:
  - `backend/evals/generation/answer_eval_metrics.py`: `compute_factual_correctness`, `compute_unsupported_claim_rate`, `compute_instruction_adherence`, `evaluate_abstention`, `compute_citation_validity`.
  - Dataset: `backend/evals/generation/generation_eval_set.jsonl`.

## 2. LangSmith 0.7.17 Evaluation API
- `langsmith.evaluation.evaluate` and `aevaluate` accept:
  - `target`: callable or `Runnable` taking `inputs: dict` and returning `outputs: dict`.
  - `data`: dataset name/UUID, iterable of `Example` objects, or list of dicts (when `upload_results=False` or local).
  - `evaluators`: functions `(run, example) -> dict` returning `{"key": str, "score": float, "comment": str}` (or list of dicts).
  - `upload_results=False` enables deterministic offline/CI execution without requiring `LANGSMITH_API_KEY` or network access, while `upload_results=True` pushes datasets/experiments to LangSmith when configured.

## 3. Performance Overhead & Android Regression Boundaries
- Latency overhead can be measured deterministically in-process using FastAPI `ASGITransport` + mocked/in-memory LLM & DB backends comparing:
  1. Baseline (`observability_enabled=False`, `langsmith_tracing=False`, `prometheus_metrics_enabled=False`, OTel disabled).
  2. Full Stack (`observability_enabled=True`, `langsmith_tracing=True` with local/no-op transport, `prometheus_metrics_enabled=True`, OTel `BatchSpanProcessor` with in-memory/no-op exporter).
- Android offline regression: `.\gradlew.bat testDebugUnitTest` (with `JAVA_HOME="C:\Program Files\Android\Android Studio\jbr"` if needed) verifies on-device AI/SQLite/sync independence without any Python/LangChain dependencies.
