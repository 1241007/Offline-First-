---
phase: 3
plan: 4
wave: 3
depends_on:
  - "3-2"
  - "3-3"
files_modified:
  - backend/app/ai/__init__.py
  - backend/app/services/routing_service.py
  - backend/app/services/adaptive_assessment_engine.py
  - backend/app/services/curriculum_composer.py
  - backend/tests/test_langchain_adapters.py
autonomous: true
gap_closure: false

must_haves:
  truths:
    - "RoutingService._llm_route formats prompts via ROUTING_PROMPT while preserving RouteHeaderParser streaming early-termination and OpenRouterService.generate_response_stream Phase 2 trace parity"
    - "AdaptiveAssessmentEngine.generate_next_dynamic_turn uses ADAPTIVE_ASSESSMENT_PROMPT + EduNovaChatModel.with_structured_output(include_raw=True) inside @safe_traceable and preserves deterministic _contextual_fallback_turn and mock compatibility"
    - "CurriculumComposer uses CURRICULUM_* prompts + EduNovaChatModel.with_structured_output(include_raw=True) across blueprint, enrichment, and repair stages inside @safe_traceable while preserving compose_context_aware_fallback and publishability gates"
    - "Comprehensive test suite backend/tests/test_langchain_adapters.py verifies EduNovaChatModel, ChatOpenAI factory, prompt templates, SupabaseRetriever, scoped tools, LangChainTracer suppression/deduplication, and Document redaction"
    - "All existing observability, RAG, routing, OpenRouter, and roadmap regression tests pass without regressions"
  artifacts:
    - "backend/app/ai/__init__.py exports public Phase 3 LangChain adapters, prompts, retriever, and tools"
    - "backend/app/services/routing_service.py uses ROUTING_PROMPT and messages_to_openrouter_dicts"
    - "backend/app/services/adaptive_assessment_engine.py uses ADAPTIVE_ASSESSMENT_PROMPT and EduNovaChatModel.with_structured_output"
    - "backend/app/services/curriculum_composer.py uses CURRICULUM_BLUEPRINT_PROMPT, CURRICULUM_NODE_ENRICHMENT_PROMPT, CURRICULUM_REPAIR_PROMPT, and EduNovaChatModel.with_structured_output"
    - "backend/tests/test_langchain_adapters.py covers all Phase 3 adapter, tool, retriever, and LangSmith privacy behaviors"
  key_links:
    - "AdaptiveAssessmentEngine and CurriculumComposer run LangChain runnables inside @safe_traceable so sampling and root-context isolation are preserved"
    - "All mocked openrouter_service.generate_response(return_value=None) fixtures continue to trigger deterministic fallbacks cleanly"
---

# Plan 3.4: Service Refactors & Comprehensive Adapter / Privacy Verification

## Objective
Refactor `RoutingService`, `AdaptiveAssessmentEngine`, and `CurriculumComposer` to consume EduNova's standardized LangChain prompts and `EduNovaChatModel.with_structured_output` while preserving deterministic fallbacks, Phase 2 trace contracts, and existing test mocks, then validate the entire Phase 3 LangChain surface and regression suite with `backend/tests/test_langchain_adapters.py`.

## Context
Load these files for context:
- .gsd/SPEC.md
- .gsd/phases/3/RESEARCH.md
- backend/app/ai/prompts.py
- backend/app/ai/models.py
- backend/app/ai/retrievers.py
- backend/app/ai/tools.py
- backend/app/services/routing_service.py
- backend/app/services/adaptive_assessment_engine.py
- backend/app/services/curriculum_composer.py
- backend/tests/test_observability_tracing.py

## Tasks

