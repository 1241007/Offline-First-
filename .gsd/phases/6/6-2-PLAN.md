---
phase: 6
plan: 2
wave: 1
depends_on: []
---

# Plan 6.2: Performance Benchmark & Operational Documentation

## Objective
Measure the actual request/streaming latency overhead of EduNova's full observability stack (LangSmith + OpenTelemetry + Prometheus) and produce comprehensive operational documentation covering privacy/retention, LangSmith dashboards, Grafana access, and deployment environment variables.

## Context
- `.gsd/SPEC.md`
- `backend/app/main.py`
- `backend/app/core/config.py`
- `backend/app/observability/redaction.py`
- `monitoring/README.md`

## Tasks

<task type="auto">
  <name>Create observability performance overhead benchmark script</name>
  <files>backend/evals/benchmark_observability.py</files>
  <action>
    Create `backend/evals/benchmark_observability.py` that executes N=50 in-process async FastAPI requests (health + mocked/in-memory chat/graph execution) under two configurations:
    1. **Baseline**: `observability_enabled=False`, `langsmith_tracing=False`, `prometheus_metrics_enabled=False`, OTel disabled.
    2. **Instrumented**: `observability_enabled=True`, `langsmith_tracing=True` (no-op/in-memory batch client so no external network variance), `prometheus_metrics_enabled=True`, OTel `BatchSpanProcessor` with in-memory exporter.
    Compute and print mean, P50, P95 latency (ms) and delta overhead (ms and %) and write results to `backend/evals/results/observability_benchmark.json`.
    AVOID: Relying on external network calls during the benchmark (which would measure internet jitter instead of instrumentation overhead).
  </action>
  <verify>$env:DATABASE_URL='sqlite+aiosqlite:///:memory:'; $env:JWT_SECRET_KEY='phase6-bench-secret-32-bytes-long'; $env:PYTHONPATH='backend'; & "C:\Users\Rushikesh Pathare\.copilot\session-state\52051ee8-9bdc-42d4-a044-cedb42bfde6c\files\phase5-venv\Scripts\python.exe" backend/evals/benchmark_observability.py --iterations 30</verify>
  <done>Benchmark executes cleanly, prints P50/P95/mean latency delta, and saves `backend/evals/results/observability_benchmark.json`.</done>
</task>

<task type="auto">
  <name>Create LangSmith privacy, dashboard, and production deployment documentation</name>
  <files>docs/observability/PRIVACY_AND_RETENTION.md, docs/observability/LANGSMITH_DASHBOARDS.md, docs/observability/DEPLOYMENT_AND_OPERATIONS.md</files>
  <action>
    Create three concise, accurate operational documents:
    1. `docs/observability/PRIVACY_AND_RETENTION.md`: Documents exact fields sent to LangSmith, `redaction.py` rules, `LANGSMITH_CAPTURE_CONTENT=false` default, offline Android exclusion, and retention/security controls.
    2. `docs/observability/LANGSMITH_DASHBOARDS.md`: Documents dev/staging/prod project separation (`edunova-development`, `edunova-staging`, `edunova-production`), trace tags/metadata filters, and how to configure the 8 operational views (AI Request Overview, LLM Provider Performance, RAG Retrieval Performance, Agent Execution Traces, Failure & Exception Analysis, Token & Cost Analysis, Evaluation Results, Dev vs Prod Comparison) using native LangSmith views + Grafana.
    3. `docs/observability/DEPLOYMENT_AND_OPERATIONS.md`: Documents all required environment variables (`.env.example`), Render/production settings, `/metrics` Bearer auth setup, Prometheus & Grafana access instructions, and alert thresholds.
    AVOID: Claiming unimplemented features or committing real API keys/tokens.
  </action>
  <verify>Test-Path "docs\observability\PRIVACY_AND_RETENTION.md"; Test-Path "docs\observability\LANGSMITH_DASHBOARDS.md"; Test-Path "docs\observability\DEPLOYMENT_AND_OPERATIONS.md"</verify>
  <done>All three operational docs exist, reference only implemented symbols/variables/dashboards, and contain zero real secrets.</done>
</task>

## Success Criteria
- [ ] Performance overhead benchmark runs and records empirical P50/P95/mean deltas.
- [ ] Privacy, LangSmith dashboard, and deployment docs are complete and accurate.
