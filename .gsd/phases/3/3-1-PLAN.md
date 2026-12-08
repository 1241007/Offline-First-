---
phase: 3
plan: 1
wave: 1
depends_on: []
files_modified:
  - backend/requirements.txt
  - backend/app/ai/__init__.py
  - backend/app/observability/redaction.py
  - backend/app/observability/langsmith_config.py
  - backend/app/observability/tracing.py
  - backend/app/services/openrouter_service.py
  - backend/app/services/supabase_retrieval_service.py
  - backend/app/services/embedding_service.py
autonomous: true
gap_closure: false

must_haves:
  truths:
    - "Compatible langchain-core and langchain-openai pins are present in backend/requirements.txt without breaking existing dependency pins"
    - "LangChainTracer never auto-attaches to bare Runnable calls outside safe_trace or @safe_traceable, preventing orphan unsampled root traces"
    - "Document.page_content, BaseMessage/ChatPromptValue payloads, and LangChain prompt/tool content keys are redacted when settings.langsmith_capture_content is False"
    - "Wrapped Phase 2 services (OpenRouterService, SupabaseRetrievalService, EmbeddingService) suppress duplicate child spans when invoked inside EduNova LangChain adapters while preserving all Phase 2 trace trees when called directly"
  artifacts:
    - "backend/requirements.txt includes langchain-core and langchain-openai pins"
    - "backend/app/ai/__init__.py exists as package marker for parallel Wave 2 modules"
    - "backend/app/observability/redaction.py serializes Pydantic/BaseModel objects and redacts page_content, prompts, and LangChain content keys"
    - "backend/app/observability/langsmith_config.py disables global LangChain auto-tracing outside safe_trace/safe_traceable"
    - "backend/app/observability/tracing.py exports suppress_wrapped_service_trace and is_wrapped_service_trace_suppressed"
  key_links:
    - "configure_langsmith() leaves global LangChain auto-tracing off so safe_trace() and @safe_traceable() exclusively activate tracing_context(enabled=True)"
    - "OpenRouterService, SupabaseRetrievalService, and EmbeddingService honor suppress_wrapped_service_trace() so adapters emit single llm/retriever spans"
---

# Plan 3.1: Dependencies, Redaction Hardening & LangChainTracer Safeguards

## Objective
Add compatible `langchain-core` and `langchain-openai` dependency pins to `backend/requirements.txt`, initialize the `backend/app/ai/` package, and close all Phase 3 LangSmith observability hazards identified in research before introducing LangChain adapters: preventing unredacted `Document`/`BaseMessage`/prompt content leakage under `langsmith_capture_content=False`, stopping `LangChainTracer` from auto-attaching outside `safe_trace`/`@safe_traceable`, and adding adapter-level child span deduplication across `OpenRouterService`, `SupabaseRetrievalService`, and `EmbeddingService`.

## Context
Load these files for context:
- .gsd/SPEC.md
- .gsd/phases/3/RESEARCH.md
- backend/requirements.txt
- backend/app/observability/redaction.py
- backend/app/observability/langsmith_config.py
- backend/app/observability/tracing.py
- backend/app/services/openrouter_service.py
- backend/app/services/supabase_retrieval_service.py
- backend/app/services/embedding_service.py

## Tasks

