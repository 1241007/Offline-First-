# EduNova Architecture Audit — LangChain, LangGraph, LangSmith & Production Observability Migration

> **Audit Date:** 2026-12-07
> **Scope:** Cloud Backend (`backend/`) and Offline Android Boundary (`app/`)
> **Existing AI/Observability Dependencies:** None (`langchain*`, `langgraph`, `langsmith`, `opentelemetry*`, `prometheus*` are absent from `backend/requirements.txt` and `backend/app/**/*.py`).

---

## 1. Existing LLM Execution Paths

1. **Primary Cloud Gateway (`backend/app/services/openrouter_service.py`)**:
   - `OpenRouterService` (singleton `openrouter_service`) uses a pooled `httpx.AsyncClient` (`connect=15.0`, `read=90.0`, `write=30.0`, `pool=15.0`; `max_keepalive_connections=20`, `max_connections=50`).
   - Calls `{openrouter_base_url}/chat/completions` with custom headers (`Authorization`, `HTTP-Referer: https://edunova.app`, `X-Title: EduNova`) and OpenRouter-specific `provider` routing payload (`order`, `allow_fallbacks`, `require_parameters`).
   - Deterministic defaults: `openrouter_model="google/gemini-3.8-flash"`, `openrouter_fallback_models=["google/gemini-2.5-flash", "openrouter/free"]`, `temperature=0.0`, `seed=42`, `max_tokens=2048`.
   - Typed error hierarchy: `OpenRouterError`, `OpenRouterPaymentError` (HTTP 402), `OpenRouterAuthError` (HTTP 401), `OpenRouterRateLimitError` (HTTP 429), `OpenRouterModelError`, `OpenRouterProviderError` parsed via `parse_openrouter_error_payload`.
   - Exposes `generate_response(...)`, `generate_response_stream(...)` (SSE token iterator), and `generate_title(...)` (with `clean_fallback_title` fallback).
   - `backend/app/services/gemini_service.py` is a backwards-compatibility alias (`gemini_service = openrouter_service`).
2. **LLM Call Sites**:
   - `ChatService.send_message` (`backend/app/services/chat_service.py`): non-streaming `DIRECT` generation + `_generate_title`.
   - `ChatService.stream_message` (`backend/app/services/chat_service.py`): SSE streaming generation for both `RAG` and `DIRECT` paths + `_generate_title`.
   - `RoutingService._llm_route` (`backend/app/services/routing_service.py`): ambiguous-query classification via `openrouter_service.generate_response_stream` + `RouteHeaderParser`, bounded by `settings.router_timeout_seconds` (2.0s).
   - `AdaptiveAssessmentEngine` (`backend/app/services/adaptive_assessment_engine.py`), `CurriculumComposer` (`backend/app/services/curriculum_composer.py`), and `PersonalizedRoadmapService` (`backend/app/services/personalized_roadmap_service.py`): structured JSON generation for diagnostics, curriculum blueprints, and personalized roadmaps.

## 2. Existing RAG Execution Paths

1. **Retrieval Endpoint & Chat Integration**:
   - `POST /api/v1/retrieve` (`backend/app/api/routes/retrieve.py`) and `ChatService.stream_message` (`backend/app/services/chat_service.py`).
   - Request/Response contracts in `backend/app/schemas/rag.py`: `RAGRequestContext`, `RetrieveRequest`, `ChunkResult`, `RetrieveResponse`, `EvidenceOutcome`, `RouteDecision`, `AppMode`, `CorpusScope`.
2. **Embedding Layer**:
   - `EmbeddingService` (`backend/app/services/embedding_service.py`) defaults to `embedding_provider="local_e5"` (`intfloat/multilingual-e5-small`, 384 dims, `query: ` and `passage: ` prefixes).
   - `LocalE5EmbeddingService` (`backend/app/services/local_e5_service.py`) runs local ONNX Runtime inference (`onnxruntime>=1.18.0`, `tokenizers>=0.19.0`) verified at FastAPI startup (`lifespan` in `backend/app/main.py`).
3. **Hybrid Retrieval & Evidence Gating (`backend/app/services/supabase_retrieval_service.py`)**:
   - `SupabaseRetrievalService.retrieve()` executes pgvector cosine similarity + PostgreSQL full-text search with strict curriculum isolation (`board`, `class_grade`, `subject`, `cbseacademic.nic.in` source filtering) and General Mode restriction (`CORPUS_NOT_CONFIGURED`).
   - Reciprocal Rank Fusion (`RRF_K = 60`, `RRF_MAX_SCORE = (1.0 / 61) * 2`).
   - `assess_evidence_outcome()` enforces calibrated thresholds:
     - `SUFFICIENT_NORMALIZED_THRESHOLD = 0.70`
     - `DENSE_ONLY_SUFFICIENT_NORMALIZED_THRESHOLD = 0.50` + `DENSE_ONLY_MIN_SIMILARITY = 0.75` + `check_lexical_corroboration()`
     - `UNCERTAIN_NORMALIZED_THRESHOLD = 0.35`
     - `MIN_CONTENT_LENGTH_BYTES = 80`
   - Outcomes `MISSING`, `CORPUS_NOT_CONFIGURED`, `RETRIEVAL_ERROR`, `CROSS_CURRICULUM_MATCH` deterministically abort LLM generation and emit safe templated responses.

