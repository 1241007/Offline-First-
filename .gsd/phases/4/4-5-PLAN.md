---
phase: 4
plan: 5
wave: 4
depends_on: ["4-4"]
files_modified:
  - backend/tests/test_langgraph_workflows.py
autonomous: true
gap_closure: false

must_haves:
  truths:
    - "`backend/tests/test_langgraph_workflows.py` empirically verifies real compiled LangGraph behavior (no mock-only tautologies) across `chat_graph`, `rag_graph`, `tutor_graph`, and `learning_graph`."
    - "Tests cover: graph conditional routing, `DIRECT` execution (`send_message` & `stream_message`), `RAG` execution (`SUFFICIENT`, `UNCERTAIN`, `DEGRADED_KEYWORD_ONLY`, `CROSS_CURRICULUM_MATCH`), `MISSING` evidence abstention (no LLM invocation), retrieval timeout (`RETRIEVAL_ERROR` abstention), LLM provider failure + fallback + `OpenRouterPaymentError`/`OpenRouterRateLimitError`, `recursion_limit` & `GraphRecursionError` enforcement across graphs, `LANGSMITH_CAPTURE_CONTENT=false` redaction of all graph/node state fields (`student_message`, `snippet`, `answer_text`, `grounded_context`, `citations`, `roadmap_struct`), named conditional spans (zero `'Unnamed'` spans), bounded tool execution with server `user_id` precedence, and concurrent graph isolation."
    - "Full regression suite passes across Phase 1–4 observability, adapter, RAG, routing, chat, roadmap, auth, memory, sync, and eval suites, and `app/` + `adapters/` remain 100% untouched."
  artifacts:
    - "backend/tests/test_langgraph_workflows.py exists and passes all tests."
  key_links:
    - "All workflow trace assertions execute against `_RecordingLangSmithServer` (real HTTP ingest server) + real SQLite `db_session` + real compiled `StateGraph` instances."
---

# Plan 4.5: Comprehensive LangGraph Workflow Tests & Full Phase 4 Regression Verification

## Objective
Create a comprehensive, non-tautological LangGraph test suite (`backend/tests/test_langgraph_workflows.py`) covering every Phase 4 requirement and failure mode against real compiled `StateGraph` execution, SQLite persistence, and `_RecordingLangSmithServer`, then run the full Phase 4 regression suite and Android independence checks.

## Context
Load these files for context:
- `.gsd/SPEC.md`
- `.gsd/ROADMAP.md`
- `.gsd/phases/4/RESEARCH.md`
- `backend/app/graphs/__init__.py`
- `backend/app/graphs/state.py`
- `backend/app/graphs/rag_graph.py`
- `backend/app/graphs/chat_graph.py`
- `backend/app/graphs/tutor_graph.py`
- `backend/app/graphs/learning_graph.py`
- `backend/tests/test_observability_tracing.py`

## Tasks

