# Configuration reference

All settings are `GATEWAY_*` environment variables, validated by pydantic-settings.
Unknown variables are rejected, so a typo fails fast.

> Source of truth: `src/mcp_gateway/config.py`

## Core

| Variable | Default | Purpose |
| --- | --- | --- |
| `GATEWAY_DATABASE_URL` | `postgresql+asyncpg://gateway:gateway@db:5432/gateway` | Postgres DSN |
| `GATEWAY_CLICKHOUSE_URL` | `http://clickhouse:8123` | Audit-store endpoint |
| `GATEWAY_CLICKHOUSE_DATABASE` | `gateway` | Audit database |
| `GATEWAY_AUDIT_SPOOL_DIR` | platform temp dir | Fail-open audit spool (JSONL) |
| `GATEWAY_HOST` | `127.0.0.1` | HTTP bind address |
| `GATEWAY_PORT` | `8000` | HTTP bind port |
| `GATEWAY_LOG_LEVEL` | `info` | Log level |

## Admin sessions

| Variable | Default | Purpose |
| --- | --- | --- |
| `GATEWAY_SESSION_COOKIE_NAME` | `mcp_admin_session` | Admin session cookie name |
| `GATEWAY_SESSION_COOKIE_SECURE` | `false` | Set `true` behind HTTPS |
| `GATEWAY_SESSION_TTL_HOURS` | `12` | Session lifetime |

## Agent authentication

| Variable | Default | Purpose |
| --- | --- | --- |
| `GATEWAY_AGENT_KEY_PREFIX` | `mcpk_` | Agent API key prefix |
| `GATEWAY_AGENT_AUTH_MODE` | `api_key` | `api_key` or `oauth2` |
| `GATEWAY_PUBLIC_BASE_URL` | `http://{host}:{port}` | Public URL for RFC 9728 metadata |

### OIDC (when `agent_auth_mode=oauth2`)

| Variable | Default | Purpose |
| --- | --- | --- |
| `GATEWAY_OIDC_ISSUER_URL` | *required* | Provider issuer URL |
| `GATEWAY_OIDC_AUDIENCE` | `mcp-gateway` | Expected token audience |
| `GATEWAY_OIDC_ROLE_CLAIM` | `groups` | JWT claim for role mapping |
| `GATEWAY_OIDC_JWKS_CACHE_TTL` | `3600` | JWKS cache TTL (seconds) |
| `GATEWAY_OIDC_SSL_VERIFY` | `true` | Verify provider TLS (set `false` for dev) |
| `GATEWAY_OIDC_CLIENT_ID` | *optional* | Enables AS facade when set |
| `GATEWAY_OIDC_CLIENT_SECRET` | *optional* | Provider client secret |
| `GATEWAY_OIDC_REDIRECT_URI` | *optional* | Callback URL |

## Tool cache

| Variable | Default | Purpose |
| --- | --- | --- |
| `GATEWAY_TOOL_CACHE_TTL_SECONDS` | `3600` | Cache TTL (0 disables) |
| `GATEWAY_TOOL_CACHE_MAX_ENTRIES` | `10000` | Cache size bound |

## Tool exposure / dynamic search

| Variable | Default | Purpose |
| --- | --- | --- |
| `GATEWAY_TOOL_EXPOSURE_MODE` | `full` | `full` or `search` |
| `GATEWAY_TOOL_SEARCH_STRATEGY` | `bm25` | `bm25` or `regex` |
| `GATEWAY_TOOL_SEARCH_MAX_RESULTS` | `5` | Max tools per search |
| `GATEWAY_TOOL_SEARCH_MIN_TOOLS` | `0` | Min tools to engage search (0 = always) |
| `GATEWAY_TOOL_SEARCH_ALWAYS_VISIBLE` | `""` | Comma-separated pinned tool names |
| `GATEWAY_TOOL_SEARCH_RESULT_FORMAT` | `json` | `json` or `markdown` |

## MCP lifecycle

| Variable | Default | Purpose |
| --- | --- | --- |
| `GATEWAY_MCP_HEARTBEAT_INTERVAL_SECONDS` | `15` | Watchdog interval (0 disables) |
| `GATEWAY_MCP_HEARTBEAT_TIMEOUT_SECONDS` | `5` | Watchdog timeout |
| `GATEWAY_MCP_HTTP_ADDRESS_MODE` | `auto` | `auto` / `network` / `published` |
| `GATEWAY_MCP_ENV_DELIVERY` | `auto` | `auto` / `env_file` / `argv` |
| `GATEWAY_MCP_GATEWAY_NETWORK` | `mcp-gateway-net` | Shared Docker network for HTTP MCPs |
| `GATEWAY_MCP_HTTP_CONNECT_TIMEOUT_SECONDS` | `60` | HTTP MCP startup probe timeout |
| `GATEWAY_MCP_HTTP_PROBE_INTERVAL_SECONDS` | `0.5` | HTTP MCP probe interval |
| `GATEWAY_MCP_HTTP_REQUEST_TIMEOUT_SECONDS` | `30` | Outbound HTTP MCP request timeout |
| `GATEWAY_MCP_HTTP_SSE_READ_TIMEOUT_SECONDS` | `300` | SSE read timeout |

