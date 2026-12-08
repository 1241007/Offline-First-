"""Paired, interleaved latency overhead benchmark for LangSmith + OpenTelemetry + Prometheus.

Measures per-request paired overhead (instrumented_i - baseline_i) across multiple
repetitions with alternating execution order, reporting percentiles and variability
of paired differences separately from cold-start initialization.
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
import langsmith
import requests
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


def _summarize(values: List[float]) -> Dict[str, float]:
    s = sorted(values)
    p25 = _percentile(s, 25)
    p50 = _percentile(s, 50)
    p75 = _percentile(s, 75)
    return {
        "n": len(values),
        "min_ms": round(s[0], 4),
        "mean_ms": round(statistics.mean(values), 4),
        "stdev_ms": round(statistics.stdev(values), 4) if len(values) > 1 else 0.0,
        "p50_ms": round(p50, 4),
        "iqr_ms": round(p75 - p25, 4),
        "p95_ms": round(_percentile(s, 95), 4),
        "p99_ms": round(_percentile(s, 99), 4),
        "max_ms": round(s[-1], 4),
    }


def _build_bench_app() -> FastAPI:
    bench_app = FastAPI()
    bench_app.add_middleware(CorrelationIdMiddleware)

    @bench_app.get("/api/v1/health")
    async def health():
        return {"status": "ok"}

    return bench_app


class _InMemorySession(requests.Session):
    """Minimal requests.Session subclass returning 202 Accepted for local serialization timing."""

    class _Resp:
        status_code = 202
        text = '{"status":"accepted"}'
        content = b'{"status":"accepted"}'
        headers: Dict[str, str] = {}

        def json(self) -> Dict[str, str]:
            return {"status": "accepted"}

        def raise_for_status(self) -> None:
            return None

    def request(self, *args: Any, **kwargs: Any) -> "_InMemorySession._Resp":  # type: ignore[override]
        return self._Resp()


async def _measure_one(client: httpx.AsyncClient, cid: str, *, instrumented: bool) -> float:
    t0 = time.perf_counter()
    if instrumented:
        async with safe_trace(
            "EduNova Benchmark Request",
            metadata={"route_decision": "DIRECT"},
            inputs={"prompt": f"bench-{cid}"},
        ) as run:
            resp = await client.get("/api/v1/health", headers={"X-Correlation-ID": cid})
            assert resp.status_code == 200
            if run is not None:
                run.end(outputs={"status": "ok"})
    else:
        resp = await client.get("/api/v1/health", headers={"X-Correlation-ID": cid})
        assert resp.status_code == 200
    return (time.perf_counter() - t0) * 1000.0


async def main_async(repetitions: int, pairs_per_rep: int, warmup: int) -> Dict[str, Any]:
    orig_obs = settings.observability_enabled
    orig_ls = settings.langsmith_tracing
    orig_key = settings.langsmith_api_key
    orig_prom = settings.prometheus_metrics_enabled
    orig_cap = settings.langsmith_capture_content

    httpx_logger = logging.getLogger("httpx")
    orig_level = httpx_logger.level
    httpx_logger.setLevel(logging.WARNING)

    baseline_app = _build_bench_app()
    instrumented_app = _build_bench_app()

    provider = TracerProvider()
    provider.add_span_processor(BatchSpanProcessor(InMemorySpanExporter()))

    try:
        # Configure instrumented app + telemetry stack
        settings.observability_enabled = True
        settings.langsmith_tracing = True
        settings.langsmith_api_key = "lsv2_pt_benchmark_placeholder_key"
        settings.langsmith_capture_content = False
        settings.prometheus_metrics_enabled = True

        configure_metrics(instrumented_app)
        otel.configure_otel(app=instrumented_app, tracer_provider=provider)

        ls_client = langsmith.Client(
            api_url="http://localhost:1984",
            api_key="lsv2_pt_benchmark_placeholder_key",
            session=_InMemorySession(),  # type: ignore[arg-type]
            hide_inputs=lambda x: x,
            hide_outputs=lambda x: x,
        )
        langsmith_config._LANGSMITH_CLIENT = ls_client

        base_transport = httpx.ASGITransport(app=baseline_app)
        inst_transport = httpx.ASGITransport(app=instrumented_app)

        async with (
            httpx.AsyncClient(transport=base_transport, base_url="http://base") as base_client,
            httpx.AsyncClient(transport=inst_transport, base_url="http://inst") as inst_client,
        ):
            # Cold-start measurements (first call on each app)
            cold_baseline_ms = round(await _measure_one(base_client, "cold-b", instrumented=False), 4)
            cold_instrumented_ms = round(await _measure_one(inst_client, "cold-i", instrumented=True), 4)

            # Warmup interleaved
            for w in range(warmup):
                await _measure_one(base_client, f"warm-b-{w}", instrumented=False)
                await _measure_one(inst_client, f"warm-i-{w}", instrumented=True)

            all_baseline: List[float] = []
            all_instrumented: List[float] = []
            all_paired_deltas: List[float] = []
            rep_summaries: List[Dict[str, Any]] = []

            for rep in range(repetitions):
                rep_deltas: List[float] = []
                for i in range(pairs_per_rep):
                    cid = f"r{rep}-p{i}"
                    # Alternate order per pair to cancel systematic ordering bias
                    if i % 2 == 0:
                        b_ms = await _measure_one(base_client, cid, instrumented=False)
                        i_ms = await _measure_one(inst_client, cid, instrumented=True)
                    else:
                        i_ms = await _measure_one(inst_client, cid, instrumented=True)
                        b_ms = await _measure_one(base_client, cid, instrumented=False)
                    delta = i_ms - b_ms
                    all_baseline.append(b_ms)
                    all_instrumented.append(i_ms)
                    all_paired_deltas.append(delta)
                    rep_deltas.append(delta)

                rep_summaries.append(
                    {
                        "repetition": rep + 1,
                        "paired_overhead": _summarize(rep_deltas),
                    }
                )

        report = {
            "methodology": "paired_interleaved_alternating_order",
            "repetitions": repetitions,
            "pairs_per_repetition": pairs_per_rep,
            "total_pairs": len(all_paired_deltas),
            "warmup_pairs": warmup,
            "cold_start": {
                "baseline_ms": cold_baseline_ms,
                "instrumented_ms": cold_instrumented_ms,
                "delta_ms": round(cold_instrumented_ms - cold_baseline_ms, 4),
            },
            "baseline_summary": _summarize(all_baseline),
            "instrumented_summary": _summarize(all_instrumented),
            "paired_overhead_summary": _summarize(all_paired_deltas),
            "per_repetition": rep_summaries,
            "limitations": (
                f"In-process ASGI /api/v1/health benchmark across {len(all_paired_deltas)} paired samples "
                "using in-memory OTel/LangSmith transports. P95/P99 tail figures reflect local Windows "
                "scheduling variance and do not constitute a production SLA or network-IO guarantee."
            ),
        }
        _RESULTS_DIR.mkdir(parents=True, exist_ok=True)
        (_RESULTS_DIR / "observability_benchmark.json").write_text(
            json.dumps(report, indent=2), encoding="utf-8"
        )
        return report
    finally:
        httpx_logger.setLevel(orig_level)
        otel.shutdown_otel(tracer_provider=provider)
        langsmith_config._LANGSMITH_CLIENT = None
        settings.observability_enabled = orig_obs
        settings.langsmith_tracing = orig_ls
        settings.langsmith_api_key = orig_key
        settings.prometheus_metrics_enabled = orig_prom
        settings.langsmith_capture_content = orig_cap


def main() -> int:
    parser = argparse.ArgumentParser(description="Paired interleaved benchmark for EduNova observability overhead.")
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--pairs", type=int, default=100)
    parser.add_argument("--warmup", type=int, default=10)
    args = parser.parse_args()
    report = asyncio.run(main_async(args.repetitions, args.pairs, args.warmup))
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
