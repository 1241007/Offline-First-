---
phase: 4
plan: 4
wave: 3
depends_on: ["4-2", "4-3"]
files_modified:
  - backend/app/graphs/__init__.py
  - backend/app/services/chat_service.py
  - backend/app/services/personalized_roadmap_service.py
  - backend/app/services/roadmap_job_worker.py
  - backend/tests/test_observability_tracing.py
autonomous: true
gap_closure: false

must_haves:
  truths:
    - "`backend/app/graphs/__init__.py` exports all 4 compiled graphs, builders, runners, and state schemas cleanly."
    - "`ChatService.send_message` and `ChatService.stream_message` delegate orchestration to `chat_graph` while preserving auth checks (`403`/`404`), SQLAlchemy persistence (no duplicate message saves), exact SSE contracts (`metadata`, `route`, `citations`, `token`, `error`, `done`), `GeneratorExit`/`asyncio.shield` partial saves, and all `app.services.chat_service.*` monkeypatches."
    - "`PersonalizedRoadmapService.process_learner_response` delegates adaptive turn orchestration to `run_tutor_graph` (preserving `AdaptiveSessionResponse` shape, server-side quiz scoring, and `correct_index` non-leakage) and `RoadmapJobWorker.execute_job` delegates roadmap synthesis/validation/repair to `run_learning_graph` inside `safe_trace('EduNova AI Request', ...)` (preserving leases, checkpoints, idempotency, and `CURRICULUM_COVERAGE_INSUFFICIENT`)."
    - "`backend/tests/test_observability_tracing.py` verifies descendant-aware hierarchy under the single `'EduNova AI Request'` root trace with intermediate LangGraph graph/node spans (`edunova_chat_graph` / `edunova_rag_graph` + node names) sitting between root and child service spans."
  artifacts:
    - "backend/app/graphs/__init__.py exports `rag_graph`, `chat_graph`, `tutor_graph`, `learning_graph`, and state/runner symbols."
    - "backend/app/services/chat_service.py invokes `chat_graph` in both `send_message` and `stream_message`."
    - "backend/app/services/personalized_roadmap_service.py invokes `run_tutor_graph` (and exposes `compose_learning_roadmap` helper via `run_learning_graph`)."
    - "backend/app/services/roadmap_job_worker.py invokes `run_learning_graph` inside `execute_job`."
    - "backend/tests/test_observability_tracing.py uses descendant-aware assertions verifying LangGraph node ancestry."
  key_links:
    - "`ChatService.stream_message` iterates `chat_graph.astream(..., stream_mode=['custom', 'updates'])` inside `aclosing(...)` and handles `OpenRouter*`, `GraphRecursionError`, `GeneratorExit`, and `finally:` persistence."
    - "`test_observability_tracing.py` proves `len(root_runs()) == 1`, `root['name'] == 'EduNova AI Request'`, zero orphan spans, and LangGraph node spans as ancestors of `RoutingService.route_query`, `SupabaseRetrievalService.retrieve`, `OpenRouterService.generate_response_stream`, `ChatService.domain_policy`, and `OpenRouterService.generate_response`."
---

# Plan 4.4: Service Integration & Descendant-Aware Trace Assertions

## Objective
Wire all 4 LangGraph workflows into `ChatService`, `PersonalizedRoadmapService`, and `RoadmapJobWorker`, finalize `backend/app/graphs/__init__.py` exports, and update `backend/tests/test_observability_tracing.py` for the Phase 4 nested LangGraph trace hierarchy.

## Context
Load these files for context:
- `.gsd/SPEC.md`
- `.gsd/phases/4/RESEARCH.md`
- `backend/app/graphs/state.py`
- `backend/app/graphs/rag_graph.py`
- `backend/app/graphs/chat_graph.py`
- `backend/app/graphs/tutor_graph.py`
- `backend/app/graphs/learning_graph.py`
- `backend/app/services/chat_service.py`
- `backend/app/services/personalized_roadmap_service.py`
- `backend/app/services/roadmap_job_worker.py`
- `backend/tests/test_observability_tracing.py`

## Tasks

