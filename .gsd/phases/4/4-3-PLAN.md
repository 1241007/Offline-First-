---
phase: 4
plan: 3
wave: 2
depends_on: ["4-1"]
files_modified:
  - backend/app/graphs/tutor_graph.py
  - backend/app/services/curriculum_composer.py
  - backend/app/graphs/learning_graph.py
autonomous: true
gap_closure: false

must_haves:
  truths:
    - "`backend/app/graphs/tutor_graph.py` implements a compiled `StateGraph(TutorGraphState)` named `edunova_tutor_graph` with bounded tool execution (`build_edunova_tools`), server `configurable['user_id']` precedence, `AdaptiveAssessmentEngine` turn synthesis, and deterministic fallback."
    - "`backend/app/graphs/learning_graph.py` implements a compiled `StateGraph(LearningGraphState)` named `edunova_learning_graph` modeling `assemble_context -> compose_roadmap -> validate_roadmap -> repair_roadmap` (bounded by `max_repair_attempts` and `recursion_limit`) -> `fallback_compose`."
    - "`CurriculumComposer._compose_ai_candidate` cleanly shares Stage 1–3 synthesis without breaking `CurriculumComposer.compose_curriculum(...)` parity or existing roadmap tests."
    - "Both graphs use named conditional functions (`decide_tutor_step`, `route_after_compose`, `decide_publish_or_repair`), enforce bounded `recursion_limit`, and catch `GraphRecursionError` before `Exception`."
  artifacts:
    - "backend/app/graphs/tutor_graph.py exports `build_tutor_graph`, `tutor_graph`, `run_tutor_graph`, `decide_tutor_step`."
    - "backend/app/graphs/learning_graph.py exports `build_learning_graph`, `learning_graph`, `run_learning_graph`, `route_after_compose`, `decide_publish_or_repair`."
    - "backend/app/services/curriculum_composer.py exposes `_compose_ai_candidate` while keeping `compose_curriculum` intact."
  key_links:
    - "`tutor_graph.execute_tutor_tool` calls `app.ai.tools.build_edunova_tools(db=..., user_id=..., resource_service=...)` with server `RunnableConfig['configurable']` precedence."
    - "`learning_graph` reuses `LearnerContextAssembler`, `CurriculumComposer`, and `RoadmapGraphValidator` with checkpoint callback forwarding via `RunnableConfig['configurable']['on_checkpoint']`."
---

# Plan 4.3: Tutor & Learning/Planning LangGraph Workflows

## Objective
Implement the bounded, stateful LangGraph workflows for EduNova's Adaptive Tutor (`tutor_graph.py`) and Curriculum/Roadmap Learning Agent (`learning_graph.py`), integrating Phase 3 `build_edunova_tools`, `EduNovaChatModel`, `AdaptiveAssessmentEngine`, `LearnerContextAssembler`, `CurriculumComposer`, and `RoadmapGraphValidator`.

## Context
Load these files for context:
- `.gsd/SPEC.md`
- `.gsd/phases/4/RESEARCH.md`
- `backend/app/graphs/state.py`
- `backend/app/ai/tools.py`
- `backend/app/ai/models.py`
- `backend/app/services/adaptive_assessment_engine.py`
- `backend/app/services/curriculum_composer.py`
- `backend/app/services/learner_context_assembler.py`
- `backend/app/services/roadmap_graph_validator.py`

## Tasks

