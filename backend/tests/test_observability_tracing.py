"""Phase 2 end-to-end LangSmith observability, streaming lifecycle, concurrency, and privacy tests."""

from __future__ import annotations

import asyncio
from contextlib import aclosing, contextmanager
import copy
from email.parser import BytesParser
from email.policy import default as email_default
import gzip
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import threading
from types import SimpleNamespace
from typing import Any, Optional
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import Request
import httpx
from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.database import Base, get_db
from app.core.deps import get_current_user_id
from app.main import app
from app.middleware.correlation import correlation_id_var
from app.models.conversation import Conversation
from app.models.learner_context_projection import LearnerContextProjection
from app.models.message import Message
from app.observability import langsmith_config
from app.observability.langsmith_config import (
    configure_langsmith,
    flush_langsmith,
    get_langsmith_client,
    reset_langsmith_state,
    should_sample_trace,
)
from app.observability.redaction import pseudonymize_id
from app.schemas.rag import AppMode, EvidenceOutcome, RAGRequestContext, RouteDecision
from app.services import supabase_retrieval_service as retrieval_module
from app.services.chat_service import ChatService
from app.services.embedding_service import embedding_service
from app.services.local_e5_service import compute_deterministic_vector, local_e5_service
from app.services.openrouter_service import (
    OpenRouterRateLimitError,
    OpenRouterService,
    openrouter_service,
)
from app.services.routing_service import RoutingService, routing_service
from app.services.supabase_retrieval_service import SupabaseRetrievalService


