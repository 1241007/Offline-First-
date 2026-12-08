---
phase: 4
plan: 2
wave: 2
depends_on: ["4-1"]
files_modified:
  - backend/app/graphs/rag_graph.py
  - backend/app/graphs/chat_graph.py
autonomous: true
gap_closure: false

must_haves:
  truths:
    - "`backend/app/graphs/rag_graph.py` implements a compiled `StateGraph(RAGGraphState)` named `edunova_rag_graph` with explicit nodes (`normalize_query`, `retrieve_evidence`, `format_abstain_response`, `construct_rag_context`, `generate_grounded_answer`) and named conditional functions (`assess_evidence_route`, `route_after_rag_context`)."
    - "`backend/app/graphs/chat_graph.py` implements a compiled `StateGraph(ChatGraphState)` named `edunova_chat_graph` supporting both `send` and `stream` modes with named conditional routers (`route_chat_branch`, `after_rag_branch`) and composed `rag_graph` execution."
    - "All conditional edges use named Python functions (never lambdas), non-serializable services/DB sessions stay in `RunnableConfig['configurable']`, `get_stream_writer()` emits SSE events immediately during `astream(stream_mode=['custom', 'updates'])`, and `GraphRecursionError` is caught before `Exception`."
    - "Dynamic module resolution against `app.services.chat_service` preserves all existing test monkeypatches (`gemini_service.generate_response`, `openrouter_service.generate_response_stream`, `routing_service.route_query`, `SupabaseRetrievalService.retrieve`) and Phase 2 LLM/RAG child spans."
  artifacts:
    - "backend/app/graphs/rag_graph.py exports `build_rag_graph`, `rag_graph`, `run_rag_graph`, `assess_evidence_route`, `route_after_rag_context`."
    - "backend/app/graphs/chat_graph.py exports `build_chat_graph`, `chat_graph`, `run_chat_graph`, `route_chat_branch`, `after_rag_branch`."
  key_links:
    - "`chat_graph.run_rag_pipeline` invokes `rag_graph.astream(..., stream_mode=['custom', 'updates'])` and forwards custom SSE payloads (`citations`, `token`) through `get_stream_writer()`."
    - "Both graphs resolve `SupabaseRetrievalService`, `routing_service`, `openrouter_service`, `gemini_service`, and `domain_policy_service` via `config['configurable']` or `app.services.chat_service` module bindings."
---

# Plan 4.2: RAG & Educational Chat LangGraph Workflows

## Objective
Build the stateful LangGraph workflows for EduNova's Hybrid RAG pipeline (`rag_graph.py`) and Educational Chat orchestration (`chat_graph.py`), preserving custom hybrid retrieval math, evidence abstention invariants, SSE custom stream emission, recursion bounds, and existing monkeypatch/observability hooks.

## Context
Load these files for context:
- `.gsd/SPEC.md`
- `.gsd/phases/4/RESEARCH.md`
- `backend/app/graphs/state.py`
- `backend/app/services/chat_service.py`
- `backend/app/services/routing_service.py`
- `backend/app/services/supabase_retrieval_service.py`
- `backend/app/services/domain_policy.py`

## Tasks

