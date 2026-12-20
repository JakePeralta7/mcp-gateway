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
   generated API keys (`mcpk_...`, `agent_auth_mode=api_key`) or with OIDC JWTs
   (`agent_auth_mode=oauth2`). Choose the mode in the first-run wizard or
   **Settings**. Unsupported HTTP methods are rejected here, not leaked to the frontend.
- **RBAC** — workspaces contain MCPs, roles, and agents. Roles grant a set of
  `(mcp_id, tool_name)` permissions; `tools/list` is filtered per agent and
  `tools/call` is enforced server-side.
- **MCP lifecycle** — the manager launches catalog servers in containers,
  supervises them, and recovers from failures:
  - explicit reconnect endpoint (`POST /api/admin/mcps/{id}/reconnect`),
  - automatic reconnect when config changes,
  - a heartbeat watchdog that detects crashed servers and retries with backoff.
- **Tool cache** — read-only (`readOnlyHint`) tool results are cached (TTL, bounded),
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
cp .env.example .env
uv run python -m mcp_gateway.bootstrap --generate   # paste into MCP_GATEWAY_MASTER_KEY in .env
docker compose up -d --build        # gateway + Postgres + ClickHouse
docker compose logs -f app
```

The gateway has exactly two bootstrap environment variables:
`MCP_GATEWAY_DATABASE_URL` (PostgreSQL DSN including the database password;
compose assembles it from `POSTGRES_USER`/`POSTGRES_PASSWORD`/`POSTGRES_DB`)
and `MCP_GATEWAY_MASTER_KEY` (base64 32-byte key encrypting secrets; compose
requires it from host env via fail-fast interpolation). There is no
`bootstrap.toml` file. Every other setting is configured in the UI.

The admin UI is served at <http://localhost:8001> (compose maps host `8001` to
the container's `8000`); the first-run wizard creates the admin account, saves
core settings in Postgres, and marks setup complete. Then add MCPs from the
catalog, create roles and agents, and point agents at
`http://<host>:8001/mcp/{agent_guid}`. Running bare metal (uvicorn) the UI is on
`http://127.0.0.1:8000` instead.

## Documentation

Project documentation lives in `docs/content/` as Markdown, organized in
section folders (e.g., `getting-started/`, `architecture/`, `operations/`). The
web app imports it with Vite and renders it at `/docs`, inside the admin UI when
signed in and in a public shell otherwise. There is no separate docs container
or build step: editing docs means rebuilding the frontend (`pnpm build`, or
`docker compose up -d --build app`).

Add new pages by creating `docs/content/<section>/<page>.md` with frontmatter
(`title`, `section`, unique `order`) — that is all. The sidebar nav
(`web/src/docs/nav.ts`) is generated from the frontmatter; do not hand-edit it.
Link between pages with relative `*.md` paths; the renderer maps them to app
routes.

### Development

```bash
uv sync                        # install deps (incl. dev group)
uv run uvicorn mcp_gateway.main:app --reload --port 8000
cd web && pnpm install && pnpm dev     # frontend dev server on :5173
```

For local Docker access the gateway needs the Docker socket (`docker_socket`
setting in **Settings**); on Windows this typically requires Docker Desktop with
the named pipe (`npipe:////./pipe/docker_engine`). Docker's own `DOCKER_HOST`
environment variable still selects the daemon for the CLI.

## Configuration

Runtime configuration is stored in Postgres (`app_config` and `app_secrets`)
and edited in the admin UI under **Settings**. No environment source is read
for application settings at runtime (not even a private prefix), and there is
no env-based fallback. One seed-once exception: when the database is first
created, legacy `GATEWAY_*` values are imported into Postgres once (the shipped
Docker image sets a few); afterwards the database rows are authoritative and
the variables are ignored. The only out-of-band inputs are:

| Input | Purpose |
| --- | --- |
| `MCP_GATEWAY_DATABASE_URL` | Required PostgreSQL DSN including the DB password |
| `MCP_GATEWAY_MASTER_KEY` | Required base64 32-byte master key for envelope-encrypted secrets |
| `DOCKER_HOST` | Docker daemon for the container runtime (deployment wiring) |
| `COMPOSE_PROJECT_NAME` | Docker Compose project label for spawned MCP containers |

