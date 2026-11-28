# syntax=docker/dockerfile:1

# ---- Stage 1: build the admin frontend (web/dist) ----
FROM node:26.13.0-slim AS frontend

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
FROM python:3.15.2-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

COPY --from=ghcr.io/astral-sh/uv:0.13.7 /uv /uvx /bin/
COPY --from=docker:cli /usr/local/bin/docker /usr/local/bin/docker

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project

COPY alembic.ini ./
COPY alembic ./alembic
COPY src ./src
RUN uv sync --frozen --no-dev

COPY --from=frontend /build/web/dist ./web/dist

ENV GATEWAY_HOST=0.0.0.0 \
    GATEWAY_PORT=8000 \
    GATEWAY_FRONTEND_MODE=dist \
    GATEWAY_WEB_DIST_DIR=/app/web/dist \
    GATEWAY_DATABASE_URL=postgresql+asyncpg://gateway:gateway@db:5432/gateway

EXPOSE 8000

CMD ["uvicorn", "mcp_gateway.main:app", "--host", "0.0.0.0", "--port", "8000"]
