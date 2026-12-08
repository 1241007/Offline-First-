"""In-process latency overhead benchmark for LangSmith + OpenTelemetry + Prometheus.

Separates cold-start latency from steady-state latency (warmup + N iterations)
using linear-interpolated percentiles on isolated FastAPI app instances.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import statistics
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

_THIS_DIR = str(Path(__file__).resolve().parent)
if _THIS_DIR in sys.path:
    sys.path.remove(_THIS_DIR)

import httpx
from fastapi import FastAPI
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.core.config import settings
from app.middleware.correlation import CorrelationIdMiddleware
from app.observability import langsmith_config, otel
from app.observability.metrics import configure_metrics
from app.observability.tracing import safe_trace

_RESULTS_DIR = Path(__file__).resolve().parent / "results"


def _percentile(sorted_values: List[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    if len(sorted_values) == 1:
        return sorted_values[0]
    rank = (pct / 100.0) * (len(sorted_values) - 1)
    lo = int(rank)
    hi = min(lo + 1, len(sorted_values) - 1)
    frac = rank - lo
    return sorted_values[lo] * (1.0 - frac) + sorted_values[hi] * frac


def _build_bench_app() -> FastAPI:
    bench_app = FastAPI()
    bench_app.add_middleware(CorrelationIdMiddleware)

    @bench_app.get("/api/v1/health")
    async def health():
        return {"status": "ok"}

    return bench_app


async def _run_batch(iterations: int, warmup: int, *, instrumented: bool) -> Dict[str, Any]:
    orig_obs = settings.observability_enabled
    orig_ls = settings.langsmith_tracing
    orig_key = settings.langsmith_api_key
    orig_prom = settings.prometheus_metrics_enabled
    orig_cap = settings.langsmith_capture_content

    httpx_logger = logging.getLogger("httpx")
    orig_level = httpx_logger.level
    httpx_logger.setLevel(logging.WARNING)

    provider = None
    bench_app = _build_bench_app()
    try:
        if instrumented:
            settings.observability_enabled = True
            settings.langsmith_tracing = True
            settings.langsmith_api_key = "lsv2_pt_benchmark_placeholder_key"
            settings.langsmith_capture_content = False
            settings.prometheus_metrics_enabled = True

            configure_metrics(bench_app)
            provider = TracerProvider()
            provider.add_span_processor(BatchSpanProcessor(InMemorySpanExporter()))
            otel.configure_otel(app=bench_app, tracer_provider=provider)

            import langsmith
            ls_client = langsmith.Client(
                api_url="http://localhost:1984",
                api_key="lsv2_pt_benchmark_placeholder_key",
                hide_inputs=lambda x: x,
                hide_outputs=lambda x: x,
            )
            langsmith_config._LANGSMITH_CLIENT = ls_client
        else:
            settings.observability_enabled = False
            settings.langsmith_tracing = False
            settings.langsmith_api_key = None
            settings.prometheus_metrics_enabled = False
            otel.shutdown_otel()
            langsmith_config._LANGSMITH_CLIENT = None

        transport = httpx.ASGITransport(app=bench_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            t_cold0 = time.perf_counter()
            async with safe_trace(
                "EduNova Benchmark Request",
                metadata={"phase": "cold", "route_decision": "DIRECT"},
                inputs={"prompt": "cold start"},
            ):
                resp = await client.get("/api/v1/health", headers={"X-Correlation-ID": "bench-cold"})
                assert resp.status_code == 200
            cold_start_ms = round((time.perf_counter() - t_cold0) * 1000.0, 4)

            for w in range(warmup):
                async with safe_trace(
                    "EduNova Benchmark Request",
                    metadata={"phase": "warmup", "route_decision": "DIRECT"},
                    inputs={"prompt": f"warmup-{w}"},
                ):
                    await client.get("/api/v1/health", headers={"X-Correlation-ID": f"bench-w-{w}"})

            durations_ms: List[float] = []
            for i in range(iterations):
                t0 = time.perf_counter()
                async with safe_trace(
                    "EduNova Benchmark Request",
                    metadata={"iteration": i, "route_decision": "DIRECT"},
                    inputs={"prompt": f"steady-state-{i}"},
                ) as run:
                    resp = await client.get("/api/v1/health", headers={"X-Correlation-ID": f"bench-{i}"})
                    assert resp.status_code == 200
                    if run is not None:
                        run.end(outputs={"status": "ok"})
                durations_ms.append((time.perf_counter() - t0) * 1000.0)

        sorted_ms = sorted(durations_ms)
        return {
            "warmup": warmup,
            "iterations": iterations,
            "cold_start_ms": cold_start_ms,
            "min_ms": round(sorted_ms[0], 4),
            "mean_ms": round(statistics.mean(durations_ms), 4),
            "p50_ms": round(_percentile(sorted_ms, 50), 4),
            "p95_ms": round(_percentile(sorted_ms, 95), 4),
            "p99_ms": round(_percentile(sorted_ms, 99), 4),
            "max_ms": round(sorted_ms[-1], 4),
        }
    finally:
        httpx_logger.setLevel(orig_level)
        if provider is not None:
            otel.shutdown_otel(tracer_provider=provider)
        langsmith_config._LANGSMITH_CLIENT = None
        settings.observability_enabled = orig_obs
        settings.langsmith_tracing = orig_ls
        settings.langsmith_api_key = orig_key
        settings.prometheus_metrics_enabled = orig_prom
        settings.langsmith_capture_content = orig_cap


async def main_async(iterations: int, warmup: int) -> Dict[str, Any]:
    baseline = await _run_batch(iterations, warmup, instrumented=False)
    instrumented = await _run_batch(iterations, warmup, instrumented=True)

    overhead = {
        "cold_start_delta_ms": round(instrumented["cold_start_ms"] - baseline["cold_start_ms"], 4),
        "mean_delta_ms": round(instrumented["mean_ms"] - baseline["mean_ms"], 4),
        "p50_delta_ms": round(instrumented["p50_ms"] - baseline["p50_ms"], 4),
        "p95_delta_ms": round(instrumented["p95_ms"] - baseline["p95_ms"], 4),
        "p99_delta_ms": round(instrumented["p99_ms"] - baseline["p99_ms"], 4),
    }

    report = {
        "iterations": iterations,
        "warmup": warmup,
        "baseline": baseline,
        "instrumented": instrumented,
        "overhead": overhead,
    }
    _RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    (_RESULTS_DIR / "observability_benchmark.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Benchmark EduNova observability latency overhead.")
    parser.add_argument("--iterations", type=int, default=100)
    parser.add_argument("--warmup", type=int, default=10)
    args = parser.parse_args()
    report = asyncio.run(main_async(args.iterations, args.warmup))
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