Missing or invalid bootstrap variables fail fast with names-only errors (never
the DSN, password, or key). Generate a key with
`uv run python -m mcp_gateway.bootstrap --generate`; rotate it by setting the
new key in `MCP_GATEWAY_NEW_MASTER_KEY` alongside
`MCP_GATEWAY_MASTER_KEY` and running
`uv run python -m mcp_gateway.bootstrap --rewrap` (keys are never accepted
as command-line arguments). Migrating from an old `bootstrap.toml`: move its
`database_url` and `master_key` values into the two variables above and
remove the file; the same master-key bytes keep existing encrypted secrets
readable.

Typed keys, sections, defaults, validation, and `restart_required` flags live in
`src/mcp_gateway/config_registry.py`. Values are validated before commit,
audited, and hot-reloaded across replicas via Postgres `LISTEN/NOTIFY` unless
marked restart-required. Secrets are write-only: the API returns only a masked
hint, and rotation is audited.

See [Configuration reference](docs/content/operations/configuration.md) for the
full key list.

## MCP catalog

Catalog entries are stored in Postgres and managed through `/api/admin/mcp-catalog`;
the UI lists available MCPs under **MCPs → Catalog** for adding to a workspace.
The YAML files in
`src/mcp_gateway/mcps/catalog_data/` (e.g. `memory`, `playwright`, `github`,
`forgejo`, `s3`, `poznote`, `duckduckgo`, `searxng`, `huggingface`, `fetch`, `sequential-thinking`,
`time`, `youtube-transcript`, `truenas`, `everything`, `clickhouse`) seed a fresh database
once. Afterwards the DB is authoritative; deletions are tombstoned so seeded
entries stay deleted.

An entry defines the container image, command, env declarations, transport, and
default tool annotations. New MCPs are created from the catalog via the admin UI
or API. Changes hot-reload across replicas and apply to MCPs on the next
reconcile; no restart is needed.

Catalog images float on `:latest` by design; upstream drift is tracked out of
band rather than pinned. Pin an exact tag or digest in a catalog entry when
reproducibility is required — note the default pull policy (`missing`) never
re-pulls an existing `:latest`.

## Database & migrations

The schema is owned by the ORM (`mcp_gateway.db.models`) and materialised through
Alembic: the app runs `alembic upgrade head` at startup (serialised by a Postgres
advisory lock). `0001_initial_schema` is the sole baseline and builds the whole
database from empty; later model changes add new revisions. Add a revision for
every model change so deployments auto-migrate on boot:

```bash
uv run alembic revision --autogenerate -m "describe change"
```

`uv run alembic upgrade head` still works manually; export
`MCP_GATEWAY_DATABASE_URL` (and a valid `MCP_GATEWAY_MASTER_KEY`) pointing at
the target database first.

## Python client

`clients/python` is the standalone Python client for the public API:
distribution `mcp-gateway-client`, import `mcp_gateway_client`, Python >= 3.14,
httpx + pydantic. It is an independent uv project (own `uv.lock`, not a
workspace member) whose wire models are generated from the committed public
contract `api/openapi-v1.json`; it never imports server code and talks to the
gateway over `/api/v1` with a bearer API token (`mcpapi_...`) only.

```bash
cd clients/python
uv sync --group dev
uv run pytest -q
uv run python scripts/check_openapi_contract.py
```

See `clients/python/README.md` for the quickstart and coverage table, and
`clients/python/AGENTS.md` for the project conventions. Releases are tag-gated
(`mcp-gateway-client-v<version>`) and operator-approved; nothing is on PyPI
until that workflow runs.

## Tests

```bash
uv run pytest
```

Tests use a dedicated Postgres database
(`GATEWAY_TEST_DATABASE_URL`, default `postgresql+asyncpg://gateway:gateway@127.0.0.1:5433/gateway_test`)
and a dedicated ClickHouse database (`GATEWAY_TEST_CLICKHOUSE_URL`, default
`http://127.0.0.1:8123`, database `gateway_test`), and run the **real Docker
container runtime**, so they need a running Docker daemon plus Postgres and
ClickHouse up (`docker compose up -d db clickhouse`). The suite sets the
bootstrap env variables (test DSN + fixed key) and seeds DB config directly,
so other local env vars cannot change test behavior. The schema is dropped and recreated per test
(`tests/e2e/conftest.py`, which also re-creates the Postgres enum types and
truncates the ClickHouse audit table). Lint with `uv run ruff check .`.