<task type="auto">
  <name>Implement stateful RAG LangGraph workflow in backend/app/graphs/rag_graph.py</name>
  <files>
    backend/app/graphs/rag_graph.py
  </files>
  <action>
    Create `backend/app/graphs/rag_graph.py` implementing the EduNova RAG workflow as a compiled `StateGraph(RAGGraphState)`:
    1. **Dynamic Service Resolution & Stream Writer Safety**:
       - Resolve runtime dependencies from `get_graph_configurable(config)` with fallback to `app.services.chat_service` bindings (`SupabaseRetrievalService`, `openrouter_service`) so `patch("app.services.chat_service....")` continues intercepting calls.
       - Never pass `suppress_wrapped_service_trace` around `SupabaseRetrievalService.retrieve` or `openrouter_service.generate_response_stream` so expected Phase 2 child spans (`SupabaseRetrievalService.retrieve`, `embed_query`, `hybrid_sql_search`, `rrf_and_evidence_assessment`, `OpenRouterService.generate_response_stream`) remain emitted under the LangGraph node spans.
       - Create a safe `_emit_custom_event(state, payload)` helper that calls `get_stream_writer()(payload)` only when `state.get("stream_tokens")` is True (catching any `RuntimeError`/`AttributeError` if invoked without custom stream mode).
    2. **Nodes**:
       - `normalize_query_node(state, config)`: wraps normalization in `safe_trace("ChatService.query_normalization", run_type="chain", inputs={"standalone_query": state.get("standalone_query"), "content": state.get("normalized_content") or state.get("student_message")}, metadata={"surface": state.get("surface", "chat_stream")})`, computes `retrieval_query = normalize_query(standalone_query) if standalone_query else (state.get("normalized_content") or normalize_query(state.get("student_message", "")))`, and closes span with `outputs={"query": retrieval_query}`, `metadata={"used_standalone_query": bool(standalone_query)}`, `end=True`.
       - `retrieve_evidence_node(state, config)`: builds `RAGRequestContext` from `configurable.get("rag_context")` or `RAGGraphState` fields (`execution_mode="ONLINE"`, `app_mode`, `board`, `class_grade`, `subject`, `language`, `explanation_mode`, `selected_chapter`, `conversation_history=state.get("history") or []`). Instantiates or uses `configurable.get("retrieval_service") or chat_service.SupabaseRetrievalService(db)` and calls `await svc.retrieve(retrieval_query, rag_context, top_k=int(state.get("top_k") or 5))`. Serializes `chunks` into JSON-safe dicts (`retrieved_chunks` with `chunk_id`, `content`, `textbook_title`, `chapter`, `section`, `page_reference`, `normalized_score`, `similarity_score`, `board`, `class_grade`, `subject`) and returns `evidence_outcome`, `error_detail`, `suggested_class`, `suggested_subject`, `suggested_chapter`, `search_time_ms`, `retrieved_chunks`.
       - `format_abstain_response_node(state, config)`: handles `CORPUS_NOT_CONFIGURED`, `RETRIEVAL_ERROR`, `CROSS_CURRICULUM_MATCH`, and `MISSING` with the exact templated messages from `ChatService.stream_message` (`lines 643–685`). Emits `{"type": "token", "content": msg}` if streaming, returns `abstained=True`, `abstention_message=msg`, `answer_text=msg`, `citations=[]`, `citation_count=0`.
       - `construct_rag_context_node(state, config)`: runs inside `safe_trace("ChatService.context_construction", ...)`, formats `citations` (`chunk_id`, `textbook_title`, `chapter`, `section`, `page_reference`, `score`), builds `grounded_context = "\nOfficial Curriculum References:\n..."` and `combined_memory = f"{memory_context}\n{grounded_context}".strip()`, updates span, emits `{"type": "citations", "outcome": evidence_outcome, "citations": citations}`, plus disclaimer `"token"` (`> [!NOTE]...` for `UNCERTAIN`, `> [!WARNING]...` for `DEGRADED_KEYWORD_ONLY`) when streaming.
       - `generate_grounded_answer_node(state, config)`: used when `state.get("generate_answer")` is True (e.g., standalone `rag_graph` invocation); executes inside `llm_call_telemetry_scope()`, copies telemetry into `configurable["telemetry_slot"]` in `finally:`, streams or invokes `openrouter_service`, and sets `answer_text`.
    3. **Named Conditional Edges (NEVER lambdas)**:
       - `assess_evidence_route(state: RAGGraphState) -> str`: returns `"abstain"` for `CORPUS_NOT_CONFIGURED`, `RETRIEVAL_ERROR`, `CROSS_CURRICULUM_MATCH`, `MISSING`; else `"ground"`.
       - `route_after_rag_context(state: RAGGraphState) -> str`: returns `"generate"` if `state.get("generate_answer")` else `"done"`.
    4. **Compile & Runner**:
       - `build_rag_graph()` compiles with `name="edunova_rag_graph"`. Export module singleton `rag_graph = build_rag_graph()`.
       - `async def run_rag_graph(initial_state: RAGGraphState, config: Optional[RunnableConfig] = None) -> RAGGraphState`: enforces `build_graph_config(..., recursion_limit=...)` and explicitly catches `GraphRecursionError` before `Exception` (logging sanitized error and either raising if `raise_on_recursion_error=True` or returning safe abstained fallback state).

    AVOID: Using `lambda` in `add_conditional_edges` because LangSmith emits `"Unnamed"` spans for lambdas.
    AVOID: Calling any LLM when `assess_evidence_route` returns `"abstain"`.
  </action>
  <verify>
    `$env:DATABASE_URL='sqlite+aiosqlite:///:memory:'; $env:JWT_SECRET_KEY='phase4-rag-graph-secret'; .\backend\.venv\Scripts\python.exe -c "import asyncio, sys; sys.path.insert(0, 'backend'); from unittest.mock import AsyncMock; from app.graphs.rag_graph import rag_graph, run_rag_graph; from app.schemas.rag import EvidenceOutcome, RetrieveResponse; mock_svc = AsyncMock(); mock_svc.retrieve = AsyncMock(return_value=RetrieveResponse(chunks=[], evidence_outcome=EvidenceOutcome.MISSING, query_used='quantum plants', search_time_ms=1.0)); res = asyncio.run(run_rag_graph({'student_message': 'Explain quantum plants', 'app_mode': 'student', 'board': 'CBSE', 'class_grade': '10', 'subject': 'Science', 'generate_answer': True}, config={'configurable': {'retrieval_service': mock_svc}})); assert res['abstained'] is True; assert res['evidence_outcome'] == 'MISSING'; assert 'not found in the official curriculum corpus' in res['answer_text']; print('RAG_GRAPH_SMOKE_OK')"`
  </verify>
  <done>
    `backend/app/graphs/rag_graph.py` compiles cleanly as `edunova_rag_graph`, uses named conditional functions, preserves abstention without LLM calls on `MISSING`, and runs standalone end-to-end.
  </done>
