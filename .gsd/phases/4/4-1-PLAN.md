---
phase: 4
plan: 1
wave: 1
depends_on: []
files_modified:
  - backend/requirements.txt
  - backend/app/core/config.py
  - backend/.env.example
  - backend/app/observability/redaction.py
  - backend/app/graphs/__init__.py
  - backend/app/graphs/state.py
autonomous: true
gap_closure: false

must_haves:
  truths:
    - "`langgraph>=1.1.2,<2.0.0` (satisfying `>=1.1.0,<2.0.0`) and `langgraph-checkpoint>=4.0.1,<5.0.0` are pinned in `backend/requirements.txt` without breaking existing dependency pins."
    - "`Settings.langgraph_recursion_limit` (`LANGGRAPH_RECURSION_LIMIT`, default `12`) is configured in `backend/app/core/config.py` and documented in `backend/.env.example`."
    - "`CONTENT_KEYS` in `backend/app/observability/redaction.py` redacts all LangGraph state student/content/evidence/citation/assessment/roadmap fields when `LANGSMITH_CAPTURE_CONTENT=false` while preserving scalar diagnostics (`route`, `decision`, `evidence_outcome`, `result_count`, `citation_count`, `chunks` summary dict, `error_detail`)."
    - "Explicit `TypedDict(total=False)` graph state schemas (`RAGGraphState`, `ChatGraphState`, `TutorGraphState`, `LearningGraphState`) and `RunnableConfig['configurable']` / `recursion_limit` helpers exist in `backend/app/graphs/state.py` without storing non-serializable DB sessions or services inside graph state."
  artifacts:
    - "backend/requirements.txt pins `langgraph>=1.1.2,<2.0.0` and `langgraph-checkpoint>=4.0.1,<5.0.0`."
    - "backend/app/core/config.py defines `langgraph_recursion_limit`."
    - "backend/app/observability/redaction.py updates `CONTENT_KEYS` with Phase 4 graph state keys."
    - "backend/app/graphs/state.py and backend/app/graphs/__init__.py exist and export state schemas and config helpers."
  key_links:
    - "`app.graphs.state.resolve_recursion_limit` reads `settings.langgraph_recursion_limit` unless explicitly overridden in `RunnableConfig`."
    - "`app.observability.langsmith_config._redact_run_dict` delegates to `app.observability.redaction.redact_payload`, automatically redacting serialized LangGraph node/graph state dicts."
---

# Plan 4.1: Dependency Pinning, Config, State Redaction & LangGraph State Schemas

## Objective
Establish the Phase 4 foundation: pin compatible `langgraph` dependencies, configure bounded recursion limits in settings, harden telemetry redaction for LangGraph serialized `TypedDict` state, and define explicit `TypedDict` state schemas plus `RunnableConfig["configurable"]` helpers under `backend/app/graphs/`.

## Context
Load these files for context:
- `.gsd/SPEC.md`
- `.gsd/phases/4/RESEARCH.md`
- `backend/requirements.txt`
- `backend/app/core/config.py`
- `backend/.env.example`
- `backend/app/observability/redaction.py`

## Tasks

