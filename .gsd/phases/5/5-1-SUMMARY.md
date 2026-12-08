---
phase: 5
plan: 1
completed_at: 2026-12-08
---

# Summary: OpenTelemetry Foundation and Lifecycle

## Results
- Completed both Plan 5.1 tasks with isolated dependency validation and focused regression evidence.
- OpenTelemetry instrumentation is optional when no endpoint is configured, batches OTLP/HTTP exports, and bounds shutdown.
- Exported spans are restricted to allowlisted operational attributes; exception events, request URLs, headers, IPs, user agents, and trace-state values are not exported.

## Tasks Completed
| Task | Description | Commit | Status |
|---|---|---|---|
| 1 | Pin monitoring dependencies and clarify secure environment configuration | `4206a82` | Verified |
| 2 | Implement fail-open FastAPI and HTTPX OpenTelemetry lifecycle | `110d7bd` | Verified |

## Deviations Applied
- Privacy hardening uses an allowlist-based span exporter because upstream FastAPI/HTTPX instrumentation collects URL and peer metadata by default; tests verify those fields and exception payloads are removed.
- No other deviations.

## Files Changed
- `backend/requirements.txt` — pinned OpenTelemetry API/SDK/exporter/instrumentors and Prometheus client.
- `backend/.env.example` — documented optional OTLP export and mandatory metrics token when enabled.
- `backend/app/observability/otel.py` — added bounded instrumentation lifecycle and privacy-filtering exporter.
- `backend/app/middleware/correlation.py` — attached validated correlation IDs to active spans.
- `backend/app/main.py` — initialized and safely shut down OTel in the existing lifespan.
- `backend/tests/test_production_monitoring.py` — added OTel privacy, correlation, no-endpoint, and unreachable-collector tests.

## Verification
- Isolated venv install with Phase 4 compatibility constraints and `pip check`: passed; no broken requirements.
- Confirmed `asyncpg==0.29.0`, `pydantic-settings==2.5.2`, OTel pins, `prometheus-client==0.26.0`, and `langsmith==0.7.17`.
- `test_production_monitoring.py -k "otel or correlation"`: 3 passed.
- `test_observability_foundation.py`: 15 passed.
- `test_observability_tracing.py`: 7 passed.
- Existing pytest deprecation and SQLAlchemy cleanup warnings remain; all selected tests passed.
