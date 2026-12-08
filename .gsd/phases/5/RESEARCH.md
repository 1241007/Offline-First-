---
phase: 5
title: Production Monitoring
status: complete
discovery_level: 2
---

# Phase 5 Research: Production Monitoring

## Goal and constraints

Phase 5 adds OpenTelemetry tracing, authenticated low-cardinality Prometheus metrics, and
Prometheus/Grafana provisioning while retaining the existing LangSmith and request
correlation lifecycle. `.gsd/SPEC.md` is finalized. Do not change RAG thresholds, service
fallback behavior, API/SSE payloads, or Android offline components.

## Current architecture

### Application lifecycle and correlation

- `backend/app/main.py:45-79` owns FastAPI lifespan: it configures LangSmith, starts the
  durable roadmap worker, then stops the worker and OpenRouter client and flushes LangSmith
  on shutdown. OTel must be initialized once before requests are accepted and shut down
  using a bounded, fail-open operation alongside the existing lifecycle.
- `backend/app/main.py:86-109` creates the global FastAPI app and adds SlowAPI,
  `CorrelationIdMiddleware`, and CORS middleware. Routers are registered at lines 194-202.
  No `/metrics` route or OTel instrumentor currently exists.
- `backend/app/middleware/correlation.py:17-34` stores `X-Correlation-ID` in a `ContextVar`,
  attaches it to request state and response headers, and resets the context in `finally`.
  Existing foundation tests cover response propagation and asyncio isolation
  (`backend/tests/test_observability_foundation.py:300-399`).
- OTel server hooks must read the already-established correlation context (or a validated
  request-scope value), write only the namespaced `edunova.correlation_id` attribute, and
  never capture all headers. HTTPX client hooks should set the same attribute without
  recording authorization, cookie, prompt, or arbitrary request headers. Do not attach raw
  user IDs, query text, request/response bodies, or secrets.

### Existing observability and privacy

- `backend/app/observability/langsmith_config.py:248` configures the existing LangSmith
  client; `:457-506` implements bounded, fail-open flush. Preserve those mechanisms and
  their exception handling.
- `backend/app/observability/redaction.py:260-333` recursively redacts sensitive/content
  payloads. OTel attributes are a separate pipeline: keep attributes to explicitly
  allowlisted operational scalars and do not send LangSmith run payloads or graph state to
  OpenTelemetry.
- `backend/app/observability/tracing.py:254-315` normalizes provider token usage and
  available reported cost. `:819-826` records per-call LLM telemetry in a `ContextVar`;
  this is a low-coupling observation point for Prometheus updates.
- `backend/app/observability/` currently contains LangSmith config, redaction, logging, and
  tracing helpers; there is no OTel or Prometheus module.

### LLM, embedding, retrieval, database, and worker signals

- `backend/app/services/openrouter_service.py:394-605` handles non-stream LLM calls,
  fallback/retry, provider/model, usage, and calls `record_llm_call_telemetry` in `finally`.
  Streaming has equivalent lifecycle in `:607-915`. Measure calls at the common telemetry
  boundary; use finite provider/model/outcome label sets, never user or prompt data.
- `backend/app/services/embedding_service.py:118-190` exposes query, passage, and batch
  embedding methods. Record duration and success/failure around these boundaries, with
  provider labels normalized to a small allowlist.
- `backend/app/services/supabase_retrieval_service.py:230-330` returns `RetrieveResponse`
  with `search_time_ms`, `evidence_outcome`, and chunks on success and all early/error
  returns. `_finalize_retrieve_response` at `:198-221` is the shared response boundary for
  result count, empty retrieval, and evidence-outcome metrics. Preserve the existing
  hybrid retrieval algorithm in `:332+`.
- `backend/app/core/database.py:22-44` lazily creates the SQLAlchemy async engine and
  session factory; pool configuration is sourced from `db_pool_size` and
  `db_max_overflow` (`backend/app/core/config.py:43-46`). SQLAlchemy engine events can
  measure query duration without retaining SQL text; pool gauges must degrade gracefully
  for SQLite/test pool types.
- `backend/app/services/roadmap_job_worker.py:28-90` exposes durable worker lifecycle via
  `_task`, `start`, `stop`, and `run_forever`; a bounded worker-health gauge can reflect
  whether the task is active, without labeling by worker ID or job ID.
- Optional Redis is already represented by `settings.redis_url` and SlowAPI storage
  (`backend/app/core/config.py:53`, `backend/app/core/rate_limit.py:11-29`). There is no
  standalone Redis health API or explicit Redis dependency in `backend/requirements.txt`;
  avoid probing Redis synchronously on every scrape. If configured, report health through
  a bounded background check using the existing rate-limit storage capability, with
  failure isolated from request handling. If Redis is unset, omit the Redis metric or mark
  it unconfigured without creating unbounded labels.

### Configuration and environment

- `backend/app/core/config.py:92-105` already defines `otel_service_name`,
  `otel_exporter_otlp_endpoint`, `prometheus_metrics_enabled`, and `metrics_auth_token`,
  with optional-string cleanup. Reuse these settings; do not duplicate them. Add only
  narrowly needed validated fields.
- `backend/.env.example:27-34` already documents the service name, optional OTLP endpoint,
  metrics enable flag, and token. Its current comment suggests a non-production private
  unauthenticated exception; change it to state that token auth is always required when
  the endpoint is enabled.
