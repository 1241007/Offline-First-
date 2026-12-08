# Phase 4 Research: LangGraph Integration

> **Phase**: 4 (`LangGraph Integration`)
> **Discovery Level**: 2
> **Status**: Complete
> **Environment Probed**: `"E:\Offline First\backend\.venv\Scripts\python.exe"` (`langgraph==1.1.2`, `langgraph-prebuilt==1.0.8`, `langgraph-checkpoint==4.0.1`, `langgraph-sdk==0.3.11`, `langchain-core==1.6.6`, `langsmith==0.7.17`, `pydantic==2.9.2`)

---

## 1. `langgraph 1.1.2` APIs, Streaming, Recursion Limits & LangSmith Interaction

### 1.1 Dependency & Environment Packaging Finding
- **`langgraph` is not yet pinned in `backend/requirements.txt`** (`backend/requirements.txt:1-23` currently lists `langsmith>=0.2.0,<1.0.0`, `langchain-core>=1.6.6,<2.0.0`, `langchain-openai>=1.2.1,<2.0.0`).
- In `E:\Offline First\backend\.venv\pyvenv.cfg`, `include-system-site-packages = true`, so `langgraph==1.1.2` currently resolves from the host Python 3.11 site-packages (`langgraph.__path__` points to `AppData\Local\Programs\Python\Python311\Lib\site-packages\langgraph`).
- **Action for Phase 4**: Pin `langgraph>=1.1.2,<2.0.0` in `backend/requirements.txt` (compatible with `langchain-core>=1.6.6,<2.0.0`, `pydantic==2.9.2`, and `httpx==0.27.2`).
- **Upstream Import Warning Note**: Importing `langgraph.graph` triggers `LangChainPendingDeprecationWarning` at `langgraph/cache/base/__init__.py:8` / `BaseCache.serde = JsonPlusSerializer(pickle_fallback=False)` (upstream `langgraph==1.1.2` + `langgraph-checkpoint==4.0.1` behavior). Test suites should not treat `PendingDeprecationWarning` from `langgraph.cache.base` as fatal.

### 1.2 Verified `langgraph 1.1.2` Graph & Streaming APIs
Inspected directly via `inspect.signature` and live execution probes in `"E:\Offline First\backend\.venv\Scripts\python.exe"`:
- **`StateGraph` / `START` / `END`** (`langgraph.graph`):
  - `StateGraph(state_schema)` accepts a `TypedDict` (e.g., `total=False`) or Pydantic model.
  - `add_node(node, action=None, *, defer=False, metadata=None, input_schema=None, retry_policy=None, cache_policy=None, destinations=None)`
  - `add_edge(start_key, end_key)`
  - `add_conditional_edges(source, path, path_map=None)` — **Always pass a named function** for `path` (e.g., `def route_after_policy(state) -> str:`), NOT a `lambda`; live probe confirmed lambdas emit LangSmith spans named `"Unnamed"`, whereas named functions emit spans with the function name (e.g., `"decide_next"`).
  - `compile(checkpointer=None, *, cache=None, store=None, interrupt_before=None, interrupt_after=None, debug=False, name=None) -> CompiledStateGraph` — Always pass explicit `name=` (e.g. `"edunova_chat_graph"`) for clear trace identification.
- **Custom + Updates Streaming (`astream` + `get_stream_writer()`)**:
  - `CompiledStateGraph.astream(input, config=None, *, context=None, stream_mode=None, subgraphs=False, ...)` with `stream_mode=["custom", "updates"]` yields `(mode, chunk)` tuples in execution order:
    - `("custom", payload)` whenever a node calls `get_stream_writer()(payload)` (`langgraph.config.get_stream_writer`) — empirically verified to yield **immediately** during node execution before the node returns.
    - `("updates", {node_name: node_return_dict})` when each node completes.
  - `CompiledStateGraph.ainvoke(input, config=None, ...)` returns the final merged state dictionary.
- **`recursion_limit` & `GraphRecursionError`**:
  - Passed per invocation via `config={"recursion_limit": N}`.
  - `recursion_limit=N` allows `N` supersteps and raises `langgraph.errors.GraphRecursionError` when superstep `N + 1` would execute.
  - **Exception Ordering Gotcha**: `GraphRecursionError` MRO is `(GraphRecursionError, RecursionError, RuntimeError, Exception, BaseException, object)`. Any `except GraphRecursionError:` handler MUST appear **before** `except Exception:`.