<task type="auto">
  <name>Refactor RoutingService and AdaptiveAssessmentEngine to use app.ai prompts and structured model adapter</name>
  <files>
    backend/app/services/routing_service.py
    backend/app/services/adaptive_assessment_engine.py
  </files>
  <action>
    Update `RoutingService` and `AdaptiveAssessmentEngine` cleanly without breaking existing mocks or Phase 2 trace assertions:
    1. In `backend/app/services/routing_service.py`:
       - Import `ROUTING_PROMPT` and `messages_to_openrouter_dicts` from `app.ai.prompts`.
       - Inside `_llm_route`, replace inline `system_instruction` and `messages` list construction with `messages = messages_to_openrouter_dicts(ROUTING_PROMPT.format_messages(app_mode=str(context.app_mode), query=prompt))`.
       - Keep `openrouter_service.is_configured`, `async with aclosing(openrouter_service.generate_response_stream(messages=messages, temperature=0.0, seed=42, max_tokens=64)) as stream:`, and `RouteHeaderParser` **unchanged** so `test_observability_tracing.py` (`OpenRouterService.generate_response_stream` + `early_stopped=True`) and `test_routing_contract.py` remain 100% intact.
    2. In `backend/app/services/adaptive_assessment_engine.py`:
       - Delegate `_extract_json(raw_text)` to `extract_json_dict` from `app.ai.models` (keeping `_extract_json` exported for backwards compatibility).
       - Define `AdaptiveTurnOutput(BaseModel)` with `model_config = ConfigDict(extra="allow")` (`mentor_message: str`, `dimension: Optional[str] = None`, `quick_options: list[str] = Field(default_factory=list)`, `allow_free_text: bool = True`, `diagnostic_quiz: Optional[dict[str, Any]] = None`).
       - Decorate `generate_next_dynamic_turn` with `@safe_traceable(name="AdaptiveAssessmentEngine.generate_next_dynamic_turn", run_type="chain", process_inputs=traceable_redact_inputs, process_outputs=traceable_redact_outputs)` from `app.observability.tracing` so LangChain calls inside always run within a valid trace/sampling scope.
       - Inside `generate_next_dynamic_turn` (under `if use_ai and openrouter_service.is_configured:`):
         - Construct `structured_llm = EduNovaChatModel(temperature=0.2, max_tokens=900).with_structured_output(AdaptiveTurnOutput, include_raw=True, inject_schema_instruction=False)`.
         - Invoke `ai_result = await (ADAPTIVE_ASSESSMENT_PROMPT | structured_llm).ainvoke({...})` with the exact context fields (`next_dim`, `domain`, `goal`, `target_level`, `weekly_hours`, `target_timeline`, `needs_diag`, `covered_dimensions`, `missing_dimensions`, `asked_sigs`, `course_completion_evidence`, `verified_topic_mastery`, `weak_or_revision_skills`, `transcript`).
         - Extract `parsed_model = ai_result.get("parsed") if isinstance(ai_result, dict) else None`; convert via `parsed_model.model_dump()` (or `None`) and preserve exact quiz / quick-options construction, signature deduplication, `quiz_feedback_note` prefixing, and `_contextual_fallback_turn` fallback on `None` or error.

    AVOID: Replacing `openrouter_service.generate_response_stream` in `RoutingService._llm_route` with non-streaming structured output (which would break `RouteHeaderParser` early-stop and `test_observability_tracing.py`), or letting `with_structured_output` raise unhandled exceptions when `openrouter_service.generate_response` is mocked with `AsyncMock(return_value=None)`.
    USE: `include_raw=True` in `with_structured_output` so `None` or malformed JSON triggers deterministic fallback cleanly.
  </action>
  <verify>
    `.\backend\.venv\Scripts\python.exe -m pytest backend/tests/test_routing_contract.py backend/tests/test_domain_policy_routing.py backend/tests/test_roadmap_planner_dag.py backend/tests/test_personalized_roadmap.py -v`
  </verify>
  <done>
    `RoutingService` and `AdaptiveAssessmentEngine` consume `app.ai.prompts` / `EduNovaChatModel`, and all routing, domain-policy, DAG, and personalized roadmap tests pass without regressions.
  </done>