## Docker

| Variable | Default | Purpose |
| --- | --- | --- |
| `GATEWAY_DOCKER_SOCKET` | `/var/run/docker.sock` | Docker endpoint (Windows: `npipe:////./pipe/docker_engine`) |
| `GATEWAY_DOCKER_DEFAULT_PULL_POLICY` | `missing` | `missing` / `always` / `never` |
| `GATEWAY_DOCKER_DEFAULT_NETWORK` | `bridge` | `none` / `bridge` / `host` |
| `GATEWAY_COMPOSE_PROJECT` | *optional* | Label spawned containers into this compose project |

## Container resource limits

| Variable | Default | Purpose |
| --- | --- | --- |
| `GATEWAY_MCP_MEMORY_LIMIT_MB` | `512` | Per-MCP memory limit (MB) |
| `GATEWAY_MCP_CPUS_LIMIT` | `1.0` | Per-MCP CPU limit |
| `GATEWAY_MCP_PIDS_LIMIT` | `256` | Per-MCP PID limit |

Set to `0` to disable (not recommended for production).

## Frontend

| Variable | Default | Purpose |
| --- | --- | --- |
| `GATEWAY_FRONTEND_MODE` | `auto` | `auto` / `dist` / `vite` |
| `GATEWAY_VITE_DEV_URL` | `http://localhost:5173` | Dev frontend target |
| `GATEWAY_WEB_DIST_DIR` | `web/dist` | Built frontend directory |

## Security

| Variable | Default | Purpose |
| --- | --- | --- |
| `GATEWAY_MAX_REQUEST_SIZE_MB` | `50` | Max request body size |
| `GATEWAY_ALLOWED_ORIGINS` | `["http://localhost:5173", ...]` | Allowed `Origin` headers (JSON array) |
| `GATEWAY_ALLOWED_HOSTS` | `["localhost", "127.0.0.1", ...]` | Allowed `Host` headers (JSON array) |
| `GATEWAY_TRUSTED_PROXIES` | `""` | Comma-separated CIDRs for `X-Forwarded-For` |
| `GATEWAY_WEBHOOK_SECRET` | `""` | HMAC key for outbound HITL webhooks |
| `GATEWAY_APPROVAL_SECRET` | *generated* | HMAC key for HITL approve/reject links |

### Login rate limiting

`POST /api/auth/login` and `POST /api/admin/bootstrap` are limited to **5 requests
per 60 seconds per client IP**. The limiter is in-process, so the effective limit
is multiplied by the number of gateway replicas. When running more than one
replica, terminate TLS and enforce a shared rate limit at the load balancer or
reverse proxy (for example nginx `limit_req` or your ingress controller).

## Trusted CAs

| Variable | Default | Purpose |
| --- | --- | --- |
| `GATEWAY_CA_BUNDLE_PATH` | *temp file* | Host PEM bundle path (bare metal) |
| `GATEWAY_CA_BUNDLE_VOLUME` | *optional* | Named Docker volume (containerized) |

## HITL (Human-in-the-Loop)

| Variable | Default | Purpose |
| --- | --- | --- |
| `GATEWAY_HITL_TIMEOUT_SECONDS` | `300` | Approval waiting timeout (5 min) |

Approvers may be served by any replica. Decisions are broadcast over Postgres
`NOTIFY`; a 1-second fallback poll still runs, so no extra configuration is
needed for multi-replica deployments.

## Container runtime

| Variable | Default | Purpose |
| --- | --- | --- |
| `GATEWAY_CONTAINER_RUNTIME` | `auto` | `docker`, `podman`, or `auto` (probe Docker first, then Podman) |

The runtime abstraction lives in `src/mcp_gateway/mcps/runtime/`; the Docker
and Podman backends share one `ContainerRuntime` protocol, so every other
setting in this reference applies to both.

## Observability

| Variable | Default | Purpose |
| --- | --- | --- |
| `GATEWAY_OTEL_EXPORTER_OTLP_ENDPOINT` | `""` | OTLP collector URL; empty keeps the console exporter |
| `GATEWAY_OTEL_EXPORTER_OTLP_PROTOCOL` | `grpc` | `grpc` or `http` |
| `GATEWAY_ENVIRONMENT` | `development` | `deployment.environment` resource attribute |

Prometheus metrics are always served at `/metrics` — see
[Observability](observability.md).

## Local overrides

On Windows set `GATEWAY_DOCKER_SOCKET=npipe:////./pipe/docker_engine`.
Check that a config loads with
`uv run python -c "from mcp_gateway.config import settings; print(settings.model_dump())"`.