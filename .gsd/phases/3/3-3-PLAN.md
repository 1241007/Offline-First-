---
phase: 3
plan: 3
wave: 2
depends_on:
  - "3-1"
files_modified:
  - backend/app/ai/retrievers.py
  - backend/app/ai/tools.py
autonomous: true
gap_closure: false

must_haves:
  truths:
    - "SupabaseRetriever(BaseRetriever) wraps SupabaseRetrievalService via _aget_relevant_documents and ainvoke, preserving RetrieveResponse, EvidenceOutcome, RRF k=60, lexical corroboration, and curriculum isolation"
    - "SupabaseRetriever preserves full RetrieveResponse and EvidenceOutcome (including empty-chunk MISSING, CORPUS_NOT_CONFIGURED, CROSS_CURRICULUM_MATCH, and RETRIEVAL_ERROR) via retrieve_with_response and documents_to_retrieve_response"
    - "SupabaseRetriever enters suppress_wrapped_service_trace('retriever') so calling ainvoke inside safe_trace emits one retriever span with zero duplicate SupabaseRetrievalService sibling spans"
    - "LangChain tools for curriculum retrieval, memory retrieval, learner context assembly, and resource retrieval hide user_id, db, resource_service, and config from tool_call_schema via InjectedToolArg and RunnableConfig"
    - "Server-side configurable['user_id'] in RunnableConfig cannot be spoofed or overridden by model arguments"
  artifacts:
    - "backend/app/ai/retrievers.py exports SupabaseRetriever, chunk_to_document, and documents_to_retrieve_response"
    - "backend/app/ai/tools.py exports retrieve_curriculum_chunks, retrieve_user_memories, assemble_learner_context, retrieve_learning_resources, and build_edunova_tools"
  key_links:
    - "SupabaseRetriever resolves per-call RunnableConfig['configurable'] overrides (db, context, top_k, response_slot) concurrency-safely via ContextVar around super().ainvoke"
    - "Tools delegate directly to SupabaseRetrievalService/SupabaseRetriever, MemoryService, LearnerContextAssembler, and ResourceRetrievalService using server-injected user_id and AsyncSession"
---

# Plan 3.3: `SupabaseRetriever` & Scoped LangChain Tools

## Objective
Implement EduNova's LangChain `BaseRetriever` wrapper (`backend/app/ai/retrievers.py`) around `SupabaseRetrievalService` and server-scoped LangChain `@tool` wrappers (`backend/app/ai/tools.py`) for curriculum retrieval, memory lookup, learner context assembly, and resource grounding while guaranteeing zero RAG precision regressions, zero duplicate retriever spans, and strict LLM tool-schema auth/DB isolation.

## Context
Load these files for context:
- .gsd/SPEC.md
- .gsd/phases/3/RESEARCH.md
- backend/app/schemas/rag.py
- backend/app/services/supabase_retrieval_service.py
- backend/app/services/memory_service.py
- backend/app/services/learner_context_assembler.py
- backend/app/services/resource_retrieval_service.py
- backend/app/observability/tracing.py

## Tasks

