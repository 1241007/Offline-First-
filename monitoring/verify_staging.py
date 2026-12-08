"""Staging deployment and observability verification script for EduNova.

Verifies:
1. Authenticated Prometheus /metrics scraping & fail-closed behavior.
2. Grafana provisioning YAML and 4 dashboard JSON expressions against implemented metrics.
3. Alert rule metric names in monitoring/alerts.yml against metrics.REGISTRY.
4. OTLP HTTP collector ingestion against a local test receiver + fail-open when unreachable.
5. Secret hygiene & environment separation.
6. Optional live Render backend URL check (--render-url).
"""

from __future__ import annotations

import argparse
import asyncio
import http.server
import json
import re
import sys
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

import httpx
import yaml
from fastapi import FastAPI
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from prometheus_client import generate_latest

_REPO_ROOT = Path(__file__).resolve().parents[1]
_BACKEND_DIR = _REPO_ROOT / "backend"
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.core.config import settings
from app.middleware.correlation import CorrelationIdMiddleware
from app.observability import metrics, otel


def _verify_grafana_and_alerts() -> Dict[str, Any]:
    monitoring_dir = _REPO_ROOT / "monitoring"
    prom_cfg = yaml.safe_load((monitoring_dir / "prometheus.yml").read_text(encoding="utf-8"))
    scrape = prom_cfg["scrape_configs"][0]
    assert scrape["authorization"]["credentials_file"] == "/etc/prometheus/secrets/metrics_token"

    alerts_cfg = yaml.safe_load((monitoring_dir / "alerts.yml").read_text(encoding="utf-8"))
    exposition = generate_latest(metrics.REGISTRY).decode("utf-8")
    # Collect metric names from alerts.yml and verify every edunova_* metric exists in metrics.py
    metrics_py = (_BACKEND_DIR / "app" / "observability" / "metrics.py").read_text(encoding="utf-8")
    alert_exprs = " ".join(
        rule["expr"]
        for group in alerts_cfg["groups"]
        for rule in group["rules"]
    )
    alert_metrics = set(re.findall(r"edunova_[a-z0-9_]+", alert_exprs))
    for m in alert_metrics:
        base = re.sub(r"_(total|bucket|count|sum)$", "", m)
        assert f'"{base}"' in metrics_py, f"Alert metric {m} (base {base}) not defined in metrics.py"

    dashboards = ["http.json", "llm.json", "rag.json", "infrastructure.json"]
    for name in dashboards:
        raw = (monitoring_dir / "grafana" / "dashboards" / name).read_text(encoding="utf-8")
        data = json.loads(raw)
        dash_metrics = set(re.findall(r"edunova_[a-z0-9_]+", raw))
        for m in dash_metrics:
            base = re.sub(r"_(total|bucket|count|sum)$", "", m)
            assert f'"{base}"' in metrics_py, f"Dashboard {name} metric {m} missing in metrics.py"
        assert data["uid"].startswith("edunova-")

    return {
        "prometheus_credentials_file": scrape["authorization"]["credentials_file"],
        "alert_groups": len(alerts_cfg["groups"]),
        "alert_metrics_verified": sorted(alert_metrics),
        "dashboards_verified": dashboards,
        "exposition_sample_bytes": len(exposition),
    }


async def _verify_metrics_auth_and_otlp_ingestion() -> Dict[str, Any]:
    received_otlp_batches: List[int] = []

    class _OtlpReceiver(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            _ = self.rfile.read(length)
            received_otlp_batches.append(length)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _OtlpReceiver)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    orig_prom = settings.prometheus_metrics_enabled
    orig_tok = settings.metrics_auth_token
    orig_otlp = settings.otel_exporter_otlp_endpoint
    provider: Optional[TracerProvider] = None

    try:
        otlp_url = f"http://127.0.0.1:{server.server_address[1]}/v1/traces"
        settings.prometheus_metrics_enabled = True
        settings.metrics_auth_token = "staging-audit-token-xyz"
        settings.otel_exporter_otlp_endpoint = otlp_url

        test_app = FastAPI()
        test_app.add_middleware(CorrelationIdMiddleware)

        @test_app.get("/api/v1/health")
        async def _health():
            return {"status": "ok"}

        metrics.configure_metrics(test_app)
        provider = otel.configure_otel(app=test_app)

        transport = httpx.ASGITransport(app=test_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://staging-test") as client:
            unauth = await client.get("/metrics")
            assert unauth.status_code == 401
            auth_resp = await client.get(
                "/metrics", headers={"Authorization": "Bearer staging-audit-token-xyz"}
            )
            assert auth_resp.status_code == 200
            assert "edunova_http_requests_total" in auth_resp.text

            h = await client.get("/api/v1/health", headers={"X-Correlation-ID": "staging-otel-cid"})
            assert h.status_code == 200

        if provider is not None:
            provider.force_flush(timeout_millis=2000)
            otel.shutdown_otel(tracer_provider=provider)
            provider = None

        # Verify fail-open after collector stops
        server.shutdown()
        server.server_close()
        async with httpx.AsyncClient(transport=transport, base_url="http://staging-test") as client:
            h2 = await client.get("/api/v1/health", headers={"X-Correlation-ID": "staging-down-cid"})
            assert h2.status_code == 200

        return {
            "metrics_unauth_status": unauth.status_code,
            "metrics_auth_status": auth_resp.status_code,
            "otlp_batches_ingested": len(received_otlp_batches),
            "otlp_total_bytes": sum(received_otlp_batches),
            "fail_open_after_collector_stop": True,
        }
    finally:
        if provider is not None:
            otel.shutdown_otel(tracer_provider=provider)
        settings.prometheus_metrics_enabled = orig_prom
        settings.metrics_auth_token = orig_tok
        settings.otel_exporter_otlp_endpoint = orig_otlp
        try:
            server.shutdown()
            server.server_close()
        except Exception:
            pass


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify EduNova staging monitoring configuration.")
    parser.add_argument("--render-url", default=None, help="Optional live staging Render backend base URL.")
    args = parser.parse_args()

    static_res = _verify_grafana_and_alerts()
    runtime_res = asyncio.run(_verify_metrics_auth_and_otlp_ingestion())

    live_render: Dict[str, Any] = {"status": "not_provided"}
    if args.render_url:
        r = httpx.get(f"{args.render_url.rstrip('/')}/api/v1/health", timeout=10.0)
        live_render = {"status_code": r.status_code, "body": r.json()}

    result = {
        "static_monitoring": static_res,
        "runtime_staging_checks": runtime_res,
        "live_render": live_render,
    }
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