### 1.3 Interaction with Phase 1–3 `langsmith_config.py` / `tracing.py` / `redaction.py`
Tested live against `_RecordingLangSmithServer` (`backend/tests/test_langchain_adapters.py:83`):
1. **Bare-Call Auto-Attach Suppression (`0` Orphan Runs)**:
   - `configure_langsmith()` (`backend/app/observability/langsmith_config.py:300-301, 341`) sets `LANGSMITH_TRACING="false"`, `LANGCHAIN_TRACING_V2="false"`, and `langsmith_configure(enabled=None)`.
   - `langchain_core.callbacks.manager._configure` checks `_tracing_v2_is_enabled()`. Outside `safe_trace` / `@safe_traceable`, a bare `compiled_graph.ainvoke(...)` emits **0 LangSmith runs** (`BARE_RUNS_COUNT: 0`).
2. **Single-Root Trace Hierarchy Under `EduNova AI Request`**:
   - Inside `async with safe_trace("EduNova AI Request", ...)`, `safe_trace` (`backend/app/observability/tracing.py:539-554`) activates `tracing_context(enabled=True, client=..., project_name=..., parent=run_tree)`.
   - `LangChainTracer` inherits `tracing_context["parent"]` automatically and binds `order_map[run_tree.id]` / `run_map[str(run_tree.id)]`.
   - Verified hierarchy: `EduNova AI Request` (root, `parent_run_id=None`) -> `<graph_name>` -> `<node_name>` -> nested `@safe_traceable` calls / conditional router functions, all sharing a single `trace_id` with **0 duplicate root traces**.
3. **CRITICAL Privacy / State Redaction Gap Found**:
   - LangGraph serializes the **entire `TypedDict` state dictionary** into `inputs` and `outputs` for BOTH the `CompiledStateGraph` span and EVERY node span!
   - `Client(hide_inputs=_redact_run_dict, hide_outputs=_redact_run_dict)` (`backend/app/observability/langsmith_config.py:56-66, 325-327`) delegates to `redact_payload(..., capture_content=settings.langsmith_capture_content)` (`backend/app/observability/redaction.py:220-297`), which redacts keys in `SENSITIVE_KEYS` (`lines 21-61`), `ID_KEYS` (`lines 64-68`), and `CONTENT_KEYS` (`lines 71-129`).
   - **Empirically observed leak with `LANGSMITH_CAPTURE_CONTENT=false`**: While `user_id` (`ID_KEYS` -> `uid_...`), `messages`, `history_messages`, `learner_profile`, and `retrieved_chunks[].content` were redacted, **`student_message`, `citations[].snippet`, and `answer_text` leaked in plaintext** because those key names are NOT in `CONTENT_KEYS`!
   - **Required Mitigation in Phase 4**:
     1. Add all LangGraph state text/evidence/curriculum keys (`student_message`, `answer_text`, `partial_text`, `citations`, `snippet`, `evidence_context`, `retrieved_chunks`, `retrieved_docs`, `refusal_message`, `clarification_prompt`, `declined_subquery`, `educational_subquery`, `roadmap_data`, `roadmap_struct`, `topic_assessments`, `learner_skill_evidence`, `feedback`, `revision_guidance`, etc.) to `CONTENT_KEYS` in `backend/app/observability/redaction.py`.
     2. Keep non-serializable or heavy runtime objects (`db: AsyncSession`, `chat_service`, `retrieval_service`, `resource_service`, `on_checkpoint`) in `RunnableConfig["configurable"]`, NEVER in graph `TypedDict` state (avoiding both PII exposure and LangGraph serialization failures).
4. **Early Disconnect / `GraphRecursionError` Trace Lifecycle**:
   - On `gen.aclose()` (`GeneratorExit`), `safe_trace(..., exceptions_to_handle=(GeneratorExit,))` closes `EduNova AI Request` cleanly (`end_time != None`, `error=None`) while `Pregel.astream` records `GeneratorExit` on the graph span and finishes node spans (`end_time != None`).
   - On `GraphRecursionError`, both graph and root runs finish with sanitized error text via `_RedactingLangSmithClient` (`backend/app/observability/langsmith_config.py:134-143`).

