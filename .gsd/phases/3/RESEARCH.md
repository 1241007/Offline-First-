---
phase: 3
researched_at: 2026-12-08
discovery_level: 2
---

# Phase 3 Research — LangChain Integration (`langchain-core 1.6.6` & `langchain-openai 1.2.1`)

## Objective
Determine the exact APIs, contracts, integration boundaries, and observability safeguards needed to implement Phase 3 (`backend/app/ai/models.py`, `prompts.py`, `retrievers.py`, `tools.py`, and targeted service refactors in `adaptive_assessment_engine.py`, `curriculum_composer.py`, and `routing_service.py`) without breaking `OpenRouterService`, `SupabaseRetrievalService`, Phase 2 LangSmith tracing/redaction, SSE contracts, or existing tests.

## Discovery Level
**Level 2** — Standard research & empirical runtime probing against the installed `.venv` (`langchain-core==1.6.6`, `langchain-openai==1.2.1`, `langsmith==0.7.17`, `langgraph==1.1.2`, `openai==2.37.0`) and full inspection of Phase 2 observability and Phase 3 target services/tests.

---

## Key Decisions

### Decision 1: Wrapping `OpenRouterService` via `BaseChatModel` vs. Using `ChatOpenAI` Directly
**Question:** How should `backend/app/ai/models.py` expose LangChain chat models while preserving 100% of `OpenRouterService`'s provider routing, fallback ordering, HTTP `402`/`401`/`429`/model/provider error classification, retry/backoff, and SSE streaming contracts?
**Options Considered:**
1. **Replace `OpenRouterService` with `langchain_openai.ChatOpenAI`**:
   - *Pros:* Native `bind_tools`, `with_structured_output(method="json_schema" | "function_calling")`, standard OpenAI payload construction.
   - *Cons:* Uses `openai.AsyncOpenAI` directly (breaks `httpx.AsyncClient.post` / `.stream` mocks in `test_openrouter_service.py`, `test_deterministic_generation.py`, `test_observability_tracing.py`); drops OpenRouter `OpenRouterPaymentError`/`OpenRouterAuthError`/`OpenRouterRateLimitError(is_daily_limit)`/`OpenRouterModelError`/`OpenRouterProviderError` classification; loses cross-model fallback loop and free-model conditional `provider` omission; converts `max_tokens` to `max_completion_tokens` (`langchain_openai/chat_models/base.py:3336-3337`); drops OpenRouter `cost`/`total_cost` from `usage_metadata` (`base.py:3984-4031`); and disables `stream_usage` automatically whenever `base_url` is set (`base.py:1145-1163`).
2. **Primary `EduNovaChatModel(BaseChatModel)` adapter delegating to `OpenRouterService` + optional `create_openrouter_chat_openai()` factory**:
   - *Pros:* Preserves 100% of `OpenRouterService` contracts (`provider` routing object omission on `:free`/`openrouter/free`, exact fallback ordering, `401`/`402`/`429`/`400`/`404`/`5xx` classification, per-attempt retry/backoff, deterministic `temperature=0.0`/`seed=42`, SSE line parsing, `normalize_openrouter_usage` with cost fields, and `llm_call_telemetry_scope`), AND keeps all existing `openrouter_service.generate_response` / `generate_response_stream` test patches working! A separate `create_openrouter_chat_openai()` helper can construct configured `ChatOpenAI` instances strictly when native OpenAI tool calling (`bind_tools` / Phase 4 ReAct tool agents) is required.
   - *Cons:* `BaseChatModel.with_structured_output` raises `NotImplementedError` unless `bind_tools` or `with_structured_output` is overridden on `EduNovaChatModel`.

**Decision:** Implement `EduNovaChatModel(BaseChatModel)` wrapping `openrouter_service` as the primary LangChain chat model adapter (implementing `_agenerate`, `_astream`, and overriding `with_structured_output` to support JSON-schema-prompted / fence-tolerant Pydantic extraction + `include_raw`), alongside a `create_openrouter_chat_openai()` factory helper for tool-calling scenarios where native `ChatOpenAI.bind_tools` is needed.
**Confidence:** High

### Decision 2: Preventing Duplicate Root Traces, Duplicate Child Spans, and Unredacted LangChain Auto-Tracing
**Question:** How does `LangChainTracer` (`langchain-core 1.6.6`) interact with Phase 2's `safe_trace` / `safe_traceable` / `Client(hide_*)` redaction layer?
**Options Considered:**
1. **Leave `LangChainTracer` and `redaction.py` untouched**:
   - *Cons (Empirically Verified Failures):*
     1. Invoking any LangChain `Runnable` outside `safe_trace` creates an unsampled root trace (`RunnableSequence`) bypassing `should_sample_trace()`.
     2. Calling `openrouter_service.generate_response()` or `supabase_retrieval_service.retrieve()` inside `EduNovaChatModel` / `SupabaseRetriever` creates **two sibling `llm` / `retriever` spans** because `BaseChatModel` / `BaseRetriever` do not push their own `Run` into `langsmith`'s `_PARENT_RUN_TREE` (`RunnableSequence` only pushes chain runs at `runnables/config.py:199-220`).
     3. `redaction.py` + `langsmith_config.py:_redact_run_dict` **fail to redact `Document(page_content=...)`** in `LangChainTracer` retriever outputs and prompt variables when `LANGSMITH_CAPTURE_CONTENT=false`.
2. **Coordinate LangSmith context + fix LangChain redaction in `redaction.py` / `langsmith_config.py` + deduplicate inner spans inside adapters**:
   - *Pros:* Preserves Phase 2 single-root-per-request traces (`"EduNova AI Request"`), honors `should_sample_trace()` via `tracing_context(enabled=False)` on every LangChain entrypoint, keeps `LangChainTracer` enabled for Phase 4 LangGraph node/edge visibility, fixes `Document.page_content` and `Prompt` variable redaction centrally, and prevents sibling duplicate spans while preserving Phase 2 direct service trace names (`OpenRouterService.generate_response`, `SupabaseRetrievalService.retrieve`).