<task type="auto">
  <name>Pin langchain-core and langchain-openai in requirements.txt and initialize backend/app/ai package</name>
  <files>
    backend/requirements.txt
    backend/app/ai/__init__.py
  </files>
  <action>
    Update `backend/requirements.txt` to pin `langchain-core>=1.6.6,<2.0.0` and `langchain-openai>=1.2.1,<2.0.0` alongside existing pins (`pydantic==2.9.2`, `httpx==0.27.2`, `langsmith>=0.2.0,<1.0.0`). Both packages are justified by the Phase 3 adapter architecture: `langchain-core` provides `BaseChatModel`, `BaseRetriever`, `ChatPromptTemplate`, `@tool`, `InjectedToolArg`, and `RunnableConfig`; `langchain-openai` provides the `ChatOpenAI` factory for native OpenRouter tool-calling (`bind_tools`). Also create `backend/app/ai/__init__.py` with a clean package docstring so Wave 2 parallel plans (`3-2` and `3-3`) do not touch the same package initializer file.

    AVOID: Modifying existing pins (`pydantic==2.9.2`, `pydantic-settings==2.5.2`, `httpx==0.27.2`, `langsmith>=0.2.0,<1.0.0`) or installing unpinned `langchain` metapackages.
    USE: Bounded compatible pins matching the `.venv` (`langchain-core==1.6.6`, `langchain-openai==1.2.1`) and verify dependency consistency with `pip check`.
  </action>
  <verify>
    `.\backend\.venv\Scripts\python.exe -m pip check && .\backend\.venv\Scripts\python.exe -c "import langchain_core, langchain_openai, pydantic, langsmith, app.ai; print(langchain_core.__version__, langchain_openai.__version__, pydantic.__version__)"`
  </verify>
  <done>
    `backend/requirements.txt` contains `langchain-core>=1.6.6,<2.0.0` and `langchain-openai>=1.2.1,<2.0.0`; `pip check` exits 0 with zero dependency conflicts; `backend/app/ai/__init__.py` imports cleanly.
  </done>
</task>

<task type="auto">
  <name>Fix Pydantic/Document/Message redaction and LangChain content key coverage</name>
  <files>
    backend/app/observability/redaction.py
    backend/app/observability/langsmith_config.py
  </files>
  <action>
    Harden `redact_payload` in `backend/app/observability/redaction.py` and `_redact_run_dict` in `backend/app/observability/langsmith_config.py` so LangChain objects (`Document`, `BaseMessage`, `AIMessage`, `HumanMessage`, `SystemMessage`, `ChatPromptValue`, `RetrieveResponse`, etc.) are never returned raw or leaked when `settings.langsmith_capture_content` is `False`:
    1. In `backend/app/observability/redaction.py`:
       - Expand `CONTENT_KEYS` to include LangChain and Phase 3 prompt/document keys: `"page_content"`, `"prompts"`, `"prompt_value"`, `"formatted_messages"`, `"question"`, `"goal"`, `"student_answer"`, `"answer"`, `"transcript"`, `"user_ctx"`, `"user_prompt"`, `"sys_prompt"`, `"repair_prompt"`, `"enrich_prompt"`, `"learner_context"`, `"collected_profile"`, `"current_prompt"`, `"message_text"`, `"context"`, `"input"`, `"tool_input"`, `"tool_output"`, `"observation"`, `"mentor_message"`, `"diagnostic_quiz"`.
       - Keep `"documents"` and `"generations"` OUT of `CONTENT_KEYS` so `redact_payload` recurses into them — redacting `page_content`, `text`, and `content` while preserving diagnostic `Document.metadata` (`board`, `class_grade`, `subject`, `evidence_outcome`, `normalized_score`, `chunk_id`) and `usage_metadata`/`response_metadata`.
       - In `redact_payload(data, capture_content=False, *, _depth=0)`: convert `Enum` values to `.value`, and convert objects with a callable `model_dump` attribute (like LangChain `Document`, `BaseMessage`, `ChatPromptValue`, and Pydantic models) via `model_dump(mode="json")` before recursing into `Mapping`/`list` handling (failing open if `model_dump` raises, with depth guard `_depth <= 16`).
    2. In `backend/app/observability/langsmith_config.py`:
       - Ensure `_redact_run_dict(payload)` routes `payload` through `redact_payload(payload, capture_content=bool(settings.langsmith_capture_content))` cleanly, preserving dict return types.

    AVOID: Adding `"rationale"`, `"route"`, `"evidence_outcome"`, or `"metadata"` to `CONTENT_KEYS`, because Phase 1/2 tests require diagnostic routing and RAG scalars to stay readable when `capture_content=False`.
    USE: Recursive `model_dump(mode="json")` normalization inside `redact_payload` so both direct `redact_payload` callers and LangSmith `Client` `hide_inputs`/`hide_outputs`/`hide_metadata` hooks sanitize `Document` and `BaseMessage` instances identically.
  </action>
  <verify>
    `.\backend\.venv\Scripts\python.exe -c "from langchain_core.documents import Document; from langchain_core.messages import HumanMessage; from app.observability.redaction import redact_payload; res = redact_payload({'documents': [Document(id='c1', page_content='SECRET_CHUNK', metadata={'board': 'CBSE', 'evidence_outcome': 'SUFFICIENT'})], 'messages': [HumanMessage(content='SECRET_MSG')], 'prompts': ['SECRET_PROMPT'], 'input': 'SECRET_INPUT'}, capture_content=False); s = str(res); assert 'SECRET_CHUNK' not in s and 'SECRET_MSG' not in s and 'SECRET_PROMPT' not in s and 'SECRET_INPUT' not in s; assert res['documents'][0]['metadata']['board'] == 'CBSE'; print('REDACTION_OK')"`
  </verify>
  <done>
    `redact_payload` and `_redact_run_dict` convert `Document`/`BaseMessage`/`ChatPromptValue` via `model_dump(mode="json")`, summarize `page_content`, `prompts`, `messages`, `input`, and Phase 3 prompt keys under `capture_content=False`, and preserve diagnostic metadata (`board`, `evidence_outcome`, `usage_metadata`).
  </done>
