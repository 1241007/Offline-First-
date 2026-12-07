---
phase: 2
plan: 1
wave: 1
depends_on: []
files_modified:
  - backend/app/observability/redaction.py
  - backend/app/observability/langsmith_config.py
  - backend/app/observability/tracing.py
  - backend/app/observability/__init__.py
  - backend/tests/test_observability_foundation.py
autonomous: true
gap_closure: false
must_haves:
  truths:
    - "pseudonymize_id is idempotent across repeated redaction passes so inputs.user_id and metadata.user_id match identically"
    - "redact_payload hides output, query, query_used, text, texts, first_message, standalone_query, response, chunk, grounded_context, and combined_memory when capture_content=False while preserving RAG/routing diagnostic scalars"
    - "configure_langsmith does not double-sample deterministic should_sample_trace decisions via Client.tracing_sample_rate"
    - "backend/app/observability/tracing.py provides fail-open safe_trace, safe_traceable, ExtractedUsageMetadata mapping, and concurrency-safe per-call ContextVar LLM telemetry"
  artifacts:
    - "backend/app/observability/redaction.py"
    - "backend/app/observability/langsmith_config.py"
    - "backend/app/observability/tracing.py"
    - "backend/tests/test_observability_foundation.py"
  key_links:
    - "tracing.safe_trace and tracing.safe_traceable dynamically evaluate langsmith_config.is_langsmith_enabled, langsmith_config.should_sample_trace, and redaction helpers"
---

# Plan 2.1: Fail-Open Tracing Primitives, Redaction Fixes & Single-Sampling Alignment

## Objective
Fix the Phase 1 redaction (`CONTENT_KEYS` gaps and double-hashing of `user_id`) and double-sampling (`Client.tracing_sampling_rate` vs `should_sample_trace`) hazards identified in `.gsd/phases/2/RESEARCH.md`, and create `backend/app/observability/tracing.py` with fail-open trace wrappers, schema-validated `ExtractedUsageMetadata` mapping, and `ContextVar`-isolated per-call LLM telemetry for Phase 2 services.

## Context
Load these files for context:
- `.gsd/SPEC.md`
- `.gsd/phases/2/RESEARCH.md`
- `backend/app/observability/redaction.py`
- `backend/app/observability/langsmith_config.py`
- `backend/tests/test_observability_foundation.py`

## Tasks

<task type="auto">
  <name>Fix telemetry redaction gaps and eliminate double-sampling in LangSmith config</name>
  <files>
    backend/app/observability/redaction.py
    backend/app/observability/langsmith_config.py
  </files>
  <action>
    Update Phase 1 observability modules to resolve the critical privacy and sampling findings from `.gsd/phases/2/RESEARCH.md`:
    1. In `backend/app/observability/redaction.py`:
       - Expand `CONTENT_KEYS` (`lines 70-84`) to include `"output"`, `"query"`, `"query_used"`, `"text"`, `"texts"`, `"first_message"`, `"standalone_query"`, `"response"`, `"chunk"`, `"grounded_context"`, and `"combined_memory"` so `@traceable` string returns (`{"output": ...}`), query/embedding inputs, and diagnostic `query`/`query_used` fields are summarized when `capture_content=False`.
       - Make `pseudonymize_id(raw_id: Optional[str]) -> Optional[str]` (`lines 121-133`) idempotent by compiling `_PSEUDONYM_RE = re.compile(r"^uid_[0-9a-f]{16}$")` and returning `text` unchanged when it already matches `_PSEUDONYM_RE`. This prevents `Client._hide_run_metadata` from double-hashing `user_id` already pseudonymized by `build_trace_metadata`.
    2. In `backend/app/observability/langsmith_config.py`:
       - Remove `"LANGSMITH_TRACING_SAMPLING_RATE": str(sample_rate)` from `env_updates` (`line 170`) and ensure `"LANGSMITH_TRACING_SAMPLING_RATE"` is popped from `os.environ` when managed/present so the SDK does not apply a second random coin flip.
       - Set `"tracing_sampling_rate": None` in `client_kwargs` (`line 189`) instead of `sample_rate` so deterministic `should_sample_trace(correlation_id)` + `tracing_context(enabled=False)` is the single authoritative sampling gate (keep `sample_rate` in `signature` and startup logs).
    AVOID: Adding `"error_detail"`, `"route"`, `"decision"`, `"evidence_outcome"`, `"result_count"`, `"top_score"`, `"citation_count"`, or `"course_id"` to `CONTENT_KEYS`, because diagnostic scalars must remain visible when `capture_content=False`.
    AVOID: Mutating caller-owned dictionaries in `redact_payload`.
  </action>
  <verify>.\backend\.venv\Scripts\python.exe -c "import sys; sys.path.insert(0, 'backend'); from app.observability.redaction import pseudonymize_id, redact_payload; p = pseudonymize_id('raw-user-99'); assert pseudonymize_id(p) == p; r = redact_payload({'output': 'secret ans', 'query': 'my question', 'query_used': 'my q', 'text': 'hello', 'first_message': 'hi', 'standalone_query': 'sq', 'user_id': p, 'evidence_outcome': 'SUFFICIENT', 'error_detail': 'Missing board'}, capture_content=False); assert all(r[k].startswith('[REDACTED len=') for k in ('output', 'query', 'query_used', 'text', 'first_message', 'standalone_query')); assert r['user_id'] == p and r['evidence_outcome'] == 'SUFFICIENT' and r['error_detail'] == 'Missing board'; print('OK')"</verify>
  <done>`pseudonymize_id` is idempotent, all new content keys are summarized when `capture_content=False` while scalar diagnostics stay intact, and `configure_langsmith()` avoids double-sampling.</done>