## 3. Existing Agent-Like Workflows

1. **Educational Chat & RAG Orchestration (`ChatService.stream_message`)**:
   - Sequential pipeline: Auth/Profile resolution -> Memory extraction & retrieval -> Query normalization (`normalize_query`) -> `RoutingService.route_query` (deterministic regex + `DomainPolicyService` + `_llm_route` with Student-mode RAG fallback) -> Conditional `SupabaseRetrievalService.retrieve` -> Evidence gating -> Grounded prompt assembly -> `OpenRouterService.generate_response_stream` -> SSE event emission (`metadata`, `route`, `citations`, `token`, `error`, `done`) -> Partial/full SQLAlchemy persistence & title update.
2. **Personalized Roadmap & Assessment Workflows**:
   - `PersonalizedRoadmapService`, `CurriculumComposer`, `AdaptiveAssessmentEngine`, `RoadmapKnowledgeGraph`, `RoadmapGraphValidator`, `ResourceRetrievalService`, and `RoadmapJobWorker` (`backend/app/services/roadmap_job_worker.py`) form a multi-step DB-backed planning, diagnostic assessment, and curriculum composition workflow.

## 4. Existing Memory & Tool Execution

- **Memory**: `MemoryService` (`backend/app/services/memory_service.py`) performs regex rule-based extraction (`_EXTRACTION_RULES`: `PREFERENCE`, `GOAL`, `LEARNING_PROFILE`) and retrieves top relevant memories via `MemoryRepository.get_relevant_memories`, formatted as bullet points and injected into system instructions.
- **Learner Context**: `LearnerContextAssembler` (`backend/app/services/learner_context_assembler.py`) aggregates `UserProfile`, `UserCourseProgress`, `UserLessonProgress`, `UserRevisionItem`, `UserMemory`, and `Roadmap` into 4 provenance buckets.
- **Tools**: No formal tool abstraction exists; retrieval, memory, and resource lookup are direct async service method calls.

## 5. Online and Offline Boundaries

- **Online Boundary**: `backend/` (FastAPI, SQLAlchemy AsyncIO, Supabase PostgreSQL + `pgvector`, `LocalE5EmbeddingService`, `OpenRouterService`).
- **Offline Boundary (Android `app/src/main/java/com/offline_First/`)**:
  - `ModeAwareAIRepository` routes offline requests to `LocalAIRepository` -> `OfflineModelManager` -> `OfflineInferenceEngine` / `llama_jni.cpp` (`llama.cpp` + Qwen 2.5 1.5B/3B GGUF).
  - Local RAG uses `E5EmbeddingService.kt` + `E5Tokenizer.kt` (ONNX Runtime Android, 384-dim parity with Python) and `OfflineSyllabusRepository` / `ChatCacheDatabase` (SQLite).
  - Sync uses `EduNovaSyncManager` -> `POST /api/v1/chat/sync` (`ChatService.sync_messages`) and `SyllabusSyncClient`.
  - **Constraint**: Android offline inference and local storage MUST remain 100% independent of LangChain, LangGraph, LangSmith, OpenRouter, and cloud databases.

## 6. Current Observability Gaps

1. **No AI Tracing**: Zero LangSmith tracing; no hierarchical request -> routing -> retrieval -> generation trace trees; no token/cost/fallback visibility.
2. **No Distributed Tracing or Metrics**: Zero OpenTelemetry spans; zero Prometheus `/metrics` endpoint; zero Grafana dashboards or alert rules.
3. **Correlation ID Gap**: `CorrelationIdMiddleware` (`backend/app/middleware/correlation.py`) sets `correlation_id_var` (`contextvars.ContextVar`) and `X-Correlation-ID` response header, and `main.py` reads `request.state.correlation_id` in the 500 handler, **but** `logging.basicConfig` in `main.py` does not inject `correlation_id_var` into log records, and non-500 error handlers (`AuthException`, `RequestValidationError`, `RateLimitExceeded`) do not return `X-Correlation-ID`.
4. **No Telemetry Redaction**: No centralized PII/secret redaction layer for user prompts, learner profiles, JWTs, or curriculum/uploaded documents.
5. **Streaming Observability Gap**: `ChatService.stream_message` yields SSE events inside an async generator; exceptions, client disconnects, and partial generations are not captured as structured trace runs.

