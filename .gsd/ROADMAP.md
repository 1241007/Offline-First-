# ROADMAP.md — EduNova LangChain, LangGraph, LangSmith & Observability Migration

> **Prior Milestones**: Archived in `.gsd/archive/ROADMAP_M1_M2.md`.
> **Governing Spec**: `.gsd/SPEC.md` (`Status: FINALIZED`)
> **Architecture Audit**: `.gsd/ARCHITECTURE_AUDIT.md`

## Migration Phases Overview

| Phase | Name | Primary Goal | Status |
|---|---|---|---|
| **Phase 0** | Architecture Audit & Specification | Inspect codebase, document execution paths/risks, finalize `.gsd/SPEC.md` and `ROADMAP.md` | **Complete** |
| **Phase 1** | Observability Foundation | LangSmith SDK, Pydantic settings, `.env.example`, telemetry redaction, correlation ID propagation, structured logging, safe lifespan flush | **Complete** |
| **Phase 2** | LLM & RAG Instrumentation | Instrument `OpenRouterService` (sync, stream, fallback, tokens), `RoutingService`, `EmbeddingService`, `SupabaseRetrievalService`, and SSE streams | **Complete** |
| **Phase 3** | LangChain Integration | Introduce `langchain-core` / `langchain-openai` model adapters, standardized prompt templates, structured outputs, `SupabaseRetriever`, and tools | **Complete** |
| **Phase 4** | LangGraph Integration | Implement stateful LangGraph workflows (Educational Chat, RAG, Tutor, Learning/Roadmap) preserving auth, persistence, and SSE contracts | **Complete** |
| **Phase 5** | Production Monitoring | OpenTelemetry tracing, bounded-cardinality Prometheus metrics (`/metrics` with auth), Prometheus/Grafana provisioning, alert rules | **Planned** |
| **Phase 6** | Evaluation & Production Readiness | LangSmith datasets & evaluators, latency overhead benchmark, privacy/redaction verification, operational & deployment docs | **Not Started** |

---

## Detailed Phase Definitions

### Phase 0: Architecture Audit & Specification (`Complete`)
- **Deliverables**: `.gsd/ARCHITECTURE_AUDIT.md`, `.gsd/SPEC.md` (`FINALIZED`), `.gsd/ROADMAP.md`, `.gsd/archive/*`.

### Phase 1: Observability Foundation
- **Objective**: Establish fail-open LangSmith tracing, centralized PII/secret redaction, correlation ID propagation into logs and trace metadata, and environment configuration.
- **Deliverables**:
  - `backend/requirements.txt` (add `langsmith`), `backend/.env.example`, `backend/app/core/config.py`.
  - `backend/app/observability/redaction.py`, `backend/app/observability/langsmith_config.py`, `backend/app/observability/logging_config.py`.
  - `backend/app/middleware/correlation.py` & `backend/app/main.py` updates (correlation ID in all error responses, structured log filter, lifespan init/flush).
  - Unit & integration tests: `backend/tests/test_observability_foundation.py`.

### Phase 2: LLM & RAG Instrumentation
- **Objective**: Create hierarchical `@traceable` LangSmith traces across `ChatService` (including SSE streaming), `RoutingService`, `OpenRouterService` (including fallbacks and token usage), `EmbeddingService`, and `SupabaseRetrievalService` without altering behavior.
- **Deliverables**:
  - Instrumented `openrouter_service.py`, `routing_service.py`, `embedding_service.py`, `supabase_retrieval_service.py`, `chat_service.py`.
  - Async context & SSE streaming trace propagation tests (`backend/tests/test_observability_tracing.py`).

### Phase 3: LangChain Integration
- **Objective**: Introduce `langchain-core` (and `langchain-openai` where appropriate) for chat model adapters, standardized prompt templates, structured outputs, `SupabaseRetriever`, and memory/context tools while preserving `OpenRouterService` and `SupabaseRetrievalService` guarantees.
- **Deliverables**:
  - `backend/app/ai/models.py`, `backend/app/ai/prompts.py`, `backend/app/ai/retrievers.py`, `backend/app/ai/tools.py`.
  - Refactor `adaptive_assessment_engine.py`, `curriculum_composer.py`, `routing_service.py` to use standardized prompts/structured outputs where beneficial.
  - Adapter & RAG parity tests (`backend/tests/test_langchain_adapters.py`).

### Phase 4: LangGraph Integration
- **Objective**: Orchestrate multi-step AI workflows with LangGraph (`TypedDict` state, conditional edges, recursion limits) while preserving authorization, SQLAlchemy persistence, and SSE contracts.
- **Deliverables**:
  - `backend/app/graphs/state.py`, `chat_graph.py`, `rag_graph.py`, `tutor_graph.py`, `learning_graph.py`.
  - `ChatService` & `PersonalizedRoadmapService` wired to LangGraph workflows.
  - Graph routing, fallback, recursion limit, and SSE contract tests (`backend/tests/test_langgraph_workflows.py`).
- **Verification**: Complete — [4-VERIFICATION.md](./phases/4/4-VERIFICATION.md), `18/18` must-haves passed; all 244 selected regression tests passed in the isolated backend environment.

### Phase 5: Production Monitoring
- **Objective**: Add OpenTelemetry distributed tracing, authenticated Prometheus `/metrics` with bounded-cardinality labels, and Grafana dashboard/alert provisioning.
- **Deliverables**:
  - `backend/app/observability/otel.py`, `backend/app/observability/metrics.py`.
  - `monitoring/prometheus.yml`, `monitoring/alerts.yml`, `monitoring/grafana/provisioning/*`, `monitoring/grafana/dashboards/*`.
  - Metrics auth, cardinality, and OTel correlation tests (`backend/tests/test_production_monitoring.py`).
- **Execution plans**: [5-1](./phases/5/5-1-PLAN.md) (OTel foundation), [5-2](./phases/5/5-2-PLAN.md) (protected HTTP metrics), [5-3](./phases/5/5-3-PLAN.md) (LLM/RAG/infrastructure metrics), and [5-4](./phases/5/5-4-PLAN.md) (provisioning and regression verification).

### Phase 6: Evaluation & Production Readiness
- **Objective**: Connect existing RAG/generation evals to LangSmith datasets & evaluators, benchmark observability overhead, verify privacy/redaction end-to-end, and finalize operational documentation.
- **Deliverables**:
  - `backend/evals/langsmith/` (datasets & evaluators).
  - `docs/observability/` (LangSmith privacy/retention, dashboard setup, deployment & alert runbooks).
  - Full regression suite + performance overhead report.