</task>

<task type="auto">
  <name>Create fail-open tracing helpers, ExtractedUsageMetadata mapper, and per-call LLM telemetry scope</name>
  <files>
    backend/app/observability/tracing.py
    backend/app/observability/__init__.py
  </files>
  <action>
    Create `backend/app/observability/tracing.py` and re-export key helpers in `backend/app/observability/__init__.py`:
    1. **Fail-open LangSmith runtime resolution**:
       - Import `trace`, `tracing_context`, `get_current_run_tree`, `get_tracing_context`, `traceable` from `langsmith.run_helpers` inside defensive `try ... except Exception:`.
       - `resolve_trace_client()`: checks `get_tracing_context().get("client")` -> `get_langsmith_client()` -> if `is_langsmith_enabled()`, calls `configure_langsmith()`, failing open to `None` on errors.
       - `is_request_tracing_active(correlation_id: Optional[str] = None) -> bool`: returns `False` if `get_tracing_context().get("enabled") is False`; returns `True` if `get_current_run_tree() is not None`; otherwise returns `bool(is_langsmith_enabled() and should_sample_trace(correlation_id or correlation_id_var.get() or None) and resolve_trace_client() is not None)`.
       - `safe_get_current_run_tree() -> Any`: fail-open wrapper around `get_current_run_tree()`.
    2. **Redaction processors for `@traceable` and `safe_trace`**:
       - `traceable_redact_inputs(inputs: dict[str, Any]) -> dict[str, Any]`: strips `"self"` / `"cls"` and sanitizes via `_redact_run_dict`.
       - `traceable_redact_outputs(outputs: Any) -> dict[str, Any]`:
         - Collapses a vector (`list`/`tuple` of numeric values) to `{"embedding_dim": len(outputs)}`, and batch vectors (`list` of `list` of numeric values) to `{"embedding_count": len(outputs), "embedding_dim": len(outputs[0]) if outputs else 0}`.
         - Converts Pydantic models via `model_dump(mode="json")`; when the dict represents a `RetrieveResponse` (`"evidence_outcome"` and `"chunks"` keys) and `not settings.langsmith_capture_content`, replaces `"chunks"` with `{"result_count": len(chunks), "chunk_ids": [c.get("chunk_id") for c in chunks if isinstance(c, Mapping)]}` before `_redact_run_dict` so textbook chunks are never leaked when `capture_content=False`.
         - Wraps bare `str` as `{"output": outputs}` before `_redact_run_dict` so `"output"` obeys `CONTENT_KEYS` and `redact_secrets`.
    3. **Schema-safe `ExtractedUsageMetadata` mapping**:
       - `normalize_openrouter_usage(raw_usage: Any) -> Optional[dict[str, Any]]`: accepts both raw OpenRouter keys (`prompt_tokens`, `completion_tokens`, `total_tokens`, `cost`, `prompt_tokens_details`, `completion_tokens_details`) and already-normalized LangSmith keys (`input_tokens`, `output_tokens`, `total_tokens`, `total_cost`, `input_cost`, `output_cost`, `input_token_details`, `output_token_details`). Enforce `isinstance(v, int) and not isinstance(v, bool)` for token counts and finite float conversion for costs; compute `total_tokens` when both `input_tokens` and `output_tokens` exist and `total_tokens` is missing; map `cached_tokens` -> `input_token_details["cache_read"]`, `cache_creation_tokens` -> `input_token_details["cache_creation"]`, `audio_tokens` -> `input_token_details["audio"]` / `output_token_details["audio"]`, and `reasoning_tokens` -> `output_token_details["reasoning"]`. Return `None` if no valid integer token fields exist.
       - `safe_set_usage_metadata(run_tree: Any, raw_usage: Any) -> None`: calls `normalize_openrouter_usage(raw_usage)` and invokes `run_tree.set(usage_metadata=normalized)` inside `try ... except Exception as exc: _handle_tracing_error(exc)`.
    4. **Fail-open run mutation, `safe_trace`, and `safe_traceable`**:
       - `safe_update_run(run_tree, *, outputs=None, metadata=None, error=None, tags=None, end=False)`: safely merges redacted metadata (preserving any existing `usage_metadata`), attaches redacted `outputs` and `redact_secrets(error)`, adds `tags`, and optionally calls `run_tree.end(...)` inside `try ... except Exception:`.
       - `safe_trace(...)` (`@asynccontextmanager`):
         - Honors `get_tracing_context().get("enabled") is False` -> yields `None`.
         - At root (`get_current_run_tree() is None`): evaluates `is_langsmith_enabled()` + `should_sample_trace(resolved_cid)` + `resolve_trace_client()`. When disabled/unsampled/`None`, enters `with tracing_context(enabled=False): yield None` so nested `@safe_traceable` calls do not emit orphaned runs.
         - When active: enters `with tracing_context(...)` (setting `enabled=True, client=effective_client, project_name=settings.langsmith_project` at root) so LangSmith `ContextVar`s are guaranteed to reset in `finally:` even if `trace.__aexit__` fails; wraps `trace(...)` `__aenter__` and `__aexit__` in `try ... except Exception as exc: _handle_tracing_error(exc)` without ever swallowing application exceptions. If `run_tree` already has `end_time is not None` or `GeneratorExit` is in `exceptions_to_handle`, ensures partial outputs are preserved rather than overwritten by `GeneratorExit` error text, and ensures `run_tree.end()` runs on clean exit when `end_time is None`.
       - `safe_traceable(name=None, run_type="chain", *, metadata=None, tags=None, process_inputs=None, process_outputs=None, exceptions_to_handle=None)`: wraps `async def`, `async def` generator, and sync `def` functions using `@functools.wraps(func)`, bypassing LangSmith with zero overhead when `is_request_tracing_active()` is `False` (supporting dynamic `monkeypatch` of `settings`) and delegating to `langsmith.run_helpers.traceable(...)` with default redaction processors when active.
    5. **Concurrency-safe per-call LLM telemetry**:
       - `_llm_telemetry_var: contextvars.ContextVar[Optional[dict[str, Any]]] = contextvars.ContextVar("llm_call_telemetry", default=None)`
       - `@contextmanager def llm_call_telemetry_scope() -> Iterator[dict[str, Any]]`: binds a fresh dict per call and resets token in `finally:`.
       - `record_llm_call_telemetry(**fields: Any) -> None`: updates the active dict in `_llm_telemetry_var` without cross-task leakage.
    AVOID: Using raw `async with trace(...)` without fail-open `try ... except` around enter/exit, or passing raw OpenAI keys (`prompt_tokens`/`completion_tokens`) to `RunTree.set(usage_metadata=...)`.
  </action>
  <verify>.\backend\.venv\Scripts\python.exe -c "import sys, asyncio; sys.path.insert(0, 'backend'); from app.observability.tracing import normalize_openrouter_usage, safe_trace, llm_call_telemetry_scope, record_llm_call_telemetry, traceable_redact_outputs; u = normalize_openrouter_usage({'prompt_tokens': 10, 'completion_tokens': 5, 'cost': 0.001, 'prompt_tokens_details': {'cached_tokens': 2}, 'completion_tokens_details': {'reasoning_tokens': 3}}); assert u == {'input_tokens': 10, 'output_tokens': 5, 'total_tokens': 15, 'total_cost': 0.001, 'input_token_details': {'cache_read': 2}, 'output_token_details': {'reasoning': 3}}; assert traceable_redact_outputs([0.1]*384) == {'embedding_dim': 384}; async def main():\n  async with safe_trace('probe') as r:\n    assert r is None\n  with llm_call_telemetry_scope() as slot:\n    record_llm_call_telemetry(finish_reason='stop', model_used='google/gemini-3.8-flash')\n    assert slot['finish_reason'] == 'stop'\nasyncio.run(main()); print('OK')"</verify>
  <done>`backend/app/observability/tracing.py` exposes fail-open `safe_trace`, `safe_traceable`, `normalize_openrouter_usage`, `safe_set_usage_metadata`, `safe_update_run`, redaction hooks, and `llm_call_telemetry_scope`.</done>
