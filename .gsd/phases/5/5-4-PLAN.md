---
phase: 5
plan: 4
wave: 4
depends_on: ["5-3"]
files_modified:
  - monitoring/prometheus.yml
  - monitoring/alerts.yml
  - monitoring/README.md
  - monitoring/grafana/provisioning/datasources/prometheus.yml
  - monitoring/grafana/provisioning/dashboards/dashboards.yml
  - monitoring/grafana/dashboards/http.json
  - monitoring/grafana/dashboards/llm.json
  - monitoring/grafana/dashboards/rag.json
  - monitoring/grafana/dashboards/infrastructure.json
  - backend/tests/test_production_monitoring.py
autonomous: true
gap_closure: false

must_haves:
  truths:
    - "Prometheus can scrape the authenticated backend metrics endpoint using a mounted credentials file, without credentials committed to the repository."
    - "Alert rules document actionable thresholds for HTTP, LLM, RAG, DB pool, and worker health."
    - "Grafana provisions a Prometheus datasource and usable HTTP, LLM, RAG, and infrastructure dashboards based on the implemented metric names."
    - "Monitoring setup documents authentication, single-process scrape assumptions, alert thresholds, and safe deployment configuration."
  artifacts:
    - path: "monitoring/prometheus.yml"
      provides: "Prometheus scrape configuration using a credentials file"
    - path: "monitoring/alerts.yml"
      provides: "Documented operational alert rules"
    - path: "monitoring/grafana/dashboards/"
      provides: "Four JSON dashboards for HTTP, LLM, RAG, and infrastructure"
    - path: "monitoring/README.md"
      provides: "Monitoring setup and operational guidance"
  key_links:
    - from: "Prometheus scrape configuration"
      to: "GET /metrics"
      via: "Bearer token loaded from a mounted credentials file"
    - from: "Grafana panels"
      to: "Prometheus metric names"
      via: "PromQL queries and histogram quantiles"
    - from: "dashboard provisioning"
      to: "monitoring/grafana/dashboards/*.json"
      via: "file provider path"
---

# Plan 5.4: Prometheus/Grafana Provisioning and Dashboards

## Objective

Ship secure Prometheus scraping, operational alert rules, and provisioned Grafana
dashboards for HTTP, LLM, RAG, and infrastructure metrics with practical deployment
documentation.

## Context

Load:
- `.gsd/SPEC.md`
- `.gsd/ROADMAP.md`
- `.gsd/phases/5/RESEARCH.md`
- `.gsd/phases/5/5-3-PLAN.md`
- `backend/app/observability/metrics.py`
- `backend/tests/test_production_monitoring.py`
- Existing deployment/compose files, if present

## Tasks

<task type="auto">
  <name>Add authenticated Prometheus scrape, alert rules, and operations guide</name>
  <files>
    monitoring/prometheus.yml
    monitoring/alerts.yml
    monitoring/README.md
  </files>
  <action>
    Configure Prometheus scrape using `authorization.credentials_file` pointing to an
    externally mounted token file; do not commit a token or permit unauthenticated scrape.
    Add alert rules with documented thresholds and `for` durations for HTTP 5xx/error rate
    and latency, LLM failures/latency/provider availability, RAG errors/empty results,
    database pool pressure, and worker down (plus Redis when configured). Document how to
    set `PROMETHEUS_METRICS_ENABLED`, mount the metrics token, configure the OTLP endpoint,
    validate scrape/auth, interpret alert thresholds, and deploy safely. Explicitly document
    that the current configuration targets a single backend process; multi-worker
    deployment requires deliberate Prometheus multiprocess aggregation or per-worker
    scraping.
  </action>
  <verify>
    Parse `monitoring/prometheus.yml` and `monitoring/alerts.yml` as YAML, validate the
    Prometheus rule structure and file-reference paths, and scan tracked monitoring files
    to confirm no token/secret literal is present.
  </verify>
  <done>
    Prometheus scrape configuration uses a mounted credentials file, alert rules contain
    documented thresholds, and operations documentation explains secure deployment and
    worker assumptions.
  </done>
</task>

<task type="auto">
  <name>Provision Grafana datasource and four metric-backed dashboards</name>
  <files>
    monitoring/grafana/provisioning/datasources/prometheus.yml
    monitoring/grafana/provisioning/dashboards/dashboards.yml
    monitoring/grafana/dashboards/http.json
    monitoring/grafana/dashboards/llm.json
    monitoring/grafana/dashboards/rag.json
    monitoring/grafana/dashboards/infrastructure.json
    backend/tests/test_production_monitoring.py
  </files>
  <action>
    Add Grafana file provisioning for the Prometheus datasource and dashboard directory.
    Create separate JSON dashboards with useful rates, latency histograms/P50/P95/P99,
    error/fallback/provider/token/cost panels, evidence/result/embedding panels, and DB
    pool/process/Redis/worker panels as supported by implemented metrics. Use only
    implemented metric names and bounded dimensions. Extend monitoring tests to parse all
    provisioning YAML and dashboard JSON, assert the four dashboard UIDs/files and core
    panel expressions, and verify that no credentials or user/content labels are embedded.
  </action>
  <verify>
    `$env:DATABASE_URL='sqlite+aiosqlite:///:memory:'; $env:JWT_SECRET_KEY='phase5-dashboard-test-secret'; $env:PYTHONPATH='backend'; .\backend\.venv\Scripts\python.exe -m pytest -c backend/pytest.ini backend/tests/test_production_monitoring.py -k "provisioning or dashboard" -v`
  </verify>
  <done>
    Grafana provisioning loads the datasource and four valid dashboards whose queries map
    to implemented metrics, and configuration tests pass.
  </done>
</task>

<task type="auto">
  <name>Run Phase 5 and existing backend regression verification</name>
  <files>
    backend/tests/test_production_monitoring.py
  </files>
  <action>
    Run the full new production-monitoring test file, then rerun the three isolated backend
    regression groups recorded in `.gsd/phases/4/4-VERIFICATION.md` (observability,
    LangChain/LangGraph, chat/RAG/routing; roadmap/curriculum; auth/memory/sync/eval) so
    shared SQLite fixtures remain isolated. Use the documented backend venv and configure
    its model path read-only if ONNX tests need the gitignored weights. Verify no Android
    `app/` or `adapters/` files changed and no LangChain/LangGraph/LangSmith/OTel/Prometheus
    dependency was introduced into Android sources. Resolve failures caused by Phase 5
    changes before final independent verification.
  </action>
  <verify>
    Run `backend/tests/test_production_monitoring.py` and the three backend regression
    groups from `.gsd/phases/4/4-VERIFICATION.md` with the Phase 5 settings, then scan
    Android source and `git diff --stat` for prohibited client-side changes.
  </verify>
  <done>
    New monitoring tests and the existing Phase 1-4 regression groups pass, with Android
    sources and offline-first architecture unchanged.
  </done>
</task>

## Must-Haves

- [ ] Prometheus scrape uses external credentials and alerts document actionable thresholds.
- [ ] Grafana provisions dashboards for all four required monitoring areas.
- [ ] Operations guidance documents auth, configuration, and single-process assumptions.
- [ ] Phase 5 tests and the existing Phase 1-4 regression groups pass.

## Success Criteria

- [ ] Both tasks have independent commits and verification outputs.
- [ ] YAML/JSON configuration validation and monitoring tests pass.
- [ ] Independent Phase 5 verification can trace every Phase 5 roadmap requirement to
  implementation and empirical evidence.