---

## 2. Chat & RAG Orchestration (`ChatService`, `RoutingService`, `SupabaseRetrievalService`, `MemoryService`, `OpenRouterService`)

### 2.1 `ChatService.send_message` (`backend/app/services/chat_service.py:134-410`)
1. **Root Trace**: `safe_trace("EduNova AI Request", metadata=build_trace_metadata(user_id=user_id, surface="chat_send", route="DIRECT", ...))` (`lines 143-162`).
2. **Authorization**: `await self.get_conversation(conversation_id, user_id)` (`lines 93-99`) raises `HTTPException(404)` if missing and `HTTPException(403)` if `conv.user_id is not None and conv.user_id != user_id`.
3. **Context & Memory (`ChatService.context_and_memory`, `lines 167-206`)**:
   - `await self.memory_service.extract_and_save_memories(user_id=user_id, message_text=content, conversation_id=conversation_id)` (`backend/app/services/memory_service.py:51-79` — regex rules `_EXTRACTION_RULES` for `PREFERENCE`, `GOAL`, `LEARNING_PROFILE`).
   - `normalized_content = normalize_query(content)` (`backend/app/core/query_normalizer.py`).
   - `memory_context = await self.memory_service.get_relevant_memory_context(user_id=user_id, current_prompt=normalized_content, limit=5)`.
   - Persists user message (`self.repo.save_message`).
4. **Domain Policy (`ChatService.domain_policy`, `lines 209-276`)**:
   - Calls `domain_policy_service.classify_prompt(normalized_content)` (`backend/app/services/domain_policy.py`).
   - Short-circuits `is_prohibited` and `DomainIntent.AMBIGUOUS_CLARIFICATION` by saving assistant refusal/clarification message directly without LLM calls.
5. **History & LLM Generation (`lines 279-352`)**:
   - Loads `settings.chat_context_messages` (`12`) recent messages (`repo.get_recent_messages`), formats Gemini-style `history = [{"role": "user"|"model", "parts": [msg.content]}]`.
   - Calls `await openrouter_service.generate_response(history=history, explanation_mode=explanation_mode, **gen_kwargs)` inside `llm_call_telemetry_scope()`.
   - Maps `OpenRouterPaymentError` -> `HTTPException(402)`, `OpenRouterAuthError` -> `HTTPException(401)`, generic `Exception` -> `HTTPException(502)`.
6. **Persistence (`ChatService.persistence`, `lines 355-410`)**:
   - Saves assistant message, generates title via `_generate_title(content)` if `conv.title == "New Conversation"` and `len(recent) <= 1`, updates conversation, sets usage/metadata on `root_run`, returns `(user_msg, assistant_msg)`.

### 2.2 `ChatService.stream_message` (`backend/app/services/chat_service.py:412-933`)
1. **Root Trace & Auth**:
   - `safe_trace("EduNova AI Request", ..., exceptions_to_handle=(GeneratorExit,))` (`lines 443-459`).
   - `await self.get_or_create_conversation(conversation_id, user_id)` (`lines 101-111`): creates conversation if missing; raises `HTTPException(403)` if `conv.user_id is not None and conv.user_id != user_id`.
2. **Profile & Memory (`ChatService.context_and_memory`, `lines 464-537`)**:
   - Reads `ProfileRepository(self.db).get_by_user_id(user_id)`.
   - Enforces School Mode curriculum precedence (`lines 485-495`): when `profile.education_mode == "school"`, trusted profile `board`/`class_grade`/`subject`/`preferred_language` override untrusted request parameters.
   - Extracts & retrieves memories, normalizes query, saves user message up front, reserves `assistant_id = str(uuid.uuid4())`.