</task>

<task type="auto">
  <name>Prevent LangChainTracer global auto-attachment and add adapter span deduplication</name>
  <files>
    backend/app/observability/langsmith_config.py
    backend/app/observability/tracing.py
    backend/app/services/openrouter_service.py
    backend/app/services/supabase_retrieval_service.py
    backend/app/services/embedding_service.py
  </files>
  <action>
    Eliminate orphan unsampled LangChain root traces and duplicate sibling spans between adapters and wrapped Phase 2 services:
    1. In `backend/app/observability/langsmith_config.py` (`configure_langsmith`):
       - Set `env_updates["LANGSMITH_TRACING"] = "false"` and `env_updates["LANGCHAIN_TRACING_V2"] = "false"` (while still configuring `LANGSMITH_API_KEY`, `LANGSMITH_ENDPOINT`, `LANGSMITH_PROJECT`, `LANGSMITH_TRACING_QUEUE_MAX_SIZE`) and call `langsmith_configure(client=client, enabled=None, project_name=project, metadata=...)` instead of `enabled=True`.
       - Reason: `safe_trace` and `@safe_traceable` already manage `tracing_context(enabled=True, client=..., project_name=...)` after enforcing `is_langsmith_enabled()` and `should_sample_trace()`. Leaving global auto-tracing off prevents `AsyncCallbackManager.configure()` from attaching `LangChainTracer` to bare LangChain `Runnable` calls outside `safe_trace` / `@safe_traceable`.
    2. In `backend/app/observability/tracing.py`:
       - Add a ContextVar `_suppressed_adapter_kinds_var: contextvars.ContextVar[frozenset[str]] = contextvars.ContextVar("suppressed_adapter_kinds", default=frozenset())`.
       - Export `@contextmanager def suppress_wrapped_service_trace(*kinds: str)` and `def is_wrapped_service_trace_suppressed(run_type: Optional[str] = None) -> bool`:
         - When `"llm"` is active, `is_wrapped_service_trace_suppressed("llm")` returns `True`.
         - When `"retriever"` is active, `is_wrapped_service_trace_suppressed(rt)` returns `True` for `rt in ("retriever", "embedding", "chain")` (suppressing duplicate `SupabaseRetrievalService.retrieve` + nested `embed_query`/`hybrid_sql_search`/`rrf_and_evidence_assessment` spans inside `SupabaseRetriever` while leaving the LangChain `SupabaseRetriever` span intact).
       - In `safe_trace(..., run_type="chain", ...)`: if `is_wrapped_service_trace_suppressed(run_type)` is `True`, immediately `yield None; return` WITHOUT altering `tracing_context` (so the outer LangChain adapter span stays active).
       - In `safe_traceable(..., run_type="chain", ...)`: in all four wrappers (`_async_gen_wrapper`, `_async_wrapper`, `_sync_gen_wrapper`, `_sync_wrapper`), check `if is_wrapped_service_trace_suppressed(run_type):` BEFORE `is_request_tracing_active()` and invoke the unwrapped function directly with `_strip_bypass_kwargs(kwargs)` without entering `tracing_context(enabled=False)`.
    3. Guard active-run metadata updates when suppressed so wrapped services do not overwrite an outer `chain` or `RunnableSequence` run:
       - `backend/app/services/openrouter_service.py`: in `generate_response`, set `run_tree = None if is_wrapped_service_trace_suppressed("llm") else safe_get_current_run_tree()`. (Note `generate_response_stream` already gets `run_tree` from `safe_trace`, which yields `None` when suppressed, and both methods still call `record_llm_call_telemetry(...)`).
       - `backend/app/services/supabase_retrieval_service.py`: in `_finalize_retrieve_response`, guard `safe_update_run` with `if not is_wrapped_service_trace_suppressed("retriever"):`.
       - `backend/app/services/embedding_service.py`: in `_record_trace_metadata`, guard `safe_update_run` with `if not is_wrapped_service_trace_suppressed("embedding"):`.

    AVOID: Entering `tracing_context(enabled=False)` when `is_wrapped_service_trace_suppressed(...)` is `True`, because that would disable the enclosing `LangChainTracer` span for `EduNovaChatModel` or `SupabaseRetriever` mid-execution!
    USE: Clean ContextVar bypass returning `None` for the suppressed inner span while keeping `llm_call_telemetry_scope` active.
  </action>
  <verify>
    `.\backend\.venv\Scripts\python.exe -c "from langsmith import utils as ls_utils; from app.core.config import settings; from app.observability.langsmith_config import configure_langsmith, reset_langsmith_state; from app.observability.tracing import is_wrapped_service_trace_suppressed, suppress_wrapped_service_trace; settings.observability_enabled=True; settings.langsmith_tracing=True; settings.langsmith_api_key='lsv2_pt_probe'; settings.langsmith_endpoint='http://127.0.0.1:59999'; configure_langsmith(); assert ls_utils.tracing_is_enabled() is False; with suppress_wrapped_service_trace('llm'): assert is_wrapped_service_trace_suppressed('llm') is True; assert is_wrapped_service_trace_suppressed('llm') is False; reset_langsmith_state(); print('TRACING_GUARD_OK')" && .\backend\.venv\Scripts\python.exe -m pytest backend/tests/test_observability_foundation.py backend/tests/test_observability_tracing.py -v`
  </verify>
  <done>
    `ls_utils.tracing_is_enabled()` is `False` outside `safe_trace`/`@safe_traceable` even after `configure_langsmith()`, and `True` inside `safe_trace`; `suppress_wrapped_service_trace` suppresses duplicate inner service spans without breaking `LangChainTracer`; all Phase 1 and Phase 2 tests in `test_observability_foundation.py` and `test_observability_tracing.py` pass without regressions.
  </done>
</task>

## Must-Haves
After all tasks complete, verify:
- [ ] `backend/requirements.txt` pins `langchain-core>=1.6.6,<2.0.0` and `langchain-openai>=1.2.1,<2.0.0` with `pip check` passing.
- [ ] `redact_payload` and `_redact_run_dict` sanitize `Document`, `BaseMessage`, `ChatPromptValue`, and `page_content` when `langsmith_capture_content=False`.
- [ ] Bare LangChain runnables outside `safe_trace`/`@safe_traceable` do not auto-attach `LangChainTracer`, and `suppress_wrapped_service_trace` prevents duplicate sibling spans without breaking Phase 2 tracing tests.

## Success Criteria
- [ ] All tasks verified passing
- [ ] Must-haves confirmed
- [ ] Zero regressions in `test_observability_foundation.py` and `test_observability_tracing.py`