<task type="auto">
  <name>Implement SupabaseRetriever(BaseRetriever) in backend/app/ai/retrievers.py</name>
  <files>
    backend/app/ai/retrievers.py
  </files>
  <action>
    Implement `backend/app/ai/retrievers.py` wrapping `SupabaseRetrievalService` (NOT replacing it with a generic vector store):
    1. Export `chunk_to_document(chunk: ChunkResult, response: Optional[RetrieveResponse] = None, context: Optional[RAGRequestContext] = None) -> Document`:
       - Maps `id=chunk.chunk_id`, `page_content=chunk.content`, and `metadata` preserving ALL `ChunkResult` fields (`chunk_id`, `board`, `class_grade`, `subject`, `chapter`, `section`, `textbook_title`, `page_reference`, `source_id`, `corpus_version`, `relevance_score`, `raw_rrf_score`, `normalized_score`, `similarity_score`, `vector_rank`, `sparse_rank`) plus response/context scalars (`evidence_outcome`, `query_used`, `search_time_ms`, `app_mode`, `suggested_class`, `suggested_subject`, `suggested_chapter`).
    2. Export `documents_to_retrieve_response(documents: Sequence[Document], *, query: str = "", fallback_response: Optional[RetrieveResponse] = None) -> RetrieveResponse`:
       - Reconstructs `ChunkResult` entries and `RetrieveResponse` (`evidence_outcome`, `query_used`, `search_time_ms`, `suggested_*`, `error_detail`), falling back cleanly to `fallback_response` when `documents` is empty.
    3. Implement `SupabaseRetriever(BaseRetriever)`:
       - Pydantic fields: `db: Optional[Any] = Field(default=None, exclude=True, repr=False)`, `retrieval_service: Optional[Any] = Field(default=None, exclude=True, repr=False)`, `context: RAGRequestContext = Field(default_factory=RAGRequestContext)`, `top_k: int = Field(default=5, ge=1, le=20)`, `last_response: Optional[RetrieveResponse] = Field(default=None, exclude=True, repr=False)`.
       - Use a ContextVar `_retriever_call_config_var` in `ainvoke(self, input: str, config: Optional[RunnableConfig] = None, **kwargs: Any) -> list[Document]` around `await super().ainvoke(input, config=config, **kwargs)` so concurrent calls can pass per-call `configurable` overrides (`db`, `retrieval_service`, `context`, `top_k`, `response_slot`) safely without mutating shared instance state.
       - Inside `_aget_relevant_documents(self, query: str, *, run_manager: AsyncCallbackManagerForRetrieverRun) -> list[Document]`:
         - Resolve `svc = effective_service or SupabaseRetrievalService(db=effective_db)`.
         - Enter `with suppress_wrapped_service_trace("retriever"):` so `await svc.retrieve(query=query, context=effective_context, top_k=effective_top_k)` emits ZERO duplicate `SupabaseRetrievalService.retrieve` sibling spans under `LangChainTracer`.
         - Save `resp` into `self.last_response` and `response_slot["response"]` (if provided).
         - Return `[chunk_to_document(c, response=resp, context=effective_context) for c in resp.chunks]` (returning `[]` when `chunks` is empty).
       - Implement `_get_relevant_documents(...)` raising `NotImplementedError("Use async ainvoke() or retrieve_with_response() with SupabaseRetriever")` (or safe sync guard if outside running loop).
       - Implement `async def retrieve_with_response(self, query: str, *, context: Optional[RAGRequestContext] = None, top_k: Optional[int] = None, db: Optional[Any] = None, config: Optional[RunnableConfig] = None) -> tuple[list[Document], RetrieveResponse]` using `response_slot` in `configurable` so callers always receive both `list[Document]` and the authoritative `RetrieveResponse` (even for `MISSING` / `CORPUS_NOT_CONFIGURED` / `CROSS_CURRICULUM_MATCH` / `RETRIEVAL_ERROR`).

    AVOID: Calling removed `BaseRetriever.aget_relevant_documents(...)` (removed in `langchain-core 1.6.6`) or returning synthetic `Document`s when `RetrieveResponse.chunks` is empty.
    USE: `await retriever.ainvoke(query, config=...)` and `retrieve_with_response(...)` backed by `SupabaseRetrievalService.retrieve`.
  </action>
  <verify>
    `.\backend\.venv\Scripts\python.exe -c "import asyncio; from app.ai.retrievers import SupabaseRetriever, documents_to_retrieve_response; from app.schemas.rag import AppMode, EvidenceOutcome, RAGRequestContext; async def main(): r = SupabaseRetriever(context=RAGRequestContext(app_mode=AppMode.GENERAL)); docs, resp = await r.retrieve_with_response('explain gravity'); assert docs == [] and resp.evidence_outcome == EvidenceOutcome.CORPUS_NOT_CONFIGURED; r_miss = SupabaseRetriever(context=RAGRequestContext(app_mode=AppMode.STUDENT, board=None, class_grade=None)); docs2, resp2 = await r_miss.retrieve_with_response('explain gravity'); assert docs2 == [] and resp2.evidence_outcome == EvidenceOutcome.MISSING; asyncio.run(main()); print('RETRIEVERS_OK')" && .\backend\.venv\Scripts\python.exe -m pytest backend/tests/test_rrf_scoring.py backend/tests/test_phase4_retrieval_policy.py backend/tests/test_restricted_document_isolation.py backend/tests/test_syllabus_authorization_gating.py -v`
  </verify>
  <done>
    `SupabaseRetriever` enforces General Mode (`CORPUS_NOT_CONFIGURED`) and missing curriculum target (`MISSING`) via `SupabaseRetrievalService`, preserves `RetrieveResponse` and `EvidenceOutcome` in `retrieve_with_response` and `documents_to_retrieve_response`, and works with `ainvoke`.
  </done>
</task>