<task type="auto">
  <name>Implement bounded Tutor Agent LangGraph workflow in backend/app/graphs/tutor_graph.py</name>
  <files>
    backend/app/graphs/tutor_graph.py
  </files>
  <action>
    Create `backend/app/graphs/tutor_graph.py` implementing the Tutor Agent workflow as a compiled `StateGraph(TutorGraphState)` named `"edunova_tutor_graph"`:
    1. **Nodes**:
       - `assemble_learner_state(state, config)`: extracts `db`, `user_id`, `assessment_engine` from `get_graph_configurable(config)`. If `state.get("learner_context")` is absent and `db` + `user_id` exist, calls `await LearnerContextAssembler(db).assemble_context(user_id=user_id, target_domain=domain)`. If `state.get("readiness")` is absent, calls `assessment_engine.evaluate_readiness(...)`. Returns normalized `learner_context`, `readiness`, `tool_iterations` (`0`), and `tool_results` (`list(state.get("tool_results") or [])`).
       - `plan_tutor_turn(state, config)`: inspects `tool_iterations`, `max_tool_steps` (default `2`), `requested_tools` (optional queue of tool dicts `{"name": str, "args": dict}`), and `state.get("force_tool_loop")`:
         - If `state.get("force_tool_loop")` is True: sets `next_action = "use_tool"` and `pending_tool_call` unconditionally so `GraphRecursionError` and `recursion_limit` enforcement can be exercised on real graph edges.
         - Else if `requested_tools` has unexecuted index `tool_iterations < len(requested_tools)`:
           - If `tool_iterations < max_tool_steps`: sets `next_action = "use_tool"` and `pending_tool_call = requested_tools[tool_iterations]`.
           - Else (tool iteration cap reached while tools still pending): sets `next_action = "fallback"` and `fallback_reason = "max_tool_steps_exceeded"`.
         - Else if `state.get("mode") == "topic_guidance"` and `tool_iterations == 0` and `state.get("enable_auto_tools")` and `db` + `user_id`: schedules `retrieve_learning_resources` (or `retrieve_user_memories`) as bounded tool step (`next_action = "use_tool"`).
         - Else: sets `next_action = "generate_turn"`.
       - `execute_tutor_tool(state, config)`: resolves tools via `configurable.get("tools") or build_edunova_tools(db=cfg.get("db"), user_id=cfg.get("user_id"), resource_service=cfg.get("resource_service"))`. Finds matching tool by name, strips or lets `InjectedToolArg` + server `config={"configurable": {"user_id": cfg.get("user_id"), "db": cfg.get("db"), "resource_service": cfg.get("resource_service")}}` enforce authenticated `user_id` precedence, invokes `await tool.ainvoke(args, config=tool_config)` (catching tool/permission errors safely into tool result metadata rather than leaking PII or crashing), increments `tool_iterations + 1`, and appends result summary to `tool_results`. Edge returns to `plan_tutor_turn`.
       - `synthesize_tutor_turn(state, config)`:
         - For `mode == "topic_guidance"`: generates structured guidance using `EduNovaChatModel` (when `use_ai=True` and `openrouter_service.is_configured`) enriched with any `tool_results`, or deterministic topic guidance fallback.
         - For `mode == "assessment_turn"` (default): delegates to `await assessment_engine.generate_next_dynamic_turn(domain=..., collected_profile=..., messages=..., readiness=..., learner_context=..., goal=..., target_level=..., weekly_hours=..., target_timeline=..., quiz_feedback_note=..., use_ai=bool(state.get("use_ai", True)))`, returning `tutor_turn` and `used_fallback=False`.
       - `deterministic_tutor_fallback(state, config)`: computes `next_dim` from `readiness["missing_dimensions"]` and calls `assessment_engine._contextual_fallback_turn(...)` deterministically without LLM calls, returning `tutor_turn` and `used_fallback=True`.
    2. **Named Conditional Edge (`decide_tutor_step`)**:
       - `def decide_tutor_step(state: TutorGraphState) -> str:` returns `"use_tool"`, `"generate_turn"`, or `"fallback"` based on `state.get("next_action")`. NEVER use a `lambda`.
    3. **Compile & Runner (`run_tutor_graph`)**:
       - Compile with `name="edunova_tutor_graph"`.
       - `async def run_tutor_graph(initial_state: TutorGraphState, config: Optional[RunnableConfig] = None) -> TutorGraphState`: runs `await tutor_graph.ainvoke(initial_state, config=graph_config)` inside `try ... except GraphRecursionError as rec_exc:`:
         - If `configurable.get("raise_on_recursion_error")` is True: re-raise `rec_exc`.
         - Otherwise logs sanitized warning (`redact_secrets(str(rec_exc))`) and invokes deterministic `assessment_engine._contextual_fallback_turn(...)` returning `used_fallback=True`, `fallback_reason="graph_recursion_limit"`.

    AVOID: Putting `db`, `assessment_engine`, `resource_service`, or raw `user_id` into `TutorGraphState` so LangSmith state serialization never fails or leaks credentials.
  </action>
  <verify>
    `$env:DATABASE_URL='sqlite+aiosqlite:///:memory:'; $env:JWT_SECRET_KEY='phase4-tutor-graph-secret'; .\backend\.venv\Scripts\python.exe -c "import asyncio, sys; sys.path.insert(0, 'backend'); from langgraph.errors import GraphRecursionError; from app.graphs.tutor_graph import run_tutor_graph; res = asyncio.run(run_tutor_graph({'domain': 'Python', 'goal': 'Backend APIs', 'target_level': 'Intermediate', 'weekly_hours': 8.0, 'collected_profile': {}, 'messages': [], 'learner_context': {}, 'use_ai': False, 'max_tool_steps': 1, 'requested_tools': [{'name': 'retrieve_learning_resources', 'args': {'topic_title': 'Asyncio', 'domain': 'Python'}}, {'name': 'retrieve_learning_resources', 'args': {'topic_title': 'FastAPI', 'domain': 'Python'}}]})); assert res['used_fallback'] is True; assert res['fallback_reason'] == 'max_tool_steps_exceeded'; assert res['tutor_turn']['mentor_message']; print('TUTOR_GRAPH_SMOKE_OK', res['tool_iterations'])"`
  </verify>
  <done>
    `backend/app/graphs/tutor_graph.py` compiles as `edunova_tutor_graph`, runs bounded tool steps via `build_edunova_tools`, enforces `max_tool_steps` and `GraphRecursionError` fallback, and passes verification.
  </done>
