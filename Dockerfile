# syntax=docker/dockerfile:1

# ---- Stage 1: build the admin frontend (web/dist) ----
FROM node:26.15.0-slim@sha256:d1bc497dd8ceb2b022365a924f667bca16d1cfe64079911ede70f426a8346818 AS frontend

WORKDIR /build/web

RUN npm install -g pnpm@12.21.0

COPY web/package.json web/pnpm-lock.yaml web/pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile

COPY web/ ./
# The docs pages are Markdown in docs/content/ and are inlined by the web
# build, so they must sit at the path web/src/docs/content.ts globs.
COPY docs/content /build/docs/content
RUN pnpm build

# ---- Stage 2: runtime ----
FROM python:3.15.2-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:0.13.7@sha256:96f40d3904aad8d0bd010539001d36c8e2188b981e1334471a90c4a1d93bb490 /uv /uvx /bin/
# Docker CLI pinned to an explicit version + digest (was floating docker:cli).
# Keep the CLI version in step with the supported daemon version.
COPY --from=docker:29.10.1-cli@sha256:960ff7847fdf81be967b26b92fb38d89a2c887452d9c4e235e82b39737183967 /usr/local/bin/docker /usr/local/bin/docker

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY alembic.ini ./
COPY alembic ./alembic
COPY src ./src
RUN uv sync --frozen --no-dev

COPY --from=frontend /build/web/dist ./web/dist

EXPOSE 8000

# Liveness only (/healthz): readiness (/readyz) belongs to the load
# balancer and must not mark the container unhealthy during a DB outage.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python3", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/healthz', timeout=4).read()"]

CMD ["uvicorn", "mcp_gateway.main:app", "--host", "0.0.0.0", "--port", "8000"]
