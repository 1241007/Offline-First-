---
phase: 3
plan: 6
wave: 2
depends_on:
  - "3-5"
files_modified:
  - backend/app/services/local_e5_service.py
  - backend/tests/test_langchain_adapters.py
autonomous: true
gap_closure: true

must_haves:
  truths:
    - "LocalE5EmbeddingService._record_trace_metadata skips updating the active RunTree when is_wrapped_service_trace_suppressed('embedding') is True"
    - "Invoking SupabaseRetriever.ainvoke() and EduNovaChatModel.ainvoke() inside safe_trace('EduNova AI Request') never leaks provider='local_e5' or model='intfloat/multilingual-e5-small' onto the root span or sibling/subsequent EduNovaChatModel LLM spans"
    - "Direct LocalE5EmbeddingService.embed_query/embed_passage/embed_passages_batch calls outside suppress_wrapped_service_trace still record local_e5 metadata on their embedding spans"
  artifacts:
    - "backend/app/services/local_e5_service.py guards _record_trace_metadata with is_wrapped_service_trace_suppressed('embedding')"
    - "backend/tests/test_langchain_adapters.py asserts root and EduNovaChatModel LLM spans do not carry provider='local_e5' metadata after SupabaseRetriever retrieval"
  key_links:
    - "LocalE5EmbeddingService._record_trace_metadata checks is_wrapped_service_trace_suppressed('embedding') identically to EmbeddingService._record_trace_metadata"
---

# Plan 3.6: Gap Closure — `LocalE5EmbeddingService` Span Suppression Guard

## Objective
Prevent `LocalE5EmbeddingService._record_trace_metadata` from mutating enclosing `"EduNova AI Request"` root spans and downstream `EduNovaChatModel` LLM spans with `provider="local_e5"` / `model="intfloat/multilingual-e5-small"` when `SupabaseRetrievalService` runs inside `SupabaseRetriever`'s `suppress_wrapped_service_trace("retriever")` context.

## Context
Load these files for context:
- .gsd/SPEC.md
- .gsd/phases/3/3-VERIFICATION.md
- backend/app/services/local_e5_service.py
- backend/app/services/embedding_service.py
- backend/app/observability/tracing.py
- backend/tests/test_langchain_adapters.py

## Tasks

<task type="auto">
  <name>Guard LocalE5EmbeddingService._record_trace_metadata against suppressed embedding traces</name>
  <files>
    backend/app/services/local_e5_service.py
  </files>
  <action>
    Update `backend/app/services/local_e5_service.py`:
    1. Import `is_wrapped_service_trace_suppressed` from `app.observability.tracing` alongside `safe_get_current_run_tree`, `safe_traceable`, `safe_update_run`.
    2. At the top of `LocalE5EmbeddingService._record_trace_metadata(self, *, batch_size: Optional[int] = None) -> None` (line 230), add:
       ```python
       if is_wrapped_service_trace_suppressed("embedding"):
           return
       ```
       matching `EmbeddingService._record_trace_metadata` (`backend/app/services/embedding_service.py:101-102`).

    AVOID: Suppressing metadata when `is_wrapped_service_trace_suppressed("embedding")` is `False` (direct `LocalE5EmbeddingService` calls and Phase 2 `ChatService`/`/api/v1/retrieve` traces must continue recording `provider="local_e5"` on `embed_query` spans).
    USE: Exact `is_wrapped_service_trace_suppressed("embedding")` early return inside `_record_trace_metadata`.
  </action>
  <verify>
    `.\backend\.venv\Scripts\python.exe -m pytest backend/tests/test_observability_tracing.py backend/tests/test_embedding_service.py -v`
  </verify>
  <done>
    `LocalE5EmbeddingService._record_trace_metadata` returns early when suppressed and preserves all direct Phase 2 embedding trace metadata.
  </done>
</task>

<task type="auto">
  <name>Add metadata isolation assertions to backend/tests/test_langchain_adapters.py</name>
  <files>
    backend/tests/test_langchain_adapters.py
  </files>
  <action>
    Update `backend/tests/test_langchain_adapters.py` (`test_langsmith_prevents_bare_auto_attach_deduplicates_spans_and_redacts_documents` Part B or a dedicated test):
    1. After running `await retriever.ainvoke(...)` followed by `await (CHAT_PROMPT_TEMPLATE | EduNovaChatModel()).ainvoke(...)` inside `safe_trace("EduNova AI Request")`:
       - Assert `roots[0].get("extra", {}).get("metadata", {}).get("provider") != "local_e5"`.
       - Assert `roots[0].get("extra", {}).get("metadata", {}).get("model") != "intfloat/multilingual-e5-small"`.
       - Assert `llm_runs[0].get("extra", {}).get("metadata", {}).get("provider") != "local_e5"`.
       - Assert `llm_runs[0].get("extra", {}).get("metadata", {}).get("ls_provider") == "openrouter"`.
       - Assert `llm_runs[0].get("extra", {}).get("metadata", {}).get("model") != "intfloat/multilingual-e5-small"`.

    AVOID: Weakening any existing retriever or LLM span assertions.
    USE: Recorded `_RecordingLangSmithServer` payloads from a real `SupabaseRetriever` + `EduNovaChatModel` sequence.
  </action>
  <verify>
    `.\backend\.venv\Scripts\python.exe -m pytest backend/tests/test_langchain_adapters.py backend/tests/test_observability_foundation.py backend/tests/test_observability_tracing.py -v`
  </verify>
  <done>
    All tests in `test_langchain_adapters.py`, `test_observability_foundation.py`, and `test_observability_tracing.py` pass, proving zero `local_e5` metadata contamination on root or LLM spans.
  </done>
</task>

## Must-Haves
After all tasks complete, verify:
- [ ] `LocalE5EmbeddingService._record_trace_metadata` returns early when `is_wrapped_service_trace_suppressed("embedding")` is `True`.
- [ ] Root `"EduNova AI Request"` and child `"EduNovaChatModel"` spans never contain `provider="local_e5"` or `model="intfloat/multilingual-e5-small"` after `SupabaseRetriever.ainvoke()`.
- [ ] Direct Phase 2 embedding and RAG tracing tests (`test_observability_tracing.py`) remain green.

## Success Criteria
- [ ] All tasks verified passing
- [ ] Must-haves confirmed
- [ ] Zero regressions across backend observability, RAG, routing, and roadmap suites
