# mcp-gateway

Centralized proxy between AI agents and downstream MCP tools with RBAC, audit,
and an admin UI.

Agents connect to a per-agent Streamable HTTP endpoint (`/mcp/{agent_guid}`) and
are granted fine-grained access to tools served by MCP servers the gateway supervises.
Admins manage workspaces, MCPs, roles, agents, and audit logs through a web UI
(`web/`) backed by the admin API.

## Architecture

```
                       ┌─────────────────────────────────────────────┐
  agents (MCP client)  │              mcp-gateway                    │
  ── Bearer key ──────►│  /mcp/{agent_guid}  Streamable HTTP         │
                       │   └─ session/transport layer                │
                       │       └─ gatekeeper (RBAC + tool cache)     │
                       │           └─ manager (lifecycle, watchdog)  │
                       │               └─ container runtime          │
                       │                   └─ MCP servers (docker)   │
                       ├─────────────────────────────────────────────┤
  admins (browser) ───►│  /api/admin/*  session-cookie auth          │
  readers (browser) ──►│  /docs         in-app documentation         │
                       └─────────────────────────────────────────────┘
```

- **Agent-facing MCP endpoint** — one Streamable HTTP endpoint per agent at
  `/mcp/{agent_guid}`; the GUID identifies the agent and is looked up by the
   transport to authenticate the request. Agents authenticate either with
   generated API keys (`mcpk_...`, `GATEWAY_AGENT_AUTH_MODE=api_key`) or with
   OIDC JWTs (`GATEWAY_AGENT_AUTH_MODE=oauth2`, the shipped compose default).
   Unsupported HTTP methods are rejected here, not leaked to the frontend.
- **RBAC** — workspaces contain MCPs, roles, and agents. Roles grant a set of
  `(mcp_id, tool_name)` permissions; `tools/list` is filtered per agent and
  `tools/call` is enforced server-side.
- **MCP lifecycle** — the manager launches catalog servers in containers,
  supervises them, and recovers from failures:
  - explicit reconnect endpoint (`POST /api/admin/mcps/{id}/reconnect`),
  - automatic reconnect when config changes,
  - a heartbeat watchdog that detects crashed servers and retries with backoff.
- **Tool cache** — read-only/idempotent tool results are cached (TTL, bounded),
  returning deep copies so cached objects can't be mutated by callers.
- **Audit** — every admin action and tool call is recorded to ClickHouse
  (`/api/admin/audit`). Storage is fail-open: if ClickHouse is down, rows are
  buffered to disk and replayed on recovery, and the viewer returns `503`
  instead of hanging.
- **Observability** — Prometheus metrics at `/metrics` (tool calls, cache hit/miss,
  MCP connection phases and status, audit spool depth, HITL waits, HTTP latency)
  and OpenTelemetry traces exported over OTLP when configured.
- **Frontend** — Vite SPA in `web/`. Production serves `web/dist`; development
  proxies to the Vite dev server. Missing dist returns `503`, not a phantom 200.
  The docs pages are Markdown in `docs/content/`, bundled into the SPA and
  rendered at `/docs` (public; embedded in the admin shell when signed in).

## Quick start

```bash
docker compose up -d --build        # gateway + Postgres + ClickHouse
docker compose logs -f app
```

The admin UI is served at <http://localhost:8001> (compose maps host `8001` to
the container's `8000`); on first login it prompts to create the admin user
(bootstrap). Then add MCPs from the catalog, create roles and agents, and point
agents at `http://<host>:8001/mcp/{agent_guid}`. Running bare metal (uvicorn)
the UI is on `http://127.0.0.1:8000` instead.

## Documentation

Project documentation lives in `docs/content/` as Markdown, organized in
section folders (e.g., `getting-started/`, `architecture/`, `operations/`). The
web app imports it with Vite and renders it at `/docs`, inside the admin UI when
signed in and in a public shell otherwise. There is no separate docs container
or build step: editing docs means rebuilding the frontend (`pnpm build`, or
`docker compose up -d --build app`).

Add new pages by creating `docs/content/<section>/<page>.md` and listing the
page in `web/src/docs/nav.ts` (which controls order, titles, and sidebar
grouping). Link between pages with relative `*.md` paths; the renderer maps
them to app routes.

### Development

```bash
uv sync                        # install deps (incl. dev group)
uv run uvicorn mcp_gateway.main:app --reload --port 8000
cd web && pnpm install && pnpm dev     # frontend dev server on :5173
```

For local Docker access the gateway needs the Docker socket
(`GATEWAY_DOCKER_SOCKET`); on Windows this typically requires Docker Desktop
with the named pipe (`npipe:////./pipe/docker_engine`).

## Configuration