3. **Exact SSE Event Sequence & Schemas (`data: <json>\n\n`)**:
   - **`metadata`** (`line 558`): `{"type": "metadata", "user_message_id": user_msg_id, "assistant_message_id": assistant_id}`.
   - **`route`** (`line 587`): after `routing_service.route_query(normalized_content, rag_context)`, yields `{"type": "route", "decision": route_decision.value, "query": standalone_query}`.
   - **Domain Policy Outcomes inside Stream (`lines 590-614`)**:
     - `is_prohibited` or `AMBIGUOUS_CLARIFICATION`: appends message to `accumulated_chunks`, yields `{"type": "token", "content": msg}`, and `return`s (entering `finally:` to save + emit `done`).
     - `MIXED_INTENT`: appends `mixed_notice` (`"*(Note: As an educational assistant, I cannot provide advice on ...)*\n\n"`), yields `{"type": "token", "content": mixed_notice}`, and continues to RAG or DIRECT.
   - **RAG Branch (`route_decision == RouteDecision.RAG`, `lines 615-758`)**:
     - `ChatService.query_normalization` (`lines 617-636`) normalizes `standalone_query or normalized_content`.
     - `await SupabaseRetrievalService(self.db).retrieve(retrieval_query, rag_context, top_k=5)` (`lines 638-640`).
     - Non-LLM Outcomes (`CORPUS_NOT_CONFIGURED`, `RETRIEVAL_ERROR`, `CROSS_CURRICULUM_MATCH`, `MISSING`, `lines 643-684`): emit single templated `{"type": "token", "content": msg}` and **never** invoke LLM.
     - Grounded Outcomes (`SUFFICIENT`, `UNCERTAIN`, `DEGRADED_KEYWORD_ONLY`, `lines 686-758`):
       - `ChatService.context_construction` builds `citations` (`chunk_id`, `textbook_title`, `chapter`, `section`, `page_reference`, `score`) and `combined_memory = f"{memory_context}\n{grounded_context}".strip()`.
       - Emits **`citations`** (`line 735`): `{"type": "citations", "outcome": retrieval_resp.evidence_outcome.value, "citations": citations}`.
       - Optional disclaimer **`token`** for `UNCERTAIN` (`> [!NOTE]...`) or `DEGRADED_KEYWORD_ONLY` (`> [!WARNING]...`) (`lines 737-744`).
       - Streams `openrouter_service.generate_response_stream(history=history, explanation_mode=explanation_mode, memory_context=combined_memory)` emitting **`token`** (`line 757`): `{"type": "token", "content": token}`.
   - **DIRECT Branch (`lines 759-773`)**: streams `openrouter_service.generate_response_stream(history=history, explanation_mode=explanation_mode, memory_context=memory_context)` emitting **`token`**.
   - **`error` Events (`lines 774-799`)**: sets `stream_interrupted = True`, emits `{"type": "error", "error_code": ..., ...}` for `PAYMENT_REQUIRED` (`limit_source`, `reason`, `detail`), `AUTH_FAILED`, `RATE_LIMIT_EXCEEDED`, `STREAM_ERROR`.
   - **`GeneratorExit` / `asyncio.CancelledError` (`lines 792-793, 800-811`)**: sets `stream_interrupted = True`, `client_disconnected = True`, `disconnect_reason`, and re-raises without yielding in `finally:`.
   - **`finally:` Partial/Full Persistence & `done` (`lines 812-932`)**:
     - Joins `accumulated_chunks` into `final_text`.
     - If `client_disconnected`: uses `await asyncio.shield(self.repo.save_message(...))` and `clean_fallback_title` + `await asyncio.shield(self.repo.update_conversation(...))` (never yields after `GeneratorExit`).
     - Else: runs `ChatService.persistence` trace span, persists message & `_generate_title` if `initial_title == "New Conversation" and len(recent) <= 1`, updates `root_run` usage & metadata (`route`, `evidence_outcome`, `citation_count`, `finish_reason`, `truncated`, `stream_interrupted`, `client_disconnected`, `partial`, `accumulated_chars`, `error_code`, `model_used`, `provider`, `fallback_used`), and yields **`done`** (`line 932`):
       `{"type": "done", "assistant_message_id": assistant_id, "title": new_title or initial_title, "finish_reason": finish_reason, "truncated": is_truncated}`.