## 7. Exact Files Requiring Modifications / Additions

- **Modified**:
  - `backend/requirements.txt` (add `langsmith`, `langchain-core`, `langchain-openai`, `langgraph`, `opentelemetry-api`, `opentelemetry-sdk`, `opentelemetry-instrumentation-fastapi`, `opentelemetry-instrumentation-httpx`, `opentelemetry-exporter-otlp`, `prometheus-client`)
  - `backend/.env.example` (add LangSmith, OTel, Prometheus, and redaction env vars)
  - `backend/app/core/config.py` (add Pydantic settings for LangSmith, observability, sampling, redaction, OTel, Prometheus)
  - `backend/app/main.py` (logging correlation filter, OTel/Prometheus/LangSmith lifespan init & safe shutdown/flush, `/metrics` endpoint with auth/token protection, correlation ID on error responses)
  - `backend/app/middleware/correlation.py` (propagate correlation ID into logging filter, OTel baggage/span attributes, and LangSmith metadata)
  - `backend/app/services/openrouter_service.py` (LangSmith `@traceable` / run metadata, token usage & fallback instrumentation, OTel/Prometheus hooks)
  - `backend/app/services/routing_service.py` (LangSmith `@traceable` for deterministic + LLM routing)
  - `backend/app/services/embedding_service.py` & `backend/app/services/supabase_retrieval_service.py` (LangSmith `@traceable` for embedding, vector/FTS, RRF, and evidence assessment metadata without altering math/thresholds)
  - `backend/app/services/chat_service.py` (delegate orchestration to LangGraph workflow while preserving exact SSE and REST contracts)
  - `backend/app/services/adaptive_assessment_engine.py`, `backend/app/services/curriculum_composer.py`, `backend/app/services/personalized_roadmap_service.py` (instrumented via LangChain adapters / `@traceable`)
- **Added**:
  - `backend/app/observability/` (`redaction.py`, `langsmith_config.py`, `otel.py`, `metrics.py`, `logging_config.py`)
  - `backend/app/ai/` (`models.py` OpenRouter LangChain adapter, `prompts.py` standardized prompt templates, `retrievers.py` `SupabaseRetriever` adapter, `tools.py` memory/context/retrieval tools)
  - `backend/app/graphs/` (`state.py`, `chat_graph.py`, `rag_graph.py`, `tutor_graph.py`, `learning_graph.py`)
  - `backend/evals/langsmith/` (LangSmith dataset sync & evaluators reusing `backend/evals/rag/` and `backend/evals/generation/`)
  - `monitoring/` (`prometheus.yml`, `alerts.yml`, `grafana/provisioning/`, `grafana/dashboards/`)
  - `docs/observability/` (LangSmith privacy/retention, dashboard setup, deployment & alert thresholds)
  - `backend/tests/test_observability_*.py`, `backend/tests/test_langgraph_*.py`, `backend/tests/test_langchain_adapters.py`

## 8. Compatibility and Migration Risks

1. **SSE Streaming & Async ContextVar Leakage**: FastAPI `StreamingResponse` executes the async generator after middleware returns; `correlation_id_var` and LangSmith parent run context must be explicitly bound inside the generator and closed in `finally:` to prevent context leakage or orphaned/duplicate traces.
2. **OpenRouter Custom Protocol**: OpenRouter uses non-standard `provider` payload fields (`order`, `allow_fallbacks`), custom `HTTP-Referer`/`X-Title` headers, and specific HTTP 402/429 error payload parsing (`parse_openrouter_error_payload`). Replacing `OpenRouterService` wholesale with `ChatOpenAI` risks breaking fallback ordering and error classification; wrapping/adapting `OpenRouterService` preserves 100% compatibility.
3. **RAG Threshold & RRF Regression**: Replacing `SupabaseRetrievalService` with a generic LangChain vector store would break RRF (`k=60`), `check_lexical_corroboration`, curriculum isolation, and `EvidenceOutcome` gating. Wrapping `SupabaseRetrievalService` in a `BaseRetriever` adapter preserves all invariants.
4. **Blocking Telemetry on Critical Path**: Synchronous LangSmith trace export or OTel export on request threads would degrade latency (especially on Render free/starter instances). Must use background/non-blocking batching, bounded queues, configurable sampling, and fail-open behavior.
5. **PII / Student Data Exposure**: Unredacted prompts, JWTs, emails, or learner profiles sent to LangSmith would violate educational privacy requirements. Centralized redaction must run before any telemetry leaves the process.