<task type="auto">
  <name>Export graphs package and wire ChatService send_message and stream_message to chat_graph</name>
  <files>
    backend/app/graphs/__init__.py
    backend/app/services/chat_service.py
  </files>
  <action>
    1. Update `backend/app/graphs/__init__.py` to export `state` schemas/helpers plus `build_rag_graph`, `rag_graph`, `run_rag_graph`, `build_chat_graph`, `chat_graph`, `run_chat_graph`, `build_tutor_graph`, `tutor_graph`, `run_tutor_graph`, `build_learning_graph`, `learning_graph`, and `run_learning_graph`.
    2. Wire `ChatService.send_message` (`backend/app/services/chat_service.py:134-410`):
       - Keep `safe_trace("EduNova AI Request", ...)`, `await self.get_conversation(conversation_id, user_id)` (404/403 checks), and `ChatService.context_and_memory` (memory extraction/retrieval, `normalize_query`, saving `user_msg` once) BEFORE `chat_graph`.
       - Build `telemetry_slot: dict[str, Any] = {}` and `graph_config = build_graph_config({"db": self.db, "repo": self.repo, "telemetry_slot": telemetry_slot})` (letting `chat_graph` resolve `app.services.chat_service` dynamically inside its node helpers rather than storing Python module objects in `configurable`).
       - Invoke `result = await run_chat_graph(initial_state, config=graph_config)` inside `try ... except OpenRouterPaymentError ... except OpenRouterAuthError ... except GraphRecursionError ... except Exception ...` (reading `telemetry_slot` to update `root_run` metadata before raising `HTTPException(402/401/502)`).
       - If `result.get("short_circuited")`: save assistant message once with `result["answer_text"]`, update `root_run` (`short_circuited=True`, `domain_intent`), and return `(user_msg, assistant_msg)` without generating title.
       - Otherwise: run `ChatService.persistence` trace span saving assistant message once, updating title if `conv.title == "New Conversation" and (result.get("recent_count") or 0) <= 1`, setting `safe_set_usage_metadata` + `safe_update_run` on `root_run`, and returning `(user_msg, assistant_msg)`.
    3. Wire `ChatService.stream_message` (`backend/app/services/chat_service.py:412-933`):
       - Keep `safe_trace("EduNova AI Request", ..., exceptions_to_handle=(GeneratorExit,))`, `await self.get_or_create_conversation(conversation_id, user_id)`, `ChatService.context_and_memory` (School Mode curriculum precedence, memory, `normalize_query`, user message save, `assistant_id = str(uuid.uuid4())`).
       - Inside `try:`: yield initial `metadata` SSE event, load `recent` & `history`, build `rag_context`, initialize `llm_telemetry: dict[str, Any] = {}` and `graph_config = build_graph_config({"db": self.db, "repo": self.repo, "rag_context": rag_context, "telemetry_slot": llm_telemetry})` (sharing the same `llm_telemetry` dict reference updated in place via `telemetry_slot.update(call_slot)` inside `chat_graph`).
       - Stream `async with aclosing(chat_graph.astream(initial_state, config=graph_config, stream_mode=["custom", "updates"])) as graph_stream:`
         - On `mode == "custom"`: track `route_decision`/`standalone_query` (on `"route"`), `evidence_outcome`/`citation_count` (on `"citations"`), append `chunk["content"]` to `accumulated_chunks` (on `"token"`), and `yield f"data: {json.dumps(chunk)}\n\n"` immediately.
         - On `mode == "updates"`: extract `evidence_outcome` / `citation_count` / `route_decision` / `standalone_query` from node updates (important for abstained outcomes that don't emit `"citations"`).
       - Preserve exact exception handlers (`OpenRouterPaymentError` -> `PAYMENT_REQUIRED`, `OpenRouterAuthError` -> `AUTH_FAILED`, `OpenRouterRateLimitError` -> `RATE_LIMIT_EXCEEDED`, `GraphRecursionError` -> `GRAPH_RECURSION_LIMIT` BEFORE `Exception`, `(GeneratorExit, asyncio.CancelledError)` -> re-raise, `Exception` -> `STREAM_ERROR`) and exact `finally:` partial/full DB persistence (`asyncio.shield` on disconnect, `ChatService.persistence` otherwise), `llm_telemetry` copy from `telemetry_slot`, `safe_set_usage_metadata`, `safe_update_run`, and `"done"` SSE event.

    AVOID: Saving user or assistant messages inside `chat_graph` nodes because `ChatService` owns persistence and partial-save `asyncio.shield` semantics.
    AVOID: Yielding anything inside `finally:` when `client_disconnected` is True (`GeneratorExit`).
  </action>
  <verify>
    `$env:DATABASE_URL='sqlite+aiosqlite:///:memory:'; $env:JWT_SECRET_KEY='phase4-chat-wire-secret'; $env:PYTHONPATH='backend'; .\backend\.venv\Scripts\python.exe -m pytest -c backend/pytest.ini backend/tests/test_chat.py backend/tests/test_chat_stream.py backend/tests/test_chat_pagination.py backend/tests/test_routing_contract.py backend/tests/test_domain_policy_routing.py -v`
  </verify>
  <done>
    All chat, streaming, pagination, routing contract, and domain policy tests pass with zero regressions and zero duplicate DB persistence.
  </done>
</task>

<task type="auto">
  <name>Wire PersonalizedRoadmapService and RoadmapJobWorker to tutor_graph and learning_graph</name>
  <files>
    backend/app/services/personalized_roadmap_service.py
    backend/app/services/roadmap_job_worker.py
  </files>
  <action>
    1. In `backend/app/services/personalized_roadmap_service.py`:
       - Import `safe_trace`, `safe_update_run` from `app.observability.tracing`, `build_trace_metadata` from `app.observability.langsmith_config`, and `build_graph_config`, `run_tutor_graph`, `run_learning_graph` from `app.graphs`.
       - In `process_learner_response` (`lines 610-652`): when `not readiness["is_ready"]`, wrap turn synthesis in `async with safe_trace("EduNova AI Request", run_type="chain", inputs={"session_id": session_id, "domain": domain, "goal": session.goal, "target_level": session.target_level}, metadata=build_trace_metadata(user_id=user_id, surface="roadmap_tutor", extra={"domain": domain, "session_id": session_id})) as tutor_root:` and invoke `graph_result = await run_tutor_graph(...)` with `config=build_graph_config({"db": self.db, "user_id": user_id, "assessment_engine": self.assessment_engine, "resource_service": self.resource_service})`. Extract `next_turn = graph_result["tutor_turn"]`, update `tutor_root` (`outputs={"dimension": next_dim, "has_quiz": bool(diag), "used_fallback": bool(graph_result.get("used_fallback"))}`, `end=True`), and keep server-side quiz scoring (`lines 503-556`) and `correct_index` omission (`lines 635-643`, `1715-1723`) 100% intact.
       - Add a clean helper method `async def compose_learning_roadmap(self, *, user_id: str, domain: str, goal: str, starting_level: str, weekly_hours: float, learner_context: Optional[Dict[str, Any]] = None, collected_profile: Optional[Dict[str, Any]] = None, checkpoint_data: Optional[Dict[str, Any]] = None, on_checkpoint: Optional[Any] = None, use_ai: bool = True) -> Dict[str, Any]` on `PersonalizedRoadmapService` delegating to `run_learning_graph(...)` so callers on `PersonalizedRoadmapService` can also invoke the learning workflow directly.
    2. In `backend/app/services/roadmap_job_worker.py`:
       - Import `safe_trace`, `safe_update_run` from `app.observability.tracing`, `build_trace_metadata` from `app.observability.langsmith_config`, `build_graph_config` and `run_learning_graph` from `app.graphs`.
       - In `execute_job` (`lines 249-272`): wrap the generation workflow inside `async with safe_trace("EduNova AI Request", run_type="chain", inputs={"job_id": job_id, "session_id": job.session_id, "domain": domain, "goal": session.goal, "use_ai": use_ai}, metadata=build_trace_metadata(user_id=user_id, surface="roadmap_generation", extra={"job_id": job_id, "domain": domain})) as job_root:`, emit `_checkpoint_cb("ANALYZING_CONTEXT", ...)`, call `graph_result = await run_learning_graph(...)` passing `db`, `user_id`, `on_checkpoint=_checkpoint_cb` inside `config["configurable"]`, extract `roadmap_struct = graph_result["roadmap_struct"]`, update `job_root` metadata (`publishable`, `used_fallback`, `repair_attempts`), and proceed to existing `FINALIZING` + idempotent `Roadmap` persistence + `ValueError("CURRICULUM_COVERAGE_INSUFFICIENT...")` error handling.

    AVOID: Altering `CurriculumComposer.compose_curriculum`, `RoadmapPlanner`, `RoadmapGraphValidator`, or `AdaptiveAssessmentEngine` public method signatures, and AVOID leaking `correct_index` or `explanation` in `AssessmentQuizPublicDto`.
  </action>
  <verify>
    `$env:DATABASE_URL='sqlite+aiosqlite:///:memory:'; $env:JWT_SECRET_KEY='phase4-roadmap-wire-secret'; $env:PYTHONPATH='backend'; .\backend\.venv\Scripts\python.exe -m pytest -c backend/pytest.ini backend/tests/test_personalized_roadmap.py backend/tests/test_personalized_roadmap_pipeline.py backend/tests/test_domain_adaptive_roadmap.py backend/tests/test_roadmap_v2_comprehensive.py backend/tests/test_roadmap_planner_dag.py backend/tests/test_roadmap_quality_fixtures.py -v`
  </verify>
  <done>
    `PersonalizedRoadmapService.process_learner_response` and `RoadmapJobWorker.execute_job` execute via `tutor_graph` and `learning_graph`, and all 6 roadmap/curriculum suites pass without regressions.
  </done>
</task>

<task type="auto">
  <name>Update descendant-aware LangGraph trace assertions in backend/tests/test_observability_tracing.py</name>
  <files>
    backend/tests/test_observability_tracing.py
  </files>
  <action>
    Update `backend/tests/test_observability_tracing.py` (`lines 596–612` and `707–711`) where Phase 2 originally asserted flat `parent_run_id == root["id"]` parenting, because Phase 4 now routes those calls through `edunova_chat_graph` and `edunova_rag_graph` nodes under `"EduNova AI Request"`:
    1. Add small helper functions in `backend/tests/test_observability_tracing.py`:
       - `_ancestor_names(runs_by_id: dict[str, dict[str, Any]], run: dict[str, Any]) -> list[str]`: walks `parent_run_id` up to the root, returning the ancestor span names.
       - `_assert_descendant_of(runs_by_id: dict[str, dict[str, Any]], child_run: dict[str, Any], ancestor_id: str, *, required_graph_ancestor: Optional[str] = None) -> None`: asserts `child_run` reaches `ancestor_id` with zero broken links AND (when `required_graph_ancestor` is given) confirms that the LangGraph graph/node span (e.g. `"edunova_chat_graph"`, `"edunova_rag_graph"`) is in the ancestor chain between `child_run` and `ancestor_id`!
    2. In `test_single_root_trace_and_hierarchical_tree_stream_rag_and_missing` (`lines 596–612`):
       - Keep `ctx_mem[0]["parent_run_id"] == root["id"]` and `persistence[0]["parent_run_id"] == root["id"]` and `det_route[0]["parent_run_id"] == route_q[0]["id"]` and `title_gen[0]["parent_run_id"] == persistence[0]["id"]` and `embed`/`sql_search`/`rrf_assess` under `retrieve[0]["id"]` exact!
       - Update `route_q`, `qnorm`, `retrieve`, `ctx_build`, and `llm_stream` from `== root["id"]` to `_assert_descendant_of(by_id, span, root["id"], required_graph_ancestor="edunova_chat_graph")` (and `"edunova_rag_graph"` for `qnorm`, `retrieve`, `ctx_build`!).
       - Also assert `len(_find_runs_by_name(runs, "edunova_chat_graph")) == 1` and `len(_find_runs_by_name(runs, "edunova_rag_graph")) == 1` and zero `"Unnamed"` spans!
    3. In `test_single_root_trace_chat_send_message_and_retrieve_endpoint` (`lines 707–711`):
       - Keep `ctx_mem[0]["parent_run_id"] == send_root["id"]` and `persistence[0]["parent_run_id"] == send_root["id"]` and `title_gen[0]["parent_run_id"] == persistence[0]["id"]`.
       - Update `policy` (`ChatService.domain_policy`) and `llm_sync` (`OpenRouterService.generate_response`) to `_assert_descendant_of(..., send_root["id"], required_graph_ancestor="edunova_chat_graph")`.
       - Keep Part B (`POST /api/v1/retrieve`, `lines 758–767`) completely unchanged (`retrieve[0]["parent_run_id"] == ret_root["id"]`).

    AVOID: Weakening `_assert_valid_trace_hierarchy`, single-root checks (`len(root_runs()) == 1`), redaction checks (`capture_content=False`), disconnect/partial save checks, or concurrency isolation checks in `test_observability_tracing.py`.
  </action>
  <verify>
    `$env:DATABASE_URL='sqlite+aiosqlite:///:memory:'; $env:JWT_SECRET_KEY='phase4-tracing-verify-secret'; $env:PYTHONPATH='backend'; .\backend\.venv\Scripts\python.exe -m pytest -c backend/pytest.ini backend/tests/test_observability_tracing.py -v`
  </verify>
  <done>
    All tests in `backend/tests/test_observability_tracing.py` (`7/7`) pass, confirming single-root `"EduNova AI Request"` traces with nested LangGraph graph/node spans, zero orphan runs, full SSE disconnect/error coverage, concurrency isolation, and zero PII leaks under `capture_content=False`.
  </done>
</task>

## Must-Haves
After all tasks complete, verify:
- [ ] `ChatService.send_message` and `ChatService.stream_message` run through `edunova_chat_graph` + `edunova_rag_graph` preserving auth, DB persistence, SSE contracts, and test patches.
- [ ] `PersonalizedRoadmapService.process_learner_response` and `RoadmapJobWorker.execute_job` run through `edunova_tutor_graph` and `edunova_learning_graph`.
- [ ] `backend/tests/test_observability_tracing.py` passes (`7/7`) with explicit LangGraph node ancestry assertions.

## Success Criteria
- [ ] All tasks verified passing via `.\backend\.venv\Scripts\python.exe`
- [ ] Zero regressions in existing chat, routing, roadmap, and observability test suites
