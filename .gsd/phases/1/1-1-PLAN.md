---
phase: 1
plan: 1
wave: 1
depends_on: []
---

# Plan 1.1: Environment Configuration & LangSmith Dependency

## Objective
Add the stable `langsmith` SDK dependency and extend EduNova's Pydantic `Settings` and `.env.example` with observability, LangSmith, sampling, and privacy capture flags while preserving all existing environment defaults and loading behavior.

## Context
- `.gsd/SPEC.md`
- `.gsd/ARCHITECTURE_AUDIT.md`
- `backend/requirements.txt`
- `backend/.env.example`
- `backend/app/core/config.py`

## Tasks

<task type="auto">
  <name>Add langsmith SDK to backend requirements</name>
  <files>backend/requirements.txt</files>
  <action>
    Add `langsmith>=0.2.0,<1.0.0` to `backend/requirements.txt` and install it in `backend/.venv`.
    AVOID: Adding `langchain`, `langgraph`, `opentelemetry`, or `prometheus-client` yet (reserved for Phases 3, 4, and 5 to keep dependencies incremental and verifiable).
    AVOID: Modifying any existing pinned dependency versions in `backend/requirements.txt`.
  </action>
  <verify>.\backend\.venv\Scripts\python.exe -c "import langsmith; print(langsmith.__version__)"</verify>
  <done>`langsmith` imports cleanly in `backend/.venv` and is listed in `backend/requirements.txt`.</done>
</task>

<task type="auto">
  <name>Add observability and LangSmith settings to Pydantic config and .env.example</name>
  <files>backend/app/core/config.py, backend/.env.example</files>
  <action>
    In `backend/app/core/config.py` (`Settings` class), add:
    - `app_version: str = "2.0.0"`
    - `observability_enabled: bool = True`
    - `langsmith_tracing: bool = False` (safe default when no key is set; `.env.example` documents `true` for dev)
    - `langsmith_api_key: Optional[str] = None` (with validator stripping whitespace/quotes, never logged)
    - `langsmith_workspace_id: Optional[str] = None`
    - `langsmith_project: str = "edunova-development"`
    - `langsmith_endpoint: str = "https://api.smith.langchain.com"`
    - `langsmith_sample_rate: float = 1.0` (validated in `[0.0, 1.0]`)
    - `langsmith_capture_content: bool = False` (privacy-first default: disabled unless explicitly enabled)
    - `otel_service_name: str = "edunova-backend"`
    - `otel_exporter_otlp_endpoint: Optional[str] = None`
    - `prometheus_metrics_enabled: bool = False`
    - `metrics_auth_token: Optional[str] = None`
    Update `backend/.env.example` with documented placeholder entries for `LANGSMITH_TRACING`, `LANGSMITH_API_KEY`, `LANGSMITH_PROJECT`, `LANGSMITH_ENDPOINT`, `LANGSMITH_WORKSPACE_ID`, `LANGSMITH_SAMPLE_RATE`, `LANGSMITH_CAPTURE_CONTENT`, `OBSERVABILITY_ENABLED`, `PROMETHEUS_METRICS_ENABLED`, and `OTEL_SERVICE_NAME`.
    AVOID: Committing real API keys or altering existing `openrouter_*`, `database_url`, `jwt_*`, or `embedding_*` settings.
  </action>
  <verify>.\backend\.venv\Scripts\python.exe -c "import sys; sys.path.insert(0, 'backend'); from app.core.config import Settings; s = Settings(database_url='sqlite+aiosqlite:///test.db', jwt_secret_key='x'*32, langsmith_api_key=' \"ls_test\" ', langsmith_sample_rate=0.5); assert s.langsmith_api_key == 'ls_test'; assert s.langsmith_capture_content is False; print('OK')"</verify>
  <done>Settings loads and validates all observability fields, strips key quotes, enforces sample rate bounds, and `.env.example` documents all new variables.</done>
</task>

## Success Criteria
- [ ] `langsmith` is installed and importable in `backend/.venv`.
- [ ] `Settings` exposes all LangSmith, sampling, privacy capture, OTel, and Prometheus fields without breaking existing config tests.
- [ ] `backend/.env.example` contains no real secrets and documents all new environment variables.