**Decision:** Adopt Option 2:
- Ensure all Phase 3 entrypoints executing LangChain `Runnable`s run inside `safe_trace` or `@safe_traceable` (so `tracing_context(enabled=False)` governs unsampled/disabled paths and `safe_trace` supplies the single root).
- Fix `_redact_run_dict` (`langsmith_config.py`) / `redact_payload` (`redaction.py`) to serialize Pydantic `BaseModel`s (`Document`, `BaseMessage`) and redact `page_content`, `documents`, `document`, and prompt/tool content keys when `capture_content=False`.
- Deduplicate `llm` / `retriever` spans between LangChain adapters (`EduNovaChatModel`, `SupabaseRetriever`) and wrapped Phase 2 services (`OpenRouterService`, `SupabaseRetrievalService`) via an internal adapter suppression contextvar (or `tracing_context` parent linking + untraced internal worker delegation) while forwarding `llm_call_telemetry_scope` usage/cost/provider metadata onto the active LangChain run.
**Confidence:** High

### Decision 3: Structured Output Strategy for `AdaptiveAssessmentEngine`, `CurriculumComposer`, and `RoutingService`
**Question:** Should Phase 3 switch these services to `ChatOpenAI.with_structured_output(method="json_schema")` or keep resilient prompt + JSON extraction inside `EduNovaChatModel.with_structured_output`?
**Decision:**
- For `AdaptiveAssessmentEngine` and `CurriculumComposer`, keep their JSON-oriented prompt contracts (migrated to `ChatPromptTemplate` in `prompts.py`) and back `EduNovaChatModel.with_structured_output(schema, ...)` with **fence-tolerant JSON extraction + Pydantic validation** (matching `_extract_json` / `_extract_json_any` semantics and returning `None` / raising cleanly so existing deterministic fallbacks work across `google/gemini-3.8-flash`, `google/gemini-2.5-flash`, `openrouter/free`, and existing `AsyncMock(return_value=None)` tests).
- For `RoutingService`, preserve `RouteHeaderParser` streaming early-termination over `OpenRouterService.generate_response_stream` (or `EduNovaChatModel.astream`) because Phase 2 tests (`backend/tests/test_observability_tracing.py:1080-1122`) and `RouteHeaderParser` (`route_header_parser.py:20-36`) explicitly test early stream closure (`ROUTE: RAG\nQUERY: ...\n`) and `OpenRouterService.generate_response_stream` metadata (`early_stopped=True`, `finish_reason="early_stop"`). Refactor `RoutingService._llm_route` prompt construction to use `ChatPromptTemplate` from `backend/app/ai/prompts.py`.
**Confidence:** High

---

## Findings

### 1. Question 1 — `langchain-core 1.6.6` & `langchain-openai 1.2.1` Probed APIs & LangSmith Interaction

*(Environment: `"E:\Offline First\backend\.venv\Scripts\python.exe"`, Python 3.11.9, resolving `langchain_core==1.6.6`, `langchain_openai==1.2.1`, `langsmith==0.7.17`, `langgraph==1.1.2`, `openai==2.37.0`.)*

#### 1.1 `BaseChatModel` (`langchain_core/language_models/chat_models.py`)
- **Fields**: `['name', 'cache', 'verbose', 'callbacks', 'tags', 'metadata', 'custom_get_token_ids', 'rate_limiter', 'disable_streaming', 'output_version', 'profile']`.
- **Exact Method Signatures**:
  - `_generate(self, messages: list[BaseMessage], stop: list[str] | None = None, run_manager: CallbackManagerForLLMRun | None = None, **kwargs: Any) -> ChatResult` (`chat_models.py:2209-2215`, `@abstractmethod`).
  - `_agenerate(self, messages: list[BaseMessage], stop: list[str] | None = None, run_manager: AsyncCallbackManagerForLLMRun | None = None, **kwargs: Any) -> ChatResult` (`chat_models.py:2228-2253`) — default delegates via `run_in_executor(None, self._generate, ...)`.
  - `_astream(self, messages: list[BaseMessage], stop: list[str] | None = None, run_manager: AsyncCallbackManagerForLLMRun | None = None, **kwargs: Any) -> AsyncIterator[ChatGenerationChunk]` (`chat_models.py:2275-2311`) — default delegates to `_stream` via executor.
  - `bind_tools(self, tools: Sequence[dict[str, Any] | type | Callable[..., Any] | BaseTool], *, tool_choice: str | None = None, **kwargs: Any) -> Runnable[LanguageModelInput, AIMessage]` (`chat_models.py:2366-2383`) — raises `NotImplementedError`.
  - `with_structured_output(self, schema: dict[str, Any] | type, *, include_raw: bool = False, **kwargs: Any) -> Runnable[LanguageModelInput, dict[str, Any] | BaseModel]` (`chat_models.py:2385-2565`) — checks `if type(self).bind_tools is BaseChatModel.bind_tools: raise NotImplementedError` (`2536-2538`), otherwise forces `bind_tools([schema], tool_choice="any")` + `PydanticToolsParser` / `JsonOutputKeyToolsParser`.
- **Critical `_agenerate_with_cache` Behaviors (`chat_models.py:2051-2206`)**:
  - When streaming implicitly (e.g., `astream_events` / `astream`), `BaseChatModel._agenerate_with_cache` calls `self._astream(messages, stop=stop, **kwargs)` **without passing `run_manager`** (`chat_models.py:2136`), and itself invokes `await run_manager.on_llm_new_token(chunk.message.content, chunk=chunk)` (`2154-2156`). Thus `_astream` implementations MUST accept `run_manager: AsyncCallbackManagerForLLMRun | None = None` and guard `if run_manager:` if forwarding tokens directly in `astream`.
  - When calling `self._agenerate(...)`, `BaseChatModel` inspects `_agenerate`'s signature for `"run_manager"` (`2178-2183`).
  - `AIMessage(content=None)` **raises `pydantic.ValidationError`** (empirically verified: `content` must be `str | list[str | dict]`). Since existing test fixtures mock `openrouter_service.generate_response` with `AsyncMock(return_value=None)` (`test_domain_adaptive_roadmap.py:26`, `test_personalized_roadmap_pipeline.py:19`, `test_roadmap_v2_comprehensive.py:381`), `_agenerate` MUST coerce `raw or ""` before constructing `AIMessage`.
  - `UsageMetadata` (`langchain_core/messages/ai.py`) is a `TypedDict` with keys `input_tokens`, `output_tokens`, `total_tokens`, `input_token_details`, `output_token_details`. Notice `LangChainTracer._on_llm_end` (`tracers/langchain.py:395-406`) extracts `usage_metadata` from `generation.message.kwargs.usage_metadata` and writes `run.extra["metadata"]["usage_metadata"] = usage_metadata` — which omits OpenRouter `total_cost`/`input_cost`/`output_cost` unless preserved via `safe_set_usage_metadata`.

