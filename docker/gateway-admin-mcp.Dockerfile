# syntax=docker/dockerfile:1
# Build from the mcp-gateway repo root:
#   docker build -f docker/gateway-admin-mcp.Dockerfile -t mcp-gateway-admin-mcp:dev .
# The context must include clients/python: the admin MCP pins
# mcp-gateway-client as a path dependency (../../clients/python) until the
# client is published to PyPI. The base and uv images are digest-pinned to the
# same digests the gateway image uses.

FROM python:3.15.3-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a AS builder
# Mirror the monorepo layout: the path dependency is ../../clients/python
# relative to mcp/gateway-admin-mcp, and uv refuses a relative path that
# climbs above the filesystem root.
WORKDIR /repo/mcp/gateway-admin-mcp

# Install uv (pinned by digest for reproducibility).
COPY --from=ghcr.io/astral-sh/uv:0.13.7@sha256:96f40d3904aad8d0bd010539001d36c8e2188b981e1334471a90c4a1d93bb490 /uv /uvx /bin/

COPY clients/python/pyproject.toml clients/python/README.md clients/python/LICENSE /repo/clients/python/
COPY clients/python/src /repo/clients/python/src

# Dependencies layer (cached independently of app source).
COPY mcp/gateway-admin-mcp/pyproject.toml mcp/gateway-admin-mcp/uv.lock mcp/gateway-admin-mcp/README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv export --frozen --no-dev --no-emit-project -o requirements.txt && \
    uv pip install --target=/install -r requirements.txt

# App layer. LICENSE is a declared hatchling build input (license-files), so
# it must be in the context the app-layer build sees.
COPY mcp/gateway-admin-mcp/LICENSE ./
COPY mcp/gateway-admin-mcp/src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv pip install --no-deps --target=/install .


FROM python:3.15.3-slim@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a
LABEL org.opencontainers.image.title="mcp-gateway-admin-mcp" \
      org.opencontainers.image.description="MCP server (stdio) for the mcp-gateway admin REST API." \
      org.opencontainers.image.licenses="MIT"
RUN groupadd --system app && useradd --system --gid app --home-dir /nonexistent app
COPY --from=builder /install/ /opt/deps/
ENV PYTHONPATH=/opt/deps
RUN python -c "import gateway_admin_mcp.server"
ENV PYTHONUNBUFFERED=1
USER app
ENTRYPOINT ["python", "-m", "gateway_admin_mcp"]
