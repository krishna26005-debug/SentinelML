# SentinelML API, worker and migration image (one image, different commands).
# Build context: repository root.  docker compose -f infra/docker-compose.yml build
FROM python:3.12-slim-bookworm AS base

COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /usr/local/bin/uv

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /app

# Dependencies first (cached layer): lockfile plus every workspace member's pyproject.
COPY pyproject.toml uv.lock ./
COPY packages/core/pyproject.toml packages/core/pyproject.toml
COPY packages/sdk/pyproject.toml packages/sdk/pyproject.toml
COPY services/api/pyproject.toml services/api/pyproject.toml
COPY services/worker/pyproject.toml services/worker/pyproject.toml
RUN uv sync --frozen --no-dev --no-install-workspace --package sentinel-worker

# Source, configs and migrations; then install the workspace members themselves.
COPY packages/core packages/core
COPY packages/sdk packages/sdk
COPY services/api services/api
COPY services/worker services/worker
COPY configs configs
RUN uv sync --frozen --no-dev --package sentinel-worker \
 && useradd --system --uid 10001 --home-dir /app --shell /usr/sbin/nologin sentinel \
 && mkdir -p /data/artifacts /app/results \
 && chown -R sentinel:sentinel /data /app/results

USER sentinel
EXPOSE 8000
CMD ["uvicorn", "sentinel_api.main:app", "--host", "0.0.0.0", "--port", "8000"]