### 2.3 Critical Compatibility Constraints: Test Mocks & Phase 2 Trace Assertions
1. **Monkeypatch Paths in Existing Tests** (graph nodes MUST respect these rather than bypassing `chat_service` module bindings):
   - `app.services.chat_service.gemini_service.generate_response` (`backend/tests/test_chat.py:39, 63, 84, 102, 119, 134`, `backend/tests/test_chat_pagination.py:12`). Note `test_chat.py:129` defines `async def capture_history(history, explanation_mode):` — calling via `EduNovaChatModel` (which passes `messages=openrouter_msgs`) would raise `TypeError` on that test mock! `ChatService.send_message` / its graph node should preserve the `(history=history, explanation_mode=explanation_mode, **gen_kwargs)` call contract on `chat_service.gemini_service.generate_response` / `openrouter_service.generate_response`.
   - `app.services.chat_service.openrouter_service.generate_response_stream` (`backend/tests/test_chat_stream.py:19, 67`, `backend/tests/test_routing_contract.py:274, 321`, `backend/tests/test_observability_tracing.py:981`).
   - `app.services.chat_service.routing_service.route_query` / `patch.object(routing_service, "route_query")` (`backend/tests/test_routing_contract.py:121, 272, 319, 416`).
   - `app.services.chat_service.SupabaseRetrievalService.retrieve` (`backend/tests/test_routing_contract.py:273, 320`, `backend/tests/test_domain_policy_routing.py:209`).
   - `httpx.AsyncClient.stream` / `httpx.AsyncClient.post` (`backend/tests/test_observability_tracing.py`).
   - **Design Consequence**: Graph nodes invoked by `ChatService` should resolve `openrouter_service`, `gemini_service`, `routing_service`, and `SupabaseRetrievalService` dynamically from `app.services.chat_service` (or accept injected callables/module hooks via `config["configurable"]`) so all `patch("app.services.chat_service....")` targets continue intercepting calls seamlessly.
2. **Phase 2 Trace Hierarchy Assertions (`backend/tests/test_observability_tracing.py:583-613, 701-712`)**:
   - Phase 2 tests currently assert:
     - Direct child parenting `parent_run_id == root["id"]` for `ChatService.context_and_memory`, `RoutingService.route_query`, `ChatService.query_normalization`, `SupabaseRetrievalService.retrieve`, `ChatService.context_construction`, `OpenRouterService.generate_response_stream`, `ChatService.persistence`, `ChatService.domain_policy`, and `OpenRouterService.generate_response` (`test_observability_tracing.py:596-612, 707-711`).
     - Exact service span names (`OpenRouterService.generate_response_stream`, `OpenRouterService.generate_response`, `SupabaseRetrievalService.retrieve`).
   - **Impact for Phase 4**:
     - When routing, RAG, and generation execute inside LangGraph nodes, their parent becomes `<graph_name> -> <node_name>` (still sharing the single `"EduNova AI Request"` root and `trace_id`), NOT directly `root["id"]`.
     - If `ChatService` delegates orchestration to `chat_graph` / `rag_graph`, Phase 4 MUST update `test_observability_tracing.py:596-612` and `707-711` from direct `== root["id"]` checks to ancestor/node-descendant assertions (while keeping `len(root_runs()) == 1`, `root["name"] == "EduNova AI Request"`, `_assert_valid_trace_hierarchy`, and all child metadata/usage checks intact), AND keep calling `openrouter_service` / `SupabaseRetrievalService` directly without `suppress_wrapped_service_trace` in the Chat/RAG graph path so the expected Phase 2 LLM/retrieval spans remain emitted.

---

## 3. Roadmap, Assessment, Tutoring & Curriculum Planning Architecture Today