<task type="auto">
  <name>Write Chat and RAG LangGraph workflow tests in backend/tests/test_langgraph_workflows.py</name>
  <files>
    backend/tests/test_langgraph_workflows.py
  </files>
  <action>
    Create `backend/tests/test_langgraph_workflows.py` reusing the ephemeral `_RecordingLangSmithServer` pattern from `test_observability_tracing.py` (with isolated env/LangSmith fixtures per test) and add thorough Part A tests covering real `chat_graph` and `rag_graph` execution:
    1. **Conditional Routing & Named Span Verification (`test_chat_graph_routing_and_named_conditional_spans`)**:
       - Exercise `DIRECT`, `RAG`, `OUT_OF_DOMAIN_PROHIBITED`, `AMBIGUOUS_CLARIFICATION`, and `MIXED_INTENT` through `ChatService.stream_message` / `chat_graph` with `_RecordingLangSmithServer` enabled (`capture_content=True`).
       - Assert single `"EduNova AI Request"` root, single `trace_id`, zero orphan runs, explicit `edunova_chat_graph` and conditional router spans (`route_chat_branch`, `assess_evidence_route`, `after_rag_branch` where applicable), and **zero `"Unnamed"` spans** (proving no `lambda` routers).
    2. **DIRECT Execution (`send_message` + `stream_message`) (`test_chat_graph_direct_send_and_stream_execution`)**:
       - Verify `ChatService.send_message` and `ChatService.stream_message` persist user+assistant messages once (no duplicates), preserve `app.services.chat_service.gemini_service.generate_response` and `openrouter_service.generate_response_stream` patches, and handle `403`/`404` authorization before graph invocation.
    3. **RAG Execution & Missing / Timeout / Cross-Curriculum Evidence (`test_rag_graph_sufficient_missing_cross_curriculum_and_timeout`)**:
       - Verify `SUFFICIENT` (real RRF `k=60`, `citations` SSE event, grounded answer), `UNCERTAIN` / `DEGRADED_KEYWORD_ONLY` disclaimer tokens, `CROSS_CURRICULUM_MATCH` abstention, `MISSING` evidence abstention (asserting LLM is NEVER invoked), and **retrieval timeout** (`settings.retrieval_timeout_seconds` set low e.g. `0.05` with slow mocked DB query raising/triggering `asyncio.TimeoutError` inside `SupabaseRetrievalService.retrieve` -> `RETRIEVAL_ERROR` graceful abstention token and zero LLM calls).
    4. **Provider Failure + Fallback & Disconnect (`test_chat_graph_provider_failure_fallback_and_disconnect`)**:
       - Verify HTTP 503 primary -> fallback 200 inside `chat_graph` updates `root_run` (`fallback_used=True`, `model_used`, `usage_metadata`).
       - Verify `OpenRouterPaymentError` (HTTP 402 -> `PAYMENT_REQUIRED` SSE `error` / HTTP 402 on `send_message`) and mid-stream `OpenRouterRateLimitError` (partial assistant message persisted in DB).
       - Verify `await gen.aclose()` (`GeneratorExit`) mid-stream saves partial text via `asyncio.shield` and closes `"EduNova AI Request"` cleanly without `error`.
    5. **Recursion Limit & `GraphRecursionError` (`test_chat_and_rag_graph_recursion_limit_enforcement`)**:
       - Test real `StateGraph` loop hitting `config={"recursion_limit": 2}` and raising `GraphRecursionError` explicitly caught before `Exception`, plus verifying `chat_graph` with an adversarial looping node or `recursion_limit=2` in `ChatService.stream_message` emits `GRAPH_RECURSION_LIMIT` SSE `error` event and closes root trace cleanly without crashing the server.
    6. **Privacy Redaction Under `LANGSMITH_CAPTURE_CONTENT=false` (`test_langgraph_state_redaction_capture_content_false`)**:
       - Embed distinct canary strings in `student_message`, retrieved chunk `content`/`snippet`, `grounded_context`, `citations`, `answer_text`, and `roadmap_struct` across `chat_graph`, `rag_graph`, `tutor_graph`, and `learning_graph` under `capture_content=False`.
       - Assert ZERO canary strings appear anywhere in ANY LangSmith root/graph/node `inputs`, `outputs`, `events`, or `metadata`, while scalar diagnostics (`route`, `evidence_outcome`, `citation_count`, `publishable`, `repair_attempts`) remain readable!

    AVOID: Writing trivial mock-only tests where the graph itself is bypassed or replaced with a `MagicMock`; every test must execute compiled `StateGraph` nodes and edges!
  </action>
  <verify>
    `$env:DATABASE_URL='sqlite+aiosqlite:///:memory:'; $env:JWT_SECRET_KEY='phase4-workflow-parta-secret'; $env:PYTHONPATH='backend'; .\backend\.venv\Scripts\python.exe -m pytest -c backend/pytest.ini backend/tests/test_langgraph_workflows.py -v`
  </verify>
  <done>
    Part A tests in `backend/tests/test_langgraph_workflows.py` pass cleanly against real `chat_graph`, `rag_graph`, SQLite DB, and `_RecordingLangSmithServer`.
  </done>
</task>

