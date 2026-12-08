---
phase: 5
plan: 1
wave: 1
depends_on: []
files_modified:
  - backend/requirements.txt
  - backend/.env.example
  - backend/app/observability/otel.py
  - backend/app/main.py
  - backend/app/middleware/correlation.py
  - backend/tests/test_production_monitoring.py
autonomous: true
gap_closure: false

must_haves:
  truths:
    - "The backend can export FastAPI and HTTPX spans through a bounded OTLP batch processor without waiting for the collector during startup or request handling."
    - "Server and client spans expose only a bounded, validated X-Correlation-ID attribute and do not capture arbitrary headers, bodies, prompts, or user identifiers."
    - "OTel initialization is idempotent and its bounded flush/shutdown cannot interfere with existing LangSmith or roadmap-worker lifecycle."
    - "The exact OTel and Prometheus dependency pins pass pip check in a clean isolated environment with existing required asyncpg and pydantic-settings pins."
  artifacts:
    - path: "backend/app/observability/otel.py"
      provides: "Idempotent FastAPI/HTTPX instrumentation and fail-open OTLP provider lifecycle"
    - path: "backend/tests/test_production_monitoring.py"
      provides: "Correlation propagation and unreachable-collector fail-open coverage"
  key_links:
    - from: "backend/app/main.py"
      to: "backend/app/observability/otel.py"
      via: "FastAPI lifespan setup and bounded shutdown"
    - from: "backend/app/middleware/correlation.py"
      to: "OTel active spans"
      via: "validated correlation context attribute"
---

# Plan 5.1: OpenTelemetry Foundation and Lifecycle

## Objective

Pin and validate the production monitoring dependencies, then add safe, fail-open
OpenTelemetry instrumentation for FastAPI and HTTPX while preserving correlation IDs and
the current LangSmith lifespan behavior.

## Context

Load:
- `.gsd/SPEC.md`
- `.gsd/ROADMAP.md`
- `.gsd/phases/5/RESEARCH.md`
- `backend/app/main.py`
- `backend/app/middleware/correlation.py`
- `backend/app/core/config.py`
- `backend/app/observability/langsmith_config.py`
- `backend/app/observability/redaction.py`
- `backend/tests/test_observability_foundation.py`

## Tasks

<task type="auto">
  <name>Pin monitoring dependencies and clarify secure environment configuration</name>
  <files>
    backend/requirements.txt
    backend/.env.example
  </files>
  <action>
    Append exact pins for `opentelemetry-api==1.46.1`,
    `opentelemetry-sdk==1.46.1`,
    `opentelemetry-instrumentation-fastapi==0.67b1`,
    `opentelemetry-instrumentation-httpx==0.67b1`,
    `opentelemetry-exporter-otlp==1.46.1`, and
    `prometheus-client==0.26.0`; do not change existing dependency pins, especially
    `asyncpg==0.29.0` and `pydantic-settings==2.5.2`. Reuse the existing OTel and metrics
    settings in `config.py`. Update `.env.example` to state that enabling `/metrics`
    always requires a token, with no unauthenticated production exception. Validate pins
    in a new venv with system site packages disabled; constrain the existing LangChain,
    LangGraph, LangSmith compatibility set described in `RESEARCH.md`, then run
    `pip check`.
  </action>
  <verify>
    In an isolated venv, install `backend/requirements.txt` with the Phase 4 compatibility
    constraints and run `python -m pip check`; confirm the six exact pins and the existing
    `asyncpg` / `pydantic-settings` versions with `python -m pip show`.
  </verify>
  <done>
    All six monitoring packages are pinned exactly, existing required pins are unchanged,
    the environment example documents fail-closed metrics authentication, and isolated
    `pip check` reports no conflicts.
  </done>
</task>

<task type="auto">
  <name>Implement fail-open FastAPI and HTTPX OpenTelemetry lifecycle</name>
  <files>
    backend/app/observability/otel.py
    backend/app/main.py
    backend/app/middleware/correlation.py
    backend/tests/test_production_monitoring.py
  </files>
  <action>
    Create `otel.py` with explicit start/stop helpers that never construct an OTLP
    exporter when no endpoint is configured, construct the exporter behind a bounded
    `BatchSpanProcessor` when configured, and
    instrument the FastAPI app plus HTTPX once. Use server/client hooks to attach only a
    namespaced `edunova.correlation_id` after validating and bounding the existing
    correlation context; do not enable header capture or attach request data. Make
    repeated app startup/instrumentation safe. Integrate setup and bounded threaded
    force-flush/shutdown into `main.py` lifespan without changing current shutdown order
    guarantees or masking LangSmith/worker cleanup errors. Extend the new monitoring test
    file with a real request span assertion for correlation propagation, using an
    in-memory span exporter attached to a test provider. Also test a no-collector no-op
    case and an unreachable local OTLP endpoint case proving requests still succeed and
    shutdown remains bounded.
  </action>
  <verify>
    `$env:DATABASE_URL='sqlite+aiosqlite:///:memory:'; $env:JWT_SECRET_KEY='phase5-otel-test-secret'; $env:PYTHONPATH='backend'; .\backend\.venv\Scripts\python.exe -m pytest -c backend/pytest.ini backend/tests/test_production_monitoring.py -k "otel or correlation" -v`
  </verify>
  <done>
    Correlation spans are emitted without PII/header capture, OTel setup is idempotent,
    unavailable OTLP export is fail-open and bounded, and focused OTel tests pass.
  </done>
</task>

## Must-Haves

- [ ] Exact monitoring dependencies pass isolated `pip check` without altering existing pins.
- [ ] FastAPI and HTTPX spans carry only the validated correlation identifier.
- [ ] Unreachable OTLP and shutdown do not interrupt request or existing application lifecycle.

## Success Criteria

- [ ] Both tasks have independent commits and verified outputs.
- [ ] `test_production_monitoring.py -k "otel or correlation"` passes.