### 3.1 Existing Services & Interactions
| Component | File | Current Responsibilities & Contracts |
|---|---|---|
| `LearnerContextAssembler` | `backend/app/services/learner_context_assembler.py:27-326` | Queries `UserProfile`, `UserCourseProgress`, `UserLessonProgress`, `UserRevisionItem`, `UserMemory`, and user `Roadmap` mastery/telemetry; separates evidence into 4 provenance buckets (`self_reported_skills`, `course_completion_evidence`, `assessment_demonstrated_skills`, `verified_topic_mastery`) + `weak_or_revision_skills`. |
| `AdaptiveAssessmentEngine` | `backend/app/services/adaptive_assessment_engine.py:71-679` | Initializes skill inventory, evaluates readiness across 5 dimensions (`goal`, `baseline_proficiency`, `availability`, `learning_constraints`, `prerequisites`), builds initial turn, and runs `@safe_traceable` `generate_next_dynamic_turn` via `ADAPTIVE_ASSESSMENT_PROMPT \| EduNovaChatModel.with_structured_output(AdaptiveTurnOutput)` with deterministic `_contextual_fallback_turn` fallback (`lines 444-574`). |
| `CurriculumComposer` | `backend/app/services/curriculum_composer.py:719-1229` | `@safe_traceable` `compose_curriculum` runs 4-stage batched AI pipeline (`BUILDING_BLUEPRINT` -> batched `ENRICHING_NODES` -> `ResourceRetrievalService.enrich_nodes_with_resources` -> assemble + `RoadmapGraphValidator.evaluate_publishability` with up to 2 `_attempt_ai_repair` cycles) using `EduNovaChatModel.with_structured_output(...)` and checkpoint callbacks, falling back to `compose_context_aware_fallback` (`lines 753-1035`). |
| `RoadmapPlanner` | `backend/app/services/roadmap_planner.py:12-223` | Synchronous deterministic DAG generator from `roadmap_knowledge_graph` + `RoadmapGraphValidator.validate_roadmap`; still directly tested by `backend/tests/test_roadmap_planner_dag.py`. |
| `RoadmapGraphValidator` | `backend/app/services/roadmap_graph_validator.py:28-379` | Deterministic publishability gate (`evaluate_publishability`, `validate_roadmap`): Pydantic `PersonalizedRoadmapSchema` check, duplicate/inflated node rejection, separate `parentTopicId` vs DAG `edges[]` validation, SSRF-safe URL validation, workload check, and 10-dimension `CurriculumCoverageEvaluator`. |
| `ResourceRetrievalService` | `backend/app/services/resource_retrieval_service.py:389-643` | Curated domain resource discovery (`discover_candidates`), SSRF-safe live verification (`verify_url_live` via `validate_and_pin_public_url`), and `enrich_nodes_with_resources`. |
| `PersonalizedRoadmapService` | `backend/app/services/personalized_roadmap_service.py:357-1846` | Orchestrates assessment sessions (`start_assessment_session`, `process_learner_response`, `correct_profile_field`, `edit_assessment_answer`), durable jobs (`enqueue_generation_job`, `get_generation_job`, `retry_generation_job`), roadmap CRUD, topic learning/tutoring (`get_topic_learning_content`, `review_topic`, `submit_topic_assessment` with DAG unlock propagation, `complete_topic`, `update_topic_progress`, `get_roadmap_recommendations`). |
| `RoadmapJobWorker` | `backend/app/services/roadmap_job_worker.py:180-419` | Claims `RoadmapGenerationJob` leases and executes `LearnerContextAssembler` -> `CurriculumComposer.compose_curriculum(..., on_checkpoint=...)` -> persists `Roadmap` + marks `RoadmapAssessmentSession` `COMPLETED`. |

### 3.2 Existing Test Patch Contracts on Roadmap Services
- `test_personalized_roadmap.py`, `test_personalized_roadmap_pipeline.py`, `test_domain_adaptive_roadmap.py`, and `test_roadmap_v2_comprehensive.py` patch `app.services.openrouter_service.openrouter_service.generate_response` (which `EduNovaChatModel` resolves dynamically via `openrouter_service_module.openrouter_service` at `backend/app/ai/models.py:332-334`) and `app.services.resource_retrieval_service.ResourceRetrievalService.verify_url_live`.
- `test_personalized_roadmap_pipeline.py:153, 266` directly invokes `PersonalizedRoadmapService._validate_roadmap_quality(...)`.
- `test_roadmap_planner_dag.py`, `test_roadmap_quality_fixtures.py`, `test_roadmap_v2_comprehensive.py`, and `test_langchain_adapters.py` directly instantiate and test `AdaptiveAssessmentEngine`, `CurriculumComposer`, `RoadmapPlanner`, `RoadmapGraphValidator`, and `ResourceRetrievalService`. All existing public signatures and methods on these classes MUST remain intact.

---

## 4. Recommended Phase 4 LangGraph Architecture (`backend/app/graphs/`)

Keep the graph layer thin, explicit, and modular across 5 files (`state.py`, `rag_graph.py`, `chat_graph.py`, `tutor_graph.py`, `learning_graph.py`), keeping DB sessions, service references, and callbacks in `RunnableConfig["configurable"]` rather than `TypedDict` state:

