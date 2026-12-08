---
phase: 6
plan: 1
wave: 1
depends_on: []
---

# Plan 6.1: LangSmith Evaluation Datasets & Evaluators

## Objective
Connect EduNova's existing RAG and generation evaluation suites (`backend/evals/rag/`, `backend/evals/generation/`) to LangSmith datasets and executable evaluators (`answer_correctness`, `groundedness`, `retrieval_relevance`, `context_relevance`, `citation_correctness`, `hallucination_detection`, `educational_response_quality`) supporting both deterministic local execution and optional LangSmith remote upload.

## Context
- `.gsd/SPEC.md`
- `.gsd/phases/6/RESEARCH.md`
- `backend/evals/rag/retrieval_metrics.py`
- `backend/evals/rag/answer_metrics.py`
- `backend/evals/generation/answer_eval_metrics.py`

## Tasks

<task type="auto">
  <name>Implement LangSmith datasets loader and 7 executable evaluators</name>
  <files>backend/evals/langsmith/__init__.py, backend/evals/langsmith/datasets.py, backend/evals/langsmith/evaluators.py, backend/evals/langsmith/run_langsmith_eval.py</files>
  <action>
    Create `backend/evals/langsmith/`:
    1. `datasets.py`: Load cases from `backend/evals/rag/golden_set.jsonl` and `backend/evals/generation/generation_eval_set.jsonl` into LangSmith-compatible `Example` dicts (sanitized via `redact_payload` so no PII/secrets enter datasets), plus `sync_dataset_to_langsmith(...)` using `langsmith.Client` when `LANGSMITH_API_KEY` is configured.
    2. `evaluators.py`: Implement 7 LangSmith evaluator functions `(run, example) -> dict` reusing existing metrics:
       - `evaluate_answer_correctness` (`compute_factual_correctness`)
       - `evaluate_groundedness` (`1.0 - compute_unsupported_claim_rate`)
       - `evaluate_retrieval_relevance` (`compute_recall_at_k` / `compute_ndcg_at_k`)
       - `evaluate_context_relevance` (retrieved chunk domain/curriculum alignment)
       - `evaluate_citation_correctness` (`compute_citation_correctness` / `compute_citation_validity`)
       - `evaluate_hallucination_detection` (`compute_unsupported_claim_rate` + `evaluate_abstention`)
       - `evaluate_educational_quality` (`compute_instruction_adherence`)
       Export `ALL_EVALUATORS` list.
    3. `run_langsmith_eval.py`: CLI supporting `--mode local` (`upload_results=False` via `langsmith.evaluation.evaluate` or direct evaluator loop, zero network required) and `--mode langsmith` (uploads dataset & experiment when configured), writing JSON + Markdown summary reports.
    AVOID: Reimplementing metric math that already exists in `evals/rag/` or `evals/generation/`.
  </action>
  <verify>$env:PYTHONPATH='backend'; & "C:\Users\Rushikesh Pathare\.copilot\session-state\52051ee8-9bdc-42d4-a044-cedb42bfde6c\files\phase5-venv\Scripts\python.exe" -m evals.langsmith.run_langsmith_eval --mode local --limit 5</verify>
  <done>All 7 evaluators execute cleanly against real golden_set / generation_eval_set cases in local mode and emit numeric scores + summary JSON.</done>
</task>

<task type="auto">
  <name>Add automated tests for LangSmith datasets and evaluators</name>
  <files>backend/tests/test_langsmith_evals.py</files>
  <action>
    Create `backend/tests/test_langsmith_evals.py` verifying:
    1. Dataset loader reads real `golden_set.jsonl` and `generation_eval_set.jsonl` cases with non-empty inputs/expected outputs and strips any PII/secrets.
    2. All 7 evaluators return `{"key": ..., "score": float in [0.0, 1.0], ...}` and distinguish good grounded answers (high score) from hallucinated/uncited/wrong answers (low score) — including negative/failure cases.
    3. `run_langsmith_eval` local mode executes end-to-end without `LANGSMITH_API_KEY` and returns exit code 0.
    AVOID: Tautological mocks; test actual evaluator math on realistic grounded vs hallucinated examples.
  </action>
  <verify>$env:DATABASE_URL='sqlite+aiosqlite:///:memory:'; $env:JWT_SECRET_KEY='phase6-eval-test-secret'; $env:PYTHONPATH='backend'; & "C:\Users\Rushikesh Pathare\.copilot\session-state\52051ee8-9bdc-42d4-a044-cedb42bfde6c\files\phase5-venv\Scripts\python.exe" -m pytest -c backend/pytest.ini backend/tests/test_langsmith_evals.py -v</verify>
  <done>All tests in `test_langsmith_evals.py` pass with 0 failures.</done>
</task>

## Success Criteria
- [ ] All 7 LangSmith evaluators reuse existing metrics and pass positive + negative unit tests.
- [ ] `evals.langsmith.run_langsmith_eval --mode local` runs cleanly without requiring network or API keys.