class _RecordingLangSmithServer:
    """Thread-safe ephemeral LangSmith ingest server capturing real Client HTTP requests."""

    def __init__(self, force_error_status: Optional[int] = None) -> None:
        self.force_error_status = force_error_status
        self.lock = threading.Lock()
        self.raw_batches: list[dict[str, Any]] = []
        self.posts: list[dict[str, Any]] = []
        self.patches: list[dict[str, Any]] = []
        self.runs_by_id: dict[str, dict[str, Any]] = {}
        self.request_paths: list[str] = []
        self._server: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    @property
    def endpoint(self) -> str:
        assert self._server is not None
        host, port = self._server.server_address
        return f"http://{host}:{port}"

    def clear(self) -> None:
        with self.lock:
            self.raw_batches.clear()
            self.posts.clear()
            self.patches.clear()
            self.runs_by_id.clear()
            self.request_paths.clear()

    def all_runs(self) -> list[dict[str, Any]]:
        with self.lock:
            return [copy.deepcopy(run) for run in self.runs_by_id.values()]

    def root_runs(self) -> list[dict[str, Any]]:
        return [run for run in self.all_runs() if not run.get("parent_run_id")]

    def runs_for_trace(self, trace_id: str) -> list[dict[str, Any]]:
        return [run for run in self.all_runs() if run.get("trace_id") == trace_id]

    @staticmethod
    def _merge_run(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
        merged = copy.deepcopy(existing)
        for key, value in incoming.items():
            if key == "extra" and isinstance(value, dict) and isinstance(merged.get("extra"), dict):
                merged_extra = copy.deepcopy(merged["extra"])
                for ek, ev in value.items():
                    if ek == "metadata" and isinstance(ev, dict) and isinstance(merged_extra.get("metadata"), dict):
                        merged_meta = dict(merged_extra["metadata"])
                        merged_meta.update(copy.deepcopy(ev))
                        merged_extra["metadata"] = merged_meta
                    else:
                        merged_extra[ek] = copy.deepcopy(ev)
                merged["extra"] = merged_extra
            elif value is not None or key not in merged:
                merged[key] = copy.deepcopy(value)
        return merged

    def _record_op(self, op: str, run_dict: dict[str, Any]) -> None:
        run_id = str(run_dict.get("id") or "")
        if not run_id:
            return
        with self.lock:
            if op == "post":
                self.posts.append(copy.deepcopy(run_dict))
            else:
                self.patches.append(copy.deepcopy(run_dict))
            if run_id in self.runs_by_id:
                self.runs_by_id[run_id] = self._merge_run(self.runs_by_id[run_id], run_dict)
            else:
                self.runs_by_id[run_id] = copy.deepcopy(run_dict)

    def _record_batch_payload(self, payload: dict[str, Any]) -> None:
        with self.lock:
            self.raw_batches.append(copy.deepcopy(payload))
        for run_dict in payload.get("post") or []:
            if isinstance(run_dict, dict):
                self._record_op("post", run_dict)
        for run_dict in payload.get("patch") or []:
            if isinstance(run_dict, dict):
                self._record_op("patch", run_dict)

    def _decode_body(self, raw_body: bytes, content_encoding: str) -> bytes:
        enc = (content_encoding or "").lower()
        if "gzip" in enc or raw_body.startswith(b"\x1f\x8b"):
            return gzip.decompress(raw_body)
        if "zstd" in enc:
            try:
                import zstandard as zstd  # type: ignore[import-not-found]

                return zstd.ZstdDecompressor().decompress(raw_body)
            except Exception:
                return raw_body
        return raw_body

    def _parse_multipart(self, content_type: str, body: bytes) -> None:
        raw_msg = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8") + body
        msg = BytesParser(policy=email_default).parsebytes(raw_msg)
        if not msg.is_multipart():
            return
        grouped: dict[tuple[str, str], dict[str, Any]] = {}
        for part in msg.iter_parts():
            disp_name = part.get_param("name", header="content-disposition")
            if not disp_name:
                continue
            pieces = str(disp_name).split(".", 2)
            if len(pieces) < 2:
                continue
            op, run_id = pieces[0], pieces[1]
            if op not in ("post", "patch"):
                continue
            payload_bytes = part.get_payload(decode=True) or b""
            if not payload_bytes:
                continue
            try:
                parsed = json.loads(payload_bytes.decode("utf-8"))
            except Exception:
                continue
            target = grouped.setdefault((op, run_id), {"id": run_id})
            if len(pieces) == 2 and isinstance(parsed, dict):
                target.update(parsed)
            elif len(pieces) == 3:
                target[pieces[2]] = parsed
        for (op, _run_id), run_dict in grouped.items():
            self._record_op(op, run_dict)

    def start(self) -> "_RecordingLangSmithServer":
        recorder = self

        class _Handler(BaseHTTPRequestHandler):
            def _read_body(self) -> bytes:
                length = int(self.headers.get("Content-Length") or "0")
                return self.rfile.read(length) if length > 0 else b""

            def _send_json(self, status: int, body: dict[str, Any]) -> None:
                encoded = json.dumps(body).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def do_GET(self) -> None:
                with recorder.lock:
                    recorder.request_paths.append(f"GET {self.path}")
                if recorder.force_error_status is not None:
                    self._send_json(recorder.force_error_status, {"error": "simulated outage"})
                    return
                if self.path.rstrip("/") == "/info":
                    self._send_json(
                        200,
                        {
                            "version": "0.7.17",
                            "batch_ingest_config": {
                                "use_multipart_endpoint": False,
                                "size_limit": 100,
                                "size_limit_bytes": 1_048_576,
                                "scale_up_nthreads_limit": 16,
                                "scale_up_qsize_trigger": 1000,
                                "scale_down_nempty_trigger": 4,
                            },
                        },
                    )
                    return
                self._send_json(200, {"status": "ok"})

            def do_POST(self) -> None:
                raw_body = self._read_body()
                with recorder.lock:
                    recorder.request_paths.append(f"POST {self.path}")
                if recorder.force_error_status is not None:
                    self._send_json(recorder.force_error_status, {"error": "simulated ingest failure"})
                    return
                decoded = recorder._decode_body(raw_body, self.headers.get("Content-Encoding", ""))
                path = self.path.split("?", 1)[0].rstrip("/")
                if path == "/runs/batch":
                    payload = json.loads(decoded.decode("utf-8"))
                    recorder._record_batch_payload(payload)
                    self._send_json(202, {"message": "accepted"})
                    return
                if path == "/runs":
                    run_dict = json.loads(decoded.decode("utf-8"))
                    if isinstance(run_dict, dict):
                        recorder._record_op("post", run_dict)
                    self._send_json(202, {"message": "accepted"})
                    return
                if path == "/runs/multipart":
                    recorder._parse_multipart(self.headers.get("Content-Type", ""), decoded)
                    self._send_json(202, {"message": "accepted"})
                    return
                self._send_json(404, {"error": f"Unhandled POST path: {path}"})

            def do_PATCH(self) -> None:
                raw_body = self._read_body()
                with recorder.lock:
                    recorder.request_paths.append(f"PATCH {self.path}")
                if recorder.force_error_status is not None:
                    self._send_json(recorder.force_error_status, {"error": "simulated patch failure"})
                    return
                decoded = recorder._decode_body(raw_body, self.headers.get("Content-Encoding", ""))
                path = self.path.split("?", 1)[0].rstrip("/")
                if path.startswith("/runs/"):
                    run_id = path.split("/runs/", 1)[1]
                    patch_dict = json.loads(decoded.decode("utf-8"))
                    if isinstance(patch_dict, dict):
                        patch_dict.setdefault("id", run_id)
                        recorder._record_op("patch", patch_dict)
                    self._send_json(202, {"message": "accepted"})
                    return
                self._send_json(404, {"error": f"Unhandled PATCH path: {path}"})

            def log_message(self, format: str, *args: Any) -> None:
                return None

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        if self._server is not None and self.force_error_status is None:
            flush_langsmith(timeout_seconds=1.5)
        reset_langsmith_state()
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None


@contextmanager
def recording_langsmith_server(force_error_status: Optional[int] = None):
    server = _RecordingLangSmithServer(force_error_status=force_error_status).start()
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture(autouse=True)
def isolated_observability_state(monkeypatch: pytest.MonkeyPatch):
    """Isolate LangSmith singleton, environment variables, and retrieval table cache per test."""
    env_snapshot = os.environ.copy()
    reset_langsmith_state()
    monkeypatch.setattr(retrieval_module, "_TABLE_EXISTS_CACHE", False)
    yield
    reset_langsmith_state()
    os.environ.clear()
    os.environ.update(env_snapshot)


def _configure_recording_langsmith(
    monkeypatch: pytest.MonkeyPatch,
    endpoint: str,
    *,
    capture_content: bool = True,
    sample_rate: float = 1.0,
) -> Any:
    monkeypatch.setattr(settings, "observability_enabled", True)
    monkeypatch.setattr(settings, "langsmith_tracing", True)
    monkeypatch.setattr(settings, "langsmith_api_key", "lsv2_pt_phase2_e2e_test_key")
    monkeypatch.setattr(settings, "langsmith_endpoint", endpoint)
    monkeypatch.setattr(settings, "langsmith_project", "edunova-phase2-test")
    monkeypatch.setattr(settings, "langsmith_capture_content", capture_content)
    monkeypatch.setattr(settings, "langsmith_sample_rate", sample_rate)
    client = configure_langsmith()
    assert client is not None
    return client


def _flush_active_client() -> None:
    client = get_langsmith_client()
    if client is not None:
        client.flush()


def _patch_local_e5(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(local_e5_service, "ensure_quantized_model_cached", lambda *a, **kw: True)
    monkeypatch.setattr(local_e5_service, "_run_inference", compute_deterministic_vector)


def _make_authorized_chunk_row(
    chunk_id: str = "chunk-cbse-10-sci-1",
    content: str = (
        "Chemical reactions involve breaking and forming chemical bonds. "
        "When magnesium ribbon burns in oxygen, magnesium oxide is formed: 2Mg + O2 -> 2MgO."
    ),
    *,
    vector_rank: int = 1,
    keyword_rank: int = 1,
    similarity_score: float = 0.91,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=chunk_id,
        content=content,
        board="CBSE",
        class_grade="10",
        subject="Science",
        chapter="Chemical Reactions and Equations",
        section="1.1",
        textbook_title="CBSE Class 10 Science Curriculum 2026-27",
        page_reference="1-3",
        source_id="src-cbse-10-sci",
        corpus_version="2026.1",
        doc_source_url="https://cbseacademic.nic.in/web_material/CurriculumMain27/SecPart1/Science_SecP1_2026-27.pdf",
        doc_ingestion_status="completed",
        doc_title="CBSE Class 10 Science Curriculum 2026-27",
        vector_rank=vector_rank,
        keyword_rank=keyword_rank,
        similarity_score=similarity_score,
    )


def _wrap_db_with_rag_rows(
    monkeypatch: pytest.MonkeyPatch,
    db_session: Any,
    active_rows: list[Any],
    cross_rows: Optional[list[Any]] = None,
) -> None:
    """Intercept pgvector SQL against syllabus_chunks while keeping SQLite ORM queries real."""
    from sqlalchemy.ext.asyncio import AsyncSession as _SAAsyncSession
    original_execute = _SAAsyncSession.execute

    async def _wrapped_execute(self_session: Any, statement: Any, params: Any = None, *args: Any, **kwargs: Any):
        sql_text = str(statement)
        if "SELECT 1 FROM syllabus_chunks" in sql_text:
            res = MagicMock()
            res.fetchall.return_value = [(1,)]
            return res
        if "FROM syllabus_chunks" in sql_text:
            res = MagicMock()
            if "AND NOT (" in sql_text:
                res.fetchall.return_value = list(cross_rows or [])
            else:
                res.fetchall.return_value = list(active_rows)
            return res
        return await original_execute(self_session, statement, params, *args, **kwargs)

    monkeypatch.setattr(_SAAsyncSession, "execute", _wrapped_execute)


def _make_stream_context(
    sse_lines: list[str],
    *,
    status_code: int = 200,
    headers: Optional[dict[str, str]] = None,
    error_body: bytes = b"",
    on_exit: Optional[Any] = None,
    delay_per_line: float = 0.0,
) -> Any:
    class _FakeStreamResponse:
        def __init__(self) -> None:
            self.status_code = status_code
            self.headers = httpx.Headers(headers or {})

        async def aread(self) -> bytes:
            return error_body

        async def aiter_lines(self):
            for line in sse_lines:
                if delay_per_line > 0:
                    await asyncio.sleep(delay_per_line)
                yield line

    class _FakeStreamContext:
        async def __aenter__(self):
            return _FakeStreamResponse()

        async def __aexit__(self, exc_type, exc_val, exc_tb):
            if callable(on_exit):
                on_exit()

    return _FakeStreamContext()


@contextmanager
def _openrouter_http_mock(
    *,
    post_return_value: Any = None,
    post_side_effect: Any = None,
    stream_return_value: Any = None,
    stream_side_effect: Any = None,
):
    """Mock OpenRouterService.get_client() without intercepting FastAPI AsyncClient calls."""
    fake_client = MagicMock()
    if post_side_effect is not None:
        fake_client.post = AsyncMock(side_effect=post_side_effect)
    elif post_return_value is not None:
        fake_client.post = AsyncMock(return_value=post_return_value)
    if stream_side_effect is not None:
        fake_client.stream = MagicMock(side_effect=stream_side_effect)
    elif stream_return_value is not None:
        fake_client.stream = MagicMock(return_value=stream_return_value)

    async def _get_client(self):
        return fake_client

    with patch.object(OpenRouterService, "get_client", _get_client):
        yield fake_client


def _parse_sse_events(body_text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for raw_line in body_text.splitlines():
        line = raw_line.strip()
        if line.startswith("data: "):
            payload = line[6:].strip()
            if payload and payload != "[DONE]":
                events.append(json.loads(payload))
    return events


def _assert_valid_trace_hierarchy(
    runs: list[dict[str, Any]],
    *,
    expected_root_name: str = "EduNova AI Request",
) -> dict[str, Any]:
    by_id = {run["id"]: run for run in runs}
    roots = [run for run in runs if not run.get("parent_run_id")]
    assert len(roots) == 1, f"Expected exactly 1 root trace, found {len(roots)}: {[r.get('name') for r in roots]}"
    root = roots[0]
    assert root["name"] == expected_root_name
    trace_id = root["trace_id"]
    for run in runs:
        assert run["trace_id"] == trace_id
        parent_id = run.get("parent_run_id")
        if parent_id is not None:
            assert parent_id in by_id, f"Orphan span {run.get('name')} parent_run_id={parent_id}"
            assert by_id[parent_id]["trace_id"] == trace_id
    return root


def _find_runs_by_name(runs: list[dict[str, Any]], name: str) -> list[dict[str, Any]]:
    return [run for run in runs if run.get("name") == name]


def _ancestor_names(
    runs_by_id: dict[str, dict[str, Any]], run: dict[str, Any]
) -> list[str]:
    names: list[str] = []
    seen_ids = {run["id"]}
    parent_id = run.get("parent_run_id")
    while parent_id is not None:
        assert parent_id in runs_by_id, (
            f"Broken trace link from {run.get('name')} to parent_run_id={parent_id}"
        )
        assert parent_id not in seen_ids, f"Trace cycle found at run_id={parent_id}"
        seen_ids.add(parent_id)
        parent = runs_by_id[parent_id]
        names.append(parent.get("name", ""))
        parent_id = parent.get("parent_run_id")
    return names


def _assert_descendant_of(
    runs_by_id: dict[str, dict[str, Any]],
    child_run: dict[str, Any],
    ancestor_id: str,
    *,
    required_graph_ancestor: Optional[str] = None,
) -> None:
    ancestor_names: list[str] = []
    ancestor_ids: list[str] = []
    seen_ids = {child_run["id"]}
    parent_id = child_run.get("parent_run_id")
    while parent_id is not None:
        assert parent_id in runs_by_id, (
            f"Broken trace link from {child_run.get('name')} to parent_run_id={parent_id}"
        )
        assert parent_id not in seen_ids, f"Trace cycle found at run_id={parent_id}"
        seen_ids.add(parent_id)
        parent = runs_by_id[parent_id]
        ancestor_ids.append(parent_id)
        ancestor_names.append(parent.get("name", ""))
        parent_id = parent.get("parent_run_id")

    assert ancestor_id in ancestor_ids, (
        f"{child_run.get('name')} is not a descendant of run_id={ancestor_id}"
    )
    if required_graph_ancestor is not None:
        ancestor_position = ancestor_ids.index(ancestor_id)
        assert required_graph_ancestor in ancestor_names[:ancestor_position], (
            f"{required_graph_ancestor} is not between {child_run.get('name')} "
            f"and ancestor run_id={ancestor_id}: {ancestor_names[:ancestor_position]}"
        )


def _collect_all_strings(obj: Any) -> list[str]:
    found: list[str] = []
    if isinstance(obj, str):
        found.append(obj)
    elif isinstance(obj, dict):
        for val in obj.values():
            found.extend(_collect_all_strings(val))
    elif isinstance(obj, (list, tuple, set)):
        for item in obj:
            found.extend(_collect_all_strings(item))
    return found


def _contains_float_vector(obj: Any, min_len: int = 32) -> bool:
    if isinstance(obj, list):
        if len(obj) >= min_len and all(
            isinstance(x, (int, float)) and not isinstance(x, bool) for x in obj
        ):
            return True
        return any(_contains_float_vector(item, min_len=min_len) for item in obj)
    if isinstance(obj, dict):
        return any(_contains_float_vector(val, min_len=min_len) for val in obj.values())
    return False


# ── 1. Single root trace & hierarchical tree (stream RAG + MISSING + send_message + /retrieve) ──


@pytest.mark.asyncio
async def test_single_root_trace_and_hierarchical_tree_stream_rag_and_missing(
    client: AsyncClient,
    db_session: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_local_e5(monkeypatch)
    monkeypatch.setattr(openrouter_service, "_api_key", "sk-or-v1-test-stream-rag")
    await db_session.merge(
        LearnerContextProjection(
            user_id="test-user-id",
            context_version=1,
            education_mode="general",
            board=None,
            class_grade=None,
            subject=None,
            preferred_language="en",
            account_status="active",
        )
    )
    await db_session.commit()

    with recording_langsmith_server() as ls_server:
        _configure_recording_langsmith(monkeypatch, ls_server.endpoint, capture_content=True)

        create_resp = await client.post("/api/v1/chat/conversations")
        assert create_resp.status_code == 201
        conv_id = create_resp.json()["id"]

        # Part A: SUFFICIENT RAG stream path through real FastAPI AsyncClient + SQLite
        _wrap_db_with_rag_rows(monkeypatch, db_session, [_make_authorized_chunk_row()])
        sse_lines = [
            'data: {"id":"cmpl-1","model":"google/gemini-3.8-flash","provider":"Google","choices":[{"delta":{"content":"Magnesium burns "}}]}',
            'data: {"id":"cmpl-1","model":"google/gemini-3.8-flash","provider":"Google","choices":[{"delta":{"content":"to form MgO."},"finish_reason":"stop"}]}',
            'data: {"id":"cmpl-1","choices":[],"usage":{"prompt_tokens":18,"completion_tokens":7,"total_tokens":25,"cost":0.00019}}',
            "data: [DONE]",
        ]

        with patch(
            "httpx.AsyncClient.stream",
            return_value=_make_stream_context(sse_lines),
        ):
            resp = await client.post(
                f"/api/v1/chat/conversations/{conv_id}/messages/stream",
                headers={"X-Correlation-ID": "cid-rag-sufficient-1"},
                json={
                    "content": "Explain Chapter 1 chemical reactions and magnesium oxide",
                    "explanation_mode": "teacher",
                    "client_message_id": "obs-rag-sufficient-1",
                    "app_mode": "student",
                    "board": "CBSE",
                    "class_grade": "10",
                    "subject": "Science",
                    "query_embedding": [1.0 / (384 ** 0.5)] * 384,
                    "embedding_query": "explain chapter 1 chemical reactions and magnesium oxide",
                    "embedding_model_id": "intfloat/multilingual-e5-small",
                    "embedding_version": "1.0",
                },
            )

        assert resp.status_code == 200
        assert resp.headers.get("X-Correlation-ID") == "cid-rag-sufficient-1"
        events = _parse_sse_events(resp.text)
        event_types = [e["type"] for e in events]
        assert "metadata" in event_types
        assert "route" in event_types
        assert "citations" in event_types
        assert "token" in event_types
        assert event_types[-1] == "done"

        _flush_active_client()
        assert len(ls_server.raw_batches) > 0
        assert "POST /runs/batch" in ls_server.request_paths
        runs = ls_server.all_runs()
        root = _assert_valid_trace_hierarchy(runs)
        by_id = {run["id"]: run for run in runs}
        assert len(ls_server.root_runs()) == 1
        root_meta = root["extra"]["metadata"]
        assert root_meta["correlation_id"] == "cid-rag-sufficient-1"
        assert root_meta["route"] == "RAG"
        assert root_meta["evidence_outcome"] == "SUFFICIENT"
        assert root_meta["citation_count"] == 1
        assert root["end_time"] is not None

        # Verify expected hierarchical child runs and parent_run_id linkage
        ctx_mem = _find_runs_by_name(runs, "ChatService.context_and_memory")
        route_q = _find_runs_by_name(runs, "RoutingService.route_query")
        det_route = _find_runs_by_name(runs, "RoutingService.evaluate_deterministic_route")
        qnorm = _find_runs_by_name(runs, "ChatService.query_normalization")
        retrieve = _find_runs_by_name(runs, "SupabaseRetrievalService.retrieve")
        embed_runs = _find_runs_by_name(runs, "embed_query")
        sql_search = _find_runs_by_name(runs, "SupabaseRetrievalService.hybrid_sql_search")
        rrf_assess = _find_runs_by_name(runs, "SupabaseRetrievalService.rrf_and_evidence_assessment")
        ctx_build = _find_runs_by_name(runs, "ChatService.context_construction")
        llm_stream = _find_runs_by_name(runs, "OpenRouterService.generate_response_stream")
        persistence = _find_runs_by_name(runs, "ChatService.persistence")
        title_gen = _find_runs_by_name(runs, "OpenRouterService.generate_title")

        assert len(_find_runs_by_name(runs, "edunova_chat_graph")) == 1
        assert len(_find_runs_by_name(runs, "edunova_rag_graph")) == 1
        assert _find_runs_by_name(runs, "Unnamed") == []
        assert len(route_q) == 1
        _assert_descendant_of(
            by_id, route_q[0], root["id"], required_graph_ancestor="edunova_chat_graph"
        )
        assert "route_and_policy" in _ancestor_names(by_id, route_q[0])
        assert len(det_route) == 1 and det_route[0]["parent_run_id"] == route_q[0]["id"]
        assert len(qnorm) == 1
        _assert_descendant_of(
            by_id, qnorm[0], root["id"], required_graph_ancestor="edunova_rag_graph"
        )
        assert "normalize_query" in _ancestor_names(by_id, qnorm[0])
        assert len(retrieve) == 1
        _assert_descendant_of(
            by_id, retrieve[0], root["id"], required_graph_ancestor="edunova_rag_graph"
        )
        assert "retrieve_evidence" in _ancestor_names(by_id, retrieve[0])
        assert len(embed_runs) == 0  # client embedding bypasses backend E5
        assert len(sql_search) == 1 and sql_search[0]["parent_run_id"] == retrieve[0]["id"]
        assert len(rrf_assess) == 1 and rrf_assess[0]["parent_run_id"] == retrieve[0]["id"]
        assert len(ctx_build) == 1
        _assert_descendant_of(
            by_id, ctx_build[0], root["id"], required_graph_ancestor="edunova_rag_graph"
        )
        assert "construct_rag_context" in _ancestor_names(by_id, ctx_build[0])
        assert len(llm_stream) == 1
        _assert_descendant_of(
            by_id, llm_stream[0], root["id"], required_graph_ancestor="edunova_chat_graph"
        )
        assert "generate_response" in _ancestor_names(by_id, llm_stream[0])
        assert len(title_gen) == 1 and title_gen[0]["parent_run_id"] == root["id"]

        retrieve_meta = retrieve[0]["extra"]["metadata"]
        assert retrieve_meta["evidence_outcome"] == "SUFFICIENT"
        assert retrieve_meta["result_count"] == 1
        assert isinstance(retrieve_meta["search_time_ms"], (int, float))
        assert retrieve_meta["top_normalized_score"] == pytest.approx(1.0)

        # Part B: MISSING RAG outcome skips LLM generation
        ls_server.clear()
        _wrap_db_with_rag_rows(monkeypatch, db_session, [], cross_rows=[])

        with patch("httpx.AsyncClient.stream", side_effect=AssertionError("LLM must not be called on MISSING")):
            miss_resp = await client.post(
                f"/api/v1/chat/conversations/{conv_id}/messages/stream",
                headers={"X-Correlation-ID": "cid-rag-missing-2"},
                json={
                    "content": "Explain Chapter 99 imaginary thermodynamics",
                    "explanation_mode": "general",
                    "client_message_id": "obs-rag-missing-2",
                    "app_mode": "student",
                    "board": "CBSE",
                    "class_grade": "10",
                    "subject": "Science",
                },
            )

        assert miss_resp.status_code == 200
        miss_events = _parse_sse_events(miss_resp.text)
        assert any(e.get("type") == "token" and "not found in the official curriculum" in e.get("content", "") for e in miss_events)
        assert not any(e.get("type") == "citations" for e in miss_events)

        flush_langsmith(timeout_seconds=3.0)
        miss_runs = ls_server.all_runs()
        miss_root = _assert_valid_trace_hierarchy(miss_runs)
        assert len(ls_server.root_runs()) == 1
        assert miss_root["extra"]["metadata"]["evidence_outcome"] == "MISSING"
        assert miss_root["extra"]["metadata"]["citation_count"] == 0
        miss_retrieve = _find_runs_by_name(miss_runs, "SupabaseRetrievalService.retrieve")[0]
        assert miss_retrieve["extra"]["metadata"]["evidence_outcome"] == "MISSING"
        assert miss_retrieve["extra"]["metadata"]["result_count"] == 0
        assert miss_retrieve["extra"]["metadata"]["top_normalized_score"] is None
        assert _find_runs_by_name(miss_runs, "OpenRouterService.generate_response_stream") == []
        assert _find_runs_by_name(miss_runs, "OpenRouterService.generate_response") == []
        assert _find_runs_by_name(miss_runs, "ChatService.context_construction") == []


@pytest.mark.asyncio
async def test_single_root_trace_chat_send_message_and_retrieve_endpoint(
    client: AsyncClient,
    db_session: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_local_e5(monkeypatch)
    monkeypatch.setattr(openrouter_service, "_api_key", "sk-or-v1-test-send-retrieve")

    with recording_langsmith_server() as ls_server:
        _configure_recording_langsmith(monkeypatch, ls_server.endpoint, capture_content=True)

        # Part A: ChatService.send_message via HTTP endpoint
        create_resp = await client.post("/api/v1/chat/conversations")
        assert create_resp.status_code == 201
        conv_id = create_resp.json()["id"]

        fake_post_resp = MagicMock()
        fake_post_resp.status_code = 200
        fake_post_resp.json.return_value = {
            "model": "google/gemini-3.8-flash",
            "provider": "Google",
            "choices": [{"message": {"content": "Force equals mass times acceleration."}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 14, "completion_tokens": 9, "total_tokens": 23, "cost": 0.0001},
        }

        with _openrouter_http_mock(post_return_value=fake_post_resp):
            send_resp = await client.post(
                f"/api/v1/chat/conversations/{conv_id}/messages",
                headers={"X-Correlation-ID": "cid-chat-send-1"},
                json={"content": "Explain Newton second law briefly", "explanation_mode": "general"},
            )

        assert send_resp.status_code == 200
        assert send_resp.json()["assistant_message"]["content"] == "Force equals mass times acceleration."

        _flush_active_client()
        send_runs = ls_server.all_runs()
        send_root = _assert_valid_trace_hierarchy(send_runs)
        send_by_id = {run["id"]: run for run in send_runs}
        assert send_root["extra"]["metadata"]["correlation_id"] == "cid-chat-send-1"
        assert send_root["extra"]["metadata"]["surface"] == "chat_send"
        assert send_root["extra"]["metadata"]["usage_metadata"]["total_tokens"] == 23

        ctx_mem = _find_runs_by_name(send_runs, "ChatService.context_and_memory")
        policy = _find_runs_by_name(send_runs, "ChatService.domain_policy")
        llm_sync = _find_runs_by_name(send_runs, "OpenRouterService.generate_response")
        persistence = _find_runs_by_name(send_runs, "ChatService.persistence")
        title_gen = _find_runs_by_name(send_runs, "OpenRouterService.generate_title")

        assert len(ctx_mem) == 1 and ctx_mem[0]["parent_run_id"] == send_root["id"]
        assert len(policy) == 1
        _assert_descendant_of(
            send_by_id,
            policy[0],
            send_root["id"],
            required_graph_ancestor="edunova_chat_graph",
        )
        assert "route_and_policy" in _ancestor_names(send_by_id, policy[0])
        assert len(llm_sync) == 1
        _assert_descendant_of(
            send_by_id,
            llm_sync[0],
            send_root["id"],
            required_graph_ancestor="edunova_chat_graph",
        )
        assert "generate_response" in _ancestor_names(send_by_id, llm_sync[0])
        assert len(persistence) == 1 and persistence[0]["parent_run_id"] == send_root["id"]
        assert len(title_gen) == 1 and title_gen[0]["parent_run_id"] == persistence[0]["id"]

        # Part B: POST /api/v1/retrieve with real SQLite LearnerContextProjection lookup
        ls_server.clear()
        profile = LearnerContextProjection(
            user_id="test-user-id",
            context_version=2,
            education_mode="school",
            board="CBSE",
            class_grade="10",
            subject="Science",
            preferred_language="en",
            account_status="active",
        )
        await db_session.merge(profile)
        await db_session.commit()

        try:
            _wrap_db_with_rag_rows(monkeypatch, db_session, [_make_authorized_chunk_row()])

            ret_resp = await client.post(
                "/api/v1/retrieve",
                headers={"X-Correlation-ID": "cid-retrieve-endpoint-1"},
                json={
                    "query": "chemical reactions and magnesium oxide",
                    "context": {"app_mode": "student"},
                    "top_k": 5,
                    "query_embedding": [1.0 / (384 ** 0.5)] * 384,
                    "embedding_query": "chemical reactions and magnesium oxide",
                    "embedding_model_id": "intfloat/multilingual-e5-small",
                    "embedding_version": "1.0",
                },
            )
            assert ret_resp.status_code == 200
            ret_body = ret_resp.json()
            assert ret_body["evidence_outcome"] == "SUFFICIENT"
            assert len(ret_body["chunks"]) == 1
        finally:
            await db_session.merge(
                LearnerContextProjection(
                    user_id="test-user-id",
                    context_version=3,
                    education_mode="general",
                    board=None,
                    class_grade=None,
                    subject=None,
                    preferred_language="en",
                    account_status="active",
                )
            )
            await db_session.commit()

        flush_langsmith(timeout_seconds=3.0)
        ret_runs = ls_server.all_runs()
        ret_root = _assert_valid_trace_hierarchy(ret_runs)
        assert ret_root["extra"]["metadata"]["correlation_id"] == "cid-retrieve-endpoint-1"
        assert ret_root["extra"]["metadata"]["surface"] == "retrieve_api"
        assert ret_root["extra"]["metadata"]["evidence_outcome"] == "SUFFICIENT"
        assert ret_root["extra"]["metadata"]["result_count"] == 1
        assert isinstance(ret_root["extra"]["metadata"]["search_time_ms"], (int, float))

        retrieve = _find_runs_by_name(ret_runs, "SupabaseRetrievalService.retrieve")
        embed_runs = _find_runs_by_name(ret_runs, "embed_query")
        sql_search = _find_runs_by_name(ret_runs, "SupabaseRetrievalService.hybrid_sql_search")
        rrf_assess = _find_runs_by_name(ret_runs, "SupabaseRetrievalService.rrf_and_evidence_assessment")

        assert len(retrieve) == 1 and retrieve[0]["parent_run_id"] == ret_root["id"]
        assert len(embed_runs) == 0  # client embedding bypasses backend E5
        assert len(sql_search) == 1 and sql_search[0]["parent_run_id"] == retrieve[0]["id"]
        assert len(rrf_assess) == 1 and rrf_assess[0]["parent_run_id"] == retrieve[0]["id"]


# ── 2. OpenRouter sync + SSE terminal usage & fallback/retry telemetry ────────


@pytest.mark.asyncio
async def test_openrouter_sync_and_stream_usage_fallback_and_retry_telemetry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    svc = OpenRouterService()
    svc._api_key = "sk-or-v1-test-fallback-usage"
    svc._model_name = "google/gemini-3.8-flash"
    svc._fallback_models = ["google/gemini-3.8-flash", "google/gemini-2.5-flash"]

    sleep_mock = AsyncMock(return_value=None)
    monkeypatch.setattr("app.services.openrouter_service.asyncio.sleep", sleep_mock)

    expected_usage = {
        "input_tokens": 25,
        "output_tokens": 12,
        "total_tokens": 37,
        "total_cost": 0.00042,
        "input_token_details": {"cache_read": 5},
        "output_token_details": {"reasoning": 4},
    }
    raw_usage = {
        "prompt_tokens": 25,
        "completion_tokens": 12,
        "total_tokens": 37,
        "cost": 0.00042,
        "prompt_tokens_details": {"cached_tokens": 5},
        "completion_tokens_details": {"reasoning_tokens": 4},
    }

    with recording_langsmith_server() as ls_server:
        _configure_recording_langsmith(monkeypatch, ls_server.endpoint, capture_content=True)

        # Sync generate_response: 503 twice on primary -> fallback 200 with usage
        post_calls = 0

        async def _mock_post(*args: Any, **kwargs: Any):
            nonlocal post_calls
            post_calls += 1
            resp = MagicMock()
            if post_calls <= 2:
                resp.status_code = 503
                resp.content = b'{"error": {"message": "Upstream overloaded"}}'
                resp.headers = httpx.Headers({})
            else:
                resp.status_code = 200
                resp.json.return_value = {
                    "model": "google/gemini-2.5-flash",
                    "provider": "Google AI Studio",
                    "choices": [{"message": {"content": "Sync fallback result"}, "finish_reason": "stop"}],
                    "usage": raw_usage,
                }
            return resp

        with patch("httpx.AsyncClient.post", side_effect=_mock_post):
            sync_text = await svc.generate_response(
                [{"role": "user", "content": "Explain inertia"}],
                explanation_mode="general",
            )
        assert sync_text == "Sync fallback result"
        assert post_calls == 3

        _flush_active_client()
        sync_runs = _find_runs_by_name(ls_server.all_runs(), "OpenRouterService.generate_response")
        assert len(sync_runs) == 1
        sync_meta = sync_runs[0]["extra"]["metadata"]
        assert sync_meta["usage_metadata"] == expected_usage
        assert sync_meta["fallback_used"] is True
        assert sync_meta["attempted_models"] == [
            "google/gemini-3.8-flash",
            "google/gemini-3.8-flash",
            "google/gemini-2.5-flash",
        ]
        assert sync_meta["retry_count"] == 1
        assert sync_meta["model_used"] == "google/gemini-2.5-flash"
        assert sync_meta["provider"] == "Google AI Studio"

        # Streaming generate_response_stream: 503 twice on primary -> fallback 200 + terminal usage-only chunk
        ls_server.clear()
        stream_calls = 0

        def _mock_stream(*args: Any, **kwargs: Any):
            nonlocal stream_calls
            stream_calls += 1
            if stream_calls <= 2:
                return _make_stream_context(
                    [],
                    status_code=503,
                    error_body=b'{"error": {"message": "Service temporarily unavailable"}}',
                )
            return _make_stream_context(
                [
                    'data: {"id":"s-1","model":"google/gemini-2.5-flash","provider":"Google AI Studio","choices":[{"delta":{"content":"Stream "}}]}',
                    'data: {"id":"s-1","model":"google/gemini-2.5-flash","provider":"Google AI Studio","choices":[{"delta":{"content":"fallback"},"finish_reason":"stop"}]}',
                    f'data: {{"id":"s-1","choices":[],"usage":{json.dumps(raw_usage)}}}',
                    "data: [DONE]",
                ],
                status_code=200,
            )

        with patch("httpx.AsyncClient.stream", side_effect=_mock_stream):
            tokens: list[str] = []
            async for chunk in svc.generate_response_stream(
                [{"role": "user", "content": "Explain osmosis"}],
                explanation_mode="explainable",
            ):
                tokens.append(chunk)

        assert "".join(tokens) == "Stream fallback"
        assert stream_calls == 3
        assert sleep_mock.await_count == 2

        flush_langsmith(timeout_seconds=3.0)
        stream_runs = _find_runs_by_name(ls_server.all_runs(), "OpenRouterService.generate_response_stream")
        assert len(stream_runs) == 1
        stream_meta = stream_runs[0]["extra"]["metadata"]
        assert stream_meta["usage_metadata"] == expected_usage
        assert stream_meta["fallback_used"] is True
        assert stream_meta["attempted_models"] == [
            "google/gemini-3.8-flash",
            "google/gemini-3.8-flash",
            "google/gemini-2.5-flash",
        ]
        assert stream_meta["retry_count"] == 1
        assert stream_meta["model_used"] == "google/gemini-2.5-flash"
        assert stream_meta["provider"] == "Google AI Studio"
        assert stream_meta["finish_reason"] == "stop"


# ── 3. Complete SSE trace lifecycle (normal, upstream error, aclose, early break) ─


@pytest.mark.asyncio
async def test_sse_trace_lifecycle_normal_upstream_error_disconnect_and_early_router_break(
    client: AsyncClient,
    db_session: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(openrouter_service, "_api_key", "sk-or-v1-test-lifecycle")
    await db_session.merge(
        LearnerContextProjection(
            user_id="test-user-id",
            context_version=1,
            education_mode="general",
            board=None,
            class_grade=None,
            subject=None,
            preferred_language="en",
            account_status="active",
        )
    )
    await db_session.commit()

    with recording_langsmith_server() as ls_server:
        _configure_recording_langsmith(monkeypatch, ls_server.endpoint, capture_content=True)

        create_resp = await client.post("/api/v1/chat/conversations")
        assert create_resp.status_code == 201
        conv_id = create_resp.json()["id"]

        # 3a. Normal stream completion
        with patch(
            "httpx.AsyncClient.stream",
            return_value=_make_stream_context(
                [
                    'data: {"model":"google/gemini-3.8-flash","provider":"Google","choices":[{"delta":{"content":"Normal "}}]}',
                    'data: {"model":"google/gemini-3.8-flash","provider":"Google","choices":[{"delta":{"content":"complete"},"finish_reason":"stop"}]}',
                    "data: [DONE]",
                ]
            ),
        ):
            norm_resp = await client.post(
                f"/api/v1/chat/conversations/{conv_id}/messages/stream",
                headers={"X-Correlation-ID": "cid-lifecycle-normal"},
                json={"content": "Tell me a fun science fact", "explanation_mode": "general", "client_message_id": "obs-life-norm-1"},
            )
        assert norm_resp.status_code == 200
        norm_events = _parse_sse_events(norm_resp.text)
        assert [e["type"] for e in norm_events if e["type"] != "token"] == ["metadata", "route", "done"]
        assert "".join(e.get("content", "") for e in norm_events if e["type"] == "token") == "Normal complete"
        assert norm_events[-1]["finish_reason"] == "stop"

        _flush_active_client()
        norm_root = _assert_valid_trace_hierarchy(ls_server.all_runs())
        assert norm_root["end_time"] is not None
        assert norm_root.get("error") is None

        # 3b. Upstream OpenRouterRateLimitError + mid-stream error with partial persistence
        ls_server.clear()
        rate_resp = _make_stream_context(
            [],
            status_code=429,
            error_body=b'{"error": {"message": "Free model daily limit reached (50 requests/day)", "metadata": {"limit_source": "free_daily"}}}',
        )
        with patch("httpx.AsyncClient.stream", return_value=rate_resp):
            err_resp = await client.post(
                f"/api/v1/chat/conversations/{conv_id}/messages/stream",
                headers={"X-Correlation-ID": "cid-lifecycle-rate-limit"},
                json={"content": "Describe gravity waves", "explanation_mode": "general", "client_message_id": "obs-life-rl-1"},
            )
        assert err_resp.status_code == 200
        err_events = _parse_sse_events(err_resp.text)
        assert any(e.get("type") == "error" and e.get("error_code") == "RATE_LIMIT_EXCEEDED" for e in err_events)
        assert err_events[-1]["type"] == "error"

        _flush_active_client()
        rate_root = _assert_valid_trace_hierarchy(ls_server.all_runs())
        assert rate_root.get("error")
        assert rate_root["extra"]["metadata"]["error_code"] == "RATE_LIMIT_EXCEEDED"
        assert rate_root["extra"]["metadata"]["finish_reason"] == "error"
        assert rate_root["extra"]["metadata"]["truncated"] is True

        # Mid-stream interruption after yielding partial tokens saves partial assistant message
        ls_server.clear()
        mid_err_conv = (await client.post("/api/v1/chat/conversations")).json()["id"]

        async def _partial_then_rate_limit(*args: Any, **kwargs: Any):
            yield "Partial "
            yield "answer"
            raise OpenRouterRateLimitError("Rate limit mid-stream", is_daily_limit=True)

        with patch(
            "app.services.chat_service.openrouter_service.generate_response_stream",
            side_effect=_partial_then_rate_limit,
        ):
            mid_resp = await client.post(
                f"/api/v1/chat/conversations/{mid_err_conv}/messages/stream",
                headers={"X-Correlation-ID": "cid-lifecycle-mid-error"},
                json={"content": "Explain thermodynamics", "explanation_mode": "general", "client_message_id": "obs-life-mid-1"},
            )
        assert mid_resp.status_code == 200
        mid_events = _parse_sse_events(mid_resp.text)
        assert any(e.get("type") == "error" and e.get("error_code") == "RATE_LIMIT_EXCEEDED" for e in mid_events)
        assert mid_events[-1]["type"] == "error"

        saved_mid_msgs = (
            await db_session.execute(
                select(Message).where(Message.conversation_id == mid_err_conv).order_by(Message.created_at)
            )
        ).scalars().all()
        assert len(saved_mid_msgs) == 2
        assert saved_mid_msgs[1].role == "assistant"
        assert saved_mid_msgs[1].content == "Partial answer"

        _flush_active_client()
        mid_root = _assert_valid_trace_hierarchy(ls_server.all_runs())
        assert mid_root.get("error")
        assert mid_root["extra"]["metadata"]["partial"] is True
        assert mid_root["extra"]["metadata"]["accumulated_chars"] == len("Partial answer")

        # 3c. Client disconnect (await gen.aclose() mid-stream after partial tokens)
        ls_server.clear()
        disc_conv = Conversation(user_id="test-user-id", title="New Conversation")
        db_session.add(disc_conv)
        await db_session.commit()

        chat_svc = ChatService(db_session)
        stream_ctx_closed = False

        def _mark_closed() -> None:
            nonlocal stream_ctx_closed
            stream_ctx_closed = True

        disc_sse = _make_stream_context(
            [
                'data: {"model":"google/gemini-3.8-flash","provider":"Google","choices":[{"delta":{"content":"Partial "}}]}',
                'data: {"model":"google/gemini-3.8-flash","provider":"Google","choices":[{"delta":{"content":"before "}}]}',
                'data: {"model":"google/gemini-3.8-flash","provider":"Google","choices":[{"delta":{"content":"disconnect"},"finish_reason":"stop"}]}',
                "data: [DONE]",
            ],
            on_exit=_mark_closed,
        )

        token_cid = correlation_id_var.set("cid-lifecycle-disconnect")
        yielded_events: list[dict[str, Any]] = []
        try:
            with patch("httpx.AsyncClient.stream", return_value=disc_sse):
                gen = chat_svc.stream_message(
                    conversation_id=disc_conv.id,
                    user_id="test-user-id",
                    content="Explain photosynthesis step by step",
                    explanation_mode="general",
                )
                try:
                    async for frame in gen:
                        evt = json.loads(frame.replace("data: ", "", 1).strip())
                        yielded_events.append(evt)
                        if evt.get("type") == "token":
                            break
                finally:
                    # Must NOT raise RuntimeError: async generator ignored GeneratorExit
                    await gen.aclose()
        finally:
            correlation_id_var.reset(token_cid)

        assert stream_ctx_closed is True
        assert not any(e.get("type") == "done" for e in yielded_events)
        assert any(e.get("type") == "token" and "Partial " in (e.get("content") or "") for e in yielded_events)
        await asyncio.sleep(0.15)

        saved_disc_msgs = (
            await db_session.execute(
                select(Message).where(Message.conversation_id == disc_conv.id).order_by(Message.created_at)
            )
        ).scalars().all()
        assert len(saved_disc_msgs) == 2
        assert saved_disc_msgs[1].role == "assistant"
        assert saved_disc_msgs[1].content.startswith("Partial")

        _flush_active_client()
        disc_runs = ls_server.all_runs()
        disc_root = _assert_valid_trace_hierarchy(disc_runs)
        assert disc_root["end_time"] is not None
        assert disc_root.get("error") is None
        disc_meta = disc_root["extra"]["metadata"]
        assert disc_meta["route"] == "DIRECT"
        assert disc_meta["accumulated_chars"] > 0

        # 3d. RoutingService._llm_route early break on ROUTE: RAG\nQUERY: ...
        ls_server.clear()
        router_closed_immediately = False

        def _on_router_stream_exit() -> None:
            nonlocal router_closed_immediately
            router_closed_immediately = True

        router_sse = _make_stream_context(
            [
                'data: {"model":"google/gemini-3.8-flash","provider":"Google","choices":[{"delta":{"content":"ROUTE: RAG\\n"}}]}',
                'data: {"model":"google/gemini-3.8-flash","provider":"Google","choices":[{"delta":{"content":"QUERY: Newton laws of motion\\n"}}]}',
                'data: {"model":"google/gemini-3.8-flash","provider":"Google","choices":[{"delta":{"content":"IGNORED TRAILING CHUNK"}}]}',
                "data: [DONE]",
            ],
            on_exit=_on_router_stream_exit,
        )

        token_r = correlation_id_var.set("cid-router-early-break")
        try:
            with patch("httpx.AsyncClient.stream", return_value=router_sse):
                dec, standalone_q = await routing_service.route_query(
                    "Compare classical mechanics and everyday motion",
                    RAGRequestContext(app_mode=AppMode.STUDENT, board="CBSE", class_grade="10"),
                )
        finally:
            correlation_id_var.reset(token_r)

        assert dec == RouteDecision.RAG
        assert standalone_q == "Newton laws of motion"
        assert router_closed_immediately is True

        _flush_active_client()
        router_runs = ls_server.all_runs()
        router_root = _assert_valid_trace_hierarchy(router_runs, expected_root_name="RoutingService.route_query")
        llm_child = _find_runs_by_name(router_runs, "OpenRouterService.generate_response_stream")
        assert len(llm_child) == 1
        assert llm_child[0]["trace_id"] == router_root["trace_id"]
        assert llm_child[0]["end_time"] is not None
        assert llm_child[0].get("error") is None
        assert llm_child[0]["extra"]["metadata"]["early_stopped"] is True
        assert llm_child[0]["extra"]["metadata"]["finish_reason"] == "early_stop"

        # 3e. Retrieval DB rollback during stream_message must not crash persistence with MissingGreenlet
        ls_server.clear()
        _patch_local_e5(monkeypatch)
        orig_execute = db_session.execute

        async def _fail_syllabus_sql(statement: Any, params: Any = None, *args: Any, **kwargs: Any):
            sql_text = str(statement)
            if "SELECT 1 FROM syllabus_chunks" in sql_text:
                res = MagicMock()
                res.fetchall.return_value = [(1,)]
                return res
            if "syllabus_chunks" in sql_text:
                raise RuntimeError("Simulated pgvector outage")
            return await orig_execute(statement, params, *args, **kwargs)

        monkeypatch.setattr(db_session, "execute", _fail_syllabus_sql)
        rollback_resp = await client.post(
            f"/api/v1/chat/conversations/{conv_id}/messages/stream",
            headers={"X-Correlation-ID": "cid-lifecycle-retrieval-rollback"},
            json={
                "content": "Explain Chapter 1 chemical reactions",
                "explanation_mode": "general",
                "client_message_id": "obs-life-rb-1",
                "app_mode": "student",
                "board": "CBSE",
                "class_grade": "10",
                "subject": "Science",
            },
        )
        assert rollback_resp.status_code == 200
        rollback_events = _parse_sse_events(rollback_resp.text)
        assert any(
            e.get("type") == "token" and "Unable to retrieve curriculum references" in e.get("content", "")
            for e in rollback_events
        )
        assert rollback_events[-1]["type"] == "done"

        flush_langsmith(timeout_seconds=3.0)
        rb_root = _assert_valid_trace_hierarchy(ls_server.all_runs())
        assert rb_root["extra"]["metadata"]["evidence_outcome"] == "RETRIEVAL_ERROR"


# ── 4. Concurrent isolation across parallel HTTP/SSE requests ────────────────


@pytest.mark.asyncio
async def test_concurrent_isolation_across_parallel_http_streams(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_local_e5(monkeypatch)
    monkeypatch.setattr(openrouter_service, "_api_key", "sk-or-v1-test-concurrency")

    db_path = tmp_path / "concurrent_tracing.db"
    conc_engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_path}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )
    async with conc_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    conc_factory = async_sessionmaker(conc_engine, expire_on_commit=False)

    num_requests = 6
    conv_ids: list[str] = []
    async with conc_factory() as seed_session:
        for idx in range(num_requests):
            uid = f"conc-user-{idx}"
            seed_session.add(LearnerContextProjection(user_id=uid, education_mode="general", account_status="active"))
            conv = Conversation(user_id=uid, title="New Conversation")
            seed_session.add(conv)
            await seed_session.flush()
            conv_ids.append(conv.id)
        await seed_session.commit()

    async def _override_get_db():
        async with conc_factory() as session:
            yield session

    async def _override_user_id(request: Request) -> str:
        return request.headers.get("X-Test-User-ID", "conc-user-0")

    def _concurrent_stream(*args: Any, **kwargs: Any):
        payload = kwargs.get("json") or {}
        messages = payload.get("messages") or []
        user_content = messages[-1]["content"] if messages else ""
        idx = next(i for i in range(num_requests) if f"token-{i}" in user_content.lower())
        expected_finish = "stop" if idx % 2 == 0 else "length"
        expected_model = "google/gemini-3.8-flash" if idx % 2 == 0 else "google/gemini-2.5-flash"
        delay = 0.015 * ((num_requests - idx) + 1)
        return _make_stream_context(
            [
                f'data: {{"model":{json.dumps(expected_model)},"provider":"Google","choices":[{{"delta":{{"content":"resp-{idx}-a "}}}}]}}',
                f'data: {{"model":{json.dumps(expected_model)},"provider":"Google","choices":[{{"delta":{{"content":"resp-{idx}-b"}},"finish_reason":{json.dumps(expected_finish)}}}]}}',
                f'data: {{"choices":[],"usage":{{"prompt_tokens":{10 + idx},"completion_tokens":{5 + idx},"total_tokens":{15 + 2 * idx}}}}}',
                "data: [DONE]",
            ],
            delay_per_line=delay,
        )

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_current_user_id] = _override_user_id

    try:
        with recording_langsmith_server() as ls_server:
            _configure_recording_langsmith(monkeypatch, ls_server.endpoint, capture_content=True)

            with _openrouter_http_mock(stream_side_effect=_concurrent_stream):
                async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as conc_client:

                    async def _run_one(idx: int):
                        cid = f"corr-concurrent-{idx}"
                        uid = f"conc-user-{idx}"
                        resp = await conc_client.post(
                            f"/api/v1/chat/conversations/{conv_ids[idx]}/messages/stream",
                            headers={"X-Correlation-ID": cid, "X-Test-User-ID": uid},
                            json={
                                "content": f"Say hello token-{idx}",
                                "explanation_mode": "general",
                                "client_message_id": f"obs-conc-{idx}",
                            },
                        )
                        return idx, cid, uid, resp

                    results = await asyncio.gather(*(_run_one(i) for i in range(num_requests)))

            flush_langsmith(timeout_seconds=4.0)
            roots = ls_server.root_runs()
            assert len(roots) == num_requests

            seen_trace_ids: set[str] = set()
            roots_by_cid = {r["extra"]["metadata"]["correlation_id"]: r for r in roots}
            assert len(roots_by_cid) == num_requests

            for idx, cid, uid, resp in results:
                assert resp.status_code == 200
                assert resp.headers.get("X-Correlation-ID") == cid
                events = _parse_sse_events(resp.text)
                done_evt = events[-1]
                expected_finish = "stop" if idx % 2 == 0 else "length"
                expected_model = "google/gemini-3.8-flash" if idx % 2 == 0 else "google/gemini-2.5-flash"
                assert done_evt["type"] == "done"
                assert done_evt["finish_reason"] == expected_finish

                root = roots_by_cid[cid]
                trace_id = root["trace_id"]
                assert trace_id not in seen_trace_ids
                seen_trace_ids.add(trace_id)

                root_meta = root["extra"]["metadata"]
                assert root_meta["user_id"] == pseudonymize_id(uid)
                assert root_meta["finish_reason"] == expected_finish
                assert root_meta["model_used"] == expected_model

                trace_runs = ls_server.runs_for_trace(trace_id)
                _assert_valid_trace_hierarchy(trace_runs)
                llm_runs = _find_runs_by_name(trace_runs, "OpenRouterService.generate_response_stream")
                assert len(llm_runs) == 1
                assert llm_runs[0]["extra"]["metadata"]["finish_reason"] == expected_finish
                assert llm_runs[0]["extra"]["metadata"]["model_used"] == expected_model
    finally:
        app.dependency_overrides.clear()
        await conc_engine.dispose()


# ── 5. Privacy redaction (capture_content=False) & single-rate deterministic sampling ──


@pytest.mark.asyncio
async def test_privacy_redaction_capture_content_false_and_single_rate_sampling(
    client: AsyncClient,
    db_session: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_local_e5(monkeypatch)
    monkeypatch.setattr(openrouter_service, "_api_key", "sk-or-v1-test-privacy")
    await db_session.merge(
        LearnerContextProjection(
            user_id="test-user-id",
            context_version=1,
            education_mode="general",
            board=None,
            class_grade=None,
            subject=None,
            preferred_language="en",
            account_status="active",
        )
    )
    await db_session.commit()

    prompt_canary = "SECRET_PROMPT_CANARY_8192"
    chunk_canary = "SECRET_CHUNK_CANARY_5512"
    response_canary = "SECRET_RESPONSE_CANARY_9044"
    bearer_canary = "secret-canary-token-7711"

    with recording_langsmith_server() as ls_server:
        _configure_recording_langsmith(
            monkeypatch,
            ls_server.endpoint,
            capture_content=False,
            sample_rate=1.0,
        )

        conv_resp = await client.post("/api/v1/chat/conversations")
        conv_id = conv_resp.json()["id"]

        _wrap_db_with_rag_rows(
            monkeypatch,
            db_session,
            [
                _make_authorized_chunk_row(
                    content=(
                        f"{chunk_canary} chemical reactions involve covalent bonding and magnesium oxide formation "
                        "in CBSE Class 10 Science."
                    )
                )
            ],
        )

        sse_lines = [
            f'data: {{"model":"google/gemini-3.8-flash","provider":"Google","choices":[{{"delta":{{"content":{json.dumps(response_canary)}}},"finish_reason":"stop"}}]}}',
            "data: [DONE]",
        ]
        with patch("httpx.AsyncClient.stream", return_value=_make_stream_context(sse_lines)):
            resp = await client.post(
                f"/api/v1/chat/conversations/{conv_id}/messages/stream",
                headers={"X-Correlation-ID": "cid-privacy-redaction-1"},
                json={
                    "content": f"Explain Chapter 1 {prompt_canary} Bearer {bearer_canary}",
                    "explanation_mode": "general",
                    "client_message_id": "obs-priv-1",
                    "app_mode": "student",
                    "board": "CBSE",
                    "class_grade": "10",
                    "subject": "Science",
                    "query_embedding": [1.0 / (384 ** 0.5)] * 384,
                    "embedding_query": f"explain chapter 1 {prompt_canary.lower()} bearer {bearer_canary.lower()}",
                    "embedding_model_id": "intfloat/multilingual-e5-small",
                    "embedding_version": "1.0",
                },
            )
        assert resp.status_code == 200

        _flush_active_client()
        assert len(ls_server.raw_batches) > 0
        assert "POST /runs/batch" in ls_server.request_paths
        runs = ls_server.all_runs()
        root = _assert_valid_trace_hierarchy(runs)

        # Verify no canary content, secret tokens, or 384-dim vectors appear in ANY run field
        all_strings = _collect_all_strings(runs)
        joined = "\n".join(all_strings)
        assert prompt_canary not in joined
        assert chunk_canary not in joined
        assert response_canary not in joined
        assert bearer_canary not in joined
        assert not _contains_float_vector(runs)

        # Idempotent user_id across inputs and metadata
        expected_uid = pseudonymize_id("test-user-id")
        assert root["inputs"]["user_id"] == expected_uid
        assert root["extra"]["metadata"]["user_id"] == expected_uid
        assert expected_uid is not None and expected_uid.startswith("uid_")

        # Scalar RAG diagnostics remain visible
        retrieve = _find_runs_by_name(runs, "SupabaseRetrievalService.retrieve")[0]
        assert retrieve["extra"]["metadata"]["evidence_outcome"] == "SUFFICIENT"
        assert retrieve["extra"]["metadata"]["result_count"] == 1
        assert isinstance(retrieve["extra"]["metadata"]["search_time_ms"], (int, float))
        assert retrieve["extra"]["metadata"]["top_normalized_score"] == pytest.approx(1.0)
        assert root["extra"]["metadata"]["citation_count"] == 1
        embed_outputs = [r.get("outputs") for r in _find_runs_by_name(runs, "embed_query")]
        assert all(out == {"embedding_dim": 384} for out in embed_outputs)

    # Part B: Single-rate deterministic sampling at langsmith_sample_rate=0.5
    with recording_langsmith_server() as ls_server:
        ls_client = _configure_recording_langsmith(
            monkeypatch,
            ls_server.endpoint,
            capture_content=False,
            sample_rate=0.5,
        )
        assert ls_client.tracing_sample_rate is None

        sampled_cids: list[str] = []
        unsampled_cids: list[str] = []
        idx = 0
        while len(sampled_cids) < 6 or len(unsampled_cids) < 6:
            cid = f"deterministic-sample-cid-{idx}"
            if should_sample_trace(cid):
                if len(sampled_cids) < 6:
                    sampled_cids.append(cid)
            else:
                if len(unsampled_cids) < 6:
                    unsampled_cids.append(cid)
            idx += 1

        _wrap_db_with_rag_rows(monkeypatch, db_session, [_make_authorized_chunk_row()])

        for cid in sampled_cids + unsampled_cids:
            ret_resp = await client.post(
                "/api/v1/retrieve",
                headers={"X-Correlation-ID": cid},
                json={
                    "query": "chemical reactions magnesium",
                    "context": {
                        "app_mode": "student",
                        "board": "CBSE",
                        "class_grade": "10",
                        "subject": "Science",
                    },
                    "top_k": 5,
                },
            )
            assert ret_resp.status_code == 200

        flush_langsmith(timeout_seconds=3.0)
        recorded_roots = ls_server.root_runs()
        recorded_cids = {r["extra"]["metadata"]["correlation_id"] for r in recorded_roots}
        assert recorded_cids == set(sampled_cids)
        assert recorded_cids.isdisjoint(set(unsampled_cids))


# ── 6. Fail-open resilience across LangSmith HTTP 500, SDK errors, and disabled ──


async def _exercise_all_core_operations(
    db_session: Any,
    conv_id: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_local_e5(monkeypatch)
    monkeypatch.setattr(openrouter_service, "_api_key", "sk-or-v1-test-fail-open")
    _wrap_db_with_rag_rows(monkeypatch, db_session, [_make_authorized_chunk_row()])

    # 1. EmbeddingService.embed_query
    vec = await embedding_service.embed_query("Explain chemical reactions")
    assert len(vec) == 384

    # 2. SupabaseRetrievalService.retrieve
    from app.services.supabase_retrieval_service import ClientEmbeddingPayload, _client_embedding_ctx
    tok_ex = _client_embedding_ctx.set(
        ClientEmbeddingPayload(
            query_embedding=tuple([1.0 / (384 ** 0.5)] * 384),
            embedding_query="chemical reactions magnesium",
            embedding_model_id="intfloat/multilingual-e5-small",
            embedding_version="1.0",
        )
    )
    try:
        ret = await SupabaseRetrievalService(db_session).retrieve(
            "chemical reactions magnesium",
            RAGRequestContext(app_mode=AppMode.STUDENT, board="CBSE", class_grade="10", subject="Science"),
        )
    finally:
        _client_embedding_ctx.reset(tok_ex)
    assert ret.evidence_outcome == EvidenceOutcome.SUFFICIENT

    # 3. RoutingService.route_query
    dec, _ = await RoutingService().route_query(
        "Hello!",
        RAGRequestContext(app_mode=AppMode.GENERAL),
    )
    assert dec == RouteDecision.DIRECT

    # 4. OpenRouterService.generate_response
    fake_post_resp = MagicMock()
    fake_post_resp.status_code = 200
    fake_post_resp.json.return_value = {
        "model": "google/gemini-3.8-flash",
        "provider": "Google",
        "choices": [{"message": {"content": "Fail-open OK"}, "finish_reason": "stop"}],
    }
    with _openrouter_http_mock(post_return_value=fake_post_resp):
        gen_text = await openrouter_service.generate_response([{"role": "user", "content": "Hi"}])
        assert gen_text == "Fail-open OK"

        # 5. ChatService.send_message
        chat_svc = ChatService(db_session)
        _u_msg, a_msg = await chat_svc.send_message(
            conversation_id=conv_id,
            user_id="test-user-id",
            content="Explain Ohm law",
            explanation_mode="general",
        )
        assert a_msg.content == "Fail-open OK"

    # 6. ChatService.stream_message
    sse_lines = [
        'data: {"model":"google/gemini-3.8-flash","provider":"Google","choices":[{"delta":{"content":"Stream OK"},"finish_reason":"stop"}]}',
        "data: [DONE]",
    ]
    with patch("httpx.AsyncClient.stream", return_value=_make_stream_context(sse_lines)):
        frames: list[str] = []
        async with aclosing(
            chat_svc.stream_message(
                conversation_id=conv_id,
                user_id="test-user-id",
                content="Say hi",
                explanation_mode="general",
            )
        ) as stream:
            async for frame in stream:
                frames.append(frame)
        events = _parse_sse_events("".join(frames))
        assert events[-1]["type"] == "done"
        assert any(e.get("type") == "token" and e.get("content") == "Stream OK" for e in events)


@pytest.mark.asyncio
async def test_fail_open_resilience_when_langsmith_errors_or_disabled(
    db_session: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await db_session.merge(
        LearnerContextProjection(
            user_id="test-user-id",
            context_version=1,
            education_mode="general",
            board=None,
            class_grade=None,
            subject=None,
            preferred_language="en",
            account_status="active",
        )
    )
    conv = Conversation(user_id="test-user-id", title="New Conversation")
    db_session.add(conv)
    await db_session.commit()

    # Mode A: LangSmith endpoint returns HTTP 500
    with recording_langsmith_server(force_error_status=500) as err_server:
        _configure_recording_langsmith(monkeypatch, err_server.endpoint)
        await _exercise_all_core_operations(db_session, conv.id, monkeypatch)
        flush_langsmith(timeout_seconds=1.5)
        assert len(err_server.request_paths) > 0

    # Mode B: Client.create_run / update_run raise RuntimeError directly
    reset_langsmith_state()
    monkeypatch.setattr(settings, "observability_enabled", True)
    monkeypatch.setattr(settings, "langsmith_tracing", True)
    monkeypatch.setattr(settings, "langsmith_api_key", "lsv2_pt_boom_client")
    monkeypatch.setattr(settings, "langsmith_sample_rate", 1.0)

    boom_client = MagicMock(auto_batch_tracing=False)
    boom_client.create_run.side_effect = RuntimeError("LangSmith create_run unavailable")
    boom_client.update_run.side_effect = RuntimeError("LangSmith update_run unavailable")
    monkeypatch.setattr(langsmith_config, "_langsmith_client", boom_client)
    await _exercise_all_core_operations(db_session, conv.id, monkeypatch)

    # Mode C: settings.langsmith_tracing = False emits 0 runs while completing normally
    with recording_langsmith_server() as disabled_server:
        monkeypatch.setattr(settings, "observability_enabled", True)
        monkeypatch.setattr(settings, "langsmith_tracing", False)
        monkeypatch.setattr(settings, "langsmith_api_key", "lsv2_pt_disabled_key")
        monkeypatch.setattr(settings, "langsmith_endpoint", disabled_server.endpoint)
        configure_langsmith()
        await _exercise_all_core_operations(db_session, conv.id, monkeypatch)
        flush_langsmith(timeout_seconds=1.0)
        assert disabled_server.all_runs() == []
        assert disabled_server.posts == []


@pytest.mark.asyncio
async def test_chat_service_sync_and_sse_fail_open_403_unreachable_timeout_and_disabled(
    db_session: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify ChatService sync & SSE streaming succeed across disabled, 403, unreachable, and timeout LangSmith modes."""
    import http.server
    import json
    import threading
    import time
    from app.services.chat_service import ChatService
    from app.services.openrouter_service import openrouter_service

    await db_session.merge(
        LearnerContextProjection(
            user_id="test-user-id",
            context_version=1,
            education_mode="general",
            board=None,
            class_grade=None,
            subject=None,
            preferred_language="en",
            account_status="active",
        )
    )
    conv = Conversation(user_id="test-user-id", title="New Conversation")
    db_session.add(conv)
    await db_session.commit()

    async def _fake_generate_response(*args: Any, **kwargs: Any) -> str:
        return "Mocked sync answer"

    async def _fake_generate_response_stream(*args: Any, **kwargs: Any):
        openrouter_service.last_finish_reason = "stop"
        yield "Mocked "
        yield "SSE answer"

    async def _fake_generate_title(first_message: str) -> str:
        return "Audit Chat"

    monkeypatch.setattr(openrouter_service, "generate_response", _fake_generate_response)
    monkeypatch.setattr(openrouter_service, "generate_response_stream", _fake_generate_response_stream)
    monkeypatch.setattr(openrouter_service, "generate_title", _fake_generate_title)
    monkeypatch.setattr("app.services.chat_service._generate_title", _fake_generate_title)

    service = ChatService(db_session)

    async def _assert_sync_and_sse_succeed() -> None:
        user_msg, assistant_msg = await service.send_message(
            conversation_id=conv.id,
            user_id="test-user-id",
            content="What is 2 + 2?",
        )
        assert user_msg.content == "What is 2 + 2?"
        assert assistant_msg.content == "Mocked sync answer"

        events = []
        async for raw_evt in service.stream_message(
            conversation_id=conv.id,
            user_id="test-user-id",
            content="What is 2 + 2?",
            app_mode="general",
        ):
            assert raw_evt.startswith("data: ")
            events.append(json.loads(raw_evt[len("data: "):].strip()))

        event_types = [e["type"] for e in events]
        assert event_types[0] == "metadata"
        assert "route" in event_types
        assert "token" in event_types
        assert event_types[-1] == "done"
        assert events[-1]["truncated"] is False
        assert "".join(e["content"] for e in events if e["type"] == "token") == "Mocked SSE answer"

    # 1. Disabled
    reset_langsmith_state()
    monkeypatch.setattr(settings, "observability_enabled", True)
    monkeypatch.setattr(settings, "langsmith_tracing", False)
    monkeypatch.setattr(settings, "langsmith_api_key", None)
    configure_langsmith()
    await _assert_sync_and_sse_succeed()
    flush_langsmith(timeout_seconds=0.3)

    # 2. HTTP 403 Forbidden
    with recording_langsmith_server(force_error_status=403) as forbidden_server:
        _configure_recording_langsmith(monkeypatch, forbidden_server.endpoint)
        await _assert_sync_and_sse_succeed()
        t0 = time.perf_counter()
        flush_langsmith(timeout_seconds=0.4)
        assert (time.perf_counter() - t0) < 2.0

    # 3. Unreachable endpoint
    reset_langsmith_state()
    monkeypatch.setattr(settings, "observability_enabled", True)
    monkeypatch.setattr(settings, "langsmith_tracing", True)
    monkeypatch.setattr(settings, "langsmith_api_key", "lsv2_pt_unreachable")
    monkeypatch.setattr(settings, "langsmith_endpoint", "http://127.0.0.1:59999")
    monkeypatch.setattr(settings, "langsmith_sample_rate", 1.0)
    configure_langsmith()
    await _assert_sync_and_sse_succeed()
    t0 = time.perf_counter()
    flush_langsmith(timeout_seconds=0.4)
    assert (time.perf_counter() - t0) < 2.0

    # 4. Slow / timing-out LangSmith server
    class _SlowHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            time.sleep(1.5)
            self.send_response(200)
            self.end_headers()

        def do_POST(self) -> None:
            time.sleep(1.5)
            self.send_response(202)
            self.end_headers()

        def log_message(self, format: str, *args: Any) -> None:
            return

    slow_server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _SlowHandler)
    slow_thread = threading.Thread(target=slow_server.serve_forever, daemon=True)
    slow_thread.start()
    try:
        slow_ep = f"http://127.0.0.1:{slow_server.server_address[1]}"
        _configure_recording_langsmith(monkeypatch, slow_ep)
        await _assert_sync_and_sse_succeed()
        t0 = time.perf_counter()
        flush_langsmith(timeout_seconds=0.4)
        elapsed = time.perf_counter() - t0
        assert elapsed < 1.5, f"flush_langsmith blocked too long: {elapsed:.2f}s"
    finally:
        slow_server.shutdown()
        slow_server.server_close()


@pytest.mark.asyncio
async def test_langsmith_root_trace_finalized_before_terminal_sse_event(
    client: AsyncClient,
    db_session: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Phase 5: LangSmith root trace metadata & end=True must complete before terminal SSE done emits."""
    monkeypatch.setattr(openrouter_service, "_api_key", "sk-or-v1-test-trace-order")
    await db_session.merge(
        LearnerContextProjection(
            user_id="test-user-id",
            context_version=1,
            education_mode="general",
            board=None,
            class_grade=None,
            subject=None,
            preferred_language="en",
            account_status="active",
        )
    )
    await db_session.commit()

    with recording_langsmith_server() as ls_server:
        _configure_recording_langsmith(monkeypatch, ls_server.endpoint, capture_content=True)
        create_resp = await client.post("/api/v1/chat/conversations")
        assert create_resp.status_code == 201
        conv_id = create_resp.json()["id"]

        order_log: list[tuple[str, Any]] = []
        from app.services import chat_service as chat_service_module

        real_update_run = chat_service_module.safe_update_run

        def _spy_update_run(run: Any, *args: Any, **kwargs: Any) -> Any:
            if getattr(run, "name", None) == "EduNova AI Request" and kwargs.get("end"):
                meta = kwargs.get("metadata") or {}
                order_log.append(
                    (
                        "root_end",
                        {
                            "has_evidence_outcome": "evidence_outcome" in meta,
                            "has_citation_count": "citation_count" in meta,
                        },
                    )
                )
            return real_update_run(run, *args, **kwargs)

        async def _fake_tokens(*args: Any, **kwargs: Any):
            yield "Trace "
            yield "ordered"

        monkeypatch.setattr(chat_service_module, "safe_update_run", _spy_update_run)
        svc = ChatService(db_session)
        with patch(
            "app.services.chat_service.openrouter_service.generate_response_stream",
            side_effect=_fake_tokens,
        ):
            async for frame in svc.stream_message(
                conversation_id=conv_id,
                user_id="test-user-id",
                content="Verify trace flush order",
                explanation_mode="general",
                client_message_id="obs-trace-order-1",
            ):
                if frame.startswith("data: "):
                    evt = json.loads(frame.replace("data: ", "", 1).strip())
                    if evt.get("type") == "done":
                        order_log.append(("sse_done", evt.get("assistant_message_id")))

        assert [item[0] for item in order_log] == ["root_end", "sse_done"]
        assert order_log[0][1] == {
            "has_evidence_outcome": True,
            "has_citation_count": True,
        }
        _flush_active_client()
        root_run = _assert_valid_trace_hierarchy(ls_server.all_runs())
        assert root_run["end_time"] is not None
        assert "evidence_outcome" in root_run["extra"]["metadata"]
        assert "citation_count" in root_run["extra"]["metadata"]
