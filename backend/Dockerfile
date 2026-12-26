# Multi-target per-service production container builds for EduNova Phase 7 / Stack B.
# Build targets: auth-api | learning-api | roadmap-api | roadmap-worker | ai-api
# Default/final stage is `ai-api` (superset image used by single-Dockerfile Render Blueprint
# services paired with per-service `dockerCommand` overrides).

FROM python:3.11-slim AS base

ARG PIP_INDEX_URL=https://pypi.org/simple
ARG PIP_TRUSTED_HOST=pypi.org

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    DB_POOL_SIZE=2 \
    DB_MAX_OVERFLOW=1 \
    DB_STATEMENT_CACHE_SIZE=0 \
    OUTBOX_SWEEP_INTERVAL_MINUTES=15 \
    PORT=8080

WORKDIR /app

COPY requirements ./requirements

RUN adduser --disabled-password --gecos "" appuser \
    && chown -R appuser:appuser /app


FROM base AS runtime-common
RUN pip install --no-cache-dir -r requirements/common.txt


FROM runtime-common AS auth-api
ENV SERVICE_DOMAIN=auth
COPY --chown=appuser:appuser alembic.ini ./alembic.ini
COPY --chown=appuser:appuser app ./app
COPY --chown=appuser:appuser migrations_domains ./migrations_domains
COPY --chown=appuser:appuser scripts ./scripts
USER appuser
EXPOSE 8080
CMD ["/bin/sh", "-c", "exec uvicorn app.services_entrypoints.auth_api:app --host 0.0.0.0 --port ${PORT:-8080}"]


FROM runtime-common AS learning-api
ENV SERVICE_DOMAIN=learning
COPY --chown=appuser:appuser alembic.ini ./alembic.ini
COPY --chown=appuser:appuser app ./app
COPY --chown=appuser:appuser migrations_domains ./migrations_domains
COPY --chown=appuser:appuser scripts ./scripts
USER appuser
EXPOSE 8080
CMD ["/bin/sh", "-c", "exec uvicorn app.services_entrypoints.learning_api:app --host 0.0.0.0 --port ${PORT:-8080}"]


FROM runtime-common AS runtime-roadmap
RUN pip install --no-cache-dir -r requirements/roadmap.txt


FROM runtime-roadmap AS roadmap-api
ENV SERVICE_DOMAIN=roadmap
COPY --chown=appuser:appuser alembic.ini ./alembic.ini
COPY --chown=appuser:appuser app ./app
COPY --chown=appuser:appuser migrations_domains ./migrations_domains
COPY --chown=appuser:appuser scripts ./scripts
USER appuser
EXPOSE 8080
CMD ["/bin/sh", "-c", "exec uvicorn app.services_entrypoints.roadmap_api:app --host 0.0.0.0 --port ${PORT:-8080}"]


FROM runtime-roadmap AS roadmap-worker
ENV SERVICE_DOMAIN=roadmap-worker
COPY --chown=appuser:appuser alembic.ini ./alembic.ini
COPY --chown=appuser:appuser app ./app
COPY --chown=appuser:appuser migrations_domains ./migrations_domains
COPY --chown=appuser:appuser scripts ./scripts
USER appuser
EXPOSE 8080
CMD ["/bin/sh", "-c", "exec uvicorn app.services_entrypoints.roadmap_worker_api:app --host 0.0.0.0 --port ${PORT:-8080}"]


FROM runtime-roadmap AS ai-api
ENV SERVICE_DOMAIN=ai
RUN pip install --no-cache-dir -r requirements/ai.txt
COPY --chown=appuser:appuser alembic.ini ./alembic.ini
COPY --chown=appuser:appuser app ./app
COPY --chown=appuser:appuser migrations_domains ./migrations_domains
COPY --chown=appuser:appuser scripts ./scripts
# Only ai-api bakes the ~135 MB quantized E5 ONNX model & tokenizer artifacts; no GGUF/llama.cpp.
# Download & SHA-256 verify at build time so Git-based builds (e.g. Render) work without tracking .onnx in Git.
RUN mkdir -p /app/models/e5_small_quantized \
    && DATABASE_URL=sqlite+aiosqlite:///./build-check.db JWT_SECRET_KEY=build-check-only python -c "from app.services.local_e5_service import local_e5_service; ok = local_e5_service.ensure_quantized_model_cached(True); assert ok, 'E5 ONNX artifacts failed checksum verification'" \
    && chown -R appuser:appuser /app/models
USER appuser
EXPOSE 8080
CMD ["/bin/sh", "-c", "exec uvicorn app.services_entrypoints.ai_api:app --host 0.0.0.0 --port ${PORT:-8080}"]