<task type="auto">
  <name>Implement server-scoped LangChain tools in backend/app/ai/tools.py</name>
  <files>
    backend/app/ai/tools.py
  </files>
  <action>
    Implement `backend/app/ai/tools.py` exposing `@tool` / `StructuredTool` wrappers with strict `InjectedToolArg` + `RunnableConfig` dependency isolation:
    1. Define four async `@tool` wrappers:
       - `retrieve_curriculum_chunks(query: str, app_mode: str = "student", board: Optional[str] = None, class_grade: Optional[str] = None, subject: Optional[str] = None, selected_chapter: Optional[str] = None, top_k: int = 5, user_id: Annotated[Optional[str], InjectedToolArg] = None, db: Annotated[Optional[Any], InjectedToolArg] = None, config: RunnableConfig = None) -> dict[str, Any]`
         - Constructs `RAGRequestContext` (clamping `top_k` to `1..20`), invokes `SupabaseRetriever(db=effective_db, context=ctx, top_k=clamped_top_k).retrieve_with_response(query, config=config)` (note: if `cfg.get("retrieval_service")` or `db` is provided in `config["configurable"]`, uses it cleanly; preserves `EvidenceOutcome`, `chunks` metadata, and `error_detail`).
       - `retrieve_user_memories(query: str, limit: int = 5, user_id: Annotated[Optional[str], InjectedToolArg] = None, db: Annotated[Optional[Any], InjectedToolArg] = None, config: RunnableConfig = None) -> dict[str, Any]`
         - Resolves `effective_user_id = cfg.get("user_id") or user_id` (ALWAYS preferring server `config["configurable"]["user_id"]` over argument!), validates `effective_user_id` and `effective_db` are present (raising `PermissionError` if `effective_user_id` is missing and `ValueError` if `effective_db` is missing), and calls `await MemoryService(effective_db).get_relevant_memory_context(user_id=effective_user_id, current_prompt=query, limit=max(1, min(limit, 20)))`.
       - `assemble_learner_context(target_domain: str = "Python", user_id: Annotated[Optional[str], InjectedToolArg] = None, db: Annotated[Optional[Any], InjectedToolArg] = None, config: RunnableConfig = None) -> dict[str, Any]`
         - Resolves `effective_user_id = cfg.get("user_id") or user_id` and `effective_db = cfg.get("db") or db` with strict server precedence + `PermissionError`/`ValueError` checks, and calls `await LearnerContextAssembler(effective_db).assemble_context(user_id=effective_user_id, target_domain=target_domain)`.
       - `retrieve_learning_resources(topic_title: str, domain: str, subtopics: Optional[list[str]] = None, verify_live: bool = False, resource_service: Annotated[Optional[Any], InjectedToolArg] = None, config: RunnableConfig = None) -> dict[str, Any]`
         - Resolves `svc = cfg.get("resource_service") or resource_service or ResourceRetrievalService(enable_live_verification=verify_live)`, calls `svc.discover_candidates(topic_title=topic_title, domain=domain, subtopics=subtopics)`, and when `verify_live` is `True`, verifies candidate URLs via `svc.verify_url_live(...)`.
    2. Implement `build_edunova_tools(*, db: Optional[Any] = None, user_id: Optional[str] = None, resource_service: Optional[Any] = None) -> list[BaseTool]`:
       - Returns tool instances (or bound `StructuredTool` wrappers via `partial`/wrapper preserving `tool_call_schema` hiding `user_id`, `db`, `resource_service`, `config`!) ready for Phase 4 LangGraph agents.
    3. Verify that for EVERY tool, `tool.tool_call_schema.model_json_schema()["properties"]` contains ONLY safe LLM arguments and NEVER contains `"user_id"`, `"db"`, `"resource_service"`, or `"config"`.

    AVOID: Exposing `user_id` or `db` in `tool_call_schema`, or allowing an LLM-supplied `user_id` argument to override `config["configurable"]["user_id"]`.
    USE: `Annotated[Optional[...], InjectedToolArg] = None` with `config: RunnableConfig` and server-first precedence (`cfg.get("user_id") or user_id`).
  </action>
  <verify>
    `.\backend\.venv\Scripts\python.exe -c "import asyncio; from app.ai.tools import retrieve_curriculum_chunks, retrieve_user_memories, assemble_learner_context, retrieve_learning_resources, build_edunova_tools; tools = build_edunova_tools(); forbidden = {'user_id', 'db', 'resource_service', 'config'}; assert all(not (forbidden & set(t.tool_call_schema.model_json_schema()['properties'].keys())) for t in tools); res = asyncio.run(retrieve_learning_resources.ainvoke({'topic_title': 'AsyncIO', 'domain': 'Python', 'verify_live': False})); assert 'candidates' in res and len(res['candidates']) >= 1; print('TOOLS_OK', [t.name for t in tools])" && .\backend\.venv\Scripts\python.exe -m pytest backend/tests/test_chat_persistence_invariants.py -v`
  </verify>
  <done>
    All four tools expose zero server/auth parameters in `tool_call_schema`, enforce `config["configurable"]["user_id"]` precedence and missing-auth errors, and execute cleanly via `ainvoke`.
  </done>
</task>

## Must-Haves
After all tasks complete, verify:
- [ ] `SupabaseRetriever` wraps `SupabaseRetrievalService` preserving `RetrieveResponse`, `EvidenceOutcome`, RRF `k=60`, curriculum isolation, and zero duplicate retriever spans.
- [ ] `backend/app/ai/tools.py` exposes curriculum, memory, learner context, and resource tools with `user_id`/`db`/`resource_service`/`config` absent from `tool_call_schema`.

## Success Criteria
- [ ] All tasks verified passing
- [ ] Must-haves confirmed
- [ ] Existing RAG isolation & RRF tests (`test_rrf_scoring.py`, `test_phase4_retrieval_policy.py`, `test_restricted_document_isolation.py`, `test_syllabus_authorization_gating.py`) pass