<task type="auto">
  <name>Add Tutor, Learning, Recursion-Limit Loop, and Concurrency tests in backend/tests/test_langgraph_workflows.py</name>
  <files>
    backend/tests/test_langgraph_workflows.py
  </files>
  <action>
    Extend `backend/tests/test_langgraph_workflows.py` with Part B tests covering `tutor_graph`, `learning_graph`, and concurrency:
    1. **Tutor Graph Bounded Tool Loop & User Isolation (`test_tutor_graph_tool_loop_user_isolation_and_fallback`)**:
       - Execute `tutor_graph` with `requested_tools` (`retrieve_user_memories`, `retrieve_learning_resources`) and attacker-supplied `user_id` inside tool args vs authenticated `config["configurable"]["user_id"]`, verifying server `user_id` wins, DB records for another user never leak, and `tool_iterations` respects `max_tool_steps` falling back cleanly to `deterministic_tutor_fallback`.
       - Test `force_tool_loop=True` with `recursion_limit=4`: verify `raise_on_recursion_error=True` raises `GraphRecursionError`, while default `run_tutor_graph` catches `GraphRecursionError` before `Exception` and returns `used_fallback=True, fallback_reason="graph_recursion_limit"`.
       - Test `PersonalizedRoadmapService.process_learner_response` end-to-end with `_RecordingLangSmithServer`: verify single `"EduNova AI Request"` root with nested `edunova_tutor_graph` nodes and zero leakage of `correct_index` or `explanation` in `AssessmentSessionResponse`.
    2. **Learning Graph Repair Loop, Fallback & Worker Integration (`test_learning_graph_repair_loop_fallback_and_worker_trace`)**:
       - Execute `learning_graph` where Stage 1–3 produces an initially defective candidate (`"TBD"` description) and `_attempt_ai_repair` repairs it on attempt 1 -> `validate_roadmap` passes -> `decide_publish_or_repair` routes to `END` with `repair_attempts == 1`, `publishable is True`.
       - Execute `learning_graph` where repair repeatedly fails (`max_repair_attempts=2`) -> routes cleanly to `fallback_compose` producing a publishable `context_aware_fallback` roadmap.
       - Test `force_repair_loop=True` with `recursion_limit=6`: verify `raise_on_recursion_error=True` raises `GraphRecursionError` and default `run_learning_graph` catches `GraphRecursionError` and recovers via `compose_context_aware_fallback`.
       - Test unsupported unknown domain propagates `ValueError("CURRICULUM_COVERAGE_INSUFFICIENT...")` and `RoadmapJobWorker.execute_job` marks job `FAILED` with `error_code="CURRICULUM_COVERAGE_INSUFFICIENT"`.
       - Execute `RoadmapJobWorker.execute_job` with `_RecordingLangSmithServer` and assert single `"EduNova AI Request"` root trace with nested `edunova_learning_graph` node spans and persisted `Roadmap` row.
    3. **Concurrent Graph Execution Isolation (`test_concurrent_langgraph_executions_isolated`)**:
       - Run multiple concurrent `chat_graph` and `tutor_graph` invocations via `asyncio.gather` with distinct users, DB sessions / inputs, and `X-Correlation-ID`s; verify zero state cross-talk and isolated trace trees.
  </action>
  <verify>
    `$env:DATABASE_URL='sqlite+aiosqlite:///:memory:'; $env:JWT_SECRET_KEY='phase4-workflow-partb-secret'; $env:PYTHONPATH='backend'; .\backend\.venv\Scripts\python.exe -m pytest -c backend/pytest.ini backend/tests/test_langgraph_workflows.py -v`
  </verify>
  <done>
    All Part A + Part B tests in `backend/tests/test_langgraph_workflows.py` pass with zero failures or skipped assertions.
  </done>
</task>

