# AGENTS.md

## Project
FastAPI proxy between AI agents and downstream MCP tools (RBAC, audit, tool cache, admin UI).
- Backend: `src/mcp_gateway/` (Python 3.11+, uv). Frontend: `web/` (React 19, Vite, pnpm).
- Backend is the single entry point. Dev: `http://127.0.0.1:8000` (uvicorn). Docker:
  `http://localhost:8001` — compose maps host `8001`→container `8000`. In dev it
  reverse-proxies everything except `/api`, `/mcp`, `/healthz`, `/metrics` to Vite (`:5173`).

## Commands
- deps: `uv sync`
- backend dev: `uv run uvicorn mcp_gateway.main:app --reload --port 8000`
- lint: `uv run ruff check .`
- tests: `uv run pytest` (needs Postgres, ClickHouse **and** Docker — see Tests)
- single test: `uv run pytest tests/e2e/test_mcp_endpoint.py::test_initialize_and_tools_list`
- migration: `uv run alembic revision --autogenerate -m "describe change"`
- frontend (in `web/`): `pnpm install`, `pnpm dev` (:5173), `pnpm typecheck`,
  `pnpm check:icons`, `pnpm build` → `web/dist`
- full stack: `docker compose up -d --build` (UI on host :8001)

## Tests
- Tests run the **real `DockerContainerRuntime`** and need a running Docker daemon plus Postgres
  and ClickHouse (`testpaths = tests/e2e`, marker `e2e`). There is no fake runtime.
- Test DB DSN: `GATEWAY_TEST_DATABASE_URL`, default
  `postgresql+asyncpg://gateway:gateway@127.0.0.1:5433/gateway_test`. Start it with
  `docker compose up -d db` (host :5433; init SQL creates `gateway_test`).
- Test ClickHouse: `GATEWAY_TEST_CLICKHOUSE_URL`, default `http://127.0.0.1:8123`, database
  `gateway_test` (conftest truncates `audit_logs` per test). Start it with
  `docker compose up -d clickhouse`.
