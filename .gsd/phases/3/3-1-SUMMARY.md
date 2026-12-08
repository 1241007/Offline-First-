---
phase: 3
plan: 1
completed_at: 2026-12-08T05:32:00Z
duration_minutes: 8
---

# Summary: Plan 3.1 — Dependencies, Redaction Hardening & LangChainTracer Safeguards

## Results
- 3/3 tasks completed and committed atomically (`63ad05a`, `720606a`, `051ce14`)
- All verifications passed (`test_observability_foundation.py` + `test_observability_tracing.py`: `22 passed`)

## Tasks Completed
| Task | Description | Commit | Status |
|------|-------------|--------|--------|
| 1 | Pin `langchain-core` and `langchain-openai` in `requirements.txt` and initialize `backend/app/ai` package | `63ad05a` | ✅ |
| 2 | Fix Pydantic/`Document`/`BaseMessage` redaction and LangChain content key coverage | `720606a` | ✅ |
| 3 | Prevent `LangChainTracer` global auto-attachment and add adapter span deduplication | `051ce14` | ✅ |

## Deviations Applied
- [Rule 2 - Missing Critical] In `backend/app/services/supabase_retrieval_service.py`, also guarded the two `safe_update_run(safe_get_current_run_tree(), ...)` calls inside `_execute_cross_class_search` (lines 659 and 841 originally) with `if not is_wrapped_service_trace_suppressed("retriever"):` so cross-class search metadata cannot overwrite an outer LangChain `chain`/`RunnableSequence` span while suppressed.
- [Verification Note — Task 1] `langchain_openai` (`1.2.1`) does not expose `__version__`, so version verification used `importlib.metadata.version(...)` (`langchain-core` `1.6.6`, `langchain-openai` `1.2.1`, `pydantic` `2.9.2`, `langsmith` `0.7.17`). Additionally, `.venv` `pip check` exited with code 1 solely because of pre-existing unrelated packages (`accelerate`, `agriai-backend`, `datasets`, `google-genai`, `gradio`, `langchain-community`, `langchain-postgres`, `onnx`, `realtime`) conflicting with existing pins in `backend/requirements.txt`; neither `langchain-core` nor `langchain-openai` appeared in any `pip check` conflict, and both `Requires-Dist` specs match `backend/requirements.txt`.

## Files Changed
- `backend/requirements.txt` - Added bounded pins `langchain-core>=1.6.6,<2.0.0` and `langchain-openai>=1.2.1,<2.0.0` alongside existing pins.
- `backend/app/ai/__init__.py` - Created clean package marker for parallel Wave 2 modules.
- `backend/app/observability/redaction.py` - Expanded `CONTENT_KEYS` with 25 LangChain/Phase 3 keys (`page_content`, `prompts`, `prompt_value`, `formatted_messages`, `question`, `goal`, `student_answer`, `answer`, `transcript`, `user_ctx`, `user_prompt`, `sys_prompt`, `repair_prompt`, `enrich_prompt`, `learner_context`, `collected_profile`, `current_prompt`, `message_text`, `context`, `input`, `tool_input`, `tool_output`, `observation`, `mentor_message`, `diagnostic_quiz`) keeping `documents` and `generations` out; updated `redact_payload` to normalize `Enum` via `.value` and `model_dump(mode="json")` objects (fail-open, `_depth <= 16`).
- `backend/app/observability/langsmith_config.py` - Hardened `_redact_run_dict` dict normalization; updated `configure_langsmith()` to keep `LANGSMITH_TRACING="false"`, `LANGCHAIN_TRACING_V2="false"`, and `langsmith_configure(client=client, enabled=None, ...)` so `LangChainTracer` does not auto-attach outside `safe_trace` / `@safe_traceable`.
- `backend/app/observability/tracing.py` - Added `_suppressed_adapter_kinds_var`, `suppress_wrapped_service_trace`, and `is_wrapped_service_trace_suppressed`; updated `safe_trace` and all four `@safe_traceable` wrappers (`_async_gen_wrapper`, `_async_wrapper`, `_sync_gen_wrapper`, `_sync_wrapper`) to bypass suppressed inner spans without altering `tracing_context`.
- `backend/app/services/openrouter_service.py` - Guarded `safe_get_current_run_tree()` in `generate_response` when `"llm"` tracing is suppressed while preserving `record_llm_call_telemetry(...)`.
- `backend/app/services/supabase_retrieval_service.py` - Guarded `_finalize_retrieve_response` and `_execute_cross_class_search` `safe_update_run` calls when `"retriever"` tracing is suppressed.
- `backend/app/services/embedding_service.py` - Guarded `_record_trace_metadata` when `"embedding"` tracing is suppressed.

## Verification
- `.\backend\.venv\Scripts\python.exe -m pip check`: Exited 1 solely on pre-existing unrelated `.venv` packages (`agriai-backend`, `gradio`, `google-genai`, `langchain-community`, `langchain-postgres`, `accelerate`, `datasets`, `onnx`, `realtime`); zero conflicts for `langchain-core` or `langchain-openai`.
- Import & `Requires-Dist` verification (`langchain_core` `1.6.6`, `langchain_openai` `1.2.1`, `pydantic` `2.9.2`, `langsmith` `0.7.17`, `app.ai`): ✅ Passed.
- Redaction verification (`Document.page_content`, `HumanMessage`, `AIMessage` in `generations`, `ChatPromptValue`, `prompts`, `input`, `Enum` metadata preservation, `_redact_run_dict`): ✅ Passed (`REDACTION_OK`).
- Tracing guard & suppression probe (`ls_utils.tracing_is_enabled()` `False` outside `safe_trace` and `True` inside, `AsyncCallbackManager.configure()` omitting/attaching `LangChainTracer`, `suppress_wrapped_service_trace('llm'|'retriever')` preserving enclosing context): ✅ Passed (`TRACING_GUARD_OK`).
- `.\backend\.venv\Scripts\python.exe -m pytest backend/tests/test_observability_foundation.py backend/tests/test_observability_tracing.py -v`: ✅ `22 passed, 1 warning in 18.73s` (15 foundation + 7 tracing E2E tests).