#### 1.2 `ChatOpenAI` / `BaseChatOpenAI` (`langchain_openai/chat_models/base.py`)
- **Fields & Aliases** (`base.py:590-900`):
  - `model_name` (alias `model`), `openai_api_key` (alias `api_key`), `openai_api_base` (alias `base_url`), `request_timeout` (alias `timeout`), `default_headers: Mapping[str, str] | None`, `extra_body: Any`, `model_kwargs: dict[str, Any]`, `stream_usage: bool | None`, `max_retries: int | None`, `temperature`, `seed`, `max_tokens`, `use_responses_api`, `stream_chunk_timeout: float | None = 120.0`.
- **Custom `base_url` / `default_headers` / `extra_body` / `stream_usage` Behavior**:
  - `validate_environment` (`base.py:1145-1163`): `self.stream_usage = True` is ONLY set automatically when `openai_api_base` / `base_url` / `http_async_client` are `None` and `OPENAI_BASE_URL` is unset. For OpenRouter (`base_url="https://openrouter.ai/api/v1"`), `stream_usage=True` **must be passed explicitly**.
  - Verified `_get_request_payload` (`base.py:1683-1713`, `3327-3345`):
    - `extra_body={"provider": {"order": ["Google"], "allow_fallbacks": True, "require_parameters": False}}` stays nested under `"extra_body"` in `payload` (which the `openai` SDK flattens into the top-level JSON request body).
    - **Quirk**: `ChatOpenAI._get_request_payload` rewrites `"max_tokens"` to `"max_completion_tokens"` (`base.py:3336-3337`).
    - **Quirk**: `_create_usage_metadata` (`base.py:3984-4031`) maps `prompt_tokens`/`completion_tokens`/`total_tokens`, `prompt_tokens_details.cached_tokens`, and `completion_tokens_details.reasoning_tokens`, **dropping** OpenRouter's `cost`/`total_cost`/`input_cost`/`output_cost` keys.
  - `ChatOpenAI.with_structured_output` (`base.py:3364-3771`): defaults to `method="json_schema"` (unlike `BaseChatOpenAI`'s `"function_calling"` at `2227`). In `_agenerate` (`1890-1895`) and `_astream` (`1815-1825`), `method="json_schema"` sets `response_format`, pops `"stream"`, and invokes `root_async_client.chat.completions.with_raw_response.parse(**payload)` / `beta.chat.completions.stream(**payload)` — which can fail on OpenRouter fallback/free models that lack strict `json_schema` support (`_handle_openai_bad_request`, `base.py:528-549`).

#### 1.3 `BaseRetriever` & `Document` (`langchain_core/retrievers.py`, `langchain_core/documents`)
- **Signatures**:
  - `_get_relevant_documents(self, query: str, *, run_manager: CallbackManagerForRetrieverRun) -> list[Document]`
  - `_aget_relevant_documents(self, query: str, *, run_manager: AsyncCallbackManagerForRetrieverRun) -> list[Document]` (`retrievers.py:311-328`)
  - `ainvoke(self, input: str, config: RunnableConfig | None = None, **kwargs: Any) -> list[Document]` (`retrievers.py:236-295`)
  - **Note**: `aget_relevant_documents` was removed in `langchain-core 1.6.6` (verified `AttributeError`); always call `await retriever.ainvoke(query, config=...)`.
- **`Document` Schema**: fields `['id', 'metadata', 'page_content', 'type']`.
  - Mapping `ChunkResult` (`backend/app/schemas/rag.py:58-76`) to `Document`:
    - `page_content = chunk.content`, `id = chunk.chunk_id`
    - `metadata` preserves all provenance/scoring fields (`chunk_id`, `board`, `class_grade`, `subject`, `chapter`, `section`, `textbook_title`, `page_reference`, `source_id`, `corpus_version`, `relevance_score`, `raw_rrf_score`, `normalized_score`, `similarity_score`, `vector_rank`, `sparse_rank`) plus `evidence_outcome` / `suggested_class` / `suggested_subject` / `suggested_chapter` / `search_time_ms` / `error_detail` (e.g., on the retriever instance or `last_response` / document metadata) so `RetrieveResponse` semantics are 100% recoverable!

#### 1.4 `ChatPromptTemplate` & `MessagesPlaceholder` (`langchain_core/prompts/chat.py`, `base.py`)
- `ChatPromptTemplate.from_messages(messages: Sequence[MessageLikeRepresentation], template_format: PromptTemplateFormat = 'f-string') -> ChatPromptTemplate` (`chat.py:1123-1172`).
- `MessagesPlaceholder(variable_name: str, *, optional: bool = False, **kwargs: Any)` (`chat.py:145-162`).
- `ChatPromptTemplate.partial(**kwargs: Any) -> ChatPromptTemplate` (`chat.py:1230-1263`).
- `ChatPromptTemplate.format_messages(**kwargs: Any) -> list[BaseMessage]` (`chat.py:1174-1200`).
- `BasePromptTemplate.ainvoke(input: dict[str, Any], config: RunnableConfig | None = None, **kwargs: Any) -> PromptValue` (`base.py:238-265`).
- **Template Escaping Note**: Because default `template_format="f-string"`, literal JSON braces inside system prompts (like JSON examples in `adaptive_assessment_engine.py:478-484` and `curriculum_composer.py:847`) MUST be escaped as `{{` / `}}` (or placed in a literal `SystemMessage(content=...)`).

#### 1.5 `@tool` & `StructuredTool` (`langchain_core/tools/convert.py`, `structured.py`, `base.py`)
- `@tool(name_or_callable=None, runnable=None, *args, description=None, return_direct=False, args_schema=None, infer_schema=True, response_format='content', parse_docstring=False, error_on_invalid_docstring=True, extras=None)`
- `StructuredTool.from_function(func=None, coroutine=None, name=None, description=None, return_direct=False, args_schema=None, infer_schema=True, *, response_format='content', parse_docstring=False, error_on_invalid_docstring=False, **kwargs) -> StructuredTool` (`structured.py:187-307`).
- `StructuredTool._arun(self, *args: Any, config: RunnableConfig, run_manager: AsyncCallbackManagerForToolRun | None = None, **kwargs: Any) -> Any` (`structured.py:156-185`): automatically injects `config` when the coroutine declares a `RunnableConfig` parameter.
- `BaseTool.ainvoke(self, input: str | dict[str, Any] | ToolCall, config: RunnableConfig | None = None, **kwargs: Any) -> Any` (`tools/base.py:766-774`).
- **Security Probe (`InjectedToolArg` + `RunnableConfig`)**: Verified empirically that for `@tool async def t(query: str, user_id: Annotated[str, InjectedToolArg], config: RunnableConfig)`:
  - `tool_call_schema` (sent to LLM) contains ONLY `{"query": str}` (hides `user_id` and `config` from the model!).
  - `args_schema` / `get_input_schema()` retain `user_id` (while excluding `config`), allowing backend/graph code to inject authenticated `user_id` from `RunnableConfig["configurable"]["user_id"]` or bound closure/args without trusting LLM-generated user IDs.

#### 1.6 LangChain Callback Tracing vs. Phase 2 LangSmith `@traceable` / `safe_trace` / Redaction
Verified by reading `callbacks/manager.py:2426-2611`, `tracers/langchain.py:134-493`, `tracers/base.py:33-250`, `runnables/config.py:190-253`, `langsmith/utils.py:tracing_is_enabled`, `langsmith/client.py:2118-3247` and running live probes:
1. **Why LangChain auto-tracing ALWAYS triggers when LangSmith is enabled**:
   - `configure_langsmith()` (`backend/app/observability/langsmith_config.py:190-191, 229-237`) sets `LANGSMITH_TRACING="true"`, `LANGCHAIN_TRACING_V2="true"`, and calls `langsmith.configure(client=client, enabled=True, ...)`.
   - `ls_utils.tracing_is_enabled()` checks `get_tracing_context()["enabled"]` -> `get_current_run_tree()` -> `_GLOBAL_TRACING_ENABLED` -> `LANGCHAIN_TRACING_V2`/`LANGSMITH_TRACING`.
   - `AsyncCallbackManager.configure()` (`callbacks/manager.py:2524-2542`) unconditionally appends a `LangChainTracer` whenever `_tracing_v2_is_enabled()` is truthy — **even if `callbacks=[]` is explicitly passed!**
2. **When it attaches cleanly vs. creates duplicate root traces**:
   - **Inside `safe_trace("EduNova AI Request")`**: `AsyncCallbackManager.configure()` sees `tracing_context["parent"]` (`run_tree`), injects `parent_run_id = run_tree.id`, shares `run_tree.client`, and nests all LangChain runs as children (`EduNova AI Request -> RunnableSequence -> ChatPromptTemplate / LLM / Retriever`). Zero duplicate roots!
   - **Inside `tracing_context(enabled=False)` (unsampled or disabled)**: `LangChainTracer._start_trace` (`tracers/langchain.py:232-233`) sets `run.extra["__disabled"] = True`, and `_persist_run_single` / `_update_run_single` return immediately (`330-331, 347-348`). Zero runs emitted!
   - **Outside `safe_trace` / `safe_traceable`**: Calling `(prompt | model).ainvoke(...)` or `retriever.ainvoke(...)` directly emits a **new un-sampled root trace** (`RunnableSequence`) bypassing `should_sample_trace()` and `build_trace_metadata()`.
3. **Sibling duplicate child spans (`llm` and `retriever`)**:
   - Empirically verified: `RunnableSequence.ainvoke` calls `set_config_context(config)` (`runnables/config.py:199-220`), setting `_PARENT_RUN_TREE = RunnableSequence`, whereas `BaseChatModel.agenerate` and `BaseRetriever.ainvoke` do **not** push their own `Run` into `_PARENT_RUN_TREE`. Consequently, if `EduNovaChatModel._agenerate` calls `@safe_traceable` `openrouter_service.generate_response`, LangSmith receives **two sibling `llm` runs** (`EduNovaChatModel` and `OpenRouterService.generate_response`) under `RunnableSequence`! Same for `SupabaseRetriever` + `SupabaseRetrievalService.retrieve` (`two sibling retriever runs`).
4. **CRITICAL REDACTION GAPS in Phase 1/2 `redaction.py` & `langsmith_config.py` for LangChain Runs**:
   - `_redact_run_dict` (`backend/app/observability/langsmith_config.py:52-60`) calls `redact_payload(payload, capture_content=capture)` **without** `_prepare_redaction_value` (`tracing.py:135-157`).
   - Empirically verified: when `LANGSMITH_CAPTURE_CONTENT=false`:
     - `{"documents": [Document(page_content="SECRET TEXT", metadata=...)]}` passes through `_redact_run_dict` **completely unredacted** (`redact_payload` returns unknown Pydantic `BaseModel` instances unchanged at `redaction.py:228`).
     - Even after `dumpd(Document(...))`, `"page_content"` and `"documents"` are **missing from `CONTENT_KEYS`** (`redaction.py:70-95`), so `page_content` leaks in full!
     - `ChatPromptTemplate` / `@tool` inputs under arbitrary parameter names (e.g., `question`, `goal`, `student_answer`) only run `redact_secrets` (email/phone/key regexes) and are **not** length/hash-summarized when `capture_content=False`.
     - `BaseTracer._get_stacktrace(error)` (`tracers/base.py:141-148`) writes raw `repr(error) + traceback` to `run.error`, and `Client.update_run` (`langsmith/client.py:3238-3239`) transmits `data["error"]` without any `hide_error` hook.

---

### 2. Question 2 — Preserving `OpenRouterService` Contracts (`openrouter_service.py` vs. `ChatOpenAI`)

Inspection of `backend/app/services/openrouter_service.py` (1000 lines) and `backend/app/core/config.py:20-41`:
- **Configuration & Fallback Chain**:
  - `settings.openrouter_model = "google/gemini-3.8-flash"` (`config.py:26`)
  - `settings.openrouter_fallback_models = ["google/gemini-2.5-flash", "openrouter/free"]` (`config.py:27-30`; module fallback `_FALLBACK_MODELS` at `openrouter_service.py:225-229` is `["google/gemini-3.8-flash", "google/gemini-2.5-flash", "google/gemini-3.5-flash"]` when setting is falsy).
  - `settings.openrouter_free_model = "openrouter/free"`, `settings.allow_free_fallback_on_payment_error = False` (`config.py:31-32`).
  - `settings.openrouter_provider_order = ["Google"]`, `settings.openrouter_provider_allow_fallbacks = True`, `settings.openrouter_require_parameters = False` (`config.py:38-40`; defaults in `openrouter_service.py:303-305` are `["Google"]`, `False`, `True` if missing from `settings`).
  - **Headers** (`openrouter_service.py:337-344`): `Authorization: Bearer <key>`, `Content-Type: application/json`, `HTTP-Referer: https://edunova.app`, `X-Title: EduNova`.
  - **Provider Routing Rule** (`openrouter_service.py:379-384`): `payload["provider"] = {"order": list(self._provider_order), "allow_fallbacks": self._provider_allow_fallbacks, "require_parameters": self._require_parameters}` is injected **only** when `self._provider_order` is non-empty AND `target_model != "openrouter/free"` AND `not target_model.endswith(":free")`.
  - **Deterministic Params** (`openrouter_service.py:300-302, 371-378`): `max_tokens=2048`, `temperature=0.0`, `seed=42`.
- **Error Classification (`parse_openrouter_error_payload`, `openrouter_service.py:88-203`)**:
  - `401`/`403` -> `OpenRouterAuthError` (never retried or cycled across fallback models, `470-471`, `702-703`).
  - `402` -> `OpenRouterPaymentError` (extracts `limit_source`, `reason`, `remedy_hint`, `retry_after`; retries once <= 2.0s ONLY if `in_flight` lock; if `allow_free_fallback_on_payment_error`, jumps straight to `openrouter_free_model` skipping paid fallbacks; otherwise aborts immediately, `474-496`, `705-726`).
  - `429` -> `OpenRouterRateLimitError(retry_after, is_daily_limit)` (if `is_daily_limit`, aborts immediately without retry; otherwise retries once only if `retry_after <= 2.0`, else tries next fallback model, `504-513`, `732-741`).
  - `400`/`404` -> `OpenRouterModelError(model_name, status_code)` (breaks immediately to next fallback model, `499-501`, `728-730`).
  - `>=500` -> `OpenRouterProviderError` (retries once after 1.5s, then tries next fallback model, `515-520`, `743-747`).
  - `httpx.TimeoutException`/`httpx.NetworkError` -> retries once after 1.5s if no tokens yielded yet, then next fallback (`544-553`, `822-833`).
- **SSE Streaming & Telemetry Contracts**:
  - `OpenRouterService.generate_response_stream` (`openrouter_service.py:602-908`) parses `data: {...}` lines, handles terminal usage-only chunks (`choices == []`, `774-795`), raises `OpenRouterError` on error chunks (`765-772`), records `last_model_used`, `last_provider`, `last_finish_reason`, captures `ttft_ms`, `chunk_count`, `accumulated_chars`, `early_stopped` on `GeneratorExit`, normalizes usage via `normalize_openrouter_usage`, and updates both `run_tree` and `record_llm_call_telemetry(...)` (`llm_call_telemetry_scope`).
  - `ChatService.stream_message` (`chat_service.py:420-955`) yields SSE events: `metadata`, `route`, `citations`, `token`, `error` (`PAYMENT_REQUIRED`, `AUTH_FAILED`, `RATE_LIMIT_EXCEEDED`, `STREAM_ERROR`), and `done`, persisting partial output on `GeneratorExit`/`CancelledError`.
- **How to Wrap cleanly**:
  - `EduNovaChatModel(BaseChatModel)` should hold a reference to `openrouter_service` (resolving `app.services.openrouter_service.openrouter_service` dynamically or via default factory so test patches on `openrouter_service.generate_response` / `.generate_response_stream` intercept it), convert `list[BaseMessage]` -> OpenRouter `messages` (`system`/`user`/`assistant`/`tool` dicts — note `_format_messages_for_openrouter` normalizes user text via `normalize_query`, whereas pre-built `messages=[...]` skips `_format_messages_for_openrouter` at `openrouter_service.py:359-360`! Calling `messages=...` preserves exact `ChatPromptTemplate` content unless normalization is explicitly requested prior to templating), forward `temperature`/`seed`/`max_tokens`, capture `llm_call_telemetry_scope()`, and populate `AIMessage(content=raw or "", usage_metadata=..., response_metadata=...)` / `ChatGenerationChunk(message=AIMessageChunk(content=token))`.

---

### 3. Question 3 — Existing Prompts, JSON Extractors, Service Signatures & Test Contracts

| Service / File | Key Methods & Signatures | Prompts & JSON Extractors | Existing Test Mocks & Assertions |
|---|---|---|---|
| `openrouter_service.py` | `generate_response(history=None, explanation_mode="general", memory_context=None, messages=None, temperature=None, seed=None, max_tokens=None) -> str` (`393`)<br>`generate_response_stream(...) -> AsyncIterator[str]` (`602`)<br>`generate_title(user_message: str) -> str` (`916`)<br>`_build_payload(...) -> tuple[str, dict]` (`346`) | `_SYSTEM_INSTRUCTIONS` dict (`205-222`): `"teacher"`, `"general"`, `"explainable"`.<br>`generate_title` inline prompt (`925-931`).<br>`gemini_service.py:5-15` re-exports `_SYSTEM_INSTRUCTIONS` and `gemini_service = openrouter_service`. | `test_prompt_construction.py:15-19` imports `_SYSTEM_INSTRUCTIONS`, `_format_messages_for_openrouter`, `OpenRouterService`.<br>`test_openrouter_service.py` & `test_deterministic_generation.py` patch `httpx.AsyncClient.post`/`.stream`.<br>`test_observability_tracing.py:450,592,703,834,884,1115` patches `OpenRouterService.get_client`/`httpx.AsyncClient.stream` and asserts run names `"OpenRouterService.generate_response"`, `"OpenRouterService.generate_response_stream"`, `"OpenRouterService.generate_title"`.<br>`test_chat.py` patches `app.services.chat_service.gemini_service.generate_response`.<br>`test_chat_stream.py`, `test_routing_contract.py`, `test_online_rag_e2e.py`, `test_pipeline_e2e_matrix.py` patch `openrouter_service.generate_response_stream`. |
| `routing_service.py` | `evaluate_deterministic_route(prompt: str, context: RAGRequestContext) -> Optional[Tuple[RouteDecision, Optional[str]]]` (`102`)<br>`get_fallback_route(prompt: str, context: RAGRequestContext, reason: str)` (`228`)<br>`route_query(prompt: str, context: RAGRequestContext) -> Tuple[RouteDecision, Optional[str]]` (`265`)<br>`_llm_route(prompt: str, context: RAGRequestContext)` (`332`) | `_llm_route` prompt (`364-377`): system asks for `ROUTE: RAG\nQUERY: <query>` or `ROUTE: DIRECT\n<direct answer>`; user `Mode: {context.app_mode}\nQuery: {prompt}`. Uses `RouteHeaderParser` (`route_header_parser.py:20-182`) with `aclosing(openrouter_service.generate_response_stream(..., temperature=0.0, seed=42, max_tokens=64))`. | `test_routing_contract.py`, `test_domain_policy_routing.py`, `test_rag_pipeline.py` assert `last_diagnostic` keys & deterministic routes.<br>`test_observability_tracing.py:584-598, 1100-1122` asserts `"RoutingService.route_query"`, `"RoutingService.evaluate_deterministic_route"`, and child `"OpenRouterService.generate_response_stream"` with `early_stopped=True`. |
| `supabase_retrieval_service.py` | `retrieve(query: str, context: RAGRequestContext, top_k: int = 5) -> RetrieveResponse` (`228`)<br>`_execute_hybrid_retrieval(...)` (`330`)<br>`_execute_cross_class_search(...)` (`648`) | No LLM prompts. Enforces `AppMode.GENERAL -> CORPUS_NOT_CONFIGURED`, missing `board`/`class_grade -> MISSING`, `embedding_service.is_configured`, `asyncio.wait_for(..., timeout=settings.retrieval_timeout_seconds)`, RRF (`RRF_K=60`, `RRF_MAX_SCORE=2/61`), `check_lexical_corroboration`, `assess_evidence_outcome`, manifest auth (`1-177, 243-328`). | `test_phase4_retrieval_policy.py`, `test_restricted_document_isolation.py`, `test_syllabus_authorization_gating.py`, `test_rrf_scoring.py` test `SupabaseRetrievalService(db=...)`.<br>`test_routing_contract.py`, `test_online_rag_e2e.py`, `test_pipeline_e2e_matrix.py` patch `SupabaseRetrievalService.retrieve`.<br>`test_observability_tracing.py:587-619, 758-761, 1365` asserts `"SupabaseRetrievalService.retrieve"`, `"embed_query"`, `"SupabaseRetrievalService.hybrid_sql_search"`, `"SupabaseRetrievalService.rrf_and_evidence_assessment"`. |
| `memory_service.py` | `MemoryService(db: AsyncSession)` (`48`): `extract_and_save_memories(user_id, message_text, conversation_id=None) -> List[UserMemory]` (`51`), `get_relevant_memory_context(user_id, current_prompt, limit=5) -> str` (`81`), CRUD methods (`101-144`). | Pure regex (`_EXTRACTION_RULES`, `11-44`) + `MemoryRepository`; no LLM prompt. | `test_chat_persistence_invariants.py:20, 107` exercises `MemoryService(db_session)` directly. |
| `learner_context_assembler.py` | `LearnerContextAssembler(db: AsyncSession)` (`37`): `assemble_context(user_id: str, target_domain: str = "Python") -> Dict[str, Any]` (`44`). | Pure SQLAlchemy + repos (`ProfileRepository`, `LearningRepository`, `MemoryRepository`, `CourseRepository`); returns 4 evidence buckets + `weak_or_revision_skills` + `learning_pace_metrics`; no LLM prompt. | `test_roadmap_v2_comprehensive.py:372-376` instantiates `LearnerContextAssembler(db_session)` and asserts `course_completion_evidence` confidence `< 0.85` and `weak_or_revision_skills`. |
| `adaptive_assessment_engine.py` | `AdaptiveAssessmentEngine()` (`69`): `initialize_skill_inventory`, `select_next_question`, `evaluate_response`, `determine_completeness`, `evaluate_readiness` (`249`), `build_initial_dynamic_question` (`347`), `generate_next_dynamic_turn(...) -> Dict[str, Any]` (`432`), `_contextual_fallback_turn` (`562`). | `_extract_json(raw_text: str) -> Optional[dict]` (`29-52`): strips ```` ``` ```` fences, tries `json.loads`, regex fallback `(\{.*\})`.<br>`generate_next_dynamic_turn` inline `sys_prompt` + `user_ctx` (`468-500`), calls `openrouter_service.generate_response(messages=[...], max_tokens=900, temperature=0.2)` (`502-509`), checks `openrouter_service.is_configured` (`462`), falls back to `_contextual_fallback_turn` on `None`/error/duplicate signature. | `test_roadmap_planner_dag.py` tests `AdaptiveAssessmentEngine` unit methods.<br>`test_domain_adaptive_roadmap.py:25`, `test_personalized_roadmap.py:39,178,250`, `test_personalized_roadmap_pipeline.py:18`, `test_roadmap_v2_comprehensive.py:381` patch `app.services.openrouter_service.openrouter_service.generate_response`. |
| `curriculum_composer.py` | `CurriculumComposer(resource_service: Optional[ResourceRetrievalService] = None)` (`693`): `compose_curriculum(...) -> Dict[str, Any]` (`715`), `_run_batched_ai_pipeline(...)` (`777`), `_attempt_ai_repair(roadmap_dict, errors)` (`930`), `compose_context_aware_fallback(...)` (`974`). | `_extract_json_any(raw_text: str) -> Optional[Any]` (`19-40`).<br>3 LLM prompts:<br>1) Stage 1 Blueprint (`799-819`, `max_tokens=8192, temperature=0.1`)<br>2) Stage 2 Batched Node Enrichment (`840-854`, `batch_size=15`, `max_tokens=4096, temperature=0.1`)<br>3) Stage 4 Repair (`932-948`, `max_tokens=8192, temperature=0.0`).<br>Checks `openrouter_service.is_configured` (`741`), falls back to `compose_context_aware_fallback` on failure/unpublishable verdict. | `test_roadmap_quality_fixtures.py:10-11` & `test_roadmap_v2_comprehensive.py:239,267` construct `CurriculumComposer(resource_service=ResourceRetrievalService(enable_live_verification=False))`.<br>`test_domain_adaptive_roadmap.py` & `test_personalized_roadmap_pipeline.py` patch `openrouter_service.generate_response` (`AsyncMock(return_value=None)`) and `ResourceRetrievalService.verify_url_live`. |
| `personalized_roadmap_service.py` | `PersonalizedRoadmapService(db: AsyncSession)` (`358`): session, job, roadmap CRUD, topic learning content/assessment, `validate_subject` (`371-1846`). | Imports `openrouter_service` (`58`) and defines `_extract_json_from_response` (`229-250`), **but neither is called inside `personalized_roadmap_service.py`** — AI calls are delegated to `self.assessment_engine.generate_next_dynamic_turn` (`611`) and `RoadmapJobWorker` -> `CurriculumComposer.compose_curriculum` (`roadmap_job_worker.py:260-261`). | `test_personalized_roadmap.py`, `test_personalized_roadmap_pipeline.py`, `test_domain_adaptive_roadmap.py`, `test_performance_pipeline.py`, `test_roadmap_v2_comprehensive.py`. |
| `resource_retrieval_service.py` | `ResourceRetrievalService(enable_live_verification=True, max_live_checks_per_run=12, cache_ttl_seconds=3600)` (`395`): `discover_candidates(topic_title, domain, subtopics=None)` (`406`), `verify_url_live(url, topic_title, domain, resource_title="", client=None, resolver=socket.getaddrinfo)` (`430`), `enrich_nodes_with_resources(nodes, domain, attempt_live=None)` (`568`). | Pure SSRF-pinned `httpx.AsyncClient` verification + `AUTHORITATIVE_RESOURCE_REGISTRY` + HTML summary relevance scoring; no LLM prompts. | `test_roadmap_v2_comprehensive.py:150,215,382`, `test_domain_adaptive_roadmap.py:28`, `test_personalized_roadmap.py:42` patch `ResourceRetrievalService.verify_url_live` or instantiate with `enable_live_verification=False`. |
| `chat_service.py` *(context)* | `send_message` (`134`), `stream_message` (`414`). | Grounded RAG prompt injection (`713-718`): `grounded_context = "\nOfficial Curriculum References:\n..."`, passed via `memory_context=combined_memory` into `openrouter_service.generate_response_stream` (`749-753`). | `test_chat.py`, `test_chat_stream.py`, `test_routing_contract.py`, `test_online_rag_e2e.py`, `test_pipeline_e2e_matrix.py`, `test_observability_tracing.py`. |

---

## Patterns to Follow
1. **Dynamic Service Resolution in `EduNovaChatModel` & `SupabaseRetriever`**: Resolve `openrouter_service` (or pass via `Field(default_factory=...)` / fallback lookup) and delegate to `SupabaseRetrievalService(db=...)` cleanly so existing `unittest.mock.patch` targets (`app.services.openrouter_service.openrouter_service.generate_response`, `SupabaseRetrievalService.retrieve`) continue to intercept adapter calls.
2. **Coerce `None` LLM Outputs to `""`**: In `EduNovaChatModel._agenerate`, always coerce `content = raw or ""` before instantiating `AIMessage` so tests mocking `generate_response` with `AsyncMock(return_value=None)` don't fail Pydantic `AIMessage` validation.
3. **Preserve `Prompt` + Fallback Robustness in `with_structured_output`**: Implement `EduNovaChatModel.with_structured_output(schema, *, include_raw=False, ...)` using resilient JSON extraction (`_extract_json` / `_extract_json_any` semantics — code fence stripping + `json.loads` + regex `{...}` recovery + `schema.model_validate` / `TypeAdapter`) instead of assuming every OpenRouter fallback model supports strict `response_format={"type": "json_schema"}`.
4. **Scoped LangChain Tool Security (`InjectedToolArg` / `RunnableConfig`)**: Annotate caller-scoped auth params (`user_id: Annotated[str, InjectedToolArg]`, `config: RunnableConfig`) in `backend/app/ai/tools.py` so `tool_call_schema` exposes only safe parameters to LLMs while binding authenticated user identity from server context.
5. **Preserve Direct `ChatService` & `RoutingService` Phase 2 Trace Names**: Until Phase 4 introduces LangGraph workflows, keep `RoutingService.route_query` -> `OpenRouterService.generate_response_stream` trace hierarchy and `early_stopped=True` metadata intact for `test_observability_tracing.py`.

## Anti-Patterns to Avoid
- **Calling `LangChain` `Runnable`s bare outside `safe_trace` / `@safe_traceable`**: Because `configure_langsmith()` sets `LANGCHAIN_TRACING_V2="true"` and `langsmith.configure(enabled=True)`, un-wrapped calls create unsampled, un-correlated orphan root traces.
- **Emitting unredacted `Document` or raw prompt variables to `LangChainTracer`**: Fix `redaction.py` / `langsmith_config.py` BEFORE tracing `SupabaseRetriever` or `ChatPromptTemplate` runs with `LANGSMITH_CAPTURE_CONTENT=false`.
- **Using `ChatOpenAI` with default `stream_usage=None` and `base_url=...`**: Always pass `stream_usage=True` explicitly if instantiating `ChatOpenAI` for OpenRouter, and remember `_create_usage_metadata` drops OpenRouter `cost` fields unless separately normalized.
- **Calling `retriever.aget_relevant_documents(...)`**: Removed in `langchain-core 1.6.6`; use `await retriever.ainvoke(query, config=...)`.
- **Unescaped JSON braces in `ChatPromptTemplate`**: Escape `{` / `}` inside JSON schema instructions (`{{` / `}}`) or pass static instructions via `SystemMessage(content=...)`.

## Dependencies Identified
| Package | Version (installed in `.venv`) | Purpose | Action Needed |
|---|---|---|---|
| `langchain-core` | `1.6.6` | `BaseChatModel`, `BaseRetriever`, `Document`, `ChatPromptTemplate`, `MessagesPlaceholder`, `@tool`, `StructuredTool`, `InjectedToolArg`, `RunnableConfig` | Pin in `backend/requirements.txt` (e.g., `langchain-core>=1.6.0,<2.0.0` or `==1.6.6`) |
| `langchain-openai` | `1.2.1` | `ChatOpenAI` factory for OpenRouter native tool-calling compatibility | Pin in `backend/requirements.txt` (e.g., `langchain-openai>=1.2.0,<2.0.0` or `==1.2.1`) |
| `langsmith` | `0.7.17` | Already in `backend/requirements.txt` (`>=0.2.0,<1.0.0`); `Client`, `trace`, `traceable`, `tracing_context` | Keep compatible range |

## Unresolved Unknowns
1. **Live OpenRouter API behavior for `ChatOpenAI`**: Outbound network calls to `https://openrouter.ai/api/v1` were not executed in this offline research pass, so runtime tolerance of OpenRouter models (especially `google/gemini-3.8-flash` vs. `openrouter/free`) for `ChatOpenAI`'s `max_completion_tokens` rewrite (`base.py:3336`) and `response_format={"type": "json_schema"}` (`base.py:1891`) could not be empirically tested against live OpenRouter servers. Wrapping `OpenRouterService` via `EduNovaChatModel` avoids both risks on all existing flows.
2. **Async DB session passing in `SupabaseRetriever` & `tools.py`**: In Phase 3 unit/adapter usage vs. Phase 4 LangGraph state, callers may inject `db: AsyncSession` at initialization (`SupabaseRetriever(retrieval_service=...)` / `SupabaseRetriever(db=...)`) or per-call via `RunnableConfig["configurable"]["db"]`. Supporting constructor injection with optional `config["configurable"]` override should be decided explicitly in the Phase 3 plan.

## Recommendations for Planning
1. **Plan 3-1 — Observability Redaction & Adapter Deduplication Readiness**: Update `backend/app/observability/redaction.py` & `langsmith_config.py` so `_redact_run_dict` serializes Pydantic `BaseModel`s (`Document`, `BaseMessage`) and `CONTENT_KEYS` covers `page_content`, `documents`, `document`, and prompt/tool inputs when `capture_content=False`; add a small ContextVar suppression/nesting helper in `tracing.py` so `EduNovaChatModel` and `SupabaseRetriever` never emit duplicate sibling `llm`/`retriever` spans when wrapping `OpenRouterService` / `SupabaseRetrievalService`.
2. **Plan 3-2 — `backend/app/ai/` Core Adapters (`models.py`, `prompts.py`, `retrievers.py`, `tools.py`) & `requirements.txt`**:
   - Pin `langchain-core` and `langchain-openai` in `backend/requirements.txt`.
   - Implement `EduNovaChatModel(BaseChatModel)` (preserving `OpenRouterService` routing, fallback, error hierarchy, deterministic params, telemetry, and `with_structured_output` JSON extraction + `include_raw`) and `create_openrouter_chat_openai()` (`stream_usage=True`, `default_headers`, conditional `extra_body`).
   - Centralize `ChatPromptTemplate` definitions in `backend/app/ai/prompts.py` (mode instructions `teacher`/`general`/`explainable`, RAG grounding, title generation, query routing, adaptive assessment turn, curriculum blueprint/enrichment/repair).
   - Implement `SupabaseRetriever(BaseRetriever)` preserving `RetrieveResponse` metadata (`evidence_outcome`, `suggested_class`, `suggested_subject`, `search_time_ms`, chunk provenance) on `Document` metadata and exposing full `RetrieveResponse` parity.
   - Implement `@tool` / `StructuredTool` wrappers in `backend/app/ai/tools.py` for `SupabaseRetrievalService`, `MemoryService`, `LearnerContextAssembler`, and `ResourceRetrievalService` with `InjectedToolArg` / `RunnableConfig` user scoping.
3. **Plan 3-3 — Targeted Service Refactors & Parity Tests (`backend/tests/test_langchain_adapters.py`)**:
   - Refactor `adaptive_assessment_engine.py`, `curriculum_composer.py`, and `routing_service.py` prompt construction / structured parsing to consume `backend/app/ai/prompts.py` + `models.py` (wrapped in `@safe_traceable` / `safe_trace` where needed, preserving `RouteHeaderParser` streaming and `openrouter_service.generate_response` mock compatibility).
   - Add `backend/tests/test_langchain_adapters.py` verifying: `EduNovaChatModel` sync/stream/fallback/`402`/`401`/`429`/structured-output parity, `SupabaseRetriever` `Document` & `EvidenceOutcome` parity, `ChatPromptTemplate` escaping/isolation, `@tool` `user_id` isolation (`tool_call_schema` check), and LangSmith single-root / zero-duplicate-span / `Document.page_content` redaction checks.