<task type="auto">
  <name>Pin LangGraph dependencies and add bounded recursion_limit configuration</name>
  <files>
    backend/requirements.txt
    backend/app/core/config.py
    backend/.env.example
  </files>
  <action>
    1. In `backend/requirements.txt`, append compatible pins after `langchain-openai>=1.2.1,<2.0.0`:
       - `langgraph>=1.1.2,<2.0.0` (which satisfies `>=1.1.0,<2.0.0` while guaranteeing the `1.1.2` `astream(stream_mode=["custom", "updates"])` and `GraphRecursionError` behavior verified in `RESEARCH.md`)
       - `langgraph-checkpoint>=4.0.1,<5.0.0`
       Do NOT alter any existing dependency pins in lines 1–23.
    2. In `backend/app/core/config.py`, add `langgraph_recursion_limit: int = Field(default=12, ge=2, le=100)` to `Settings` (placed cleanly under the LangSmith/observability or AI orchestration section).
    3. In `backend/.env.example`, document `LANGGRAPH_RECURSION_LIMIT=12` with a brief comment explaining bounded LangGraph superstep enforcement.

    AVOID: Loosening or modifying existing `pydantic==2.9.2`, `httpx==0.27.2`, `langchain-core>=1.6.6,<2.0.0`, or `langchain-openai>=1.2.1,<2.0.0` pins because all existing adapters depend on them.
    USE: `pip show` and targeted import probe with `.\backend\.venv\Scripts\python.exe` to verify installed versions satisfy the pins with zero conflicts against `backend/requirements.txt`.
  </action>
  <verify>
    `.\backend\.venv\Scripts\python.exe -c "import importlib.metadata, sys; sys.path.insert(0, 'backend'); from packaging.requirements import Requirement; from app.core.config import Settings; reqs = {Requirement(line.strip()).name: Requirement(line.strip()) for line in open('backend/requirements.txt') if line.strip() and not line.startswith('#')}; assert importlib.metadata.version('langgraph') in reqs['langgraph'].specifier; assert importlib.metadata.version('langgraph-checkpoint') in reqs['langgraph-checkpoint'].specifier; s = Settings(database_url='sqlite+aiosqlite:///:memory:', jwt_secret_key='test-secret-key-at-least-32-bytes-long'); assert s.langgraph_recursion_limit == 12; print('LANGGRAPH_PINS_AND_CONFIG_OK', importlib.metadata.version('langgraph'))"`
  </verify>
  <done>
    `backend/requirements.txt` pins `langgraph>=1.1.2,<2.0.0` and `langgraph-checkpoint>=4.0.1,<5.0.0` matching installed `.venv` packages, and `Settings.langgraph_recursion_limit` defaults to `12` with `[2, 100]` validation.
  </done>
</task>

<task type="auto">
  <name>Harden CONTENT_KEYS in telemetry redaction for LangGraph state serialization</name>
  <files>
    backend/app/observability/redaction.py
  </files>
  <action>
    LangGraph serializes the entire `TypedDict` state into `inputs` and `outputs` on both graph and node runs. When `LANGSMITH_CAPTURE_CONTENT=false`, all text/evidence/curriculum state keys must be redacted without masking scalar diagnostics.
    1. In `backend/app/observability/redaction.py`, expand `CONTENT_KEYS` to include:
       - Chat & RAG state fields: `"student_message"`, `"normalized_content"`, `"retrieval_query"`, `"answer_text"`, `"partial_text"`, `"accumulated_chunks"`, `"citations"`, `"snippet"`, `"evidence_context"`, `"retrieved_chunks"`, `"retrieved_docs"`, `"refusal_message"`, `"clarification_prompt"`, `"declined_subquery"`, `"educational_subquery"`, `"mixed_notice"`, `"abstention_message"`, `"disclaimer_text"`
       - Tutor & Learning state fields: `"roadmap_data"`, `"roadmap_struct"`, `"topic_assessments"`, `"learner_skill_evidence"`, `"feedback"`, `"revision_guidance"`, `"checkpoint_data"`, `"new_answer"`, `"quiz_feedback_note"`, `"correction_note"`, `"next_mentor_text"`, `"explanation"`, `"tutor_turn"`, `"tool_result"`, `"tool_results"`, `"tool_args"`, `"tool_calls"`, `"pending_tool_call"`, `"requested_tools"`, `"mastered_skills"`, `"weak_skills"`, `"validation_errors"`
    2. Preserve existing behavior for keys that existing tests expect unredacted as structured/scalar diagnostics:
       - AVOID adding `"chunks"` to `CONTENT_KEYS` because `app.observability.tracing.traceable_redact_outputs` transforms `RetrieveResponse.chunks` into `{"result_count": len(chunks), "chunk_ids": [...]}` and `test_observability_foundation.py` explicitly asserts that structure.
       - AVOID adding `"error_detail"`, `"route"`, `"decision"`, `"evidence_outcome"`, `"result_count"`, `"citation_count"`, `"publishable"`, `"repair_attempts"`, or `"tool_iterations"` to `CONTENT_KEYS` because scalar diagnostic telemetry must stay readable (`redact_secrets` still scrubs any PII/secrets inside string values).

    USE: Existing `_summarize_content` and `redact_payload` pathways in `redaction.py`.
  </action>
  <verify>
    `$env:DATABASE_URL='sqlite+aiosqlite:///:memory:'; $env:JWT_SECRET_KEY='phase4-redaction-test-secret'; $env:PYTHONPATH='backend'; .\backend\.venv\Scripts\python.exe -m pytest -c backend/pytest.ini backend/tests/test_observability_foundation.py -v; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; .\backend\.venv\Scripts\python.exe -c "import sys; sys.path.insert(0, 'backend'); from app.observability.redaction import redact_payload; sample = {'student_message': 'Explain Newton law', 'answer_text': 'F=ma', 'grounded_context': 'Ref 1', 'citations': [{'chunk_id': 'c1', 'snippet': 'secret text'}], 'retrieved_chunks': [{'content': 'chunk body'}], 'roadmap_struct': {'nodes': []}, 'route': 'RAG', 'evidence_outcome': 'SUFFICIENT', 'citation_count': 1}; out = redact_payload(sample, capture_content=False); assert all(out[k].startswith('[REDACTED len=') for k in ('student_message', 'answer_text', 'grounded_context', 'citations', 'retrieved_chunks', 'roadmap_struct')); assert out['route'] == 'RAG' and out['evidence_outcome'] == 'SUFFICIENT' and out['citation_count'] == 1; print('REDACTION_STATE_KEYS_OK')"`
  </verify>
  <done>
    All existing tests in `test_observability_foundation.py` pass (`15/15`), and `redact_payload(..., capture_content=False)` redacts every LangGraph student/evidence/answer/tutor/roadmap key while preserving scalar diagnostics.
  </done>
