"""Phase 7 verification suite: 5-service extraction, JWKS rotation, origin auth, Cloud Tasks & packaging."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
import threading
from typing import Any, Dict, List
from unittest.mock import AsyncMock, patch
import uuid

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
import httpx
from httpx import ASGITransport, AsyncClient
import jwt
import pytest
import yaml
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.contracts.internal_ai import AIGenerationStatus
from app.core.cloud_tasks import (
    enqueue_cloud_tasks_http_task,
    get_cloud_tasks_token_provider,
    register_cloud_tasks_token_provider,
)
from app.core.config import Settings, settings
from app.core.database import (
    dispose_all_domain_engines,
    get_learning_db,
    get_roadmap_db,
)
from app.core.outbox import get_registered_domain_handlers
from app.core.security import (
    clear_jwt_caches,
    create_access_token,
    decode_access_token,
    get_oidc_token_verifier,
    register_oidc_token_verifier,
    validate_jwt_configuration,
)
from app.domains.ai.models import (
    AIBase,
    AIGenerationJob,
    AIOutboxEvent,
    Conversation,
    LearnerContextProjection,
    Message,
    SyllabusChunk,
    SyllabusDocument,
    UserMemory,
)
from app.domains.auth.models import AuthBase, AuthOutboxEvent, User
from app.domains.learning.models import LearningBase, LearningOutboxEvent, UserProfile
from app.domains.roadmap.models import (
    Roadmap,
    RoadmapAssessmentSession,
    RoadmapBase,
    RoadmapGenerationJob,
)
from app.services.ai_curriculum_service import drain_ai_generation_tasks
from app.services.auth_service import AuthService
from app.services_entrypoints.ai_api import app as ai_app
from app.services_entrypoints.auth_api import app as auth_app
from app.services_entrypoints.learning_api import app as learning_app
from app.services_entrypoints.roadmap_api import app as roadmap_app
from app.services_entrypoints.roadmap_worker_api import app as roadmap_worker_app
from tests.test_ai_roadmap_contract_boundary import _sample_canonical_blueprint

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"


def _gen_rsa_pem_pair() -> tuple[str, str]:
    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv_pem = priv.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("utf-8")
    pub_pem = priv.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode("utf-8")
    return priv_pem, pub_pem


async def _make_domain_factory(tmp_path: Path, name: str, base_cls):
    db_file = tmp_path / f"{name}.db"
    eng = create_async_engine(
        f"sqlite+aiosqlite:///{db_file.as_posix()}",
        connect_args={"check_same_thread": False},
    )
    async with eng.begin() as conn:
        await conn.run_sync(base_cls.metadata.create_all)
    factory = async_sessionmaker(eng, class_=AsyncSession, expire_on_commit=False)
    return eng, factory


def _start_jwks_http_server(jwks_getter):
    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/.well-known/jwks.json":
                body = json.dumps(jwks_getter()).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    return server, f"http://{host}:{port}/.well-known/jwks.json"


@pytest.mark.asyncio
async def test_five_service_entrypoint_routes_handlers_and_ready_isolation(tmp_path):
    handlers = get_registered_domain_handlers()
    assert {"learning", "ai", "roadmap"}.issubset(set(handlers.keys()))

    auth_paths = {r.path for r in auth_app.routes}
    learning_paths = {r.path for r in learning_app.routes}
    ai_paths = {r.path for r in ai_app.routes}
    roadmap_paths = {r.path for r in roadmap_app.routes}
    worker_paths = {r.path for r in roadmap_worker_app.routes}

    assert "/api/v1/auth/login" in auth_paths
    assert "/.well-known/jwks.json" in auth_paths
    assert not any(p.startswith(("/api/v1/profile", "/api/v1/chat", "/api/v1/roadmaps")) for p in auth_paths)

    assert "/api/v1/profile" in learning_paths
    assert "/api/v1/courses" in learning_paths
    assert "/internal/v1/learners/{user_id}/context" in learning_paths
    assert not any(p.startswith(("/api/v1/auth", "/api/v1/chat", "/api/v1/roadmaps")) for p in learning_paths)

    assert "/api/v1/chat/conversations" in ai_paths
    assert "/api/v1/syllabus/packs" in ai_paths
    assert "/internal/v1/generations" in ai_paths
    assert not any(p.startswith(("/api/v1/auth", "/api/v1/profile", "/api/v1/roadmaps")) for p in ai_paths)

    assert "/api/v1/roadmaps" in roadmap_paths
    assert "/internal/v1/worker/roadmap-jobs/execute" not in roadmap_paths
    assert not any(p.startswith(("/api/v1/auth", "/api/v1/profile", "/api/v1/chat")) for p in roadmap_paths)

    assert "/internal/v1/worker/roadmap-jobs/execute" in worker_paths
    assert "/internal/v1/worker/roadmap-jobs/sweep" in worker_paths

    # Verify each app's /api/v1/health/ready checks ONLY its own DB domain
    eng, factory = await _make_domain_factory(tmp_path, "ready", RoadmapBase)
    try:
        with patch("app.runtime.service_app.get_domain_session_factory", return_value=factory):
            for app_obj, expected_keys in (
                (auth_app, {"db:auth"}),
                (learning_app, {"db:learning"}),
                (ai_app, {"db:ai", "e5_onnx"}),
                (roadmap_app, {"db:roadmap"}),
                (roadmap_worker_app, {"db:roadmap"}),
            ):
                async with AsyncClient(transport=ASGITransport(app=app_obj), base_url="http://svc") as c:
                    ready = await c.get("/api/v1/health/ready")
                    assert ready.status_code == 200
                    assert set(ready.json()["checks"].keys()) == expected_keys
    finally:
        await eng.dispose()


def test_strict_service_domain_validation_and_hs256_cutover(monkeypatch):
    priv_pem, pub_pem = _gen_rsa_pem_pair()
    strong_secret = "prod-secret-key-at-least-32-bytes-long-value!"

    # 1. auth holds signing key in non-dev
    auth_cfg = Settings(
        environment="production",
        service_domain="auth",
        database_url="sqlite+aiosqlite:///:memory:",
        jwt_secret_key=strong_secret,
        jwt_signing_algorithm="RS256",
        jwt_private_key_pem=priv_pem,
    )
    assert auth_cfg.service_domain == "auth"

    # 2. Non-auth APIs reject JWT_PRIVATE_KEY_PEM outside development
    for non_auth in ("learning", "ai", "roadmap", "roadmap-worker"):
        with pytest.raises(ValueError, match="must not hold JWT_PRIVATE_KEY_PEM"):
            Settings(
                environment="production",
                service_domain=non_auth,
                database_url="sqlite+aiosqlite:///:memory:",
                jwt_secret_key=strong_secret,
                jwt_signing_algorithm="RS256",
                jwt_private_key_pem=priv_pem,
                jwt_public_key_pem=pub_pem,
            )

    # 3. Non-auth APIs without public/JWKS fail closed; with public key succeed
    for verify_api in ("learning", "ai", "roadmap"):
        with pytest.raises(ValueError):
            Settings(
                environment="production",
                service_domain=verify_api,
                database_url="sqlite+aiosqlite:///:memory:",
                jwt_secret_key=strong_secret,
                jwt_signing_algorithm="RS256",
            )
        ok_cfg = Settings(
            environment="production",
            service_domain=verify_api,
            database_url="sqlite+aiosqlite:///:memory:",
            jwt_secret_key=strong_secret,
            jwt_signing_algorithm="RS256",
            jwt_public_key_pem=pub_pem,
            jwt_accept_legacy_hs256=False,
        )
        assert ok_cfg.jwt_accept_legacy_hs256 is False

    # 4. roadmap-worker boots in production without user JWT keys
    worker_cfg = Settings(
        environment="production",
        service_domain="roadmap-worker",
        database_url="sqlite+aiosqlite:///:memory:",
        jwt_secret_key=strong_secret,
        jwt_signing_algorithm="RS256",
    )
    assert worker_cfg.service_domain == "roadmap-worker"

    # 5. Contradictory HS256 signing + jwt_accept_legacy_hs256=False fails closed
    with pytest.raises(ValueError, match="jwt_accept_legacy_hs256"):
        Settings(
            environment="production",
            service_domain="auth",
            database_url="sqlite+aiosqlite:///:memory:",
            jwt_secret_key=strong_secret,
            jwt_signing_algorithm="HS256",
            jwt_accept_legacy_hs256=False,
        )

    # 6. Runtime validate_jwt_configuration + HS256 cutover rejection
    clear_jwt_caches()
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "service_domain", "learning")
    monkeypatch.setattr(settings, "jwt_private_key_pem", priv_pem)
    monkeypatch.setattr(settings, "jwt_public_key_pem", pub_pem)
    with pytest.raises(RuntimeError, match="must not hold"):
        validate_jwt_configuration(require_signing_key=False)

    monkeypatch.setattr(settings, "jwt_private_key_pem", None)
    validate_jwt_configuration(require_signing_key=False)

    hs_token = jwt.encode(
        {
            "sub": "u-hs",
            "type": "access",
            "iss": settings.jwt_issuer,
            "aud": settings.jwt_audience,
            "exp": int((datetime.now(timezone.utc) + timedelta(minutes=10)).timestamp()),
        },
        settings.jwt_secret_key,
        algorithm="HS256",
    )
    monkeypatch.setattr(settings, "jwt_accept_legacy_hs256", False)
    assert decode_access_token(hs_token) is None

    # RS256 token signed by auth private key still verifies with verify-only public key
    rs_token = jwt.encode(
        {
            "sub": "u-rs",
            "email": "u@example.com",
            "role": "user",
            "type": "access",
            "iss": settings.jwt_issuer,
            "aud": settings.jwt_audience,
            "exp": int((datetime.now(timezone.utc) + timedelta(minutes=10)).timestamp()),
        },
        priv_pem,
        algorithm="RS256",
        headers={"kid": "edunova-key-1"},
    )
    decoded = decode_access_token(rs_token)
    assert decoded is not None and decoded["sub"] == "u-rs"


@pytest.mark.asyncio
async def test_cloud_run_origin_auth_oidc_and_origin_verify(tmp_path, monkeypatch):
    learn_eng, learn_factory = await _make_domain_factory(tmp_path, "origin", LearningBase)

    async def _override_learn_db():
        async with learn_factory() as s:
            yield s

    learning_app.dependency_overrides[get_learning_db] = _override_learn_db
    prev_verifier = get_oidc_token_verifier()
    try:
        # Mode 1: origin_verify header
        monkeypatch.setattr(settings, "cloud_run_origin_auth_mode", "origin_verify")
        monkeypatch.setattr(settings, "origin_verify_secret", "edge-origin-secret-v1")
        monkeypatch.setattr(settings, "internal_service_token", "internal-svc-secret")

        async with AsyncClient(transport=ASGITransport(app=learning_app), base_url="http://learning") as c:
            denied = await c.get("/api/v1/courses")
            assert denied.status_code == 403
            assert denied.json()["code"] == "ORIGIN_AUTH_REQUIRED"

            wrong = await c.get("/api/v1/courses", headers={"X-Origin-Verify": "wrong"})
            assert wrong.status_code == 403

            ok_courses = await c.get("/api/v1/courses", headers={"X-Origin-Verify": "edge-origin-secret-v1"})
            assert ok_courses.status_code == 200

            # Health probe stays exempt
            ok_live = await c.get("/api/v1/health/live")
            assert ok_live.status_code == 200

            # /internal/v1/* stays protected by require_internal_service_auth (not blocked by origin_verify)
            unauth_internal = await c.get("/internal/v1/courses/missing-course")
            assert unauth_internal.status_code == 403
            auth_internal = await c.get(
                "/internal/v1/courses/missing-course",
                headers={"X-Internal-Service-Token": "internal-svc-secret"},
            )
            assert auth_internal.status_code == 404

        # Mode 2: Google OIDC X-Serverless-Authorization while keeping user JWT in Authorization
        oidc_priv, oidc_pub = _gen_rsa_pem_pair()
        expected_aud = "https://learning-service.run.app"

        def _local_oidc_verify(tok: str):
            try:
                return jwt.decode(
                    tok,
                    oidc_pub,
                    algorithms=["RS256"],
                    audience=expected_aud,
                    issuer="https://accounts.google.com",
                    options={"require": ["exp", "iss", "aud"]},
                )
            except jwt.PyJWTError:
                return None

        register_oidc_token_verifier(_local_oidc_verify)
        monkeypatch.setattr(settings, "cloud_run_origin_auth_mode", "oidc")
        monkeypatch.setattr(settings, "cloud_run_oidc_audience", expected_aud)

        valid_oidc = jwt.encode(
            {
                "iss": "https://accounts.google.com",
                "aud": expected_aud,
                "email": "cf-worker@edunova.iam.gserviceaccount.com",
                "exp": int((datetime.now(timezone.utc) + timedelta(minutes=5)).timestamp()),
            },
            oidc_priv,
            algorithm="RS256",
        )
        wrong_aud_oidc = jwt.encode(
            {
                "iss": "https://accounts.google.com",
                "aud": "https://wrong.run.app",
                "exp": int((datetime.now(timezone.utc) + timedelta(minutes=5)).timestamp()),
            },
            oidc_priv,
            algorithm="RS256",
        )
        user_jwt = create_access_token("oidc-user-1", "oidc@example.com")
        async with learn_factory() as s:
            s.add(
                UserProfile(
                    user_id="oidc-user-1",
                    full_name="OIDC Learner",
                    email="oidc@example.com",
                    level="Beginner",
                    education_mode="general",
                    preferred_language="en",
                    context_version=1,
                    account_status="active",
                )
            )
            await s.commit()

        async with AsyncClient(transport=ASGITransport(app=learning_app), base_url="http://learning") as c:
            missing_hdr = await c.get(
                "/api/v1/profile",
                headers={"Authorization": f"Bearer {user_jwt}"},
            )
            assert missing_hdr.status_code == 403

            bad_aud = await c.get(
                "/api/v1/profile",
                headers={
                    "Authorization": f"Bearer {user_jwt}",
                    "X-Serverless-Authorization": f"Bearer {wrong_aud_oidc}",
                },
            )
            assert bad_aud.status_code == 403

            ok_prof = await c.get(
                "/api/v1/profile",
                headers={
                    "Authorization": f"Bearer {user_jwt}",
                    "X-Serverless-Authorization": f"Bearer {valid_oidc}",
                },
            )
            assert ok_prof.status_code == 200
            assert ok_prof.json()["email"] == "oidc@example.com"
    finally:
        register_oidc_token_verifier(prev_verifier)
        learning_app.dependency_overrides.clear()
        await learn_eng.dispose()


@pytest.mark.asyncio
async def test_cloud_tasks_rest_dispatch_nonblocking_generate_and_sweep(tmp_path, monkeypatch):
    rm_eng, rm_factory = await _make_domain_factory(tmp_path, "cloudtasks_rm", RoadmapBase)
    auth_eng, auth_factory = await _make_domain_factory(tmp_path, "cloudtasks_auth", AuthBase)
    ai_eng, ai_factory = await _make_domain_factory(tmp_path, "cloudtasks_ai", AIBase)

    async def _override_rm_db():
        async with rm_factory() as s:
            yield s

    roadmap_app.dependency_overrides[get_roadmap_db] = _override_rm_db
    roadmap_worker_app.dependency_overrides[get_roadmap_db] = _override_rm_db
    captured_tasks: List[Dict[str, Any]] = []
    real_client = httpx.AsyncClient

    class _FakeCloudTasksHttpClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url: str, **kwargs):
            if url.endswith("/tasks") and "cloudtasks.googleapis.com" in url:
                captured_tasks.append({"url": url, "headers": dict(kwargs.get("headers") or {}), "json": kwargs.get("json")})
                resp = httpx.Response(200, json={"name": f"{url}/task-{len(captured_tasks)}"})
                resp._request = httpx.Request("POST", url)
                return resp
            if url.startswith("http://worker-internal.local/internal/v1/worker/roadmap-jobs/execute"):
                raise AssertionError("POST /generate must enqueue Cloud Task, not block on direct /execute!")
            raise AssertionError(f"Unexpected HTTP call in Cloud Tasks mode: {url}")

    prev_token_provider = get_cloud_tasks_token_provider()
    try:
        register_cloud_tasks_token_provider(lambda: "gcp-oauth-test-token")
        monkeypatch.setattr(settings, "internal_service_token", "phase7-internal-secret")
        monkeypatch.setattr(settings, "roadmap_worker_internal_url", "http://worker-internal.local")
        monkeypatch.setattr(settings, "learning_service_internal_url", "http://learning-internal.local")
        monkeypatch.setattr(settings, "ai_service_internal_url", "http://ai-internal.local")
        monkeypatch.setattr(settings, "outbox_dispatch_mode", "cloud_tasks")
        monkeypatch.setattr(settings, "cloud_tasks_enabled", True)
        monkeypatch.setattr(
            settings,
            "cloud_tasks_queue_path",
            "projects/edunova-prod/locations/us-central1/queues/edunova-roadmap",
        )
        monkeypatch.setattr(
            settings,
            "cloud_tasks_service_account_email",
            "worker-invoker@edunova-prod.iam.gserviceaccount.com",
        )
        monkeypatch.setattr("app.services.roadmap_worker_dispatcher.httpx.AsyncClient", _FakeCloudTasksHttpClient)
        monkeypatch.setattr("app.core.outbox.httpx.AsyncClient", _FakeCloudTasksHttpClient)

        user_id = "ct-user-1"
        user_jwt = create_access_token(user_id, "ct@example.com")
        sess_id = str(uuid.uuid4())
        async with rm_factory() as s:
            s.add(
                RoadmapAssessmentSession(
                    id=sess_id,
                    user_id=user_id,
                    domain="Python",
                    goal="Master FastAPI Cloud Run",
                    target_level="Beginner",
                    weekly_hours=6.0,
                    state="READY_FOR_GENERATION",
                    collected_profile={},
                    messages=[],
                )
            )
            await s.commit()

        with (
            patch(
                "app.services.personalized_roadmap_service.fetch_learning_context",
                AsyncMock(return_value={"user_id": user_id, "target_domain": "Python", "stated_level": "Beginner"}),
            ),
            patch(
                "app.services.personalized_roadmap_service.fetch_ai_memories_summary",
                AsyncMock(return_value=None),
            ),
            patch("app.services.roadmap_event_consumer.ensure_roadmap_account_active", AsyncMock()),
        ):
            async with real_client(transport=ASGITransport(app=roadmap_app), base_url="http://roadmap") as rc:
                gen_resp = await rc.post(
                    f"/api/v1/roadmaps/personalized/session/{sess_id}/generate",
                    headers={"Authorization": f"Bearer {user_jwt}"},
                    json={"idempotencyKey": "ct-gen-1"},
                )
        assert gen_resp.status_code == 202
        job_id = gen_resp.json()["jobId"]
        assert len(captured_tasks) == 1

        ct_req = captured_tasks[0]
        assert ct_req["url"] == "https://cloudtasks.googleapis.com/v2/projects/edunova-prod/locations/us-central1/queues/edunova-roadmap/tasks"
        assert ct_req["headers"]["Authorization"] == "Bearer gcp-oauth-test-token"
        http_task = ct_req["json"]["task"]["httpRequest"]
        assert http_task["url"] == "http://worker-internal.local/internal/v1/worker/roadmap-jobs/execute"
        assert http_task["headers"]["X-Internal-Service-Token"] == "phase7-internal-secret"
        assert http_task["oidcToken"]["serviceAccountEmail"] == "worker-invoker@edunova-prod.iam.gserviceaccount.com"
        decoded_body = json.loads(base64.b64decode(http_task["body"]).decode("utf-8"))
        assert decoded_body == {"job_id": job_id}

        # Job remains QUEUED until worker processes the delivered Cloud Task payload
        async with rm_factory() as check_db:
            queued_job = await check_db.get(RoadmapGenerationJob, job_id)
            assert queued_job is not None and queued_job.status == "QUEUED"

        # Verify sweep(dispatch_only=True) enqueues Cloud Tasks instead of blocking serially
        async with real_client(transport=ASGITransport(app=roadmap_worker_app), base_url="http://worker") as wc:
            sweep_resp = await wc.post(
                "/internal/v1/worker/roadmap-jobs/sweep",
                json={"limit": 5, "dispatch_only": True},
                headers={"X-Internal-Service-Token": "phase7-internal-secret"},
            )
            assert sweep_resp.status_code == 200
            assert sweep_resp.json()["dispatch_mode"] == "cloud_tasks"
            assert sweep_resp.json()["triggered_job_ids"] == [job_id]
            assert len(captured_tasks) == 2

            # Now simulate Cloud Tasks delivering the task to roadmap_worker_api /execute
            monkeypatch.setattr(settings, "ai_service_internal_url", None)
            exec_resp = await wc.post(
                "/internal/v1/worker/roadmap-jobs/execute",
                json=decoded_body,
                headers=http_task["headers"],
            )
            assert exec_resp.status_code == 200
            assert exec_resp.json()["status"] == "COMPLETED"

        # Also test HTTP 409 deduplication + core/outbox.py Cloud Tasks delivery
        class _DedupClient:
            async def post(self, url: str, **kwargs):
                resp = httpx.Response(409, json={"error": {"status": "ALREADY_EXISTS"}})
                resp._request = httpx.Request("POST", url)
                return resp

        dedup = await enqueue_cloud_tasks_http_task(
            queue_path="projects/p/locations/us/queues/q",
            target_url="http://ai-internal.local/internal/v1/events/deliver",
            payload={"hello": "world"},
            task_id="outbox-ai-123",
            http_client=_DedupClient(),  # type: ignore[arg-type]
        )
        assert dedup["deduplicated"] is True

        # Verify auth outbox in cloud_tasks mode enqueues Cloud Tasks for learning & ai
        async with auth_factory() as a_db:
            await AuthService(a_db).register(
                type(
                    "Reg",
                    (),
                    {
                        "full_name": "CT Learner",
                        "email": "ct-outbox@example.com",
                        "mobile": None,
                        "password": "StrongPassword!123",
                    },
                )()
            )
        assert any(
            t["json"]["task"]["httpRequest"]["url"] == "http://learning-internal.local/internal/v1/events/deliver"
            for t in captured_tasks
        )
    finally:
        register_cloud_tasks_token_provider(prev_token_provider)
        roadmap_app.dependency_overrides.clear()
        roadmap_worker_app.dependency_overrides.clear()
        await rm_eng.dispose()
        await auth_eng.dispose()
        await ai_eng.dispose()


def test_container_packaging_and_artifact_isolation():
    dockerfile_text = (BACKEND_DIR / "Dockerfile").read_text(encoding="utf-8")
    dockerignore_text = (BACKEND_DIR / ".dockerignore").read_text(encoding="utf-8")
    compose_services = yaml.safe_load(
        (REPO_ROOT / "infra" / "docker" / "docker-compose.services.yml").read_text(encoding="utf-8")
    )

    for forbidden_line in ("DB_POOL_SIZE=2", "DB_MAX_OVERFLOW=1", "DB_STATEMENT_CACHE_SIZE=0", "OUTBOX_SWEEP_INTERVAL_MINUTES=15"):
        assert forbidden_line in dockerfile_text

    for svc_target in ("auth-api", "learning-api", "roadmap-api", "roadmap-worker", "ai-api"):
        assert f"AS {svc_target}" in dockerfile_text
        assert svc_target in compose_services["services"]
        env_cfg = compose_services["services"][svc_target]["environment"]
        assert env_cfg["DB_POOL_SIZE"] == "2"
        assert env_cfg["DB_MAX_OVERFLOW"] == "1"
        assert env_cfg["DB_STATEMENT_CACHE_SIZE"] == "0"
        assert int(env_cfg["OUTBOX_SWEEP_INTERVAL_MINUTES"]) >= 15

    # Only ai-api stage copies E5 artifacts; non-AI stages inherit shared slim dependency layers without models/
    import re as _re

    stage_pairs = _re.findall(
        r"(?ms)^FROM\s+(\S+)\s+AS\s+([a-z0-9-]+)\b(.*?)(?=^FROM\s|\Z)",
        dockerfile_text,
    )
    stage_parents = {name: parent for parent, name, _body in stage_pairs}
    stage_map = {name: body for _parent, name, body in stage_pairs}
    for svc_target in ("auth-api", "learning-api", "roadmap-api", "roadmap-worker", "ai-api"):
        assert svc_target in stage_map
    assert stage_parents["auth-api"] in {"base", "runtime-common"}
    assert stage_parents["learning-api"] in {"base", "runtime-common"}
    assert stage_parents["roadmap-api"] in {"base", "runtime-roadmap"}
    assert stage_parents["roadmap-worker"] in {"base", "runtime-roadmap"}
    assert "models/e5_small_quantized" in stage_map["ai-api"]
    for non_ai in ("runtime-common", "runtime-roadmap", "auth-api", "learning-api", "roadmap-api", "roadmap-worker"):
        if non_ai in stage_map:
            assert "e5_small_quantized" not in stage_map[non_ai]
            assert "gguf" not in stage_map[non_ai].lower()

    assert "*.gguf" in dockerignore_text
    assert "llama.cpp/" in dockerignore_text
    assert "models/*" in dockerignore_text

    auth_reqs = (BACKEND_DIR / "requirements" / "auth.txt").read_text(encoding="utf-8")
    learning_reqs = (BACKEND_DIR / "requirements" / "learning.txt").read_text(encoding="utf-8")
    roadmap_reqs = (BACKEND_DIR / "requirements" / "roadmap.txt").read_text(encoding="utf-8")
    ai_reqs = (BACKEND_DIR / "requirements" / "ai.txt").read_text(encoding="utf-8")
    common_reqs = (BACKEND_DIR / "requirements" / "common.txt").read_text(encoding="utf-8")

    for non_ai_req in (common_reqs, auth_reqs, learning_reqs, roadmap_reqs):
        assert "onnxruntime" not in non_ai_req
        assert "tokenizers" not in non_ai_req
        assert "langchain-openai" not in non_ai_req
    assert "onnxruntime" in ai_reqs and "tokenizers" in ai_reqs


def test_non_ai_entrypoints_do_not_eager_import_ai_packages():
    import app.graphs as graphs_pkg

    assert callable(graphs_pkg.run_learning_graph)
    for entrypoint_mod in ("auth_api", "learning_api", "roadmap_api", "roadmap_worker_api"):
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    f"import importlib, sys; importlib.import_module('app.services_entrypoints.{entrypoint_mod}'); "
                    "bad = [m for m in ('app.ai', 'langchain_openai', 'openai', 'tiktoken', 'onnxruntime', 'tokenizers') if m in sys.modules]; "
                    "assert not bad, f'Unexpected AI modules imported: {bad}'"
                ),
            ],
            cwd=str(BACKEND_DIR),
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"{entrypoint_mod} failed isolation check: {proc.stderr or proc.stdout}"

    from app.graphs.chat_graph import chat_graph as mod_chat_graph
    from app.graphs import chat_graph as pkg_chat_graph

    assert pkg_chat_graph is mod_chat_graph and hasattr(pkg_chat_graph, "ainvoke")


def test_neon_asyncpg_url_normalization_strips_libpq_only_params():
    normalized = Settings._normalize_async_database_url(
        "postgresql://user:p@ss@ep-pooler.ap-southeast-1.aws.neon.tech/neondb?sslmode=require&channel_binding=require"
    )
    assert normalized.startswith("postgresql+asyncpg://user:p%40ss@ep-pooler.ap-southeast-1.aws.neon.tech/neondb?")
    assert "channel_binding=" not in normalized
    assert "sslmode=" not in normalized
    assert "ssl=require" in normalized


@pytest.mark.asyncio
async def test_five_services_e2e_without_core_api_sqlite(tmp_path, monkeypatch):
    await dispose_all_domain_engines()
    auth_eng, auth_factory = await _make_domain_factory(tmp_path, "e2e_auth", AuthBase)
    learn_eng, learn_factory = await _make_domain_factory(tmp_path, "e2e_learn", LearningBase)
    ai_eng, ai_factory = await _make_domain_factory(tmp_path, "e2e_ai", AIBase)
    rm_eng, rm_factory = await _make_domain_factory(tmp_path, "e2e_rm", RoadmapBase)

    priv1, pub1 = _gen_rsa_pem_pair()
    priv2, pub2 = _gen_rsa_pem_pair()
    jwks_doc: Dict[str, Any] = {"keys": []}
    jwks_server, jwks_url = _start_jwks_http_server(lambda: jwks_doc)

    real_client = httpx.AsyncClient
    app_router_map = {
        "http://auth-internal.local": auth_app,
        "http://learning-internal.local": learning_app,
        "http://ai-internal.local": ai_app,
        "http://roadmap-internal.local": roadmap_app,
        "http://worker-internal.local": roadmap_worker_app,
    }

    class _FiveServiceHttpClient:
        def __init__(self, *args, **kwargs):
            self._timeout = kwargs.get("timeout", 10.0)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def request(self, method: str, url: str, **kwargs):
            for base, target_app in app_router_map.items():
                if url.startswith(base):
                    path = url[len(base) :]
                    async with real_client(
                        transport=ASGITransport(app=target_app),
                        base_url=base,
                        timeout=self._timeout,
                    ) as c:
                        return await c.request(method, path, **kwargs)
            raise AssertionError(f"Unrouted 5-service URL: {method} {url}")

        async def get(self, url: str, **kwargs):
            return await self.request("GET", url, **kwargs)

        async def post(self, url: str, **kwargs):
            return await self.request("POST", url, **kwargs)

    blueprint = _sample_canonical_blueprint()
    try:
        clear_jwt_caches()
        monkeypatch.setattr(
            settings,
            "auth_database_url",
            f"sqlite+aiosqlite:///{(tmp_path / 'e2e_auth.db').as_posix()}",
        )
        monkeypatch.setattr(
            settings,
            "learning_database_url",
            f"sqlite+aiosqlite:///{(tmp_path / 'e2e_learn.db').as_posix()}",
        )
        monkeypatch.setattr(
            settings,
            "ai_database_url",
            f"sqlite+aiosqlite:///{(tmp_path / 'e2e_ai.db').as_posix()}",
        )
        monkeypatch.setattr(
            settings,
            "roadmap_database_url",
            f"sqlite+aiosqlite:///{(tmp_path / 'e2e_rm.db').as_posix()}",
        )
        monkeypatch.setattr(settings, "internal_service_token", "phase7-five-svc-secret")
        monkeypatch.setattr(settings, "jwt_signing_algorithm", "RS256")
        monkeypatch.setattr(settings, "jwt_key_id", "key-v1")
        monkeypatch.setattr(settings, "jwt_private_key_pem", priv1)
        monkeypatch.setattr(settings, "jwt_public_key_pem", None)
        monkeypatch.setattr(settings, "jwt_additional_public_keys_json", None)
        monkeypatch.setattr(settings, "jwt_jwks_url", None)
        monkeypatch.setattr(settings, "jwt_jwks_cooldown_seconds", 0.0)
        monkeypatch.setattr(settings, "jwt_accept_legacy_hs256", False)
        monkeypatch.setattr(settings, "learning_service_internal_url", "http://learning-internal.local")
        monkeypatch.setattr(settings, "ai_service_internal_url", "http://ai-internal.local")
        monkeypatch.setattr(settings, "roadmap_service_internal_url", "http://roadmap-internal.local")
        monkeypatch.setattr(settings, "roadmap_worker_internal_url", "http://worker-internal.local")
        monkeypatch.setattr(settings, "outbox_dispatch_mode", "http")
        monkeypatch.setattr(settings, "outbox_inline_dispatch", False)

        monkeypatch.setattr("app.core.outbox.httpx.AsyncClient", _FiveServiceHttpClient)
        monkeypatch.setattr("app.services.learner_context_resolver.httpx.AsyncClient", _FiveServiceHttpClient)
        monkeypatch.setattr("app.services.roadmap_internal_clients.httpx.AsyncClient", _FiveServiceHttpClient)
        monkeypatch.setattr("app.services.roadmap_worker_dispatcher.httpx.AsyncClient", _FiveServiceHttpClient)

        internal_headers = {"X-Internal-Service-Token": "phase7-five-svc-secret"}

        # 1. Register user on auth_app -> publish JWKS -> verify /auth/me is identity-only
        async with real_client(transport=ASGITransport(app=auth_app), base_url="http://auth") as ac:
            reg = await ac.post(
                "/api/v1/auth/register",
                json={
                    "full_name": "Five Service Learner",
                    "email": "five.svc@example.com",
                    "password": "StrongPassword!123",
                },
            )
            assert reg.status_code == 201
            token_v1 = reg.json()["accessToken"]
            jwks_resp = await ac.get("/.well-known/jwks.json")
            assert jwks_resp.status_code == 200
            jwks_doc["keys"] = jwks_resp.json()["keys"]

            me = await ac.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token_v1}"})
            assert me.status_code == 200
            me_json = me.json()
            user_id = me_json["id"]
            assert me_json["fullName"] == "Five Service Learner"
            assert "education_mode" not in me_json

        # Switch process verifier settings to JWKS-only (simulating non-auth verify-only services!)
        monkeypatch.setattr(settings, "jwt_private_key_pem", None)
        monkeypatch.setattr(settings, "jwt_jwks_url", jwks_url)
        clear_jwt_caches()

        # 2. Before outbox delivery, GET /api/v1/profile -> 202 PROFILE_PROVISIONING
        async with real_client(transport=ASGITransport(app=learning_app), base_url="http://learning") as lc:
            prof_202 = await lc.get("/api/v1/profile", headers={"Authorization": f"Bearer {token_v1}"})
            assert prof_202.status_code == 202
            assert prof_202.json()["code"] == "PROFILE_PROVISIONING"

        # 3. Sweep auth + learning outboxes via HTTP -> 200 profile hydration
        async with real_client(transport=ASGITransport(app=auth_app), base_url="http://auth") as ac:
            sw_auth = await ac.post("/internal/v1/outbox/sweep", json={"domain": "auth"}, headers=internal_headers)
            assert sw_auth.status_code == 200 and sw_auth.json()["published"] == 1

        async with real_client(transport=ASGITransport(app=learning_app), base_url="http://learning") as lc:
            prof_200 = await lc.get("/api/v1/profile", headers={"Authorization": f"Bearer {token_v1}"})
            assert prof_200.status_code == 200
            sw_learn = await lc.post("/internal/v1/outbox/sweep", json={"domain": "learning"}, headers=internal_headers)
            assert sw_learn.status_code == 200 and sw_learn.json()["published"] >= 1

        # 4. Key rotation (auth signs key-v2, JWKS serves key-v1 + key-v2; HS256 rejected)
        monkeypatch.setattr(settings, "jwt_private_key_pem", priv2)
        monkeypatch.setattr(settings, "jwt_key_id", "key-v2")
        async with real_client(transport=ASGITransport(app=auth_app), base_url="http://auth") as ac:
            monkeypatch.setattr(
                settings,
                "jwt_additional_public_keys_json",
                json.dumps([{"kid": "key-v1", "public_key_pem": pub1, "alg": "RS256"}]),
            )
            rotated_jwks = (await ac.get("/.well-known/jwks.json")).json()
            assert {k["kid"] for k in rotated_jwks["keys"]} == {"key-v1", "key-v2"}
            jwks_doc["keys"] = rotated_jwks["keys"]

        token_v2 = create_access_token(user_id, "five.svc@example.com", key_id="key-v2")
        monkeypatch.setattr(settings, "jwt_private_key_pem", None)
        monkeypatch.setattr(settings, "jwt_additional_public_keys_json", None)

        hs_bad = jwt.encode(
            {"sub": user_id, "type": "access", "exp": int((datetime.now(timezone.utc) + timedelta(minutes=5)).timestamp())},
            settings.jwt_secret_key,
            algorithm="HS256",
        )
        async with real_client(transport=ASGITransport(app=learning_app), base_url="http://learning") as lc:
            assert (await lc.get("/api/v1/profile", headers={"Authorization": f"Bearer {hs_bad}"})).status_code == 401
            assert (await lc.get("/api/v1/profile", headers={"Authorization": f"Bearer {token_v2}"})).status_code == 200

            # 5. Update profile to CBSE Class 10 Science & deliver LEARNER_PROFILE_UPDATED -> ai_api
            upd = await lc.put(
                "/api/v1/profile",
                headers={"Authorization": f"Bearer {token_v2}"},
                json={
                    "full_name": "Five Service Learner",
                    "email": "five.svc@example.com",
                    "level": "Beginner",
                    "education_mode": "school",
                    "board": "CBSE",
                    "class_grade": "10",
                    "subject": "Science",
                    "preferred_language": "en",
                },
            )
            assert upd.status_code == 200, upd.text
            sw_l2 = await lc.post("/internal/v1/outbox/sweep", json={"domain": "learning"}, headers=internal_headers)
            assert sw_l2.json()["published"] >= 1

        async with ai_factory() as ai_db:
            doc10 = SyllabusDocument(
                id="doc-p7-10",
                title="CBSE Class 10 Science Curriculum 2026-27",
                board="CBSE",
                class_grade="10",
                subject="Science",
                language="en",
                source_url="https://cbseacademic.nic.in/curriculum_2026/sec_science.pdf",
                corpus_version="1.0",
                ingestion_status="completed",
                chunk_count=1,
            )
            doc12 = SyllabusDocument(
                id="doc-p7-12",
                title="CBSE Class 12 Physics Curriculum 2026-27",
                board="CBSE",
                class_grade="12",
                subject="Physics",
                language="en",
                source_url="https://cbseacademic.nic.in/curriculum_2026/sr_physics.pdf",
                corpus_version="1.0",
                ingestion_status="completed",
                chunk_count=1,
            )
            c10 = SyllabusChunk(
                id="chunk-p7-10",
                document_id=doc10.id,
                board="CBSE",
                class_grade="10",
                subject="Science",
                chapter="Chapter 1",
                content="Official CBSE Class 10 Science content.",
                content_hash="hash-p7-10",
                corpus_version="1.0",
            )
            c12 = SyllabusChunk(
                id="chunk-p7-12",
                document_id=doc12.id,
                board="CBSE",
                class_grade="12",
                subject="Physics",
                chapter="Chapter 1",
                content="Official CBSE Class 12 Physics content.",
                content_hash="hash-p7-12",
                corpus_version="1.0",
            )
            ai_db.add_all([doc10, doc12, c10, c12])
            await ai_db.commit()

        async with real_client(transport=ASGITransport(app=ai_app), base_url="http://ai") as aic:
            ok_pack = await aic.get(
                "/api/v1/syllabus/packs",
                headers={"Authorization": f"Bearer {token_v2}"},
            )
            assert ok_pack.status_code == 200

            ok_manifest = await aic.get(
                "/api/v1/syllabus/packs/cbse-10-science/manifest",
                headers={"Authorization": f"Bearer {token_v2}"},
            )
            assert ok_manifest.status_code == 200

            denied_pack = await aic.get(
                "/api/v1/syllabus/packs/cbse-12-physics/manifest",
                headers={"Authorization": f"Bearer {token_v2}"},
            )
            assert denied_pack.status_code == 403

        # 6. Async roadmap generation across roadmap_api -> roadmap_worker_api <-> ai_api
        async with real_client(transport=ASGITransport(app=roadmap_app), base_url="http://roadmap") as rc:
            st = await rc.post(
                "/api/v1/roadmaps/personalized/start",
                headers={"Authorization": f"Bearer {token_v2}"},
                json={"domain": "Python", "goal": "Master FastAPI", "level": "Beginner", "weekly_hours": 6.0},
            )
            assert st.status_code in (200, 201)
            sess_id = st.json()["id"]

        async with rm_factory() as rm_db:
            s_row = await rm_db.get(RoadmapAssessmentSession, sess_id)
            assert s_row is not None
            s_row.state = "READY_FOR_GENERATION"
            await rm_db.commit()

        monkeypatch.setattr(settings, "outbox_inline_dispatch", True)
        with patch(
            "app.services.ai_curriculum_service.AICurriculumService.compose_full_curriculum",
            AsyncMock(return_value={"blueprint": blueprint, "enriched": True}),
        ):
            async with real_client(transport=ASGITransport(app=roadmap_app), base_url="http://roadmap") as rc:
                gen = await rc.post(
                    f"/api/v1/roadmaps/personalized/session/{sess_id}/generate",
                    headers={"Authorization": f"Bearer {token_v2}"},
                    json={"idempotencyKey": f"five-svc-{sess_id}"},
                )
                assert gen.status_code == 202
                job_id = gen.json()["jobId"]

            await drain_ai_generation_tasks()

            async with real_client(transport=ASGITransport(app=roadmap_app), base_url="http://roadmap") as rc:
                job_status = await rc.get(
                    f"/api/v1/roadmaps/personalized/jobs/{job_id}",
                    headers={"Authorization": f"Bearer {token_v2}"},
                )
                assert job_status.status_code == 200
                assert job_status.json()["status"] == "COMPLETED"
                assert job_status.json()["roadmapId"] is not None

        # Seed AI conversation/memory then trigger disable & delete propagation across all services
        async with ai_factory() as ai_db:
            conv = Conversation(id=str(uuid.uuid4()), user_id=user_id, title="Delete Me")
            ai_db.add(conv)
            ai_db.add(
                UserMemory(
                    id=str(uuid.uuid4()),
                    user_id=user_id,
                    category="GOAL",
                    content="Target memory",
                )
            )
            await ai_db.commit()

        async with auth_factory() as auth_db:
            await AuthService(auth_db).disable_user(user_id, reason="phase7_test")
            await AuthService(auth_db).delete_user(user_id)

        async with real_client(transport=ASGITransport(app=learning_app), base_url="http://learning") as lc:
            prof_gone = await lc.get("/api/v1/profile", headers={"Authorization": f"Bearer {token_v2}"})
            assert prof_gone.status_code in (403, 404)

        async with real_client(transport=ASGITransport(app=ai_app), base_url="http://ai") as aic:
            ai_disabled = await aic.get(
                "/api/v1/syllabus/packs",
                headers={"Authorization": f"Bearer {token_v2}"},
            )
            assert ai_disabled.status_code == 403

        async with ai_factory() as ai_db:
            assert (await ai_db.scalar(select(func.count()).select_from(Conversation).where(Conversation.user_id == user_id))) == 0
            assert (await ai_db.scalar(select(func.count()).select_from(UserMemory).where(UserMemory.user_id == user_id))) == 0
            assert (await ai_db.scalar(select(func.count()).select_from(AIGenerationJob).where(AIGenerationJob.requester_user_id == user_id))) == 0

        async with rm_factory() as rm_db:
            assert (await rm_db.scalar(select(func.count()).select_from(RoadmapGenerationJob).where(RoadmapGenerationJob.user_id == user_id))) == 0
            assert (await rm_db.scalar(select(func.count()).select_from(RoadmapAssessmentSession).where(RoadmapAssessmentSession.user_id == user_id))) == 0
            assert (await rm_db.scalar(select(func.count()).select_from(Roadmap).where(Roadmap.user_id == user_id, Roadmap.is_system == False))) == 0  # noqa: E712
    finally:
        clear_jwt_caches()
        jwks_server.shutdown()
        jwks_server.server_close()
        await dispose_all_domain_engines()
        for eng in (auth_eng, learn_eng, ai_eng, rm_eng):
            await eng.dispose()


def test_stack_b_render_blueprint_and_cloudflare_gateway_rules(tmp_path):
    render_doc = yaml.safe_load((REPO_ROOT / "render.yaml").read_text(encoding="utf-8"))
    services = render_doc["services"]
    assert len(services) == 5
    by_name = {svc["name"]: svc for svc in services}
    expected_specs = {
        "edunova-auth-api": ("auth", "auth_api:app", "AUTH_DATABASE_URL", "./Dockerfile.auth"),
        "edunova-learning-api": ("learning", "learning_api:app", "LEARNING_DATABASE_URL", "./Dockerfile.learning"),
        "edunova-ai-api": ("ai", "ai_api:app", "AI_DATABASE_URL", "./Dockerfile"),
        "edunova-roadmap-api": ("roadmap", "roadmap_api:app", "ROADMAP_DATABASE_URL", "./Dockerfile.roadmap"),
        "edunova-roadmap-worker": ("roadmap-worker", "roadmap_worker_api:app", "ROADMAP_DATABASE_URL", "./Dockerfile.roadmap-worker"),
    }
    assert set(by_name.keys()) == set(expected_specs.keys())

    for svc_name, (dom, app_target, domain_db_key, expected_dockerfile) in expected_specs.items():
        svc = by_name[svc_name]
        assert svc["type"] == "web"
        assert svc["runtime"] == "docker"
        assert svc["plan"] == "free"
        assert svc["rootDir"] == "backend"
        assert svc["dockerfilePath"] == expected_dockerfile
        assert (BACKEND_DIR / expected_dockerfile.lstrip("./")).exists()
        assert app_target in svc["dockerCommand"]
        assert svc["healthCheckPath"] == "/api/v1/health/ready"

        env_entries = svc["envVars"]
        env_keys = [e["key"] for e in env_entries]
        assert len(env_keys) == len(set(env_keys)), f"Duplicate env keys in {svc_name}: {env_keys}"
        env_map = {e["key"]: e for e in env_entries}

        assert env_map["SERVICE_DOMAIN"]["value"] == dom
        assert env_map["DB_POOL_SIZE"]["value"] == "2"
        assert env_map["DB_MAX_OVERFLOW"]["value"] == "1"
        assert env_map["DB_STATEMENT_CACHE_SIZE"]["value"] == "0"
        assert env_map["CLOUD_RUN_ORIGIN_AUTH_MODE"]["value"] == "origin_verify"
        assert env_map["ROADMAP_WORKER_ASYNC_EXECUTE"]["value"] == "true"
        assert env_map["OUTBOX_DISPATCH_MODE"]["value"] == "http"
        assert int(env_map["INTERNAL_HTTP_TIMEOUT_SECONDS"]["value"]) >= 65
        assert domain_db_key in env_map

        if expected_dockerfile != "./Dockerfile":
            thin_df = (BACKEND_DIR / expected_dockerfile.lstrip("./")).read_text(encoding="utf-8")
            assert "e5_small_quantized" not in thin_df
            assert "requirements/ai.txt" not in thin_df
            assert app_target in thin_df

        # Isolated secrets & DB URLs per service
        if dom != "auth":
            assert "JWT_PRIVATE_KEY_PEM" not in env_map
            assert "AUTH_DATABASE_URL" not in env_map
        else:
            assert "JWT_PRIVATE_KEY_PEM" in env_map
        if dom != "ai":
            assert "OPENROUTER_API_KEY" not in env_map
            assert "AI_DATABASE_URL" not in env_map
        else:
            assert "OPENROUTER_API_KEY" in env_map
        if dom != "learning":
            assert "LEARNING_DATABASE_URL" not in env_map
        if dom not in {"roadmap", "roadmap-worker"}:
            assert "ROADMAP_DATABASE_URL" not in env_map

    gw_dir = REPO_ROOT / "infra" / "cloudflare-gateway"
    wrangler_text = (gw_dir / "wrangler.toml").read_text(encoding="utf-8")
    assert 'crons = ["0 */6 * * *"]' in wrangler_text
    assert 'main = "src/index.js"' in wrangler_text

    # Verify E5 readiness caching avoids repeated SHA-256 hashing across /health/ready calls
    from app.services.local_e5_service import LocalE5EmbeddingService
    import hashlib as _hashlib

    fake_dir = tmp_path / "fake_e5_ready"
    fake_dir.mkdir(parents=True, exist_ok=True)
    m_file = fake_dir / "model_quantized.onnx"
    t_file = fake_dir / "tokenizer.json"
    m_file.write_bytes(b"fake-onnx")
    t_file.write_bytes(b"fake-tok")
    m_sha = _hashlib.sha256(b"fake-onnx").hexdigest()
    t_sha = _hashlib.sha256(b"fake-tok").hexdigest()
    hash_calls = 0

    def _counting_verify(path: Path, expected: str) -> bool:
        nonlocal hash_calls
        hash_calls += 1
        return path.exists() and _hashlib.sha256(path.read_bytes()).hexdigest().lower() == expected.lower()

    svc_e5 = LocalE5EmbeddingService(cache_dir=fake_dir)
    with (
        patch("app.services.local_e5_service.ONNX_QUANTIZED_SHA256", m_sha),
        patch("app.services.local_e5_service.TOKENIZER_SHA256", t_sha),
        patch("app.services.local_e5_service.verify_file_sha256", side_effect=_counting_verify),
    ):
        assert svc_e5.ensure_quantized_model_cached(False) is True
        assert hash_calls == 2
        assert svc_e5.is_startup_cached_ready() is True
        assert svc_e5.is_startup_cached_ready() is True
        assert hash_calls == 2  # No re-hashing on subsequent readiness probes
        m_file.write_bytes(b"changed-size-onnx")
        assert svc_e5.is_startup_cached_ready() is False
        assert hash_calls == 3

    # Verify Neon SSL URL normalization inside compare_migrated_databases.py and verify_cross_db_integrity.py
    import importlib.util as _iu

    for script_name in ("compare_migrated_databases.py", "verify_cross_db_integrity.py"):
        spec = _iu.spec_from_file_location(f"script_{script_name}", BACKEND_DIR / "scripts" / script_name)
        mod = _iu.module_from_spec(spec)
        assert spec and spec.loader
        spec.loader.exec_module(mod)
        assert "Settings" in (BACKEND_DIR / "scripts" / script_name).read_text(encoding="utf-8")

    proc = subprocess.run(
        ["node", "--test", str(gw_dir / "tests" / "gateway.test.mjs")],
        cwd=str(gw_dir),
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"Cloudflare gateway tests failed:\n{proc.stdout}\n{proc.stderr}"


@pytest.mark.asyncio
async def test_jwks_origin_auth_exempt_async_worker_execute_and_internal_timeouts(tmp_path, monkeypatch):
    from app.core.database import get_auth_db
    from app.services.learner_context_resolver import LearnerContextResolver
    from app.services.roadmap_job_worker import drain_roadmap_worker_tasks
    from app.services_entrypoints.auth_api import app as auth_app
    from app.domains.roadmap.models import RoadmapAssessmentSession, RoadmapBase, RoadmapGenerationJob
    from tests.test_ai_roadmap_contract_boundary import _sample_canonical_blueprint

    auth_eng, auth_factory = await _make_domain_factory(tmp_path, "jwks_exempt_auth", AuthBase)
    rm_eng, rm_factory = await _make_domain_factory(tmp_path, "async_exec_rm", RoadmapBase)

    async def _override_auth_db():
        async with auth_factory() as s:
            yield s

    async def _override_rm_db():
        async with rm_factory() as s:
            yield s

    auth_app.dependency_overrides[get_auth_db] = _override_auth_db
    roadmap_worker_app.dependency_overrides[get_roadmap_db] = _override_rm_db
    try:
        # 1. /.well-known/jwks.json stays accessible when origin_verify mode is active
        monkeypatch.setattr(settings, "cloud_run_origin_auth_mode", "origin_verify")
        monkeypatch.setattr(settings, "origin_verify_secret", "stackb-origin-secret")
        monkeypatch.setattr(settings, "internal_service_token", "stackb-internal-secret")

        async with AsyncClient(transport=ASGITransport(app=auth_app), base_url="http://auth") as ac:
            jwks_resp = await ac.get("/.well-known/jwks.json")
            assert jwks_resp.status_code == 200
            assert "keys" in jwks_resp.json()

            blocked_pub = await ac.post("/api/v1/auth/login", json={"email": "x@y.com", "password": "z"})
            assert blocked_pub.status_code == 403
            assert blocked_pub.json()["code"] == "ORIGIN_AUTH_REQUIRED"

        # 2. Configurable INTERNAL_HTTP_TIMEOUT_SECONDS flows into resolvers and HTTP clients
        monkeypatch.setattr(settings, "internal_http_timeout_seconds", 42.0)
        resolver = LearnerContextResolver(None)  # type: ignore[arg-type]
        assert resolver.http_timeout_seconds == 42.0

        seen_timeouts: list[Any] = []

        class _TimeoutInspectClient:
            def __init__(self, *args, **kwargs):
                seen_timeouts.append(kwargs.get("timeout"))

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                return False

            async def get(self, url, **kwargs):
                return httpx.Response(
                    200,
                    json={
                        "user_id": "u-t",
                        "target_domain": "Python",
                        "stated_level": "Beginner",
                    },
                    request=httpx.Request("GET", url),
                )

        from app.services.roadmap_internal_clients import fetch_learning_context

        monkeypatch.setattr(settings, "learning_service_internal_url", "http://learning-stackb.local")
        with patch("app.services.roadmap_internal_clients.httpx.AsyncClient", _TimeoutInspectClient):
            await fetch_learning_context(None, user_id="u-t", target_domain="Python")
        assert seen_timeouts == [42.0]

        # 3. ROADMAP_WORKER_ASYNC_EXECUTE=True returns 202 Accepted cleanly without blocking
        uid = str(uuid.uuid4())
        sess_id = str(uuid.uuid4())
        job_id = str(uuid.uuid4())
        blueprint = _sample_canonical_blueprint()
        async with rm_factory() as s:
            s.add(
                RoadmapAssessmentSession(
                    id=sess_id,
                    user_id=uid,
                    domain="Python",
                    goal="Master FastAPI",
                    target_level="Beginner",
                    weekly_hours=6.0,
                    state="READY_FOR_GENERATION",
                )
            )
            s.add(
                RoadmapGenerationJob(
                    id=job_id,
                    session_id=sess_id,
                    user_id=uid,
                    status="QUEUED",
                    idempotency_key="async-exec-1",
                    max_attempts=3,
                    context_snapshot={
                        "schema_version": 1,
                        "user_id": uid,
                        "domain": "Python",
                        "goal": "Master FastAPI",
                        "target_level": "Beginner",
                        "weekly_hours": 6.0,
                        "education_context": {
                            "app_mode": "general",
                            "education_mode": "general",
                            "preferred_language": "en",
                        },
                        "collected_profile": {},
                        "learner_context": {"stated_level": "Beginner"},
                    },
                )
            )
            await s.commit()

        monkeypatch.setattr(settings, "roadmap_worker_async_execute", True)
        monkeypatch.setattr(settings, "ai_service_internal_url", None)

        import asyncio as _asyncio
        from app.services.roadmap_job_worker import RoadmapJobWorker

        started_gate = _asyncio.Event()
        release_gate = _asyncio.Event()
        real_execute_job = RoadmapJobWorker.execute_job

        async def _gated_execute(self_worker, jid: str, use_ai: bool = True):
            started_gate.set()
            await release_gate.wait()
            return await real_execute_job(self_worker, jid, use_ai=use_ai)

        with patch.object(RoadmapJobWorker, "execute_job", _gated_execute):
            async with AsyncClient(transport=ASGITransport(app=roadmap_worker_app), base_url="http://worker") as wc:
                exec_resp = await wc.post(
                    "/internal/v1/worker/roadmap-jobs/execute",
                    json={"job_id": job_id},
                    headers={"X-Internal-Service-Token": "stackb-internal-secret"},
                )
                assert exec_resp.status_code == 202
                body = exec_resp.json()
                assert body["claimed"] is True
                assert body["status"] == "RUNNING"
                assert body["detail"] == "ASYNCHRONOUSLY_SCHEDULED"

                await _asyncio.wait_for(started_gate.wait(), timeout=2.0)

                # Duplicate delivery while lease is active returns idempotent 200 ALREADY_RUNNING
                dup_resp = await wc.post(
                    "/internal/v1/worker/roadmap-jobs/execute",
                    json={"job_id": job_id},
                    headers={"X-Internal-Service-Token": "stackb-internal-secret"},
                )
                assert dup_resp.status_code == 200
                assert dup_resp.json()["claimed"] is False
                assert dup_resp.json()["status"] == "ALREADY_RUNNING"

                release_gate.set()

            await drain_roadmap_worker_tasks()

        async with rm_factory() as check_db:
            done_job = await check_db.get(RoadmapGenerationJob, job_id)
            assert done_job is not None and done_job.status == "COMPLETED"
            assert done_job.roadmap_id is not None
    finally:
        await drain_roadmap_worker_tasks()
        auth_app.dependency_overrides.clear()
        roadmap_worker_app.dependency_overrides.clear()
        await auth_eng.dispose()
        await rm_eng.dispose()
