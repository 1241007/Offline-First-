---
phase: 3
plan: 4
completed_at: 2026-12-08T06:11:00Z
duration_minutes: 11
---

# Summary: Plan 3.4 — Service Refactors & Comprehensive Adapter / Privacy Verification

## Results
- 3 tasks completed atomically (`ff6bef3`, `95783e4`, `5a145d7`)
- All verifications passed (`47/47` Task 1 suite, `28/28` Task 2 suite, `14/14` `test_langchain_adapters.py`, `126/126` Group 1 observability/RAG/chat/routing suites, `62/62` Group 2 LangChain/roadmap suites)

## Tasks Completed
| Task | Description | Commit | Status |
|------|-------------|--------|--------|
| 1 | Refactor `RoutingService` and `AdaptiveAssessmentEngine` to use `app.ai` prompts and structured model adapter | `ff6bef3` | ✅ |
| 2 | Refactor `CurriculumComposer` and export public Phase 3 APIs in `backend/app/ai/__init__.py` | `95783e4` | ✅ |
| 3 | Create comprehensive Phase 3 test suite in `backend/tests/test_langchain_adapters.py` and run full regression checks | `5a145d7` | ✅ |

## Deviations Applied
None — executed as planned.

*(Execution note: Running `test_roadmap_v2_comprehensive.py::test_alembic_upgrade_from_d8e9f0a1b2c3_preserves_data_and_downgrades` requires CWD `backend/` because `backend/alembic.ini` sets relative `script_location = migrations`; all verification runs after identifying that executed from `backend/`.)*

## Files Changed
- `backend/app/services/routing_service.py` — Replaced inline router prompt construction in `_llm_route` with `ROUTING_PROMPT` + `messages_to_openrouter_dicts`, preserving `openrouter_service.generate_response_stream`, `RouteHeaderParser` early break, and Phase 2 trace parity.
- `backend/app/services/adaptive_assessment_engine.py` — Delegated `_extract_json` to `extract_json_dict`, added `AdaptiveTurnOutput` (`ConfigDict(extra="allow")`, `None`-tolerant field validators), decorated `generate_next_dynamic_turn` with `@safe_traceable`, and refactored AI turn generation to `ADAPTIVE_ASSESSMENT_PROMPT | EduNovaChatModel(...).with_structured_output(AdaptiveTurnOutput, include_raw=True, inject_schema_instruction=False)` while preserving `_contextual_fallback_turn`.
- `backend/app/services/curriculum_composer.py` — Delegated `_extract_json_any` to `extract_json_any`, added `CurriculumBlueprintOutput`, `EnrichedNodesBatchOutput`, and `RepairedRoadmapOutput` (`ConfigDict(extra="allow")`), decorated `compose_curriculum` with `@safe_traceable`, and refactored Stage 1 Blueprint, Stage 2 Batched Node Enrichment, and Stage 4 Repair to `CURRICULUM_*` prompts + `EduNovaChatModel.with_structured_output(..., include_raw=True, inject_schema_instruction=False)` while preserving checkpoints, resource grounding, publishability gates, and `compose_context_aware_fallback`.
- `backend/app/ai/__init__.py` — Exported all public Phase 3 adapters, prompts, retriever, and tools in `__all__`.
- `backend/tests/test_langchain_adapters.py` — Added 14 comprehensive tests covering `EduNovaChatModel` (`ainvoke`, headers, provider routing, free-model omission, 503/400 fallback, `401`/`402`/`429` error preservation, `None` coercion, `astream` usage + early `aclose()`, `with_structured_output` valid/malformed/`None`), `create_openrouter_chat_openai`, `prompts.py` formatting and injection isolation, `SupabaseRetriever` gating/RRF/`RetrieveResponse` parity, `tools.py` `tool_call_schema` hiding and `configurable["user_id"]` auth isolation, LangSmith bare auto-attach prevention + zero duplicate sibling spans + `Document.page_content` redaction under `capture_content=False`, and refactored `AdaptiveAssessmentEngine`, `CurriculumComposer`, and `RoutingService` parity.
- `.gsd/phases/3/3-4-SUMMARY.md` — Recorded execution results, commits, verification outputs, and deferred items.

## Verification
- Task 1 (`pytest tests/test_routing_contract.py tests/test_domain_policy_routing.py tests/test_roadmap_planner_dag.py tests/test_personalized_roadmap.py -v`): ✅ Passed (`47 passed in 17.75s`)
- Task 2 (`Push-Location backend; pytest tests/test_domain_adaptive_roadmap.py tests/test_personalized_roadmap_pipeline.py tests/test_roadmap_v2_comprehensive.py tests/test_roadmap_quality_fixtures.py -v`): ✅ Passed (`28 passed in 4.79s`)
- Task 3 (`Push-Location backend; pytest tests/test_langchain_adapters.py -v`): ✅ Passed (`14 passed in 4.60s`)
- Full Regression Group 1 (`Push-Location backend; pytest tests/test_langchain_adapters.py tests/test_observability_foundation.py tests/test_observability_tracing.py tests/test_prompt_construction.py tests/test_openrouter_service.py tests/test_deterministic_generation.py tests/test_chat.py tests/test_chat_stream.py tests/test_routing_contract.py tests/test_domain_policy_routing.py tests/test_rrf_scoring.py tests/test_phase4_retrieval_policy.py tests/test_restricted_document_isolation.py tests/test_syllabus_authorization_gating.py -v`): ✅ Passed (`126 passed in 37.97s`)
- Full Regression Group 2 (`Push-Location backend; pytest tests/test_langchain_adapters.py tests/test_personalized_roadmap.py tests/test_personalized_roadmap_pipeline.py tests/test_domain_adaptive_roadmap.py tests/test_roadmap_v2_comprehensive.py tests/test_roadmap_planner_dag.py tests/test_roadmap_quality_fixtures.py -v`): ✅ Passed (`62 passed in 10.21s`)

## Deferred
- **Pre-existing cross-file SQLite fixture collision in shared pytest runs (`test_observability_tracing.py` + `test_personalized_roadmap.py` / `test_personalized_roadmap_pipeline.py`)**: When all 20 files are invoked in one single pytest process, `test_observability_tracing.py:715` inserts a `UserProfile(user_id="test-user-id")` without a `User(id="test-user-id")` row into the session-scoped SQLite database from `conftest.py` and does not remove it; subsequently `test_personalized_roadmap.py:75` / `test_personalized_roadmap_pipeline.py:27` check `select(User).where(User.id == "test-user-id")` (`None`) and attempt to insert `UserProfile(user_id="test-user-id")`, triggering `sqlite3.IntegrityError: UNIQUE constraint failed: user_profiles.user_id` across 21 tests (all 153 other tests pass). Running the observability/RAG/chat/routing group and roadmap group separately passes 100% (`126/126` and `62/62`). Left untouched per plan scope (`files_modified` / no modifying existing Phase 1/2/3 regression tests).

## Must-Haves Confirmed
- [x] `RoutingService`, `AdaptiveAssessmentEngine`, and `CurriculumComposer` use standardized `app.ai` prompts/models while preserving deterministic fallbacks, Phase 2 trace parity, and mock compatibility.
- [x] `backend/tests/test_langchain_adapters.py` verifies adapter round-trips, structured parsing + fallback, `SupabaseRetriever` parity, tool schema auth isolation, LangChainTracer auto-attach prevention, zero duplicate sibling spans, and `Document.page_content` redaction.
- [x] All regression tests pass without regressions (`126/126` Group 1 + `62/62` Group 2).