</task>

<task type="auto">
  <name>Create LangGraph TypedDict state schemas and RunnableConfig helpers</name>
  <files>
    backend/app/graphs/__init__.py
    backend/app/graphs/state.py
  </files>
  <action>
    1. Create `backend/app/graphs/state.py` defining explicit `TypedDict(..., total=False)` schemas with strictly JSON-serializable fields (never `AsyncSession`, service instances, Pydantic `BaseModel`s, or callbacks):
       - `RAGGraphState`: `student_message`, `normalized_content`, `standalone_query`, `retrieval_query`, `memory_context`, `explanation_mode`, `history`, `app_mode`, `board`, `class_grade`, `subject`, `language`, `selected_chapter`, `top_k`, `generate_answer`, `stream_tokens`, `surface`, `evidence_outcome`, `error_detail`, `suggested_class`, `suggested_subject`, `suggested_chapter`, `search_time_ms`, `retrieved_chunks`, `citations`, `citation_count`, `grounded_context`, `combined_memory`, `abstained`, `abstention_message`, `disclaimer_text`, `answer_text`.
       - `ChatGraphState`: `mode` (`"send"` | `"stream"`), `conversation_id`, `student_message`, `normalized_content`, `memory_context`, `explanation_mode`, `history`, `app_mode`, `board`, `class_grade`, `subject`, `language`, `selected_chapter`, `surface`, `route_decision`, `standalone_query`, `domain_intent`, `is_prohibited`, `prohibited_category`, `refusal_message`, `clarification_prompt`, `declined_subquery`, `educational_subquery`, `mixed_notice`, `short_circuited`, `retrieval_query`, `evidence_outcome`, `error_detail`, `suggested_class`, `suggested_subject`, `suggested_chapter`, `search_time_ms`, `retrieved_chunks`, `citations`, `citation_count`, `grounded_context`, `combined_memory`, `abstained`, `abstention_message`, `disclaimer_text`, `answer_text`, `recent_count`, `finish_reason`.
       - `TutorGraphState`: `mode` (`"assessment_turn"` | `"topic_guidance"`), `domain`, `goal`, `target_level`, `weekly_hours`, `target_timeline`, `collected_profile`, `messages`, `readiness`, `learner_context`, `quiz_feedback_note`, `use_ai`, `max_tool_steps`, `requested_tools`, `enable_auto_tools`, `force_tool_loop`, `topic_id`, `topic_title`, `student_message`, `tool_iterations`, `tool_results`, `pending_tool_call`, `next_action`, `tutor_turn`, `used_fallback`, `fallback_reason`.
       - `LearningGraphState`: `domain`, `goal`, `starting_level`, `weekly_hours`, `scope`, `use_ai`, `max_repair_attempts`, `force_repair_loop`, `collected_profile`, `learner_context`, `checkpoint_data`, `mastered_skills`, `weak_skills`, `repair_attempts`, `roadmap_struct`, `validation_metadata`, `validation_errors`, `publishable`, `used_fallback`, `fallback_reason`, `ai_failed`.
    2. Define clean config/recursion helpers in `backend/app/graphs/state.py`:
       - `DEFAULT_LANGGRAPH_RECURSION_LIMIT = 12`
       - `get_graph_configurable(config: Optional[RunnableConfig]) -> dict[str, Any]`
       - `resolve_recursion_limit(config: Optional[RunnableConfig] = None, default: Optional[int] = None) -> int` (reads `config.get("recursion_limit")` if positive int, else `settings.langgraph_recursion_limit`, clamped `>= 2`)
       - `build_graph_config(configurable: Optional[Mapping[str, Any]] = None, *, base_config: Optional[RunnableConfig] = None, recursion_limit: Optional[int] = None) -> dict[str, Any]` (merges `configurable` cleanly without mutating caller dicts and sets `recursion_limit`).
    3. Create `backend/app/graphs/__init__.py` exporting the `state.py` types and helpers (later Plan 4.4 will add the compiled graph exports once Plans 4.2 and 4.3 finish).

    AVOID: Putting `db: AsyncSession`, `chat_service`, `retrieval_service`, `resource_service`, `on_checkpoint`, or `RAGRequestContext` instances inside any `TypedDict` state because LangGraph serializes state to LangSmith and checkpointers.
    USE: `RunnableConfig["configurable"]` for all runtime dependencies and callbacks.
  </action>
  <verify>
    `$env:DATABASE_URL='sqlite+aiosqlite:///:memory:'; $env:JWT_SECRET_KEY='phase4-state-test-secret'; .\backend\.venv\Scripts\python.exe -c "import sys; sys.path.insert(0, 'backend'); from app.graphs.state import RAGGraphState, ChatGraphState, TutorGraphState, LearningGraphState, build_graph_config, get_graph_configurable, resolve_recursion_limit; cfg = build_graph_config({'user_id': 'u1', 'db': object()}); assert cfg['recursion_limit'] == 12; assert get_graph_configurable(cfg)['user_id'] == 'u1'; assert resolve_recursion_limit({'recursion_limit': 5}) == 5; print('GRAPH_STATE_OK')"`
  </verify>
  <done>
    `backend/app/graphs/state.py` and `backend/app/graphs/__init__.py` import cleanly, expose all 4 `TypedDict` state schemas, and enforce bounded `recursion_limit` and `configurable` extraction.
  </done>
</task>

## Must-Haves
After all tasks complete, verify:
- [ ] `langgraph>=1.1.2,<2.0.0` and `langgraph-checkpoint>=4.0.1,<5.0.0` pinned in `backend/requirements.txt` without altering existing pins.
- [ ] `Settings.langgraph_recursion_limit` configured in `backend/app/core/config.py` and `.env.example`.
- [ ] `CONTENT_KEYS` in `backend/app/observability/redaction.py` masks all Phase 4 graph state content keys while preserving `test_observability_foundation.py` invariants.
- [ ] `backend/app/graphs/state.py` defines explicit `TypedDict` state schemas and `RunnableConfig` helpers.

## Success Criteria
- [ ] All tasks verified passing via `.\backend\.venv\Scripts\python.exe`
- [ ] `test_observability_foundation.py` passes with zero regressions
- [ ] No changes to `app/` or `adapters/`
