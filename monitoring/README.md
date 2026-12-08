# EduNova Production Monitoring (OpenTelemetry, Prometheus & Grafana)

## 1. Backend Environment Configuration

Set the following environment variables on the FastAPI service (never commit real tokens):

```ini
PROMETHEUS_METRICS_ENABLED=true
METRICS_AUTH_TOKEN=<strong-random-bearer-token>
OTEL_SERVICE_NAME=edunova-backend
OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4318/v1/traces
```

- When `PROMETHEUS_METRICS_ENABLED=false` (default), `/metrics` is not registered.
- When `PROMETHEUS_METRICS_ENABLED=true` and `METRICS_AUTH_TOKEN` is unset, `/metrics` fails closed with HTTP `503` (never exposes unauthenticated metrics publicly).
- When `OTEL_EXPORTER_OTLP_ENDPOINT` is unset, OpenTelemetry export is a safe no-op; if an unreachable endpoint is configured, export runs asynchronously with bounded batching and never blocks API responses or shutdown.

## 2. Authenticated Prometheus Scrape Setup

`monitoring/prometheus.yml` scrapes `GET /metrics` using `authorization.credentials_file: /etc/prometheus/secrets/metrics_token`.

1. Write your runtime `METRICS_AUTH_TOKEN` value to a secret file mounted read-only at `/etc/prometheus/secrets/metrics_token` (no trailing newline required, single token line).
2. Validate scrape access manually:
   ```bash
   curl -H "Authorization: Bearer $METRICS_AUTH_TOKEN" http://localhost:8000/metrics
   ```
   Unauthenticated requests must return `401 Unauthorized`.

## 3. Single-Process vs. Multi-Worker Assumption

The current `prometheus-client` setup targets a **single backend worker process** (e.g., `uvicorn app.main:app --workers 1`).
If deploying multiple Uvicorn/Gunicorn workers, either:
- Configure `PROMETHEUS_MULTIPROC_DIR` with a `MultiProcessCollector`, or
- Scrape each worker instance individually with service discovery.

## 4. Alert Thresholds & Operational Rationale

| Alert | Threshold & Window | Rationale |
|---|---|---|
| `EduNovaHighHttpErrorRate` | `> 5%` HTTP 5xx for `5m` | Detects backend regressions or DB outages while tolerating brief transient spikes. |
| `EduNovaHighHttpLatencyP95` | `P95 > 2.5s` for `5m` | Flags API slowdowns before mobile client timeouts occur. |
| `EduNovaLlmProviderUnavailable` | `min == 0` for `2m` | Alerts immediately when primary/fallback OpenRouter availability drops. |
| `EduNovaHighLlmFailureRate` | `> 10%` for `5m` | Captures sustained upstream LLM errors beyond isolated retries. |
| `EduNovaLlmLatencyP95High` | `P95 > 15s` for `5m` | Identifies severe OpenRouter/model tail latency degradation. |
| `EduNovaLlmRateLimitSpike` | `> 0.05/s` for `3m` | Surfaces HTTP 429 / 402 quota pressure early. |
| `EduNovaRagRetrievalErrors` | `> 5%` for `5m` | Detects pgvector/Supabase query or embedding failures. |
| `EduNovaRagEmptyResultSpike` | `> 40%` for `10m` | Signals potential curriculum sync/corpus or threshold regression. |
| `EduNovaDbPoolExhaustionRisk` | `> 85%` for `3m` | Warns before `asyncpg` pool saturation causes request queueing. |
| `EduNovaRoadmapWorkerDown` | `== 0` for `2m` | Ensures background personalized roadmap worker stays alive. |
| `EduNovaRedisUnhealthy` | `configured==1 & health==0` (`2m`) | Alerts only when Redis is configured for distributed rate limiting and fails health checks. |

## 5. Grafana Provisioning

Mount `monitoring/grafana/provisioning` to `/etc/grafana/provisioning` and `monitoring/grafana/dashboards` to `/var/lib/grafana/dashboards` (or update the provisioning path accordingly). Four dashboards are provisioned automatically:
- `edunova-http` (`http.json`)
- `edunova-llm` (`llm.json`)
- `edunova-rag` (`rag.json`)
- `edunova-infrastructure` (`infrastructure.json`)