</task>

<task type="auto">
  <name>Extract AI candidate helper in CurriculumComposer and build Learning LangGraph workflow</name>
  <files>
    backend/app/services/curriculum_composer.py
    backend/app/graphs/learning_graph.py
  </files>
  <action>
    1. In `backend/app/services/curriculum_composer.py`:
       - Extract Stage 1 (Blueprint), Stage 2 (Batched Enrichment), Stage 3 (Resource Grounding), and `_assemble_canonical_roadmap` from `_run_batched_ai_pipeline` into a clean reusable method `async def _compose_ai_candidate(...) -> Optional[Dict[str, Any]]` on `CurriculumComposer`.
       - Keep `_run_batched_ai_pipeline` calling `await self._compose_ai_candidate(...)` and then running its 3-iteration `evaluate_publishability` + `_attempt_ai_repair` loop so direct callers of `CurriculumComposer.compose_curriculum(...)` retain 100% identical behavior and trace compatibility.
    2. Create `backend/app/graphs/learning_graph.py` implementing the Learning/Planning Agent workflow as a compiled `StateGraph(LearningGraphState)` named `"edunova_learning_graph"`:
       - **Nodes**:
         - `assemble_context_node(state, config)`: if `state.get("learner_context")` is None and `db` + `user_id` exist in `configurable`, awaits `LearnerContextAssembler(db).assemble_context(user_id=user_id, target_domain=domain)`. Extracts `mastered_skills` and `weak_skills` using the exact confidence `>= 0.85` / non-outdated evidence rules from `CurriculumComposer.compose_curriculum:768-776`.
         - `compose_roadmap_node(state, config)`: uses `composer = cfg.get("composer") or CurriculumComposer(resource_service=cfg.get("resource_service"))`. When `state.get("use_ai", True)` and `openrouter_service.is_configured`: calls `await composer._compose_ai_candidate(...)` forwarding `on_checkpoint` from `configurable` (catching AI exceptions cleanly into `ai_failed=True, roadmap_struct=None`). When AI disabled/unconfigured: returns `roadmap_struct=None, ai_failed=False`.
         - `validate_roadmap_node(state, config)`: runs `verdict = validator.evaluate_publishability(state["roadmap_struct"])`. If publishable, attaches `validationMetadata = verdict["metadata"]`. Returns `publishable`, `validation_metadata=verdict["metadata"]`, `validation_errors=list(verdict.get("errors") or [])`, `roadmap_struct`.
         - `repair_roadmap_node(state, config)`: emits `on_checkpoint("REPAIRING", cp, 88, ...)` if present, calls `await composer._attempt_ai_repair(roadmap_struct, validation_errors)`, increments `repair_attempts`, and sets `repaired["repairAttempts"] = repair_attempts` if repaired succeeds. Edge loops back to `validate_roadmap`.
         - `fallback_compose_node(state, config)`: emits `on_checkpoint("FALLBACK_COMPOSING", cp, 75, ...)` if present and awaits `composer.compose_context_aware_fallback(...)`. Allows `ValueError("CURRICULUM_COVERAGE_INSUFFICIENT: ...")` to propagate unchanged so `RoadmapJobWorker` records the exact error code.
       - **Named Conditional Edges (NEVER lambdas)**:
         - `route_after_compose(state: LearningGraphState) -> str`: `"validate"` if `state.get("roadmap_struct")` else `"fallback"`.
         - `decide_publish_or_repair(state: LearningGraphState) -> str`: `"publish"` if `state.get("publishable")`; `"repair"` if `state.get("force_repair_loop")` is True OR (`state.get("use_ai", True)` and `openrouter_service.is_configured` and `int(state.get("repair_attempts") or 0) < int(state.get("max_repair_attempts") if state.get("max_repair_attempts") is not None else 2)`); else `"fallback"`. (Reading `force_repair_loop` from `state` ensures `decide_publish_or_repair(state)` remains a pure single-arg function.)
       - **Runner (`run_learning_graph`)**:
         - Compiles `learning_graph = build_learning_graph()` (`name="edunova_learning_graph"`).
         - Runs with bounded `recursion_limit = resolve_recursion_limit(config)`, catching `GraphRecursionError` before `Exception` (re-raising when `configurable.get("raise_on_recursion_error")` is True, otherwise falling back deterministically via `composer.compose_context_aware_fallback(...)`).

    AVOID: Swallowing `ValueError("CURRICULUM_COVERAGE_INSUFFICIENT...")` inside `fallback_compose_node` or `run_learning_graph` because unsupported-subject rejection contracts require it.
  </action>
  <verify>
    `$env:DATABASE_URL='sqlite+aiosqlite:///:memory:'; $env:JWT_SECRET_KEY='phase4-learning-graph-secret'; .\backend\.venv\Scripts\python.exe -c "import asyncio, sys; sys.path.insert(0, 'backend'); from app.graphs.learning_graph import run_learning_graph; from app.services.resource_retrieval_service import ResourceRetrievalService; res = asyncio.run(run_learning_graph({'domain': 'Python', 'goal': 'FastAPI Async Testing', 'starting_level': 'Intermediate', 'weekly_hours': 8.0, 'use_ai': False, 'collected_profile': {}, 'learner_context': {'verified_topic_mastery': [], 'weak_or_revision_skills': [], 'course_completion_evidence': [], 'verified_records': [], 'self_reported_skills': []}}, config={'configurable': {'resource_service': ResourceRetrievalService(enable_live_verification=False)}})); assert res['publishable'] is True; assert res['used_fallback'] is True; assert res['roadmap_struct']['generationMode'] == 'context_aware_fallback'; print('LEARNING_GRAPH_SMOKE_OK', len(res['roadmap_struct']['nodes']))"`
  </verify>
  <done>
    `CurriculumComposer._compose_ai_candidate` works without changing `compose_curriculum` parity, and `learning_graph.py` executes `assemble_context -> compose_roadmap -> validate_roadmap -> repair_roadmap / fallback_compose` cleanly.
  </done>
</task>

## Must-Haves
After all tasks complete, verify:
- [ ] `backend/app/graphs/tutor_graph.py` executes bounded tool loops (`build_edunova_tools`) and deterministic fallback on iteration cap or `GraphRecursionError`.
- [ ] `backend/app/graphs/learning_graph.py` executes the validation/repair DAG loop with `CurriculumComposer` + `RoadmapGraphValidator` + checkpoint forwarding + fallback.
- [ ] Neither graph uses `lambda` conditional routers or embeds non-serializable services/DB sessions in `TypedDict` state.

## Success Criteria
- [ ] All tasks verified passing via `.\backend\.venv\Scripts\python.exe`
- [ ] Both `edunova_tutor_graph` and `edunova_learning_graph` smoke probes succeed