All settings are read from environment variables prefixed with `GATEWAY_`
(see `src/mcp_gateway/config.py`):

| Variable | Default | Purpose |
| --- | --- | --- |
| `GATEWAY_DATABASE_URL` | `postgresql+asyncpg://gateway:gateway@db:5432/gateway` | Postgres DSN |
| `GATEWAY_CLICKHOUSE_URL` | `http://clickhouse:8123` | Audit-store ClickHouse HTTP endpoint |
| `GATEWAY_CLICKHOUSE_DATABASE` | `gateway` | ClickHouse database for audit logs |
| `GATEWAY_AUDIT_SPOOL_DIR` | *(platform temp dir)* | Fail-open audit spool directory |
| `GATEWAY_HOST` / `GATEWAY_PORT` | `127.0.0.1` / `8000` | HTTP bind address |
| `GATEWAY_SESSION_COOKIE_NAME` | `mcp_admin_session` | Admin session cookie |
| `GATEWAY_SESSION_TTL_HOURS` | `12` | Admin session lifetime |
| `GATEWAY_AGENT_KEY_PREFIX` | `mcpk_` | Agent API key prefix |
| `GATEWAY_TOOL_CACHE_TTL_SECONDS` | `3600` | Tool cache TTL (0 disables) |
| `GATEWAY_TOOL_CACHE_MAX_ENTRIES` | `10000` | Tool cache size bound |
| `GATEWAY_MCP_HEARTBEAT_INTERVAL_SECONDS` | `15` | Crash-watchdog ping interval (0 disables) |
| `GATEWAY_MCP_HEARTBEAT_TIMEOUT_SECONDS` | `5` | Watchdog response timeout |
| `GATEWAY_DOCKER_SOCKET` | `/var/run/docker.sock` | Docker socket for container runtime |
| `GATEWAY_CONTAINER_RUNTIME` | `auto` | `docker` \| `podman` \| `auto` |
| `GATEWAY_DOCKER_DEFAULT_PULL_POLICY` | `missing` | `missing` \| `always` \| `never` |
| `GATEWAY_DOCKER_DEFAULT_NETWORK` | `bridge` | `none` \| `bridge` \| `host` |
| `GATEWAY_OTEL_EXPORTER_OTLP_ENDPOINT` | *(unset)* | OTLP collector URL for traces (unset = console) |
| `GATEWAY_OTEL_EXPORTER_OTLP_PROTOCOL` | `grpc` | `grpc` \| `http` |
| `GATEWAY_ENVIRONMENT` | `development` | `deployment.environment` resource attribute |
| `GATEWAY_FRONTEND_MODE` | `auto` | `auto` \| `dist` \| `vite` |
| `GATEWAY_VITE_DEV_URL` | `http://localhost:5173` | Dev frontend target |

## MCP catalog

Downstream servers are declared in `src/mcp_gateway/mcps/catalog_data/*.yaml`
(e.g. `memory`, `playwright`, `github`, `forgejo`, `s3`, `poznote`,
`duckduckgo`, `fetch`, `sequential-thinking`, `time`, `youtube-transcript`,
`truenas`, `everything`). A catalog
entry defines the container image, command, env, and default tool permissions.
New MCPs are created from the catalog via the admin UI or API.

Catalog images float on `:latest` by design; upstream drift is tracked out of
band rather than pinned. Pin an exact tag or digest in an entry's YAML when
reproducibility is required — note the default pull policy (`missing`) never
re-pulls an existing `:latest`.

## Database & migrations

The schema is owned by the ORM (`mcp_gateway.db.models`) and materialised through
Alembic: the app runs `alembic upgrade head` at startup (serialised by a Postgres
advisory lock). `0001_initial_schema` builds the database from empty;
`0002_groups_and_source_group` is the current head. Add a revision for every
model change so deployments auto-migrate on boot:

```bash
uv run alembic revision --autogenerate -m "describe change"
```

`uv run alembic upgrade head` still works manually (set `GATEWAY_DATABASE_URL`
to target a specific database).

## Tests

```bash
uv run pytest
```

Tests use a dedicated Postgres database
(`GATEWAY_TEST_DATABASE_URL`, default `postgresql+asyncpg://gateway:gateway@127.0.0.1:5433/gateway_test`)
and a dedicated ClickHouse database (`GATEWAY_TEST_CLICKHOUSE_URL`, default
`http://127.0.0.1:8123`, database `gateway_test`), and run the **real Docker
container runtime**, so they need a running Docker daemon plus Postgres and
ClickHouse up (`docker compose up -d db clickhouse`). The schema is dropped and
recreated per test (`tests/e2e/conftest.py`, which also re-creates the Postgres
enum types and truncates the ClickHouse audit table). Lint with `uv run ruff check .`.
