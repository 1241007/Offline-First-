# Phase 2 Research — LLM & RAG Instrumentation (`langsmith 0.7.17`)

> **Mode:** Research (Level 2)
> **Scope:** LangSmith SDK (`0.7.17`), Phase 2 service targets (`openrouter_service.py`, `routing_service.py`, `embedding_service.py`, `local_e5_service.py`, `supabase_retrieval_service.py`, `chat_service.py`), and Phase 1 observability integration (`langsmith_config.py`, `redaction.py`, `logging_config.py`).
> **Python Probe Environment:** `"E:\Offline First\backend\.venv\Scripts\python.exe"` (Python 3.11.9, `langsmith==0.7.17` resolved via `C:\Users\Rushikesh Pathare\AppData\Local\Programs\Python\Python311\Lib\site-packages\langsmith\`).

---

## 1. Question 1 — Exact `langsmith 0.7.17` SDK APIs

### 1.1 `@traceable` Decorator (`langsmith/run_helpers.py`)

- **Signature & Parameters** (`langsmith/run_helpers.py:343-396`, `525-580`):
  - Positional/kwarg `run_type` (`"chain"` default; valid set `_VALID_RUN_TYPES = {"tool", "chain", "llm", "retriever", "embedding", "prompt", "parser"}` at `langsmith/run_helpers.py:1362-1370`).
  - Keyword args: `name`, `metadata`, `tags`, `client`, `reduce_fn`, `project_name`, `process_inputs`, `process_outputs`, `process_chunk`, `dangerously_allow_filesystem`, `enabled`, `exceptions_to_handle` (plus deprecated `extra`).
  - Dynamically injects `run_tree` kwarg if the wrapped function's signature declares a `run_tree` parameter (`langsmith/run_helpers.py:583, 606-607, 668-669`), and accepts runtime `langsmith_extra: Optional[LangSmithExtra]` (`langsmith/run_helpers.py:589, 654`) plus `config` (`langsmith/run_helpers.py:920-938`).
- **Wrapper Selection** (`langsmith/run_helpers.py:892-905`):
  - `inspect.isasyncgenfunction(func)` → `async_generator_wrapper` (`langsmith/run_helpers.py:652-723`).
  - `inspect.iscoroutinefunction(func)` → `async_wrapper` (`langsmith/run_helpers.py:586-650`).
  - Note: `@traceable` checks `inspect.isasyncgenfunction` directly; if an `async def` method *returns* an `AsyncIterator` (rather than containing `yield` directly), `is_async` selects `async_wrapper` unless `reduce_fn` is passed (`async_stream_wrapper`, `langsmith/run_helpers.py:860-898`). Both `OpenRouterService.generate_response_stream` (`openrouter_service.py:523-696`) and `ChatService.stream_message` (`chat_service.py:248-518`) contain `yield`, so `inspect.isasyncgenfunction` is `True`.
- **Fail-Open Behavior of `@traceable`**:
  - On start (`_setup_run`, `langsmith/run_helpers.py:1661-1666`), `new_run.post()` is wrapped in `try ... except BaseException`, logging an error without raising.
  - On finish (`_handle_container_end`, `langsmith/run_helpers.py:1685-1697`), `outputs_processor` and `_container_end` (which calls `run_tree.patch()`) are wrapped in `try ... except BaseException`, logging a warning without raising.
  - Empirically verified against `langsmith 0.7.17`: when `client.create_run` and `client.update_run` both raise `RuntimeError`, `@traceable` catches both and returns the wrapped function's value normally.

### 1.2 `tracing_context` & `configure` (`langsmith/run_helpers.py`, `langsmith/run_trees.py`)

- **`tracing_context` signature** (`langsmith/run_helpers.py:130-198`):
  `tracing_context(*, project_name=None, tags=None, metadata=None, parent=None, enabled=None, client=None, replicas=None, distributed_parent_id=None)`
  - Stores values in `contextvars.ContextVar`s in `langsmith/_internal/_context.py:13-25` (`_PROJECT_NAME`, `_TAGS`, `_METADATA`, `_TRACING_ENABLED`, `_CLIENT`, `_PARENT_RUN_TREE`) and restores `current_context` in `finally:` (`langsmith/run_helpers.py:169, 196-197`).
  - **Important override semantics**: `_set_tracing_context` overwrites ALL context keys passed in the dict (for instance, passing `parent=None` clears an active parent unless `parent=False`? Wait: at `langsmith/run_helpers.py:170-174`, `parent=False` sets `parent_run = None`; if `parent=None` is passed inside an existing run, `parent_run` becomes `get_current_run_tree()` via `_get_parent_run`!). Always inspect/preserve active parent if calling `tracing_context` nested inside another run.
  - **Precedence for `enabled`** (`langsmith/utils.py:tracing_is_enabled`):
    1. `tc["enabled"]` from `tracing_context(enabled=...)` (if not `None`) — checked FIRST so a branch or unsampled request can be disabled with `tracing_context(enabled=False)`.
    2. `get_current_run_tree()` (if active, returns `True`).
    3. `langsmith._internal._context._GLOBAL_TRACING_ENABLED` (set by `langsmith.configure(enabled=...)`).
    4. Environment vars `LANGSMITH_TRACING_V2` / `LANGSMITH_TRACING`.
- **`langsmith.configure` (`langsmith/run_trees.py:108`)**:
  - `configure(client=..., enabled=..., project_name=..., tags=..., metadata=...)` sets process-wide `_GLOBAL_*` fallbacks AND `run_trees._CLIENT` (returned by `run_trees.get_cached_client()` when `RunTree.ls_client is None`, `langsmith/run_trees.py`).
  - **Client resolution order in `@traceable`** (`langsmith/run_helpers.py:1553`):
    `langsmith_extra.get("client", decorator_client) or _context._CLIENT.get()`; if `None`, `RunTree.client` lazily resolves `run_trees.get_cached_client()` (which returns the `Client` set by `configure_langsmith()` via `langsmith_configure(client=client, ...)` in `backend/app/observability/langsmith_config.py:204`).
  - **Client resolution order in `trace(...)`** (`langsmith/run_helpers.py:1077`):
    `self.client or self.old_ctx.get("client")`, then same lazy fallback to `get_cached_client()` if `None`.

### 1.3 `trace` / `RunTree` Async Context Managers (`langsmith/run_helpers.py:949-1229`)

- **`trace(...)` signature** (`langsmith/run_helpers.py:1012-1031`):
  `trace(name, run_type="chain", *, inputs=None, extra=None, project_name=None, parent=None, tags=None, metadata=None, client=None, run_id=None, reference_example_id=None, exceptions_to_handle=None, attachments=None)`
  - Implements `__aenter__` (`langsmith/run_helpers.py:1192-1202`) and `__aexit__` (`langsmith/run_helpers.py:1204-1228`), running `_setup` and `_teardown` via `aitertools.aio_to_thread` with `copy_context()` and synchronizing contextvars back onto the asyncio task (`_set_tracing_context(get_tracing_context(ctx))`).
  - On exception, `__aexit__` uses `asyncio.shield(...)` (`langsmith/run_helpers.py:1218-1223`) so run patching completes even on cancellation.
- **CRITICAL FAIL-OPEN HAZARD in `trace`**:
  - Unlike `@traceable`, `trace._setup()` (`langsmith/run_helpers.py:1126-1127`) calls `self.new_run.post()` **without** `try...except`, and `trace._teardown()` (`langsmith/run_helpers.py:1162-1163`) calls `self.new_run.patch()` **without** `try...except`.
  - Empirically verified: when `client.create_run` raises `RuntimeError`, `async with trace(...)` propagates the `RuntimeError` into application code!
  - **Mitigation**: Phase 2 MUST NOT use raw `async with trace(...)` directly on request paths; wrap it in a fail-open async context manager (e.g., `safe_trace(...)` or a wrapper around `trace`/`RunTree` that catches and logs transport/serialization errors during enter/exit without swallowing business exceptions).

### 1.4 Async Generator Tracing & SSE Streaming (`langsmith/run_helpers.py:652-723`, `1908-1978`)

- **How `@traceable` traces `async def` generators**:
  - `async_generator_wrapper` (`langsmith/run_helpers.py:652-723`) calls `_setup_run` once, then iterates `async_gen_result` through `_process_async_iterator` (`langsmith/run_helpers.py:1908-1978`).
  - Each `py_anext` executes in `asyncio.create_task(..., context=run_container["context"])` (`langsmith/run_helpers.py:1933-1936, 1945-1948`), so child `@traceable` calls and `get_current_run_tree()` inside the async generator preserve parent linkage and `correlation_id_var` across `await` and `yield`!
  - If `run_type == "llm"`, `_process_async_iterator` logs a `"new_token"` event on the first yielded chunk (`langsmith/run_helpers.py:1959-1973`).
  - **Chunk accumulation & `reduce_fn`**: Every yielded item is appended to `results` (after optional `process_chunk(item)`). Without `reduce_fn`, `@traceable` sends `{"output": results}` (a list of every yielded token or SSE frame!). Passing `reduce_fn` (e.g., `lambda chunks: "".join(...)` or metadata summary) avoids massive trace payloads. Note: if `results` is empty (`[]`), `_get_function_result(results, reduce_fn)` (`langsmith/run_helpers.py:2155-2165`) returns `None` without calling `reduce_fn`.
- **Early Break & Disconnect (`GeneratorExit`) Behavior**:
  - Empirically verified: when a consumer breaks early and calls `await gen.aclose()`, `GeneratorExit` (a `BaseException`, not `Exception`) hits `except BaseException as e:` in `async_generator_wrapper` (`langsmith/run_helpers.py:707-717`), which shields `_on_run_end(..., error=e, outputs=_get_function_result(results, reduce_fn))`.
  - If `exceptions_to_handle=(GeneratorExit,)` is NOT set, `RunTree.error` is recorded as `'GeneratorExit()\n\nNoneType: None\n'`.
  - **CRITICAL FOR `RoutingService._llm_route`**: `_llm_route` (`routing_service.py:257-265`) breaks early out of `openrouter_service.generate_response_stream(...)` as soon as `parser.is_complete` is `True`. If `generate_response_stream` is `@traceable` and the caller simply `break`s without closing the generator, the inner async generator stays suspended until GC (leaving the LLM child run unpatched until GC or unfinalized!). Wrapping the stream consumption in `contextlib.aclosing(...)` AND passing/handling `GeneratorExit` (or marking intentional early parser stop cleanly, e.g., via `exceptions_to_handle=(GeneratorExit,)` or `run_tree.add_metadata({"early_stop": "route_header_complete"})` before breaking) guarantees deterministic immediate span closure!
- **FastAPI `StreamingResponse` + `CorrelationIdMiddleware` Concurrency Probe**:
  - Empirically verified with 6 concurrent `AsyncClient.stream("POST", ...)` calls through FastAPI `CorrelationIdMiddleware` (`backend/app/middleware/correlation.py:17-34`): `correlation_id_var` and `async with trace(...)` / nested `@traceable` spans stay strictly isolated per concurrent SSE stream (`sse-cid-0..5`), and `get_current_run_tree()` and `correlation_id_var` both reset cleanly after completion.
  - **However**, `ChatService.stream_message` takes a `user_id` and `content` and runs in `StreamingResponse`: binding `tracing_context(enabled=sampled, client=client, metadata=build_trace_metadata(...))` + root trace INSIDE `stream_message` (or explicitly capturing `cid` before yielding) ensures `StreamMessage` tracing works even if `ChatService.stream_message` is called directly in unit tests bypassing HTTP middleware.

### 1.5 `process_inputs` / `process_outputs` Redaction Hooks vs `Client.hide_*`

- **`@traceable` hooks** (`langsmith/run_helpers.py:1621-1626`, `1692-1695`):
  - `process_inputs(inputs: dict) -> dict`: runs inside `_setup_run` **before** `RunTree` creation (`self` and `cls` are already stripped by `_get_inputs` at `langsmith/run_helpers.py:1711-1712`). Exceptions in `process_inputs` are caught and logged (`langsmith/run_helpers.py:1625-1626`).
  - `process_outputs(outputs: Any) -> dict`: runs inside `_handle_container_end` **before** `_container_end` (note: it runs *before* Pydantic `model_dump` at `langsmith/run_helpers.py:1434-1439`, so `process_outputs` receives the raw return object—e.g. `str`, `list[float]`, `RetrieveResponse`, or reduced generator output). Exceptions in `process_outputs` are caught and logged (`langsmith/run_helpers.py:1696-1697`).
  - **Caveat**: If `process_outputs` strips `"usage_metadata"` from a dict output, `_extract_usage` (`langsmith/run_helpers.py:1447`) still reads `(run_tree.metadata or {}).get("usage_metadata")` as long as `usage_metadata` was set via `run_tree.set(usage_metadata=...)`.
  - **`trace(...)` context manager** has **no** `process_inputs`/`process_outputs` parameters (`langsmith/run_helpers.py:1012-1031`); callers must sanitize `inputs`, `metadata`, and `outputs` before passing them to `trace(...)` / `run.end(...)`.
- **`Client` hooks** (`langsmith/client.py`, `backend/app/observability/langsmith_config.py:190-192`):
  - `Client._run_transform` (`create_run`) and `Client.update_run` call `_hide_run_inputs`, `_hide_run_outputs`, and `_hide_run_metadata` (which invoke `_redact_run_dict` in `langsmith_config.py:50-58`).
  - **Why `@traceable` `process_inputs` / `process_outputs` are STILL needed**:
    1. Test/mock `Client`s without `hide_*` still see redacted `RunTree.inputs` / `RunTree.outputs` in memory.
    2. `EmbeddingService` / `LocalE5EmbeddingService` return `List[float]` (384 dims) — `process_outputs` can collapse vectors to `{"embedding_dim": len(vec)}` instead of sending 384 raw floats.
    3. `redaction.py`'s `CONTENT_KEYS` has a critical gap for `"output"` (see Section 3.3).

### 1.6 `usage_metadata` / Token Usage Reporting (`langsmith/schemas.py`, `langsmith/run_trees.py`)

- **How LangSmith stores usage**:
  - `RunTree.set(usage_metadata=...)` (`langsmith/run_trees.py`) calls `validate_extracted_usage_metadata(usage_metadata)` and stores it in `self.extra.setdefault("metadata", {})["usage_metadata"]`.
  - **Strict allowed keys** (`validate_extracted_usage_metadata` in `langsmith/run_trees.py`, backed by `ExtractedUsageMetadata` in `langsmith/schemas.py`):
    - `input_tokens: int`
    - `output_tokens: int`
    - `total_tokens: int`
    - `input_token_details: InputTokenDetails` (`audio`, `cache_creation`, `cache_read`, `cache_read_over_200k`, `ephemeral_5m_input_tokens`, `ephemeral_1h_input_tokens`)
    - `output_token_details: OutputTokenDetails` (`audio`, `reasoning`)
    - `input_cost: float`, `output_cost: float`, `total_cost: float`, `input_cost_details`, `output_cost_details`
  - **CRITICAL VALIDATION RULE**: Passing OpenAI/OpenRouter raw keys like `"prompt_tokens"` or `"completion_tokens"` directly to `RunTree.set(usage_metadata=...)` **raises `ValueError: Unexpected keys in usage metadata: {'prompt_tokens', ...}`**!
  - **Alternative**: Returning `{"output": ..., "usage_metadata": ...}` triggers `_extract_usage` (`langsmith/run_helpers.py:1447`), which copies `outputs["usage_metadata"]` into `run_tree.metadata["usage_metadata"]`, **but** calling `run_tree.set(usage_metadata=...)` explicitly preserves clean domain return types (`str`, `AsyncIterator[str]`) on `OpenRouterService` methods without changing return signatures!
  - Empirically verified in live batch probe: `run_tree.set(usage_metadata={"input_tokens": 12, "output_tokens": 8, "total_tokens": 20, "total_cost": 0.0001})` passes `hide_metadata=_redact_run_dict` untouched and appears under `extra.metadata.usage_metadata` in `/runs/batch`.

---

## 2. Question 2 — Current Execution Paths of Target Services

### 2.1 `OpenRouterService` (`backend/app/services/openrouter_service.py`)

- **Singleton & Client** (`openrouter_service.py:266-324, 781`):
  - Module singleton `openrouter_service = OpenRouterService()` (aliased by `gemini_service = openrouter_service` in `backend/app/services/gemini_service.py:15` and `backend/app/services/chat_service.py:18`).
  - Pooled `httpx.AsyncClient` (`connect=15.0, read=90.0, write=30.0, pool=15.0`; `max_keepalive_connections=20, max_connections=50`).
  - Custom headers: `Authorization`, `Content-Type`, `HTTP-Referer: https://edunova.app`, `X-Title: EduNova` (`openrouter_service.py:325-332`).
  - `_build_payload` (`openrouter_service.py:334-373`) sets `model`, `messages`, `stream`, `max_tokens`, `temperature`, `seed`, and OpenRouter `provider` object (`order`, `allow_fallbacks`, `require_parameters`) except for `openrouter/free` / `*:free`.
- **Fallback & Retry Loop** (`generate_response` `375-521`, `generate_response_stream` `523-696`):
  - `models_to_try = [self._model_name] + [m for m in self._fallback_models if m != self._model_name]`.
  - Outer `while model_idx < len(models_to_try):`, inner `for attempt in range(2):`.
  - **Error classification (`parse_openrouter_error_payload`, `76-191`)**:
    - `401/403` → `OpenRouterAuthError`: immediately raised, no retry/fallback (`433-434, 580-581`).
    - `402` → `OpenRouterPaymentError`: if `in_flight` on `attempt == 0`, sleeps `min(retry_after or 1.0, 2.0)` and retries once; else if `settings.allow_free_fallback_on_payment_error` and `openrouter_free_model` differs, replaces `models_to_try = [free_model]`, resets `model_idx = 0`, breaks inner loop; otherwise raises immediately (`437-459, 583-604`).
    - `400/404` → `OpenRouterModelError`: breaks inner loop to try next fallback model (`462-464, 606-608`).
    - `429` → `OpenRouterRateLimitError`: if `is_daily_limit`, raises immediately (`470-471, 613-614`); else if `attempt == 0` and `retry_after <= 2.0`, sleeps and retries once; else tries next fallback model (`473-476, 616-619`).
    - `5xx` / `httpx.TimeoutException` / `httpx.NetworkError`: retries once (`1.5s` backoff) unless `yielded_any` is already `True` in stream (`671-672, 688-689`), then falls back to next model.
- **Token Usage & OpenRouter Response/Stream Parsing**:
  - **Non-streaming (`openrouter_service.py:485-498`)**: `data = response.json()` currently reads `choices[0]["message"]["content"]`, `finish_reason`, `data.get("model", model_name)`, `data.get("provider", "Google")`. **It currently ignores `data.get("usage")` completely.**
  - **Streaming (`openrouter_service.py:627-666`)**: Parses SSE `data: {...}` lines. OpenRouter automatically returns a `usage` object in the terminal SSE chunk (verified in OpenRouter docs: Chat Completions format returns `usage: {"prompt_tokens": int, "completion_tokens": int, "total_tokens": int, "cost": float, "prompt_tokens_details": {"cached_tokens": ...}, "completion_tokens_details": {"reasoning_tokens": ...}}` without requiring `stream_options`). Currently, `generate_response_stream` only inspects `choices = chunk_data.get("choices", [])` (`649-660`); terminal chunks where `choices == []` and `"usage"` is present (or `"usage"` alongside `finish_reason`) are ignored!
  - **Concurrency / Singleton Hazard**: `self.last_finish_reason`, `self.last_model_used`, `self.last_provider` (`295-297, 491-493, 655-657`) are mutable instance attributes on singleton `openrouter_service`. Trace metadata/usage for a given call must be tracked in local per-call variables inside `generate_response` / `generate_response_stream` (while still updating `self.last_*` for backwards compatibility with scripts and `ChatService:515`).
  - **`generate_title` (`698-736`)**: Calls `self.generate_response(...)` directly (skipped when `not is_configured`, empty message, or `PYTEST_CURRENT_TEST` is set).
- **Test Patch / Contract Constraints**:
  - `test_deterministic_generation.py:15-30` tests `_build_payload` directly — do not add unexpected payload keys that could interfere with `test_query_normalization_produces_identical_model_payloads` or `test_openrouter_service.py` (which patches `httpx.AsyncClient.post` and `httpx.AsyncClient.stream`).
  - External callers outside `ChatService`: `adaptive_assessment_engine.py:502`, `curriculum_composer.py:815,850,937`, `personalized_roadmap_service.py:58`.

### 2.2 `RoutingService` (`backend/app/services/routing_service.py`)

- **Execution Flow (`route_query`, `203-225`)**:
  1. `evaluate_deterministic_route(prompt, context)` (`71-170`, synchronous):
     - Checks `GREETINGS_PATTERN`, `ARITHMETIC_PATTERN`, `APP_COMMAND_PATTERN` → `RouteDecision.DIRECT`.
     - Calls `domain_policy_service.classify_prompt(cleaned, app_mode=...)` (`103`), mutating `context.domain_classification` (`104-114`): prohibited OOD → `DIRECT`; `AMBIGUOUS_CLARIFICATION` → `DIRECT`; `MIXED_INTENT` → `RAG` (if Student mode + curriculum signal) or `DIRECT` with `edu_sub`.
     - Student mode with `selected_chapter` or `CURRICULUM_KEYWORDS_PATTERN` → `RAG` (`159-162`).
     - General mode without curriculum keywords → `DIRECT` (`166-168`).
     - Otherwise returns `None` (ambiguous).
  2. Ambiguous fallback to LLM (`216-225`):
     - Calls `asyncio.wait_for(self._llm_route(prompt, context), timeout=settings.router_timeout_seconds)` (`2.0s` default in `config.py:78`).
     - On `TimeoutError` or `Exception`, invokes `get_fallback_route(...)` (`172-201`), which forces `RAG` for Student mode, curriculum context, or curriculum keywords.
  3. `_llm_route` (`227-276`):
     - If `not openrouter_service.is_configured`, returns `get_fallback_route(..., "openrouter_not_configured")`.
     - Streams `openrouter_service.generate_response_stream(messages=..., temperature=0.0, seed=42, max_tokens=64)` into `RouteHeaderParser` and executes `break` as soon as `parser.is_complete` (`257-265`).
  - **Diagnostics State Hazard**: `self.last_diagnostic` (`47, 61-69`) is also a mutable singleton attribute on `routing_service = RoutingService()` (`279`); note `last_diagnostic` contains `"query"` (which must be redacted/guarded by `langsmith_capture_content` when attached to traces!).
  - **Test Patch Constraints**: `test_routing_contract.py:121, 272, 319, 416` patches `routing_service.route_query` / `app.services.chat_service.routing_service.route_query`. Note `evaluate_deterministic_route` and `get_fallback_route` are **synchronous** methods.

### 2.3 `EmbeddingService` & `LocalE5EmbeddingService`

- **`EmbeddingService` (`backend/app/services/embedding_service.py`)**:
  - Singleton `embedding_service = EmbeddingService()` (`213`), default `provider="local_e5"`, `model="intfloat/multilingual-e5-small"`, `dimensions=384`, `timeout_seconds=8.0` (`config.py:70-77`).
  - `embed_query(text)` (`91-114`), `embed_passage(text)` (`116-139`), `embed_passages_batch(texts)` (`141-151`):
    - If `local_e5`/`onnx`/`local`, delegates to `local_e5_service.embed_query` / `embed_passage` / `embed_passages_batch` and enforces `len(vec) == self.dimensions` (`EmbeddingDimensionMismatchError`).
    - Otherwise applies `query: ` / `passage: ` prefix for E5 models and calls `_remote_embed(input_text)` (`153-210`) via transient `httpx.AsyncClient`.
  - **CRITICAL PRIVACY/SIZE NOTE**: Embeddings take raw `text` (`query: ...` / `passage: ...`) and return `List[float]` (384 floats). Tracing MUST scrub `text` when `langsmith_capture_content=False` and summarize vector outputs (`{"dimensions": len(vec)}`) via `process_outputs` rather than emitting 384-float arrays!
  - **Test Patch Constraints**: `test_phase4_retrieval_policy.py:415,469` patches `embedding_service.embed_query`; `test_rag_pipeline.py:91` and `test_audit_e2e_scenarios.py:136` patch `embedding_service.api_key`.
- **`LocalE5EmbeddingService` (`backend/app/services/local_e5_service.py`)**:
  - Singleton `local_e5_service = LocalE5EmbeddingService()` (`331`).
  - `embed_query` (`222-226`) & `embed_passage` (`228-232`) normalize prefix and await `_embed_text(prefixed)` (`238-244`), which dispatches `_run_inference(text)` (`246-306`) via `loop.run_in_executor(None, self._run_inference, text)`.
  - **Important ContextVar Behavior**: `loop.run_in_executor` uses `contextvars.copy_context()` automatically in Python 3.11 `asyncio`, **but** tracing `_embed_text` (or `EmbeddingService.embed_query`) at the async boundary avoids needing child spans inside the threadpool worker `_run_inference` (which is CPU-bound ONNX inference).
  - **Test Patch Constraints**: `test_embedding_service.py:188` and `test_observability_foundation.py:456` patch `local_e5_service.ensure_quantized_model_cached`.

### 2.4 `SupabaseRetrievalService` (`backend/app/services/supabase_retrieval_service.py`)

- **Execution Flow (`retrieve`, `180-264`)**:
  - Per-request instance `SupabaseRetrievalService(db)` (`chat_service.py:381`, `retrieve.py:50`).
  - Fast-fail gates:
    1. `GENERAL` mode or `GENERAL_DOCUMENTS` scope → `EvidenceOutcome.CORPUS_NOT_CONFIGURED` (`196-203`).
    2. Missing `board` or `class_grade` in Student/Curriculum scope → `EvidenceOutcome.MISSING` (`206-214`).
    3. `not embedding_service.is_configured` → `EvidenceOutcome.RETRIEVAL_ERROR` (`217-229`).
  - Wraps `_execute_hybrid_retrieval(query, context, top_k, start_time)` (`266-518`) in `asyncio.wait_for(..., timeout=settings.retrieval_timeout_seconds)` (`12.0s` default); on `TimeoutError` or `Exception`, rolls back `self.db` and returns `EvidenceOutcome.RETRIEVAL_ERROR`.
- **Internal Stages in `_execute_hybrid_retrieval` (`266-518`)**:
  1. `await embedding_service.embed_query(query)` (`278`); on exception, sets `is_degraded_keyword = True` (`279-281`).
  2. Table existence check (`_TABLE_EXISTS_CACHE`, `293-305`).
  3. SQL hybrid query (`vector_matches` + `keyword_matches` FULL OUTER JOIN, `324-410`) or keyword-only SQL (`387-408`).
  4. If `not rows` and `context.class_grade`: calls `_execute_cross_class_search(...)` (`414-417`, `520-717`).
  5. Manifest filtering via `curriculum_manifest_registry.is_authorized(...)` (`433-441`), RRF scoring via `compute_rrf_score(v_rank, k_rank)` (`81-100, 445`), deterministic sort (`484-491`), and `assess_evidence_outcome(top_chunks, query=query)` (`103-168, 501`).
  6. If `outcome == MISSING` and `context.class_grade`: runs `_execute_cross_class_search(...)` (`504-507`); clears `chunks=[]` when `MISSING` (`511`).
- **Observability Metadata Available**: `evidence_outcome.value`, `len(resp.chunks)`, `search_time_ms`, top `normalized_score`, top `similarity_score`, `is_degraded_keyword`, `board`, `class_grade`, `subject`, `suggested_class`/`suggested_subject` (`CROSS_CURRICULUM_MATCH`), and `query_used` (only when `capture_content=True`).
- **Test Patch Constraints**: `test_routing_contract.py:273,320` and `test_domain_policy_routing.py:209` patch `"app.services.chat_service.SupabaseRetrievalService.retrieve"`. Keep exact method signature & `RetrieveResponse` return value.

### 2.5 `ChatService` (`backend/app/services/chat_service.py`)

- **`send_message` (`124-246`)**:
  1. Ownership check `get_conversation` (`134`).
  2. `memory_service.extract_and_save_memories` (`137-141`) & `get_relevant_memory_context` (`145-149`) on `normalize_query(content)`.
  3. Persist user message (`152-158`).
  4. Domain policy check (`162-183`): prohibited or ambiguous clarification returns templated response immediately without calling LLM.
  5. Load recent history (`186-195`), call `openrouter_service.generate_response(...)` (`203-207`), persist assistant message (`228-233`), conditionally call `_generate_title(content)` (`239-244`).
- **`stream_message` (`248-518`)** — Async generator serving `POST /api/v1/chat/conversations/{id}/messages/stream` (`backend/app/api/routes/chat.py:171-212`):
  1. Setup (`267-345`): `get_or_create_conversation`, `ProfileRepository.get_by_user_id` (trusted school-mode curriculum precedence at `282-287`), memory extract & retrieve, save user message, reserve `assistant_id`, **yield `metadata` SSE event (`322`)** *before* `try:` block!
  2. Routing (`348-349`): `await routing_service.route_query(normalized_content, rag_context)`, **yield `route` SSE event (`349`)** *before* `try:` block!
  3. `try:` (`353-476`):
     - Domain policy shortcuts (`is_prohibited` / `AMBIGUOUS_CLARIFICATION` return early at `363, 369` → triggers `finally:`! `MIXED_INTENT` prepends disclaimer).
     - If `RouteDecision.RAG` (`380-466`): `SupabaseRetrievalService(self.db).retrieve(...)`; on `CORPUS_NOT_CONFIGURED` / `RETRIEVAL_ERROR` / `CROSS_CURRICULUM_MATCH` / `MISSING`, yields deterministic `token` event; else yields `citations` SSE event (`441`), optional disclaimer, builds `grounded_context`, and streams `openrouter_service.generate_response_stream(...)` (`459-465`).
     - Else (`RouteDecision.DIRECT`, `467-475`): streams `openrouter_service.generate_response_stream(...)`.
  4. `except` blocks (`477-492`): catch `OpenRouterPaymentError`, `OpenRouterAuthError`, `OpenRouterRateLimitError`, and `Exception`, set `stream_interrupted = True`, yield `{"type": "error", ...}`.
  5. **`finally:` block (`493-517`)**:
     - Persists `final_text = "".join(accumulated_chunks).strip()` if non-empty (`496-503`).
     - Conditionally generates title (`508-513`).
     - Reads `getattr(openrouter_service, "last_finish_reason", "stop")` (`515`) and **yields `{"type": "done", ...}` at line 517!**
  - **CRITICAL BUG/HAZARD ON CLIENT DISCONNECT (`GeneratorExit`)**:
    - Empirically verified on Python 3.11: if a client disconnects mid-stream and `aclose()` throws `GeneratorExit` into `stream_message`, `except Exception` does NOT catch `GeneratorExit`, execution enters `finally:`, DB persistence runs, and then `yield` at line `517` **raises `RuntimeError: async generator ignored GeneratorExit`**!
    - Also, lines `322` (`metadata`) and `349` (`route`) yield **outside** the `try ... finally` block; if `GeneratorExit` occurs on line `322` or `349`, or an error occurs before `try:`, a root trace opened inside `stream_message` must wrap the entire `stream_message` body (from line `267` through `517`), NOT just lines `353-517`!

---

## 3. Question 3 — Integration with Phase 1 Observability Modules

### 3.1 Avoiding Duplicate Root Traces

- **Single Root Trace Entry Points**:
  - **Chat REST & SSE**: `ChatService.send_message` and `ChatService.stream_message` create the single root span `"EduNova AI Request"` (`run_type="chain"`). Because `RoutingService`, `SupabaseRetrievalService`, `EmbeddingService`, `LocalE5EmbeddingService`, and `OpenRouterService` (including `_generate_title`) execute inside that active root run tree context, LangSmith automatically links all of them as child spans (`parent_run_id` / `trace_id` inherited via `_PARENT_RUN_TREE` `ContextVar`, verified in Probe 3).
  - **Direct Retrieval Endpoint**: `POST /api/v1/retrieve` (`backend/app/api/routes/retrieve.py:17-55`) calls `SupabaseRetrievalService(db).retrieve(...)` **without** `ChatService`. Wrapping `retrieve_chunks` (or establishing request tracing context when `get_current_run_tree() is None`) ensures `/api/v1/retrieve` also gets sampling, correlation ID metadata, and a single root trace without duplicating roots inside `ChatService`.
  - **Standalone Service Calls** (e.g., `adaptive_assessment_engine.py`, `curriculum_composer.py`, `personalized_roadmap_service.py`, or unit tests calling `OpenRouterService` / `RoutingService` directly): When `get_current_run_tree() is None`, a `@traceable` call becomes a root run and still respects `is_langsmith_enabled()` and `Client` redaction if Phase 2 gates tracing via a shared context/enabled check (see Section 3.2).

### 3.2 Respecting `langsmith_sample_rate` Without Double-Sampling

- **CRITICAL DISCOVERY (`backend/app/observability/langsmith_config.py:170, 189, 245-264`)**:
  - `configure_langsmith()` currently sets `LANGSMITH_TRACING_SAMPLING_RATE=str(sample_rate)` (`170`) AND passes `tracing_sampling_rate=sample_rate` to `Client(...)` (`189`).
  - Meanwhile, `should_sample_trace(correlation_id)` (`245-264`) implements deterministic SHA-256 correlation-ID sampling against `settings.langsmith_sample_rate`.
  - **Double-sampling hazard**: If Phase 2 uses `should_sample_trace(cid)` at the request boundary (e.g., `tracing_context(enabled=False)` for unsampled requests) **and** `Client.tracing_sample_rate` remains `0.5`, then `Client._filter_for_sampling` (`langsmith/client.py`, using `random.random() < self.tracing_sample_rate`) will drop another 50% of already-sampled requests (`0.5 * 0.5 = 0.25` effective rate)!
  - **Verified test baseline**: `backend/tests/test_observability_foundation.py` tests `should_sample_trace()` (`114-135`), **not** `client.tracing_sample_rate`.
  - **Recommended Phase 2 Resolution**: Decide sampling authoritatively at request/root entry via `should_sample_trace(correlation_id)` (entering `tracing_context(enabled=False)` when `not is_langsmith_enabled() or not should_sample_trace(cid)`) AND configure `Client(..., tracing_sampling_rate=None)` (removing `LANGSMITH_TRACING_SAMPLING_RATE` export in `langsmith_config.py:170, 189`, or setting it to `None` when deterministic request sampling is active). Note: if standalone `@traceable` methods (outside `ChatService`/`/retrieve`) can run when `get_current_run_tree() is None`, gating them via `enabled_fn` or an observability helper calling `should_sample_trace(correlation_id_var.get())` ensures `langsmith_sample_rate` is respected everywhere without double-sampling.

### 3.3 Respecting `langsmith_capture_content` & Fixing Redaction Gaps

Live batch probing against `configure_langsmith()` (`hide_inputs=_redact_run_dict`, `hide_outputs=_redact_run_dict`, `hide_metadata=_redact_run_dict`) uncovered **two critical gaps** in `backend/app/observability/redaction.py`:

1. **`CONTENT_KEYS` (`redaction.py:70-84`) is missing `"output"`, `"query"`, `"query_used"`, `"text"`, `"first_message"`, `"standalone_query"`, `"response"`, `"chunk"`**:
   - When a `@traceable` function returns a `str` (e.g., `OpenRouterService.generate_response` or `generate_title`), LangSmith's `_container_end` wraps it as `{"output": "<raw LLM text>"}` (`langsmith/run_helpers.py:1446`).
   - Empirically verified: with `langsmith_capture_content=False`, `"Secret response with Bearer ..."` bypassed `_redact_run_dict` as plaintext under `"output"` (with only secrets scrubbed, not content hidden)!
   - Likewise, function parameter names `query` (`SupabaseRetrievalService.retrieve`, `EmbeddingService.embed_query`), `text` (`LocalE5EmbeddingService.embed_query`), and `first_message` (`_generate_title`) are not in `CONTENT_KEYS`, so raw student queries leak into `inputs` unless either added to `CONTENT_KEYS` or scrubbed in `@traceable` `process_inputs` / `process_outputs` hooks!
   - **Caution on adding `"query"` globally vs hook-level**: `redaction.py` is tested by `test_observability_foundation.py:141-226`; `RoutingService.last_diagnostic["query"]` and `RetrieveResponse.query_used` contain user query text (must be hidden when `capture_content=False`), whereas diagnostic fields like `"route"`, `"evidence_outcome"`, `"result_count"`, `"top_score"`, `"citation_count"`, `"course_id"` MUST remain visible (`test_observability_foundation.py:160-210`). Using explicit `process_inputs` / `process_outputs` hooks per service AND/OR updating `CONTENT_KEYS` carefully (checking `test_observability_foundation.py` assertions) prevents leaks cleanly.
2. **Non-idempotent `pseudonymize_id` double-hashing (`redaction.py:121-133, 187-190`)**:
   - Empirically verified in live batch probe: `build_trace_metadata(user_id="raw-user-99")` hashes `"raw-user-99"` → `"uid_ab19decda3f448ed"`. When `Client._hide_run_metadata` then runs `_redact_run_dict` on `extra["metadata"]`, it sees key `"user_id"` again and hashes `"uid_ab19decda3f448ed"` a second time → `"uid_e742..."`? Wait: in the live probe, `inputs["user_id"]` was `"uid_e742e2e1b7f5169f"` (hashed once) while `extra.metadata["user_id"]` was `"uid_ab19decda3f448ed"` (double-hashed)! Thus `inputs.user_id != metadata.user_id` on the same run!
   - **Fix**: Make `pseudonymize_id` (or `redact_payload` for `ID_KEYS`) idempotent when value already matches `uid_<16 hex>` (or check before re-hashing) so `inputs.user_id` and `metadata.user_id` match identically across `build_trace_metadata` and `Client._hide_run_metadata`.

### 3.4 Fail-Open Guarantees & Dynamic Test Compatibility

- **`settings` dynamic toggles in tests**:
  - `configure_langsmith()` runs at FastAPI startup (`main.py:53`), setting global `_CLIENT` and env vars. However, tests may mutate `settings.langsmith_tracing` / `settings.observability_enabled` / `settings.langsmith_sample_rate` via `monkeypatch` without re-calling `configure_langsmith()`.
  - Therefore, Phase 2 tracing helpers MUST evaluate `is_langsmith_enabled()` and `should_sample_trace(cid)` at call/request time and explicitly pass `enabled=False` into `tracing_context(...)` whenever disabled or unsampled (because `tracing_context(enabled=False)` overrides `_GLOBAL_TRACING_ENABLED` and `LANGSMITH_TRACING` env vars per `langsmith/utils.py:tracing_is_enabled`).
- **Fail-open helper wrapper**:
  - Because `trace(...)` does not catch errors in `post()` / `patch()`, and `RunTree.set(usage_metadata=...)` raises `ValueError` on bad keys, Phase 2 should centralize helper functions in `backend/app/observability/langsmith_config.py` (or a new `backend/app/observability/tracing.py`):
    - `safe_trace(...)` async context manager (wraps `trace` or `RunTree`, catching exceptions from LangSmith setup/teardown/export while never suppressing business/application exceptions).
    - `safe_set_usage_metadata(run_tree, usage)` (normalizes OpenRouter `prompt_tokens`/`completion_tokens`/`total_tokens`/`cost`/`prompt_tokens_details`/`completion_tokens_details` into `ExtractedUsageMetadata` keys inside `try...except`).
    - `traceable_redact_inputs` / `traceable_redact_outputs` (`process_inputs` / `process_outputs` helpers honoring `settings.langsmith_capture_content` and `redact_payload`).
- **Correlation ID linkage**:
  - `CorrelationIdLogFilter` (`logging_config.py:12-17`) injects `correlation_id_var.get() or "-"` onto every Python log record; `build_trace_metadata(...)` (`langsmith_config.py:267-319`) reads `correlation_id_var.get()` automatically when `correlation_id` is omitted and populates `correlation_id`, `request_id`, `environment`, `application_version`, `capture_content`.

---

## 4. Open Unknowns & Risks to Resolve in Planning

1. **OpenRouter `cost` / `details` field presence across models**: OpenRouter documentation states `usage` includes `prompt_tokens`, `completion_tokens`, `total_tokens`, `cost`, `prompt_tokens_details`, and `completion_tokens_details` by default, including in the terminal SSE chunk; however, live upstream providers (or mocked test payloads in `test_openrouter_service.py` / `test_deterministic_generation.py`) may omit `usage`, `cost`, or nested detail dicts. Usage extraction must treat every sub-field as optional (`int`/`float` type-guarded) and skip `RunTree.set(usage_metadata=...)` when no integer token counts are present.
2. **DB partial-save vs client disconnect in `ChatService.stream_message`**: On `GeneratorExit` (`aclose()`), `stream_message` (`chat_service.py:493-517`) currently attempts `await self.repo.save_message(...)` and `await _generate_title(...)` before crashing on `yield` (`line 517`). Suppressing line `517`'s `yield` when a `BaseException` (`GeneratorExit` / `asyncio.CancelledError`) occurred fixes the `RuntimeError`, and the planner should verify whether `asyncio.shield` is needed around partial DB save if ASGI cancels the task rather than calling `aclose()`.
3. **Standalone callers of `openrouter_service` (`adaptive_assessment_engine.py`, `curriculum_composer.py`, `personalized_roadmap_service.py`)**: Instrumenting `OpenRouterService` means those Phase 3/4 services will emit standalone `llm` root runs whenever LangSmith is enabled. Confirm whether standalone `OpenRouterService` calls should also respect `should_sample_trace` when no active `RunTree` exists, or wait for Phase 4 workflows to wrap them.
