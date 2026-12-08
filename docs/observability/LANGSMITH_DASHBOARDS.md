# LangSmith Project Organization & Operational Views

## 1. Environment Projects

Configure `LANGSMITH_PROJECT` per deployment environment:
- **Development**: `edunova-development` (`LANGSMITH_SAMPLE_RATE=1.0`)
- **Staging**: `edunova-staging` (`LANGSMITH_SAMPLE_RATE=1.0`)
- **Production**: `edunova-production` (`LANGSMITH_SAMPLE_RATE=0.25`–`1.0`, `LANGSMITH_CAPTURE_CONTENT=false`)

## 2. Trace Hierarchy & Metadata

Every AI request creates a single root trace (`EduNova AI Request` or `EduNova Retrieve Request`) with nested child runs for:
- `route_query` (deterministic / domain policy / LLM router)
- `rag_retrieval` (`query_normalization`, `embedding_generation`, `vector_retrieval`, `keyword_retrieval`, `rrf_ranking`, `evidence_assessment`)
- `EduNovaChatModel` / `OpenRouterService` (provider, model, fallback, `usage_metadata`)
- LangGraph workflow nodes (`chat_graph`, `rag_graph`, `tutor_graph`, `learning_graph`)

Standard metadata attached to traces: `environment`, `application_version`, `correlation_id`, `request_id`, `workflow_name`, `route_decision`, `app_mode`, `model_provider`, `model_name`, `retrieval_enabled`, `retrieval_latency_ms`, `retrieval_result_count`, `evidence_outcome`, `fallback_used`, `generation_latency_ms`, `execution_status`.

## 3. Eight Operational Views (LangSmith + Grafana)

1. **AI Request Overview**: LangSmith project Runs view filtered by `name = "EduNova AI Request"` + Grafana [http.json](file:///e:/Offline%20First/monitoring/grafana/dashboards/http.json).
2. **LLM Provider Performance**: LangSmith filter `metadata.model_provider` + Grafana [llm.json](file:///e:/Offline%20First/monitoring/grafana/dashboards/llm.json) (P50/P95 latency, availability, fallbacks).
3. **RAG Retrieval Performance**: LangSmith filter `metadata.evidence_outcome` + Grafana [rag.json](file:///e:/Offline%20First/monitoring/grafana/dashboards/rag.json) (retrieval/embedding P95, result counts, empty rate).
4. **Agent Execution Traces**: LangSmith Run Tree view showing LangGraph node transitions (`chat_graph`, `rag_graph`, `tutor_graph`, `learning_graph`).
5. **Failure & Exception Analysis**: LangSmith filter `status = error` (sanitized `run['error']`) + Prometheus `EduNovaHighLlmFailureRate` / `EduNovaRagRetrievalErrors` alerts.
6. **Token & Cost Analysis**: LangSmith `usage_metadata` (`input_tokens`, `output_tokens`, `total_cost`) + Grafana `edunova_llm_tokens_total` & `edunova_llm_reported_cost_total`.
7. **Evaluation Results**: LangSmith Datasets & Experiments fed by `python -m evals.langsmith.run_langsmith_eval --mode langsmith`.
8. **Development vs Production Comparison**: Compare runs/experiments across `edunova-development` and `edunova-production` using identical `dataset_version` tags.