1. **`backend/app/graphs/state.py`**:
   - Define explicit `TypedDict(total=False)` schemas: `RAGGraphState`, `ChatGraphState`, `TutorGraphState`, `LearningGraphState`.
   - Define small helper `get_graph_configurable(config)` + default `DEFAULT_LANGGRAPH_RECURSION_LIMIT` (e.g., `12` or configurable via `settings`) so every graph compilation/invocation uses bounded `recursion_limit` and clean `GraphRecursionError` handling.

2. **`backend/app/graphs/rag_graph.py` — RAG Workflow (`compile(name="edunova_rag_graph")`)**:
   - **Nodes**:
     - `normalize_query`: runs `ChatService.query_normalization` trace span on `standalone_query or normalized_content`.
     - `retrieve_evidence`: invokes `SupabaseRetrievalService(db).retrieve(retrieval_query, rag_context, top_k=5)` (resolved via `config["configurable"]` / `app.services.chat_service.SupabaseRetrievalService` so test patches work).
     - `format_abstain_response`: handles `MISSING`, `CORPUS_NOT_CONFIGURED`, `RETRIEVAL_ERROR`, `CROSS_CURRICULUM_MATCH` deterministically and writes templated `"token"` via `get_stream_writer()`, ensuring LLM is **never** called.
     - `construct_rag_context`: runs `ChatService.context_construction`, builds `citations` + `combined_memory`, emits `"citations"` custom event + optional `UNCERTAIN` / `DEGRADED_KEYWORD_ONLY` disclaimer `"token"` via `get_stream_writer()`.
   - **Conditional Edge (`assess_evidence_route`)**: `retrieve_evidence` -> `format_abstain_response` (when non-groundable) or `construct_rag_context` (when `SUFFICIENT` / `UNCERTAIN` / `DEGRADED_KEYWORD_ONLY`).
   - Also supports optional standalone RAG invocation (`generate_grounded_answer` node when `generate_answer=True` in state) so `rag_graph` works both standalone and composed inside `chat_graph`!

3. **`backend/app/graphs/chat_graph.py` — Educational Chat Workflow (`compile(name="edunova_chat_graph")`)**:
   - **Pre-graph boundary in `ChatService`**: Auth (`get_conversation` / `get_or_create_conversation`), `ChatService.context_and_memory` (profile precedence, memory extraction/retrieval, user message DB save), and `metadata` SSE yield stay in `ChatService` before graph streaming so `403`/`404` fail before `StreamingResponse` headers and `accumulated_chunks` / `finally:` partial persistence + `GeneratorExit` handling remain deterministic.
   - **Graph Nodes (`send` and `stream` modes)**:
     - `route_and_policy`: in streaming mode calls `routing_service.route_query(normalized_content, rag_context)` and emits `{"type": "route", ...}` via `get_stream_writer()`; in sync `send_message` mode runs `ChatService.domain_policy` via `domain_policy_service.classify_prompt(...)`.
     - Conditional edge `route_chat_branch`:
       - `"policy_short_circuit"` -> `emit_policy_response` (emits refusal/clarification `"token"` via stream writer or sets `answer_text`) -> `END`
       - `"rag"` -> `run_rag_pipeline` (emits `MIXED_INTENT` notice if applicable, invokes `rag_graph` / RAG nodes) -> conditional `after_rag_branch` (`"abstained"` -> `END`, `"grounded"` -> `generate_response`)
       - `"direct"` -> `generate_response` (emits `MIXED_INTENT` notice if applicable, then calls `openrouter_service.generate_response_stream` emitting `"token"` via `get_stream_writer()`, or `gemini_service.generate_response(history=..., explanation_mode=..., **gen_kwargs)` in sync mode, propagating `llm_telemetry` back in state/slot).
   - **SSE Bridge in `ChatService.stream_message`**: iterates `chat_graph.astream(..., stream_mode=["custom", "updates"], config={"recursion_limit": ..., "configurable": ...})` inside `try / except OpenRouter* / except GraphRecursionError / except (GeneratorExit, asyncio.CancelledError) / finally:` with explicit `await aclosing(graph_stream)` so client disconnect closes cleanly and `finally:` saves partial `accumulated_chunks`.

