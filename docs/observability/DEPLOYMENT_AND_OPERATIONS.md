# EduNova Production Deployment & Observability Operations

## 1. Required & Optional Environment Variables

Reference template: [backend/.env.example](file:///e:/Offline%20First/backend/.env.example).

| Variable | Default | Purpose |
|---|---|---|
| `ENVIRONMENT` | `development` | Environment tag (`development`, `staging`, `production`) |
| `OBSERVABILITY_ENABLED` | `true` | Master toggle for observability stack |
| `LANGSMITH_TRACING` | `false` | Enable LangSmith trace export |
| `LANGSMITH_API_KEY` | `None` | LangSmith API key (never commit or log) |
| `LANGSMITH_PROJECT` | `edunova-development` | LangSmith project name |
| `LANGSMITH_ENDPOINT` | `https://api.smith.langchain.com` | LangSmith ingestion endpoint |
| `LANGSMITH_WORKSPACE_ID` | `None` | Optional org/workspace ID |
| `LANGSMITH_SAMPLE_RATE` | `1.0` | Trace sampling rate in `[0.0, 1.0]` |
| `LANGSMITH_CAPTURE_CONTENT` | `false` | Must remain `false` in production to redact prompts/responses |
| `LANGGRAPH_RECURSION_LIMIT` | `12` | Upper bound for LangGraph step recursion |
| `OTEL_SERVICE_NAME` | `edunova-backend` | OpenTelemetry resource service name |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | `None` | OTLP/HTTP trace endpoint (no-op when unset) |
| `PROMETHEUS_METRICS_ENABLED` | `false` | Enable authenticated `/metrics` endpoint |
| `METRICS_AUTH_TOKEN` | `None` | Required Bearer token when Prometheus metrics are enabled |

## 2. Prometheus & Grafana Access

- **Metrics Endpoint**: `GET /metrics` requires `Authorization: Bearer <METRICS_AUTH_TOKEN>`. Missing token configuration fails closed with HTTP `503`; invalid/missing header returns `401`/`403`.
- **Prometheus**: Configured in [monitoring/prometheus.yml](file:///e:/Offline%20First/monitoring/prometheus.yml) with `authorization.credentials_file: /etc/prometheus/secrets/metrics_token` and alert rules in [monitoring/alerts.yml](file:///e:/Offline%20First/monitoring/alerts.yml).
- **Grafana**: Provisioned automatically via `monitoring/grafana/provisioning/` with four dashboards (`edunova-http`, `edunova-llm`, `edunova-rag`, `edunova-infrastructure`). See [monitoring/README.md](file:///e:/Offline%20First/monitoring/README.md) for single-process vs multi-worker scraping details.

## 3. Graceful Degradation & Reliability

- If LangSmith is disabled, missing an API key, or unreachable, EduNova continues serving all AI and RAG requests with zero errors.
- If `OTEL_EXPORTER_OTLP_ENDPOINT` is unreachable, OTel batch export drops/times out asynchronously without blocking API responses or shutdown (`shutdown_otel` and `flush_langsmith` run bounded in FastAPI `lifespan`).