- `conftest.py` force-sets `GATEWAY_FRONTEND_MODE=dist`, `GATEWAY_AGENT_AUTH_MODE=api_key`
  (so a dev `.env` can't leak oauth2 in) and a 1s heartbeat. Per test it drops/recreates Postgres
  enum types **derived from ORM metadata** (models use `create_type=False`), `create_all`s and
  stamps the current Alembic head. New enums need no fixture edit.
- The autouse reset applies to every `tests/e2e/` file, including config-validation tests.
  `tests/e2e/test_migrations.py` separately checks empty→head + `compare_metadata` drift; keep
  migrations in sync with the models.
- `pyproject.toml` sets `asyncio_mode = auto`.

## Architecture & gotchas
- Agent endpoint is **`/mcp/{agent_guid}`** (Streamable HTTP); the GUID is in the path and the
  middleware looks the agent up by it. Bare `/mcp` is not a route — it falls through to the
  frontend catch-all. Registered as a Starlette `Route` inserted at index 0; frontend catch-all last.
- Flow: `/mcp/{guid}` → transport/session → gatekeeper (RBAC + cache) → manager (lifecycle/watchdog)
  → container runtime → one container per MCP.
- **Container runtime abstraction** lives in `mcps/runtime/` (`ContainerRuntime` protocol; `Docker`
  and `Podman` backends share it; `GATEWAY_CONTAINER_RUNTIME=docker|podman|auto`). Import from
  `mcps.runtime`; the old `mcps/container.py` shim has been removed.
- Audit logs live in **ClickHouse only** (`audit/` pkg; `record_audit()` writes once — no Postgres
  table, no dual-write; no Alembic revision creates one). Fail-open:
  every op is `asyncio.wait_for`-bounded (5s) because clickhouse-connect's client init isn't lazy,
  its retry loop stacks connection timeouts, and aiohttp sock timeouts don't bound DNS; failed rows
  spool to JSONL on the `audit_spool` volume and a 30s relay drains them on recovery. The app boots
  degraded while ClickHouse is down (compose dep `service_started`, not `service_healthy`) and the
  viewer answers 503. No TTL — rows are retained forever. Knobs: `GATEWAY_CLICKHOUSE_URL`,
  `GATEWAY_CLICKHOUSE_DATABASE`, `GATEWAY_AUDIT_SPOOL_DIR`.
- Agents see namespaced tool names `{ws_slug}__{mcp_slug}__{tool_name}`; names from `mcp_slug()` in
  `mcps/handle.py`: container `mcp-gw-{ws}-{mcp}`, data volume `-data` suffix.
- Tool cache only caches tools carrying `readOnlyHint`/`idempotentHint`.
- Tool **search** mode (`GATEWAY_TOOL_EXPOSURE_MODE=search`, or per-agent `Agent.tool_exposure_mode`)
  advertises only the synthetic `gateway__search_tools`/`gateway__call_tool` meta-tools; real
  namespaced tools stay callable and are discovered on demand (`proxy/tool_search.py`). Ranking reuses
  FastMCP private search primitives, so `fastmcp` is pinned `>=3.4,<4`.
- `transport: http` MCPs run their server in-container and the gateway dials them as an MCP client.
  Addressing: `GATEWAY_MCP_HTTP_ADDRESS_MODE` (auto|network|published); env delivered via a private
  0600 env-file by default (`GATEWAY_MCP_ENV_DELIVERY`). http entries join
  `GATEWAY_MCP_GATEWAY_NETWORK` (default `mcp-gateway-net`).
- Trusted CAs load from DB at startup; the bundle is shared with MCPs via named volume
  `mcp-gateway-ca` (`/etc/mcp-gateway`; `GATEWAY_CA_BUNDLE_VOLUME`, or `GATEWAY_CA_BUNDLE_PATH` bare-metal).
- DB schema owned by the ORM (`db/models.py`) and materialised through Alembic: the app runs
  `alembic upgrade head` at startup (`db/migrate.py`, serialised by a Postgres advisory lock).
  `0001_initial_schema` builds the DB from empty; `0002_groups_and_source_group` adds groups and
  workspace sharing. Schema changes go in the models + a new revision; `create_all` is test-only.
- Groups expand into `WorkspaceMember` rows tagged with `source_group_id` (`db/group_sync.py`);
  individual memberships (`NULL` source) take precedence. Use those helpers when changing group
  membership or workspace shares.
- Container limits on by default (`GATEWAY_MCP_MEMORY_LIMIT_MB`, `_CPUS_LIMIT`, `_PIDS_LIMIT`).
- `GATEWAY_*`/`UV_*`, `VIRTUAL_ENV`/`PYTHONHOME`/`PYTHONPATH`, and `.venv` PATH entries are scrubbed
  when spawning the docker CLI (`mcps/env_scrub.py`) so secrets/venv never reach MCP containers.
- All config is `GATEWAY_*` env vars (pydantic-settings, optional `.env`; see `config.py`).
  `Settings` validates values at import (auth/OIDC, tool search, frontend mode, runtime, pull
  policy): bad values fail startup, unknown `GATEWAY_*` names are silently ignored. Windows local
  Docker: `GATEWAY_DOCKER_SOCKET=npipe:////./pipe/docker_engine`.
- Shipped compose never mounts the raw Docker socket into the app: a `socket-proxy` service
  (`tecnativa/docker-socket-proxy`) is the sole holder, kept off `mcp-gateway-net` and allow-listing
  only the CONTAINERS/IMAGES/NETWORKS/VOLUMES/INFO API sections (plus POST/DELETE methods). The
  gateway reaches it via `DOCKER_HOST=tcp://socket-proxy:2375` (`GATEWAY_DOCKER_SOCKET` mirrors it).
  Local sockets (`unix://`/`npipe://`) still work bare-metal; `preflight` skips the on-disk check
  for `tcp://`/`http(s)://` endpoints.
- Security middleware: request-size limit (`GATEWAY_MAX_REQUEST_SIZE_MB`) and rate limit on
  `/api/auth/login` + `/api/admin/bootstrap` (5/60s).

## Observability & HA
- Prometheus metrics (`metrics.py`) are always served at `/metrics` (no auth). HTTP metrics use a raw
  ASGI middleware (`middleware/metrics.py`) so the `/mcp/{guid}` streams are untouched, label
  `endpoint` with the route template, and exclude `/metrics`/static.
- OpenTelemetry (`telemetry.py`) auto-instruments FastAPI/SQLAlchemy/HTTPX/asyncio/logging and exports
  OTLP when `GATEWAY_OTEL_EXPORTER_OTLP_ENDPOINT` is set (console exporter otherwise). Protocol is
  `GATEWAY_OTEL_EXPORTER_OTLP_PROTOCOL` (grpc|http); resource env is `GATEWAY_ENVIRONMENT`. These are
  real `Settings` fields now — never read the raw env in telemetry code.
- Audit writer is multi-replica safe: every replica inserts; only the Postgres advisory-lock leader
  drains the JSONL spool (`audit/clickhouse.py`). HTTP metrics can be scraped per replica.
- HITL approvals scale across replicas via Postgres `LISTEN/NOTIFY` on `mcp_gateway_approvals`
  (`proxy/approval_notifier.py`); waiters subscribe to an `asyncio.Event` with a 1s fallback poll, and
  the decision endpoints `pg_notify` before commit plus wake local waiters directly.
- Admin audit query API (`api/audit_log.py`): `GET /api/admin/audit/columns` + `POST
  /api/admin/audit/query`. Ad-hoc SQL is admin-only, a single read-only SELECT/WITH, restricted to
  `audit_logs` (table whitelist + function denylist) and auto-capped at 1000 rows.

## Agent auth
- `GATEWAY_AGENT_AUTH_MODE`: `api_key` (default; keys `mcpk_...`) or `oauth2` (OIDC JWT; agent
  `auth_type=oidc`; JWT `preferred_username` must equal the owner's username). Shipped compose uses `oauth2`.
- OAuth2 also serves RFC 9728 protected-resource metadata; when `oidc_client_id` is set the gateway acts
  as an **AS facade** intercepting DCR/authorize/token (avoids per-connection Keycloak clients).

## MCP catalog
- `src/mcp_gateway/mcps/catalog_data/*.yaml`, loaded at import (restart to reload); wheel packages the
  YAMLs (hatch config).
- Rules: `key` must equal the filename stem; unknown keys rejected (`extra="forbid"`); a `secret` env var
  may not declare a `default`; `transport: http` requires `container_port`.
- Fields: `image`, `command`, `env[{name,description,required,default,secret}]`, `persistent`+`data_path`,
  `tool_annotations`, `transport`, `container_port`, `path`, `publish`, `network`, `headers`.
- Invalid files are logged and skipped (one bad entry can't stop startup).
- Images float on `:latest` by design. Upstream drift is accepted and tracked out of band
  (Poznote `has_update` check + post-bump re-verify), not by pinning.
  `GATEWAY_DOCKER_DEFAULT_PULL_POLICY` defaults to `missing`, so an existing `:latest` is never
  re-pulled — bump by removing the local image or changing the pull policy. Pin an exact tag/digest
  per YAML entry where reproducibility matters.

## Docs
- Project documentation is plain Markdown under `docs/content/`, organized in section folders
  (`getting-started/`, `architecture/`, `operations/`, `security/`, `mcp-catalog/`, `development/`).
  Vite globs `docs/content/**/*.md` (in `web/src/docs/content.ts`) and renders at `/docs` — inside
  the admin shell when signed in, in a public shell otherwise. No separate docs container or build;
  a docs change needs a web rebuild (`pnpm build` / `docker compose up -d --build app`).
- Add new pages to `web/src/docs/nav.ts` (page order, titles, and `section` for sidebar grouping);
  dev warns about unlisted or stale slugs. `section/index.md` is the section landing page at
  `/docs/section`. Relative `*.md` links are
  resolved against the current page's directory by `web/src/docs/markdown.tsx`; MkDocs-only syntax
  (admonitions, tabs) is not supported, but GFM tables/task lists and code highlighting are.
- The docs live at the repo-root `docs/content/`; the Docker frontend stage copies it to
  `/build/docs/content` so the relative Vite glob still resolves.
- **Keep `docs/content/` current in the same change as the code it documents** — stale docs = stale
  decisions. Never put real tokens in docs; use placeholders (`<catalog env>`, `<data volume token>`).
  Everything under `docs/content/` ships in the public web bundle.

## Conventions
- Ruff: line-length 100, target py311, rules `E,F,I,UP,B` (`B008` ignored). Modules use
  `from __future__ import annotations`.
- Frontend: strict TS (+ `noUnusedLocals`/`noUnusedParameters`); Tailwind + Radix UI + TanStack
  Router/Query; shared UI in `web/src/components/ui`.
- OIDC issuer/secret are interpolated from `.env` in `docker-compose.yml` (documented in
  `.env.example`); `.env` is git-ignored. Never commit real values or add new secrets.
