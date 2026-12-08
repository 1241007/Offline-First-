# SPEC.md — EduNova LangChain, LangGraph, LangSmith & Production Observability Migration

> **Status**: `FINALIZED`
>
> ⚠️ **Planning Lock**: Migration requirements and architectural boundaries locked. Prior Milestone 1.0/2.0 specs are archived in `.gsd/archive/SPEC_M1_M2.md`.

## Vision

Introduce a standardized, observable, and production-ready AI orchestration and monitoring architecture to EduNova's FastAPI cloud backend using **LangSmith**, **LangChain**, **LangGraph**, **OpenTelemetry**, and **Prometheus + Grafana**, without sacrificing EduNova's offline-first Android architecture, custom hybrid RAG precision, security, or existing SSE/API contracts.

## Core Architectural Guarantees

1. **LangSmith Observability & Privacy-First Telemetry (Mandatory)**:
   - Hierarchical root-per-request traces (`EduNova AI Request`) covering context loading, memory retrieval, intent routing, conditional RAG (`query_normalization -> embedding -> vector -> keyword -> rrf -> evidence_assessment -> context_construction`), LLM generation (provider/model/fallback), validation, and persistence.
   - Complete SSE streaming trace lifecycle including partial generations, client disconnects, and errors.
   - Non-blocking export, bounded buffering, configurable sampling rate, safe shutdown/flush in FastAPI `lifespan`, and 100% graceful degradation when LangSmith is disabled or unreachable.
   - Centralized telemetry redaction layer (`backend/app/observability/redaction.py`): never send passwords, JWTs, API keys, auth headers, emails, phone numbers, raw PII, unredacted learner profiles, or private conversation history by default; independent toggle for sensitive content capture (`LANGSMITH_CAPTURE_CONTENT`).
2. **Correlation ID Propagation**:
   - Reuse existing `CorrelationIdMiddleware` (`correlation_id_var` / `X-Correlation-ID`) across structured logs, LangSmith trace metadata, OpenTelemetry spans, and error responses without asyncio context leakage.
3. **Preserved Custom Hybrid RAG**:
   - `SupabaseRetrievalService`, `EmbeddingService`, and `LocalE5EmbeddingService` remain authoritative: 384-dim local E5 ONNX (`query: ` / `passage: `), pgvector + PostgreSQL FTS, RRF (`k=60`, `RRF_MAX_SCORE=2/61`), `check_lexical_corroboration`, calibrated thresholds (`SUFFICIENT >= 0.70`, `DENSE_ONLY >= 0.50 & sim >= 0.75`, `UNCERTAIN >= 0.35`, `MIN_CONTENT_LENGTH_BYTES=80`), curriculum isolation, and `EvidenceOutcome` gating.
   - Any LangChain `BaseRetriever` adapter wraps `SupabaseRetrievalService` and preserves `RetrieveResponse` semantics.
4. **Selective LangChain & Provider Preservation**:
   - Introduce `langchain-core` (and `langchain-openai` where suitable) for standardized prompt templates, structured outputs, retriever/tool interfaces, and chat model adapters.
   - Preserve `OpenRouterService` fallback ordering, custom headers (`HTTP-Referer`, `X-Title`), provider routing, error classification (`402`, `429`, `401`), retry/timeout policies, model defaults, and SSE streaming contracts.
5. **LangGraph Stateful Workflows**:
   - Explicit `TypedDict` state, conditional edges, bounded recursion limits, safe exception/retry handling, and preserved authorization + SQLAlchemy persistence across:
     - Educational Chat Workflow (`DIRECT` vs `RAG` + domain policy)
     - RAG Workflow (normalization, curriculum validation, hybrid retrieval, evidence gating, grounded generation, citations)
     - Tutor Agent & Learning/Planning Agent workflows.
6. **Production Monitoring (OpenTelemetry + Prometheus + Grafana)**:
   - OpenTelemetry FastAPI + HTTPX instrumentation with correlation ID span attributes.
   - Protected `/metrics` endpoint exposing bounded-cardinality HTTP, LLM, RAG, and infrastructure metrics (no raw user IDs or prompt text in labels).
   - Provisioned Grafana dashboards, Prometheus scrape config, and documented alert thresholds.
7. **Evaluation & Offline-First Independence**:
   - LangSmith datasets & evaluators reusing `backend/evals/rag/` and `backend/evals/generation/`.
   - Android on-device AI (`llama.cpp`, Qwen GGUF, `E5EmbeddingService.kt`, SQLite, `EduNovaSyncManager`) remains 100% independent of LangChain, LangGraph, LangSmith, and cloud availability.

## Non-Goals (Out of Scope)

- Replacing `SupabaseRetrievalService` with a generic vector store.
- Removing or breaking `OpenRouterService` error classification, fallback ordering, or SSE event schemas (`metadata`, `route`, `citations`, `token`, `error`, `done`).
- Adding Python LangChain/LangGraph/LangSmith dependencies to the Android client or auto-syncing offline chats to LangSmith.
- Exposing unauthenticated `/metrics` endpoints publicly or logging/committing real API keys.

## Acceptance Criteria

1. Real AI requests produce a single root LangSmith trace with nested routing, retrieval, and generation spans.
2. RAG traces include retrieval latency, result count, RRF/evidence outcome metadata, and citation counts without leaking unredacted PII.
3. LangGraph agent traces show individual node execution and respect recursion limits.
4. LLM provider failures and fallbacks are observable in both LangSmith and Prometheus metrics.
5. SSE streaming requests produce complete traces on normal completion, partial generation, and error.
6. `X-Correlation-ID` connects HTTP responses, structured logs, OpenTelemetry spans, and LangSmith traces.
7. Application operates normally when LangSmith is disabled or unreachable.
8. All existing RAG, routing, and Android offline tests pass; new automated tests cover LangSmith, redaction, LangGraph, LangChain adapters, and metrics auth/cardinality.
9. Prometheus metrics, Grafana dashboards, deployment env vars (`.env.example`), and performance overhead benchmarks are documented and verified.
 