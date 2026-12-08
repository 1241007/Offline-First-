---
phase: 5
plan: 3
wave: 3
depends_on: ["5-2"]
files_modified:
  - backend/app/observability/metrics.py
  - backend/app/observability/tracing.py
  - backend/app/services/openrouter_service.py
  - backend/app/services/embedding_service.py
  - backend/app/services/supabase_retrieval_service.py
  - backend/app/core/database.py
  - backend/app/services/roadmap_job_worker.py
  - backend/tests/test_production_monitoring.py
autonomous: true
gap_closure: false

must_haves:
  truths:
    - "LLM metrics report latency, allowlisted provider/model usage, token counts, reported cost, fallback, timeout, and classified 429/402 outcomes without prompt or user labels."
    - "Embedding and RAG metrics report latency, bounded result counts/outcomes, empty retrieval, and errors without changing retrieval, evidence, or fallback behavior."
    - "Infrastructure metrics expose DB pool utilization/query latency, process resource use, worker health, and optional Redis health without blocking request or scrape handling."
    - "All metric labels are finite or allowlisted and raw user IDs, prompts, resource IDs, SQL text, and job identifiers never become labels."
  artifacts:
    - path: "backend/app/observability/metrics.py"
      provides: "LLM, embedding, retrieval, and infrastructure Prometheus instruments"
    - path: "backend/tests/test_production_monitoring.py"
      provides: "Domain metric behavior and bounded-cardinality coverage"
  key_links:
    - from: "backend/app/observability/tracing.py"
      to: "LLM Prometheus instruments"
      via: "existing normalized usage and call telemetry boundary"
    - from: "backend/app/services/supabase_retrieval_service.py"
      to: "RAG Prometheus instruments"
      via: "finalized retrieval response and embedding call boundaries"
    - from: "backend/app/core/database.py and roadmap_job_worker.py"
      to: "infrastructure gauges"
      via: "SQLAlchemy pool/query events and worker lifecycle state"
---

# Plan 5.3: LLM, RAG, and Infrastructure Metrics

## Objective

Connect production metrics to existing LLM, embedding, retrieval, database, worker, and
optional Redis lifecycle signals without changing service behavior or introducing
high-cardinality labels.

## Context

Load:
- `.gsd/SPEC.md`
- `.gsd/ROADMAP.md`
- `.gsd/phases/5/RESEARCH.md`
- `.gsd/phases/5/5-2-PLAN.md`
- `backend/app/observability/metrics.py`
- `backend/app/observability/tracing.py`
- `backend/app/services/openrouter_service.py`
- `backend/app/services/embedding_service.py`
- `backend/app/services/supabase_retrieval_service.py`
- `backend/app/core/database.py`
- `backend/app/services/roadmap_job_worker.py`

## Tasks

<task type="auto">
  <name>Record bounded LLM latency, usage, cost, fallback, and failure metrics</name>
  <files>
    backend/app/observability/metrics.py
    backend/app/observability/tracing.py
    backend/tests/test_production_monitoring.py
  </files>
  <action>
    Define LLM duration, provider availability, model usage, input/output token, reported
    cost, fallback, timeout, and classified rate-limit/payment failure metrics. Connect
    them to the existing `record_llm_call_telemetry` / normalized-usage boundary so sync,
    streaming, retry, and fallback paths are counted once. Normalize provider/model values
    through fixed allowlists with `other` fallback; use finite outcome/error labels and do
    not attach user ID, prompt, completion, raw exception, or provider response. Add tests
    for success with usage/cost, fallback, timeout, HTTP 429 and 402, and cardinality under
    varying user/prompt canaries.
  </action>
  <verify>
    `$env:DATABASE_URL='sqlite+aiosqlite:///:memory:'; $env:JWT_SECRET_KEY='phase5-llm-metrics-secret'; $env:PYTHONPATH='backend'; .\backend\.venv\Scripts\python.exe -m pytest -c backend/pytest.ini backend/tests/test_production_monitoring.py -k "llm_metrics" -v`
  </verify>
  <done>
    LLM metric cases pass for synchronous/streaming telemetry and fallback/error outcomes,
    with no raw user or content data in labels.
  </done>
</task>

<task type="auto">
  <name>Record embedding and hybrid retrieval metrics at existing response boundaries</name>
  <files>
    backend/app/observability/metrics.py
    backend/app/services/embedding_service.py
    backend/app/services/supabase_retrieval_service.py
    backend/tests/test_production_monitoring.py
  </files>
  <action>
    Observe query/passage embedding duration and outcome around existing embedding
    boundaries. At `_finalize_retrieve_response` and existing retrieval error/early-return
    boundaries, record retrieval duration, bounded result-count buckets, evidence outcome,
    empty result, and error metrics. Use only finite retrieval stage/outcome labels. Keep
    all hybrid thresholds, RRF behavior, minimum content length, evidence selection,
    response structure, and exception/fallback behavior unchanged. Add tests for empty,
    successful, and failed retrieval plus embedding success/failure, including assertions
    that distinct prompts and content never become labels.
  </action>
  <verify>
    `$env:DATABASE_URL='sqlite+aiosqlite:///:memory:'; $env:JWT_SECRET_KEY='phase5-rag-metrics-secret'; $env:PYTHONPATH='backend'; .\backend\.venv\Scripts\python.exe -m pytest -c backend/pytest.ini backend/tests/test_production_monitoring.py -k "rag_metrics or embedding_metrics" -v`
  </verify>
  <done>
    Embedding and retrieval metrics cover the required outcomes while existing RAG behavior
    and response contracts remain unchanged.
  </done>
</task>

<task type="auto">
  <name>Expose bounded database, process, Redis, and roadmap-worker health metrics</name>
  <files>
    backend/app/observability/metrics.py
    backend/app/core/database.py
    backend/app/services/roadmap_job_worker.py
    backend/tests/test_production_monitoring.py
  </files>
  <action>
    Add DB pool utilization gauges using configured pool capacity where the SQLAlchemy pool
    supports it, and query duration observations via SQLAlchemy events without recording
    SQL text or parameters. Expose standard process CPU-time and resident-memory metrics
    supported by the Prometheus client. Report roadmap worker active/inactive state with a
    finite label set. If Redis is configured, measure availability using an isolated,
    low-frequency background health check of the existing limiter storage (not on each
    scrape or request); leave the metric absent or explicitly unconfigured when Redis is
    not configured. Handle unsupported test pool types and optional Redis without breaking
    startup or `/metrics`. Add tests for pool utilization, worker status, Redis disabled /
    configured check behavior, and query label privacy.
  </action>
  <verify>
    `$env:DATABASE_URL='sqlite+aiosqlite:///:memory:'; $env:JWT_SECRET_KEY='phase5-infra-metrics-secret'; $env:PYTHONPATH='backend'; .\backend\.venv\Scripts\python.exe -m pytest -c backend/pytest.ini backend/tests/test_production_monitoring.py -k "infra_metrics or database_metrics or worker_metrics or redis_metrics" -v`
  </verify>
  <done>
    Infrastructure metrics degrade safely for unsupported pools and absent Redis, report
    worker and DB health, and do not block requests or expose SQL/identifier data.
  </done>
</task>

## Must-Haves

- [ ] LLM and RAG metrics use existing telemetry boundaries without changing behavior.
- [ ] DB, process, worker, and optional Redis health are observable and fail-safe.
- [ ] No user/content/SQL/job identifiers appear in metric labels.

## Success Criteria

- [ ] Each task has an independent commit and focused tests pass.
- [ ] Existing RAG, LLM streaming, trace, and service regression tests remain green.
