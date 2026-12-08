---
phase: 5
plan: 2
wave: 2
depends_on: ["5-1"]
files_modified:
  - backend/app/observability/metrics.py
  - backend/app/main.py
  - backend/tests/test_production_monitoring.py
autonomous: true
gap_closure: false

must_haves:
  truths:
    - "The /metrics endpoint is absent while disabled and is never served without a valid bearer token while enabled."
    - "When enabled without a configured token, metrics access fails closed rather than becoming public."
    - "HTTP request count, duration distribution, status, errors, and concurrency are measured with bounded labels and no self-scrape feedback."
    - "Metric registration remains safe across repeated app creation and tests."
  artifacts:
    - path: "backend/app/observability/metrics.py"
      provides: "Stable metric registry, HTTP instrumentation, bounded labels, and authenticated exposition"
    - path: "backend/tests/test_production_monitoring.py"
      provides: "Endpoint authorization and HTTP cardinality tests"
  key_links:
    - from: "backend/app/main.py"
      to: "backend/app/observability/metrics.py"
      via: "HTTP middleware and conditional /metrics route"
    - from: "GET /metrics"
      to: "settings.metrics_auth_token"
      via: "constant-time bearer-token validation"
---

# Plan 5.2: Protected Prometheus Endpoint and HTTP Metrics

## Objective

Expose a disabled-by-default, authenticated Prometheus endpoint and instrument HTTP
request volume, latency, status/error distribution, and in-flight concurrency without
unbounded labels or scrape recursion.

## Context

Load:
- `.gsd/SPEC.md`
- `.gsd/ROADMAP.md`
- `.gsd/phases/5/RESEARCH.md`
- `.gsd/phases/5/5-1-PLAN.md`
- `backend/app/core/config.py`
- `backend/app/main.py`
- `backend/app/middleware/correlation.py`
- `backend/app/observability/otel.py`

## Tasks

<task type="auto">
  <name>Create stable bounded HTTP metrics and middleware</name>
  <files>
    backend/app/observability/metrics.py
    backend/app/main.py
    backend/tests/test_production_monitoring.py
  </files>
  <action>
    Define a stable private `CollectorRegistry` and HTTP counter, histogram, in-progress
    gauge, and error counter. Use route templates rather than raw paths, allowlist methods,
    and normalize status to a valid three-digit code or `unknown` (a finite label domain);
    exclude `/metrics` from all request
    observations. Add middleware that observes status and elapsed time on both successful
    responses and exceptions while always decrementing in-progress state. Ensure repeated
    app construction does not duplicate-register collectors. Add tests issuing requests
    to routes with distinct user-like path/query values and prove those values never appear
    in metric labels or increase series cardinality beyond the finite route/method/status
    combinations.
  </action>
  <verify>
    `$env:DATABASE_URL='sqlite+aiosqlite:///:memory:'; $env:JWT_SECRET_KEY='phase5-http-metrics-secret'; $env:PYTHONPATH='backend'; .\backend\.venv\Scripts\python.exe -m pytest -c backend/pytest.ini backend/tests/test_production_monitoring.py -k "http_metrics or cardinality" -v`
  </verify>
  <done>
    HTTP metrics use only bounded labels, observe success/error paths, exclude their own
    scrape, and remain stable across app/test initialization.
  </done>
</task>

<task type="auto">
  <name>Add fail-closed bearer authentication to the metrics route</name>
  <files>
    backend/app/observability/metrics.py
    backend/app/main.py
    backend/tests/test_production_monitoring.py
  </files>
  <action>
    Register `GET /metrics` only when `prometheus_metrics_enabled` is true. Require
    `Authorization: Bearer <token>` and compare the configured secret with a
    constant-time comparison. Return 401 when absent, 403 when invalid, and 503 (or the
    repository-standard fail-closed response) when enabled without a configured token;
    never return metric exposition in these cases. Return Prometheus content type and the
    private registry output only for valid credentials. Add endpoint tests for disabled,
    missing-token, wrong-token, valid-token, and enabled-without-secret settings.
  </action>
  <verify>
    `$env:DATABASE_URL='sqlite+aiosqlite:///:memory:'; $env:JWT_SECRET_KEY='phase5-metrics-auth-secret'; $env:PYTHONPATH='backend'; .\backend\.venv\Scripts\python.exe -m pytest -c backend/pytest.ini backend/tests/test_production_monitoring.py -k "metrics_auth or metrics_disabled" -v`
  </verify>
  <done>
    All authorization cases pass, disabled mode exposes no route, and unauthenticated or
    invalid requests cannot retrieve metric samples.
  </done>
</task>

## Must-Haves

- [ ] `/metrics` cannot be accessed publicly or while disabled.
- [ ] HTTP metric labels remain bounded and exclude user/query data.
- [ ] Endpoint and registry behave consistently through app creation and test isolation.

## Success Criteria

- [ ] Both tasks have independent commits and verified outputs.
- [ ] All focused HTTP metrics and authorization tests pass.