</task>

<task type="auto">
  <name>Add Phase 1 foundation regression tests for idempotent pseudonymization, expanded CONTENT_KEYS, and single-sampling</name>
  <files>backend/tests/test_observability_foundation.py</files>
  <action>
    Extend `backend/tests/test_observability_foundation.py` with real assertions covering the Wave 1 fixes:
    1. Verify `pseudonymize_id` is idempotent (`pseudonymize_id(pseudonymize_id("raw-user-99")) == pseudonymize_id("raw-user-99")`), and that `build_trace_metadata(user_id="raw-user-99")["user_id"]` equals `client._hide_run_metadata(build_trace_metadata(user_id="raw-user-99"))["user_id"]`.
    2. Verify `redact_payload(..., capture_content=False)` redacts `"output"`, `"query"`, `"query_used"`, `"text"`, `"first_message"`, and `"standalone_query"`, while preserving `"route"`, `"evidence_outcome"`, `"result_count"`, `"citation_count"`, and `"error_detail"`.
    3. Verify `configure_langsmith()` sets `client.tracing_sample_rate is None` and does not set `LANGSMITH_TRACING_SAMPLING_RATE` in `os.environ` even when `settings.langsmith_sample_rate = 0.5`.
    AVOID: Modifying or relaxing any existing assertions in `backend/tests/test_observability_foundation.py`.
  </action>
  <verify>.\backend\.venv\Scripts\python.exe -m pytest backend/tests/test_observability_foundation.py backend/tests/test_health.py -v</verify>
  <done>All Phase 1 foundation tests, new redaction/single-sampling tests, and `test_health.py` pass with 0 failures.</done>
</task>

## Must-Haves
- [ ] `pseudonymize_id` is idempotent and prevents `inputs.user_id` vs `metadata.user_id` double-hash mismatch.
- [ ] `CONTENT_KEYS` masks `output`, `query`, `query_used`, `text`, `texts`, `first_message`, `standalone_query`, `response`, `chunk`, `grounded_context`, and `combined_memory` when `capture_content=False`.
- [ ] `configure_langsmith()` disables `Client` double-sampling (`tracing_sampling_rate=None`, no `LANGSMITH_TRACING_SAMPLING_RATE`).
- [ ] `backend/app/observability/tracing.py` provides fail-open `safe_trace`, `safe_traceable`, `ExtractedUsageMetadata` normalization, and `ContextVar`-isolated `llm_call_telemetry_scope`.

## Success Criteria
- [ ] All tasks verified passing via `.\backend\.venv\Scripts\python.exe`.
- [ ] `test_observability_foundation.py` and `test_health.py` pass with 0 regressions.
