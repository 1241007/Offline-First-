"""In-process latency overhead benchmark for LangSmith + OpenTelemetry + Prometheus."""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from pathlib import Path
from typing import Dict, List

# Prevent backend/evals/langsmith from shadowing the installed langsmith package if run directly.
_THIS_DIR = str(Path(__file__).resolve().parent)
if _THIS_DIR in sys.path:
    sys.path.remove(_THIS_DIR)

import httpx
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.core.config import settings
from app.main import app
from app.observability import langsmith_config, otel
from app.observability.tracing import safe_trace

_RESULTS_DIR = Path(__file__).resolve().parent / "results"


def _percentile(sorted_values: List[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    idx = min(len(sorted_values) - 1, max(0, int(round((pct / 100.0) * (len(sorted_values) - 1)))))
    return sorted_values[idx]


async def _run_batch(iterations: int, *, instrumented: bool) -> Dict[str, float]:
    orig_obs = settings.observability_enabled
    orig_ls = settings.langsmith_tracing
    orig_key = settings.langsmith_api_key
    orig_prom = settings.prometheus_metrics_enabled

    provider = None
    try:
        if instrumented:
            settings.observability_enabled = True
            settings.langsmith_tracing = True
            settings.langsmith_api_key = None  # Local safe_trace/redaction path without outbound network
            settings.prometheus_metrics_enabled = True
            provider = TracerProvider()
            provider.add_span_processor(SimpleSpanProcessor(InMemorySpanExporter()))
            otel.configure_otel(app=app, tracer_provider=provider)
        else:
            settings.observability_enabled = False
            settings.langsmith_tracing = False
            settings.langsmith_api_key = None
            settings.prometheus_metrics_enabled = False
            otel.shutdown_otel()

        langsmith_config._LANGSMITH_CLIENT = None
        durations_ms: List[float] = []

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            await client.get("/api/v1/health")

            for i in range(iterations):
                t0 = time.perf_counter()
                async with safe_trace(
                    "EduNova Benchmark Request",
                    metadata={"iteration": i, "route_decision": "DIRECT"},
                ):
                    resp = await client.get("/api/v1/health", headers={"X-Correlation-ID": f"bench-{i}"})
                    assert resp.status_code == 200
                durations_ms.append((time.perf_counter() - t0) * 1000.0)

        sorted_ms = sorted(durations_ms)
        return {
            "iterations": iterations,
            "mean_ms": round(statistics.mean(durations_ms), 4),
            "p50_ms": round(_percentile(sorted_ms, 50), 4),
            "p95_ms": round(_percentile(sorted_ms, 95), 4),
        }
    finally:
        if provider is not None:
            otel.shutdown_otel(tracer_provider=provider)
        settings.observability_enabled = orig_obs
        settings.langsmith_tracing = orig_ls
        settings.langsmith_api_key = orig_key
        settings.prometheus_metrics_enabled = orig_prom


async def main_async(iterations: int) -> Dict[str, object]:
    baseline = await _run_batch(iterations, instrumented=False)
    instrumented = await _run_batch(iterations, instrumented=True)

    mean_delta_ms = round(instrumented["mean_ms"] - baseline["mean_ms"], 4)
    p50_delta_ms = round(instrumented["p50_ms"] - baseline["p50_ms"], 4)
    p95_delta_ms = round(instrumented["p95_ms"] - baseline["p95_ms"], 4)

    report = {
        "iterations": iterations,
        "baseline": baseline,
        "instrumented": instrumented,
        "overhead": {
            "mean_delta_ms": mean_delta_ms,
            "p50_delta_ms": p50_delta_ms,
            "p95_delta_ms": p95_delta_ms,
        },
    }
    _RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    (_RESULTS_DIR / "observability_benchmark.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Benchmark EduNova observability latency overhead.")
    parser.add_argument("--iterations", type=int, default=30)
    args = parser.parse_args()
    report = asyncio.run(main_async(args.iterations))
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