4. **`backend/app/graphs/tutor_graph.py` — Tutor Agent Workflow (`compile(name="edunova_tutor_graph")`)**:
   - Wraps adaptive tutoring & diagnostic turn orchestration (combining `LearnerContextAssembler`, `AdaptiveAssessmentEngine`, `PersonalizedRoadmapService` topic guidance, and optional bounded Phase 3 tool execution via `build_edunova_tools(db=..., user_id=..., resource_service=...)` + `EduNovaChatModel` / `create_openrouter_chat_openai`).
   - **Nodes & Bounded Loop**:
     - `assemble_learner_state` -> `plan_tutor_turn` -> conditional `decide_tutor_step`:
       - `"use_tool"` (capped by `tool_iterations < max_tool_steps`, e.g., 2) -> `execute_tutor_tool` (invokes `app.ai.tools` with server `config["configurable"]["user_id"]` and `["db"]`) -> loops back to `plan_tutor_turn`.
       - `"generate_turn"` -> `synthesize_tutor_turn` (`AdaptiveAssessmentEngine.generate_next_dynamic_turn` / topic guidance) -> `END`.
       - `"fallback"` (on `GraphRecursionError` or iteration cap) -> `deterministic_tutor_fallback` -> `END`.
   - Wired cleanly from `PersonalizedRoadmapService.process_learner_response` (replacing direct `generate_next_dynamic_turn` call or delegating turn generation while preserving `AdaptiveSessionResponse` shape, server-side quiz scoring, and `correct_index` non-leakage!).

5. **`backend/app/graphs/learning_graph.py` — Learning / Planning Agent Workflow (`compile(name="edunova_learning_graph")`)**:
   - Models the end-to-end personalized roadmap synthesis & self-healing repair cycle used by `RoadmapJobWorker` / `CurriculumComposer`:
   - **Nodes & Bounded Repair Loop**:
     - `assemble_context` (`LearnerContextAssembler.assemble_context`)
     - `compose_roadmap` (runs `CurriculumComposer` blueprint -> batched enrichment -> `ResourceRetrievalService.enrich_nodes_with_resources` -> `_assemble_canonical_roadmap`, forwarding `on_checkpoint` from `config["configurable"]`)
     - `validate_roadmap` (`RoadmapGraphValidator.evaluate_publishability`)
     - Conditional edge `decide_publish_or_repair`:
       - `"publish"` (`verdict["publishable"] == True`) -> `END`
       - `"repair"` (`repair_attempts < 2` and AI enabled) -> `repair_roadmap` (`CurriculumComposer._attempt_ai_repair`, increments `repair_attempts`) -> loops back to `validate_roadmap`!
       - `"fallback"` (AI unavailable, `repair_attempts >= 2`, or `GraphRecursionError`) -> `fallback_compose` (`CurriculumComposer.compose_context_aware_fallback` / `RoadmapPlanner`) -> `END`.
   - Wired into `RoadmapJobWorker.execute_job` (`backend/app/services/roadmap_job_worker.py:250-272`) and optionally exposed via `PersonalizedRoadmapService` without breaking direct calls to `CurriculumComposer.compose_curriculum`, `RoadmapPlanner.plan_roadmap`, or `RoadmapGraphValidator.evaluate_publishability`.

---

## 5. Unknowns & Implementation Watch-Outs

1. **Production `test_observability_tracing.py` Parenting Decision**:
   - `backend/tests/test_observability_tracing.py:596-612, 707-711` asserts `parent_run_id == root["id"]` (Phase 2 flat hierarchy). Because `SPEC.md` Acceptance Criterion 3 explicitly requires LangGraph node spans inside traces, Phase 4 MUST update those exact assertions in `test_observability_tracing.py` to verify LangGraph node ancestry under the single `"EduNova AI Request"` root rather than direct `root["id"]` equality.
2. **ONNX Weights in Isolated Worktrees**:
   - As verified in Phase 3, fresh git worktrees lack gitignored `backend/models/e5_small_quantized/` and `.env`; retrieval tests requiring local ONNX either need `local_e5_service` pointed read-only at `E:\Offline First\backend\models\e5_small_quantized` or mock inference (`_run_inference`).
3. **Android Offline Independence**:
   - Zero changes may touch `app/` or `adapters/` (`.kt`/`.kts`/`.java`/`.xml`); offline inference remains 100% independent of LangGraph.