<task type="auto">
  <name>Run full Phase 4 regression suite and Android independence verification</name>
  <files>
    backend/tests/test_langgraph_workflows.py
  </files>
  <action>
    Execute comprehensive verification using `.\backend\.venv\Scripts\python.exe` across all backend test suites and verify Android client independence:
    1. Run Phase 4 + Observability + Adapter + Chat + Routing + RAG suites (`local_e5_service` uses `backend/models/e5_small_quantized` in the main workspace; if running in an isolated git worktree lacking gitignored ONNX binaries, note that in verification output or test with read-only model dir).
    2. Run all Personalized Roadmap + Curriculum + Planner + Quality suites (in a separate pytest invocation from `test_observability_tracing.py` to avoid the pre-existing shared `"test-user-id"` SQLite fixture collision).
    3. Run Auth + Conversations + Memory + Offline Syllabus Sync + Eval suites.
    4. Run `pip show langgraph langgraph-checkpoint langchain-core langchain-openai langsmith` and `pip check` confirming zero conflicts involving LangGraph/LangChain/LangSmith dependencies.
    5. Verify `app/` and `adapters/` (`*.kt`, `*.kts`, `*.java`, `*.xml`) contain zero references to `langgraph`, `langchain`, or `langsmith`, and `git diff --stat` shows zero Android file modifications.
  </action>
  <verify>
    `$env:DATABASE_URL='sqlite+aiosqlite:///:memory:'; $env:JWT_SECRET_KEY='phase4-regression-secret'; $env:PYTHONPATH='backend'; .\backend\.venv\Scripts\python.exe -m pytest -c backend/pytest.ini backend/tests/test_langgraph_workflows.py backend/tests/test_observability_foundation.py backend/tests/test_observability_tracing.py backend/tests/test_langchain_adapters.py backend/tests/test_chat.py backend/tests/test_chat_stream.py backend/tests/test_chat_pagination.py backend/tests/test_routing_contract.py backend/tests/test_domain_policy_routing.py backend/tests/test_rrf_scoring.py backend/tests/test_phase4_retrieval_policy.py backend/tests/test_syllabus_authorization_gating.py backend/tests/test_rag_pipeline.py backend/tests/test_audit_e2e_scenarios.py -v; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\backend\.venv\Scripts\python.exe -m pytest -c backend/pytest.ini backend/tests/test_personalized_roadmap.py backend/tests/test_personalized_roadmap_pipeline.py backend/tests/test_domain_adaptive_roadmap.py backend/tests/test_roadmap_v2_comprehensive.py backend/tests/test_roadmap_planner_dag.py backend/tests/test_roadmap_quality_fixtures.py -v; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\backend\.venv\Scripts\python.exe -m pytest -c backend/pytest.ini backend/tests/test_auth.py backend/tests/test_conversations.py backend/tests/test_memory.py backend/tests/test_curriculum_sync_e2e.py backend/tests/test_syllabus_sync.py backend/tests/test_saved_courses_and_roadmaps.py backend/tests/test_eval_metrics.py backend/tests/test_eval_runner_governance.py backend/tests/test_run_eval.py -v; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\backend\.venv\Scripts\python.exe -m pip show langgraph langgraph-checkpoint langchain-core langchain-openai langsmith; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; $androidMatches = Get-ChildItem -Recurse app, adapters -Include *.kt, *.kts, *.java, *.xml | Select-String -Pattern "langsmith|langchain|langgraph"; if ($androidMatches) { throw "Unexpected LangChain/LangGraph/LangSmith reference in Android code" }; Write-Output "PHASE4_REGRESSION_AND_ANDROID_CHECK_OK"`
  </verify>
  <done>
    All Phase 4 workflow tests and all existing backend regression suites pass, dependency versions are verified, and Android `app/` + `adapters/` remain 100% independent of LangGraph/LangChain/LangSmith.
  </done>
</task>

## Must-Haves
After all tasks complete, verify:
- [ ] `backend/tests/test_langgraph_workflows.py` passes all Chat, RAG, Tutor, Learning, Recursion-Limit, Redaction, Fallback, and Concurrency tests against real compiled LangGraph `StateGraph` instances.
- [ ] Full backend regression suites pass via `.\backend\.venv\Scripts\python.exe`.
- [ ] Zero changes or LangGraph/LangChain/LangSmith imports exist in Android `app/` or `adapters/`.

## Success Criteria
- [ ] All tasks verified passing via `.\backend\.venv\Scripts\python.exe`
- [ ] Full regression pass across observability, adapters, chat, RAG, routing, roadmaps, auth, sync, and evals
- [ ] Android offline independence verified