- `backend/requirements.txt:1-25` currently pins `asyncpg==0.29.0` and
  `pydantic-settings==2.5.2`; retain these exact pins. Phase 4's isolated compatibility
  set (`langsmith==0.7.17`, `langchain-core==1.6.6`, `langgraph==1.1.2`, and
  `langgraph-checkpoint==4.0.1`) passed 244 selected regression tests and clean `pip
  check`. Validate the new OTel/Prometheus dependency set in a fresh venv with system site
  packages disabled and these same in-range LangChain versions constrained.
- `.gsd/phases/4/4-VERIFICATION.md` records that the shared interpreter has optional
  `langchain-community` and `langchain-postgres` conflicts. Do not uninstall them or alter
  shared packages during Phase 5.

## External API and dependency research

Current PyPI release and upstream docs were checked on 2026-12-08:

- OpenTelemetry Python SDK and OTLP exporter latest release is `1.46.1`; Python contrib
  release train is `0.67b1` (including FastAPI/HTTPX instrumentation). The contrib
  instrumentations are beta-versioned; use matching exact versions and verify dependency
  consistency in an isolated environment before committing.
- Prometheus Python client latest release is `0.26.0`.
- FastAPI instrumentation supports server request/response hooks. Its documentation
  describes opt-in request-header capture; do not enable broad header capture:
  <https://opentelemetry-python-contrib.readthedocs.io/en/latest/instrumentation/fastapi/fastapi.html>
- HTTPX instrumentation supports request/response hooks and opt-in header capture/sanitize
  lists. Prefer hooks that explicitly attach only the correlation ID:
  <https://opentelemetry-python-contrib.readthedocs.io/en/latest/instrumentation/httpx/httpx.html>
- OpenTelemetry SDK supports `BatchSpanProcessor`, force flush, and bounded shutdown;
  startup must not wait for collector availability:
  <https://opentelemetry.io/docs/languages/python/instrumentation/>
  <https://opentelemetry.io/docs/specs/otel/trace/sdk/>
- Prometheus histograms provide bucket observations; calculate P50/P95/P99 in PromQL with
  `histogram_quantile`, not as per-process summary quantiles. Its multiprocess mode needs a
  distinct registry/collector and deployment configuration:
  <https://prometheus.github.io/client_python/multiprocess/>

Suggested exact pins to validate against the Phase 4 set:

```text
opentelemetry-api==1.46.1
opentelemetry-sdk==1.46.1
opentelemetry-instrumentation-fastapi==0.67b1
opentelemetry-instrumentation-httpx==0.67b1
opentelemetry-exporter-otlp==1.46.1
prometheus-client==0.26.0
```

## Design decisions for planning

1. Keep OTel and LangSmith as independent telemetry pipelines. Use the OTLP/HTTP exporter
   with OTel SDK's bounded
   `BatchSpanProcessor`; export only when an OTLP endpoint is configured. Collector
   unavailability must never block request handling or application startup. At lifespan
   shutdown, force-flush and shut down in a worker thread with a strict timeout and
   sanitized fail-open logging.
2. Make instrumentation idempotent per FastAPI app and per process for HTTPX. Use FastAPI
   request/response hooks and HTTPX request/response hooks; do not use global header
   capture. Correlation middleware must expose the current correlation ID to the active
   server span, and outbound client spans must use the same context-local ID.
3. Keep `/metrics` disabled by default. When enabled, require a configured bearer token;
   missing/invalid credentials must not expose metrics, and enabled-without-token must fail
   closed. Exclude the metrics scrape endpoint from its own request counters to avoid
   scrape feedback.
4. Use a private `CollectorRegistry` or stable singleton metric definitions to avoid
   duplicate-registration failures in tests/reloads. Never use user IDs, prompt text,
   resource IDs, full URLs, job IDs, worker IDs, or unbounded provider strings as labels.
   Use route templates, fixed HTTP status/method values, and allowlisted model/provider
   names with `other` fallback.
5. Record HTTP counts/duration/in-flight requests; LLM latency, availability, token counts,
   reported cost when available, fallback/retry and classified 402/429 failures; embedding
   and retrieval latency, result counts, empty/error rates, and evidence outcomes; DB
   query/pool health; process CPU/memory where supported; worker health; and optional Redis
   health when configured. Histogram quantiles are calculated in Grafana/PromQL.
6. There is no deployment manifest defining multi-worker Python behavior. Keep the
   Prometheus deployment instructions explicit about the chosen single-process target
   model and note that multi-process serving requires Prometheus client's multiprocess
   mode or per-worker scraping, not an unsafe implicit aggregation.
7. Prometheus scrape credentials must be referenced from a mounted credentials file, not
   committed in YAML. Include alert threshold values and rationale in the alerts file and
   a `monitoring/README.md`.

## Unknowns / risks

- The exact production OTLP collector/protocol is deployment-specific. The config has a
  single endpoint and no credentials field; use standard OTLP environment support and
  avoid adding secret values to repository configuration.
- Redis health can only be measured when `REDIS_URL` is configured and the SlowAPI storage
  backend is available; disabled/unconfigured Redis must not make `/metrics` fail.
- Process CPU/memory collectors vary by OS; production Linux exposes standard process
  metrics, while Windows tests should validate graceful behavior rather than require
  platform-specific CPU counters.
- Current `CorrelationIdMiddleware` accepts arbitrary client values except CR/LF. Span
  attribute handling must bound/validate this value before recording it to prevent
  oversized or user-supplied sensitive content.