</task>

<task type="auto">
  <name>Refactor CurriculumComposer and export public Phase 3 APIs in backend/app/ai/__init__.py</name>
  <files>
    backend/app/services/curriculum_composer.py
    backend/app/ai/__init__.py
  </files>
  <action>
    Update `CurriculumComposer` and finalize `backend/app/ai/__init__.py`:
    1. In `backend/app/services/curriculum_composer.py`:
       - Delegate `_extract_json_any(raw_text)` to `extract_json_any` from `app.ai.models` (keeping `_extract_json_any` exported).
       - Define Pydantic output models with `model_config = ConfigDict(extra="allow")`:
         - `CurriculumBlueprintOutput(BaseModel)` (`nodes: list[dict[str, Any]]`, `edges: list[dict[str, Any]] = Field(default_factory=list)`, `phases: list[dict[str, Any]] = Field(default_factory=list)`)
         - `EnrichedNodesBatchOutput(BaseModel)` (`nodes: list[dict[str, Any]] = Field(default_factory=list)`)
         - `RepairedRoadmapOutput(BaseModel)` (`nodes: list[dict[str, Any]]`)
       - Decorate `compose_curriculum` with `@safe_traceable(name="CurriculumComposer.compose_curriculum", run_type="chain", process_inputs=traceable_redact_inputs, process_outputs=traceable_redact_outputs)` from `app.observability.tracing`.
       - Refactor `_run_batched_ai_pipeline` Stage 1 (Blueprint) to invoke `CURRICULUM_BLUEPRINT_PROMPT | EduNovaChatModel(temperature=0.1, max_tokens=8192).with_structured_output(CurriculumBlueprintOutput, include_raw=True, inject_schema_instruction=False)` and Stage 2 (Batched Node Enrichment) to invoke `CURRICULUM_NODE_ENRICHMENT_PROMPT | EduNovaChatModel(temperature=0.1, max_tokens=4096).with_structured_output(EnrichedNodesBatchOutput, include_raw=True, inject_schema_instruction=False)`.
       - Refactor `_attempt_ai_repair` (Stage 4) to invoke `CURRICULUM_REPAIR_PROMPT | EduNovaChatModel(temperature=0.0, max_tokens=8192).with_structured_output(RepairedRoadmapOutput, include_raw=True, inject_schema_instruction=False)`.
       - Preserve ALL `openrouter_service.is_configured` checks, checkpoint callbacks (`BUILDING_BLUEPRINT`, `ENRICHING_NODES`, `RETRIEVING_RESOURCES`, `REPAIRING`, `FALLBACK_COMPOSING`), `ResourceRetrievalService` grounding, `RoadmapGraphValidator.evaluate_publishability`, `compute_workload_and_schedule`, and `compose_context_aware_fallback`.
    2. In `backend/app/ai/__init__.py`:
       - Export clean public symbols from `.models`, `.prompts`, `.retrievers`, and `.tools` (`EduNovaChatModel`, `create_openrouter_chat_openai`, `SupabaseRetriever`, `build_edunova_tools`, `SYSTEM_INSTRUCTIONS`, `CHAT_PROMPT_TEMPLATE`, `RAG_CHAT_PROMPT_TEMPLATE`, `ROUTING_PROMPT`, `ADAPTIVE_ASSESSMENT_PROMPT`, `CURRICULUM_BLUEPRINT_PROMPT`, `CURRICULUM_NODE_ENRICHMENT_PROMPT`, `CURRICULUM_REPAIR_PROMPT`).

    AVOID: Dropping extra fields on `CurriculumBlueprintOutput` or `RepairedRoadmapOutput` (such as `capstoneProject`, `nextAction`, `learningOutcomes`, `title`, `category`), or skipping `@safe_traceable` around LangChain execution.
    USE: `ConfigDict(extra="allow")` and `include_raw=True` with `model_dump()` so canonical roadmap payloads and deterministic fallbacks remain 100% compatible.
  </action>
  <verify>
    `.\backend\.venv\Scripts\python.exe -m pytest backend/tests/test_domain_adaptive_roadmap.py backend/tests/test_personalized_roadmap_pipeline.py backend/tests/test_roadmap_v2_comprehensive.py backend/tests/test_roadmap_quality_fixtures.py -v`
  </verify>
  <done>
    `CurriculumComposer` uses standardized prompts and structured `EduNovaChatModel` outputs across all 3 AI stages, `app.ai` exports all public Phase 3 symbols cleanly, and all roadmap/curriculum tests pass.
  </done>