</task>

<task type="auto">
  <name>Implement stateful Educational Chat LangGraph workflow in backend/app/graphs/chat_graph.py</name>
  <files>
    backend/app/graphs/chat_graph.py
  </files>
  <action>
    Create `backend/app/graphs/chat_graph.py` implementing the Educational Chat workflow as a compiled `StateGraph(ChatGraphState)` named `"edunova_chat_graph"`:
    1. **Supported Modes**:
       - `mode == "send"` (non-streaming `DIRECT` path matching `ChatService.send_message`): runs domain policy (`ChatService.domain_policy` trace span), short-circuits `is_prohibited` or `AMBIGUOUS_CLARIFICATION`, otherwise loads recent messages (if `history` not already supplied and `repo` is in `configurable`) and calls `chat_service_module.gemini_service.generate_response(history=history, explanation_mode=explanation_mode, **gen_kwargs)` (only passing `memory_context` when truthy so `test_chat.py::capture_history(history, explanation_mode)` never receives unexpected kwargs!) inside `llm_call_telemetry_scope()`.
       - `mode == "stream"` (SSE streaming path matching `ChatService.stream_message`): calls `routing_service.route_query(normalized_content, rag_context)`, immediately emits `{"type": "route", "decision": route_decision.value, "query": standalone_query}` via `get_stream_writer()`, checks `rag_context.domain_classification`:
         - If `is_prohibited` or `AMBIGUOUS_CLARIFICATION`: transitions to `emit_policy_response` -> emits `"token"` and ends (`short_circuited=True`).
         - If `MIXED_INTENT`: emits `{"type": "token", "content": mixed_notice}` immediately before RAG/DIRECT branch.
         - If `route_decision == RouteDecision.RAG`: transitions to `run_rag_pipeline`, which invokes `rag_graph.astream(rag_input, config=sub_config, stream_mode=["custom", "updates"])` (forwarding all `"custom"` SSE payloads to the parent `get_stream_writer()` in real time and merging `updates` into `ChatGraphState`). Note: pass `generate_answer=False, stream_tokens=True` to `rag_graph` so `chat_graph.generate_response` handles the grounded LLM stream consistently!
         - If not abstained (or `DIRECT`): transitions to `generate_response`, opening `llm_call_telemetry_scope()` (updating `configurable["telemetry_slot"].update(call_slot)` in place inside `finally:` so partial/error/disconnect telemetry is always preserved!) and iterating `async with aclosing(chat_service_module.openrouter_service.generate_response_stream(history=history, explanation_mode=explanation_mode, memory_context=memory_arg))` emitting `{"type": "token", "content": token}` via `get_stream_writer()`.
    2. **Named Conditional Routing Functions (NEVER lambdas)**:
       - `route_chat_branch(state: ChatGraphState) -> str`: returns `"policy_short_circuit"` if `state.get("is_prohibited")` or (`state.get("domain_intent") == "AMBIGUOUS_CLARIFICATION"` and `state.get("clarification_prompt")`); returns `"rag"` if `state.get("mode") == "stream"` and `state.get("route_decision") == RouteDecision.RAG.value`; else `"direct"`.
       - `after_rag_branch(state: ChatGraphState) -> str`: returns `"abstained"` if `state.get("abstained")` else `"grounded"`.
    3. **Graph Topology & Compile**:
       - `START -> route_and_policy`
       - `add_conditional_edges("route_and_policy", route_chat_branch, {"policy_short_circuit": "emit_policy_response", "rag": "run_rag_pipeline", "direct": "generate_response"})`
       - `add_edge("emit_policy_response", END)`
       - `add_conditional_edges("run_rag_pipeline", after_rag_branch, {"abstained": END, "grounded": "generate_response"})`
       - `add_edge("generate_response", END)`
       - Compile with `name="edunova_chat_graph"`, export `build_chat_graph`, `chat_graph`, `run_chat_graph` (which catches `GraphRecursionError` before `Exception`).
    4. **Error & Disconnect Propagation**:
       - Let `OpenRouterPaymentError`, `OpenRouterAuthError`, `OpenRouterRateLimitError`, `GraphRecursionError`, `GeneratorExit`, and `asyncio.CancelledError` propagate out of `chat_graph.astream` / `ainvoke` (never swallow them inside nodes!) so `ChatService` catches them in its exact existing exception/finally order and preserves `telemetry_slot` + `aclosing` cleanup.

    AVOID: Duplicating DB persistence inside `chat_graph` nodes because `ChatService` manages `user_msg` / `assistant_msg` persistence and `GeneratorExit` `asyncio.shield` partial saves cleanly at the outer boundary.
  </action>
  <verify>
    `$env:DATABASE_URL='sqlite+aiosqlite:///:memory:'; $env:JWT_SECRET_KEY='phase4-chat-graph-secret'; .\backend\.venv\Scripts\python.exe -c "import asyncio, sys; sys.path.insert(0, 'backend'); from app.graphs.chat_graph import chat_graph, run_chat_graph; from app.graphs.state import build_graph_config; from app.schemas.rag import AppMode, RAGRequestContext; async def _probe(): ctx = RAGRequestContext(app_mode=AppMode.GENERAL); cfg = build_graph_config({'rag_context': ctx}); chunks = []; async for mode, item in chat_graph.astream({'mode': 'stream', 'student_message': 'Give me day trading tips for crypto', 'normalized_content': 'Give me day trading tips for crypto', 'history': [], 'explanation_mode': 'general', 'app_mode': 'general'}, config=cfg, stream_mode=['custom', 'updates']): chunks.append((mode, item)); return chunks; events = [item for m, item in asyncio.run(_probe()) if m == 'custom']; assert any(e.get('type') == 'route' and e.get('decision') == 'DIRECT' for e in events); assert any(e.get('type') == 'token' for e in events); print('CHAT_GRAPH_SMOKE_OK', len(events))"`
  </verify>
  <done>
    `backend/app/graphs/chat_graph.py` compiles cleanly as `edunova_chat_graph`, streams `custom` + `updates` events immediately, composes `rag_graph`, uses named conditional edges, and propagates exceptions/telemetry cleanly.
  </done>
</task>

## Must-Haves
After all tasks complete, verify:
- [ ] `backend/app/graphs/rag_graph.py` executes real `StateGraph` nodes and abstains without LLM calls on `MISSING` / `RETRIEVAL_ERROR` / `CORPUS_NOT_CONFIGURED` / `CROSS_CURRICULUM_MATCH`.
- [ ] `backend/app/graphs/chat_graph.py` executes real `StateGraph` nodes for both `send` and `stream` modes, emitting `"route"`, `"citations"`, and `"token"` custom events via `get_stream_writer()`.
- [ ] Zero `lambda` routing functions are used; `GraphRecursionError` is explicitly caught before `Exception`.

## Success Criteria
- [ ] All tasks verified passing via `.\backend\.venv\Scripts\python.exe`
- [ ] Both `edunova_rag_graph` and `edunova_chat_graph` smoke probes succeed