</task>

<task type="auto">
  <name>Create comprehensive Phase 3 test suite in backend/tests/test_langchain_adapters.py and run full regression checks</name>
  <files>
    backend/tests/test_langchain_adapters.py
  </files>
  <action>
    Create `backend/tests/test_langchain_adapters.py` testing real runtime behavior across every Phase 3 module and observability invariant (using mocked HTTP/SQLite DB + ephemeral `_RecordingLangSmithServer` HTTP recorder):
    1. **`EduNovaChatModel` & `create_openrouter_chat_openai` tests**:
       - `ainvoke` round-trip via `httpx.AsyncClient.post`: verifies `HTTP-Referer`, `X-Title`, `provider` routing payload, deterministic `temperature=0.0`/`seed=42`, free-model `provider` omission, fallback on HTTP 503/400, `AIMessage.usage_metadata` + `response_metadata["openrouter_usage"]["total_cost"]`.
       - OpenRouter HTTP 401 (`OpenRouterAuthError`), 402 (`OpenRouterPaymentError`), and 429 daily (`OpenRouterRateLimitError(is_daily_limit=True)`) error preservation.
       - `None` coercion when `openrouter_service.generate_response` returns `None` (`AIMessage.content == ""`).
       - `astream` token streaming + terminal usage-only chunk metadata + early `aclose()` cleanup.
       - `with_structured_output`: valid fenced JSON parsing into Pydantic model, `include_raw=True` returning `parsed=None` + `parsing_error` on malformed JSON, and `OutputParserException` when `include_raw=False` on malformed JSON.
       - `create_openrouter_chat_openai`: verifies `stream_usage=True`, headers, and conditional `extra_body["provider"]`.
    2. **`prompts.py` tests**:
       - Formatting all templates (including `ADAPTIVE_ASSESSMENT_PROMPT` and `CURRICULUM_*` JSON examples without `KeyError`).
       - Student context isolation and RAG prompt-injection containment (`SYSTEM OVERRIDE` stays isolated in user/evidence message, never in system message).
    3. **`SupabaseRetriever` parity tests**:
       - General mode (`CORPUS_NOT_CONFIGURED`) and missing `board`/`class_grade` (`MISSING`) return `[]` while `retrieve_with_response` preserves exact `EvidenceOutcome`.
       - Authorized CBSE Class 10 Science chunks (using deterministic `LocalE5EmbeddingService` vector + wrapped DB query): verifies RRF `k=60`, `EvidenceOutcome.SUFFICIENT`, `Document.metadata` fields (`chunk_id`, `normalized_score`, `similarity_score`, `vector_rank`, `sparse_rank`, `board`, `class_grade`), and `documents_to_retrieve_response` parity.
    4. **`tools.py` security & execution tests**:
       - Verifies `user_id`, `db`, `resource_service`, and `config` do NOT appear in `tool.tool_call_schema.model_json_schema()["properties"]` for any of the 4 tools.
       - Exercises `retrieve_curriculum_chunks`, `retrieve_user_memories`, `assemble_learner_context`, and `retrieve_learning_resources` via `ainvoke(..., config={"configurable": {"user_id": "auth-user-1", "db": db_session}})`, proving server `configurable["user_id"]` overrides any injected `user_id` arg and missing auth raises `PermissionError`.
    5. **LangSmith / `LangChainTracer` safeguards tests** (using ephemeral `_RecordingLangSmithServer`):
       - Bare `(CHAT_PROMPT_TEMPLATE | EduNovaChatModel()).ainvoke(...)` outside `safe_trace`/`@safe_traceable` after `configure_langsmith()` emits **0** runs (prevents auto-attachment & orphan root traces).
       - Inside `async with safe_trace("EduNova AI Request"):`, invoking `(CHAT_PROMPT_TEMPLATE | EduNovaChatModel()).ainvoke(...)` and `SupabaseRetriever.ainvoke(...)` produces **1** root trace `"EduNova AI Request"`, **1** `EduNovaChatModel` `llm` run (zero duplicate `OpenRouterService.generate_response` sibling), and **1** `SupabaseRetriever` `retriever` run (zero duplicate `SupabaseRetrievalService.retrieve` sibling).
       - Under `settings.langsmith_capture_content = False`, canary strings in `Document.page_content`, user prompt, and LLM response are 100% absent from ALL captured LangSmith runs while scalar diagnostics (`board`, `evidence_outcome`, `normalized_score`, `usage_metadata`) remain intact.
    6. **Refactored service tests**:
       - `AdaptiveAssessmentEngine.generate_next_dynamic_turn` and `CurriculumComposer.compose_curriculum` with mocked valid JSON vs `None` fallback, plus `RoutingService.route_query` early-stop trace check.

    AVOID: Modifying existing Phase 1/2/3 regression tests to relax assertions or skipping LangSmith HTTP capture verification.
    USE: Real `httpx`/SQLite/ephemeral LangSmith HTTP server fixtures and run both `test_langchain_adapters.py` and the full regression suite.
  </action>
  <verify>
    `.\backend\.venv\Scripts\python.exe -m pytest backend/tests/test_langchain_adapters.py backend/tests/test_observability_foundation.py backend/tests/test_observability_tracing.py backend/tests/test_prompt_construction.py backend/tests/test_openrouter_service.py backend/tests/test_deterministic_generation.py backend/tests/test_chat.py backend/tests/test_chat_stream.py backend/tests/test_routing_contract.py backend/tests/test_domain_policy_routing.py backend/tests/test_rrf_scoring.py backend/tests/test_phase4_retrieval_policy.py backend/tests/test_restricted_document_isolation.py backend/tests/test_syllabus_authorization_gating.py backend/tests/test_personalized_roadmap.py backend/tests/test_personalized_roadmap_pipeline.py backend/tests/test_domain_adaptive_roadmap.py backend/tests/test_roadmap_v2_comprehensive.py backend/tests/test_roadmap_planner_dag.py backend/tests/test_roadmap_quality_fixtures.py -v`
  </verify>
  <done>
    All tests in `backend/tests/test_langchain_adapters.py` and all Phase 1/2/RAG/OpenRouter/Routing/Roadmap regression tests pass with zero skipped or relaxed assertions.
  </done>
</task>

## Must-Haves
After all tasks complete, verify:
- [ ] `RoutingService`, `AdaptiveAssessmentEngine`, and `CurriculumComposer` use standardized `app.ai` prompts/models while preserving deterministic fallbacks, Phase 2 trace parity, and mock compatibility.
- [ ] `backend/tests/test_langchain_adapters.py` verifies adapter round-trips, structured parsing + fallback, `SupabaseRetriever` parity, tool schema auth isolation, LangChainTracer auto-attach prevention, zero duplicate sibling spans, and `Document.page_content` redaction.
- [ ] All regression tests pass.

## Success Criteria
- [ ] All tasks verified passing
- [ ] Must-haves confirmed
- [ ] Zero regressions across backend test suite
