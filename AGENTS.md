# AGENTS.md

## Project
FastAPI proxy between AI agents and downstream MCP tools (RBAC, audit, tool cache, admin UI).
- Backend: `src/mcp_gateway/` (Python 3.14+, uv). Frontend: `web/` (React 19, Vite, pnpm).
- Backend is the single entry point. Dev: `http://127.0.0.1:8000` (uvicorn). Docker:
  `http://localhost:8001` — compose maps host `${MCP_GATEWAY_PORT:-8001}`→container `80`. In dev it
  reverse-proxies everything except `/api`, `/mcp`, `/healthz`, `/metrics` to Vite (`:5173`).

## Commands
- deps: `uv sync`
- backend dev: `uv run uvicorn mcp_gateway.main:app --reload --port 8000`
- lint: `uv run ruff check .`
- format check: `uv run ruff format --check .`
- typecheck (backend): `uv run mypy src` (Python 3.14)
- architecture checks: `uv run python scripts/check_architecture.py --all` (service-free)
- tests: `uv run pytest` (includes service-free `tests/static` plus e2e; e2e needs Postgres,
  ClickHouse **and** Docker — see Tests)
- service-free tests only: `uv run pytest tests/static -q`
- Pre-commit hooks are deliberately not used: CI runs Ruff check + format, mypy, `scripts/check_architecture.py --all`,
  and the service-free tests on every push/PR. Run those commands locally before committing.
- fast dependency-upgrade validation: use the reduced pytest command in `docs/content/development/testing.md` (full suite stays nightly/manual)
- single test: `uv run pytest tests/e2e/test_mcp_endpoint.py::test_initialize_and_tools_list`
- migration: `uv run alembic revision --autogenerate -m "describe change"`
- API snapshot: `uv run python scripts/export_openapi.py` (regenerate), `--check` (verify)
- python client (in `clients/python`, an independent uv project -- hub ADR
  0012/0022; not a workspace member): `uv sync --group dev`, `uv run ruff check .`,
  `uv run mypy src`, `uv run pytest -q`, `uv run python -m mcp_gateway_client.registry
  --check`, `uv run python scripts/check_openapi_contract.py`, `uv build --no-sources`
- admin MCP (in `mcp/gateway-admin-mcp`, another independent uv project -- hub ADR
  0022): `uv sync --group dev`, `uv run ruff check .`, `uv run mypy src`, `uv run
  pytest -q`, `uv build`
- frontend (in `web/`): `pnpm install`, `pnpm dev` (:5173), `pnpm typecheck`, `pnpm lint`, `pnpm format`, `pnpm test`,
  `pnpm check:api`, `pnpm check:docs`, `pnpm check:icons`,
  `pnpm check:icons:coverage`, `pnpm check:resources`, `pnpm check:routes`,
  `pnpm check:tokens`, `pnpm check:contrast`, `pnpm build` → `web/dist`
- full stack: `docker compose up -d --build` (UI on host :8001)

## Tests
- `tests/static/` runs without services and holds architecture/registry checks; CI runs it on
  every push/PR together with Ruff and `scripts/check_architecture.py`.
- E2E tests run the **real `DockerContainerRuntime`** and need a running Docker daemon plus
  Postgres and ClickHouse (`testpaths = tests/static, tests/e2e`, marker `e2e`). There is no fake
  runtime.
- Test DB DSN: `GATEWAY_TEST_DATABASE_URL`, default
  `postgresql+asyncpg://gateway:gateway@127.0.0.1:5433/gateway_test`. Start it with
  `docker compose up -d db` (host :5433; init SQL creates `gateway_test`).
- Test ClickHouse: `GATEWAY_TEST_CLICKHOUSE_URL`, default `http://127.0.0.1:8123`, database
  `gateway_test` (conftest truncates `audit_logs` per test). Start it with
  `docker compose up -d clickhouse`.
- `conftest.py` sets `MCP_GATEWAY_DATABASE_URL` (test DSN) and `MCP_GATEWAY_MASTER_KEY`
  (fixed test key) in the environment. No `GATEWAY_*` application env vars exist. It seeds DB
  config overrides (`frontend_mode=dist`, `agent_auth_mode=api_key`, 1s heartbeat, test audit
  store),
  drops/recreates Postgres enum types **derived from ORM metadata** (models use
  `create_type=False`), `create_all`s and stamps the current Alembic head. New enums need no
  fixture edit.
- The `fresh_db` reset fixture is **not** autouse: `client`/`app` depend on it transitively, and
  tests that use the DB without the app request it directly. Service-free tests live in
  `tests/static/` and never touch Postgres/ClickHouse/Docker.
  `tests/e2e/test_migrations.py` checks empty→head, `compare_metadata` drift, and `init_db`
  seeding from empty (there is a single baseline revision, so no mid-history upgrade path exists);
  `tests/e2e/test_ha_safety.py` covers leases, audit spool replay, and
  config/catalog `NOTIFY` convergence. Keep migrations in sync with the models.
- `pyproject.toml` sets `asyncio_mode = auto`.

## Architecture & gotchas
- Agent endpoint is **`/mcp/{agent_guid}`** (Streamable HTTP); the GUID is in the path and the
  middleware looks the agent up by it. Bare `/mcp` is not a route — it falls through to the
  frontend catch-all. Mounted via `app.mount` before any other application route
  registration (only FastAPI's own OpenAPI route precedes it; the lifespan
  asserts this); frontend catch-all last. `main.py` only
  orchestrates: `app_factory.py` builds the MCP sub-app/lifespan and starts catalog
  stores from `CATALOG_DOMAINS`, `http_routes.py` registers `/metrics` + OAuth routes,
  and the architecture checks ban direct route/middleware registration in `main.py`
  outside the single allow-listed MCP mount.
- Flow: `/mcp/{guid}` → transport/session → gatekeeper (RBAC + cache) → manager (lifecycle/watchdog)
  → container runtime → one container per MCP.
- Multi-replica: `mcp_runtime_leases` elects one owner per MCP (30s TTL, renewed every manager
  tick). Only the owner starts/stops containers or holds the process-local MCP session.
  Non-owner `/mcp/{guid}` requests get `503 mcp_runtime_owner_changed` with `Retry-After: 5` and
  `X-Gateway-Owner`; sticky routing is required for HA. Never tear down a runtime until another
  replica has taken the lease.
- **Container runtime abstraction** lives in `mcps/runtime/` (`ContainerRuntime` protocol; `Docker`
  and `Podman` backends share it; `container_runtime=docker|podman|auto` in Settings). Import from
  `mcps.runtime`; the old `mcps/container.py` shim has been removed.
- Audit logs live in **ClickHouse only** (`audit/` pkg; `record_audit()` writes once — no Postgres
  table, no dual-write; no Alembic revision creates one). Fail-open:
  every op is `asyncio.wait_for`-bounded (5s) because clickhouse-connect's client init isn't lazy,
  its retry loop stacks connection timeouts, and aiohttp sock timeouts don't bound DNS; failed rows
  spool to per-replica JSONL files on the `audit_spool` volume and a 30s relay drains them on
  recovery. The app boots degraded while ClickHouse is down (compose dep `service_started`, not
  `service_healthy`) and the
  viewer answers 503. Rows are retained 90 days by default (`audit_retention_days=90`; 0 = deliberate
  retain-forever opt-out, does not remove an existing TTL); `audit_arguments_mode=full` is the pinned
  D7 default (complete arguments, bounded by the 90-day retention; `keys_hash` stores keys + hash only).
  Existing deployments keep persisted values until an operator sets 90. Knobs
  (Settings): `clickhouse_url`, `clickhouse_database`, `audit_spool_dir`, `audit_spool_max_mb`
  (default 100 MiB per replica, 0 = unbounded opt-out; beyond the cap the oldest spooled rows are
  dropped, loud log + metric; the `.dead` quarantine file shares the same cap budget and is
  dropped first). Catalog revisions are trimmed to the promoted revision +
  `catalog_revision_retention` newest eligible revisions (default 5; 0 = keep all) on the catalog
  lifecycle path — see `mcps/catalog_store.py` and the persisted-adoption checklist in
  `docs/content/operations/database.md`.
  Operation facts live once in `audit/schema.py` (`DATASETS` / `EventSpec`, including viewer summary
  rules); `api/audit_log.py` renders from `summarize_audit_row()` and never branches on operation
  prefixes. `scripts/check_architecture.py --audit` checks operation/identity/summary completeness
  without services.
- Agents see namespaced tool names `{ws_slug}__{mcp_slug}__{tool_name}`; names from `mcp_slug()` in
  `mcps/handle.py`: container `mcp-gw-{ws}-{mcp}`, data volume `-data` suffix.
- Tool cache only caches tools carrying `readOnlyHint` (`idempotentHint` alone never enables caching).
- Tool **search** mode (`tool_exposure_mode=search` in Settings, or per-agent `Agent.tool_exposure_mode`)
  advertises only the synthetic `gateway__search_tools`/`gateway__call_tool` meta-tools; real
  namespaced tools stay callable and are discovered on demand (`proxy/tool_search.py`). Ranking reuses
  FastMCP private search primitives, so `fastmcp` is pinned `>=4.2.4,<5`.
- `transport: http` MCPs run their server in-container and the gateway dials them as an MCP client.
  Addressing: `mcp_http_address_mode` (auto|network|published); env delivered via a private
  0600 env-file by default (`mcp_env_delivery`). http entries join
  `mcp_gateway_network` (default `mcp-gateway-net`). stdio MCPs launch with `--network none`
  by default; catalog tiers are `none`, gateway (network name), `egress` (open NAT,
  app not attached), and `proxied` (internal network, egress only via the allowlisting
  `egress-proxy` Squid service — proxy env injected at launch, operator proxy vars
  overridden with a warning; allowlist in `docker/egress-proxy/squid.conf`), and legacy
  snapshot networks are clamped to `none` at launch argv construction.
- Trusted CAs load from DB at startup; the bundle is shared with MCPs via named volume
  `mcp-gateway-ca` (`/etc/mcp-gateway`; `ca_bundle_volume`, or `ca_bundle_path` bare-metal).
- DB schema owned by the ORM (`db/models.py`) and materialised through Alembic: the app runs
  `alembic upgrade head` at startup (`db/migrate.py`, serialised by a Postgres advisory lock).
  `0001_initial_schema` is the sole baseline and builds the entire DB from empty (tables plus the
  `authtype`/`mcpeventstatus`/`mcpeventphase`/`approvalstatus` enum types). Later model changes add
  new revisions; the released baseline is never edited. `create_all` is test-only.
- Groups expand into `WorkspaceMember` rows tagged with `source_group_id` (`db/group_sync.py`);
  individual memberships (`NULL` source) take precedence. Use those helpers when changing group
  membership or workspace shares.
- Container limits on by default (`mcp_memory_limit_mb`, `mcp_cpus_limit`, `mcp_pids_limit`).
- `GATEWAY_*`/`MCP_GATEWAY_INTERNAL_*`/`UV_*`, `MCP_GATEWAY_DATABASE_URL`/`MCP_GATEWAY_MASTER_KEY`/
  `MCP_GATEWAY_NEW_MASTER_KEY`, `VIRTUAL_ENV`/`PYTHONHOME`/`PYTHONPATH`, and `.venv` PATH entries
  are scrubbed when spawning the docker CLI (`mcps/env_scrub.py`) so secrets/venv never reach MCP
  containers.
- **Config source of truth is Postgres** (`app_config` + `app_secrets`), edited in **Settings** or
  the first-run wizard. The only bootstrap inputs are env vars: `MCP_GATEWAY_DATABASE_URL`
  (PostgreSQL DSN including password) and `MCP_GATEWAY_MASTER_KEY` (base64 32-byte key); no
  `bootstrap.toml`/`MCP_GATEWAY_BOOTSTRAP` is read. Missing/invalid values fail fast with
  names-only errors and secrets never appear in repr/errors/logs. No other environment source
  (including a private prefix), dotenv file, or secret file configures the app (test-only
  `GATEWAY_TEST_*`, Docker's own `DOCKER_HOST`, and `COMPOSE_PROJECT_NAME` are the exceptions).
  Windows local Docker: set `docker_socket=npipe:////./pipe/docker_engine` in Settings.
- `config_registry.py` owns types/seed defaults/single-field validation, UI labels and ordering,
  wizard groups/visibility, section labels, and restart flags; `validate_config_snapshot()` only
  applies those rules plus cross-field OAuth invariants. `STATIC_DEFAULTS` mirrors the `Settings`
  fields and is checked by `scripts/check_architecture.py --config`; every registry key must have a
  `Settings` field (only `database_url` is bootstrap-only) and every API entry is built from the
  spec. `ConfigStore` owns row-locked global revisions,
  encrypted secrets, desired vs effective snapshots, and
  `pg_notify('mcp_gateway_config', revision)` hot reload. Every mutation requires
  `expected_revision`; a stale revision is `409`. `create_app()` never connects to the database:
  the serving entrypoint (`mcp_gateway.main:app`) preloads the DB config snapshot on lifespan
  startup and only then constructs the app, so construction-bound consumers (OAuth routes/
  validator, proxy settings, runtime, telemetry, request size) see restart-required values on
  restart; direct `create_app()` callers get the same load from the app lifespan before serving.
- Application composition and security policy are declarative: `composition.py` owns router
  inclusion/order with `MCP_FIRST` and `FRONTEND_LAST` sentinels, `catalog_registry.py` names the
  two catalog domains, `middleware/registry.py` owns middleware priorities/rate limits/metrics
  exclusions, `auth/registry.py` owns agent identity strategies and OAuth route predicates, and
  `mcps/runtime/registry.py` owns Docker/Podman adapters. `main.py` must not include routers or add
  middleware directly. `--composition`, `--catalogs`, `--middleware`, and `--auth` fail on drift.
- Config/catalog listeners use `config_notifier.ResourceNotifier`: reconnecting LISTEN plus
  singleton-revision polling, exported as `gateway_notifier_healthy` and
  `gateway_notifier_reconnects_total`. `db/revisioned.py` is the source of truth for the three
  revisioned snapshots (config, MCP catalog, skill catalog): it owns the state model, NOTIFY
  channel, derived poller SQL, and row-locked revision helpers; all notifier instances and
  lifecycle loops derive from `REVISIONED_RESOURCES`. Catalog notifications trigger
  `manager.tick()` so existing MCPs reconcile immediately on a remote catalog change.
  `scripts/check_architecture.py --resources` fails on channel/poller drift, hardcoded revision
  SQL, or a notifier/reloader that is not in the registry.
- Shipped compose never mounts the raw Docker socket into the app: a `socket-proxy` service
  (`tecnativa/docker-socket-proxy`) is the sole holder, kept off `mcp-gateway-net` and allow-listing
  only the CONTAINERS/IMAGES/NETWORKS/VOLUMES/INFO API sections (plus POST/DELETE methods and
  `ATTACH=1` for stdio attach). The
  gateway reaches it via `DOCKER_HOST=tcp://socket-proxy:2375` (the `docker_socket` setting mirrors it).
  Local sockets (`unix://`/`npipe://`) still work bare-metal; `preflight` skips the on-disk check
  for `tcp://`/`http(s)://` endpoints.
- Security middleware: request-size limit (`max_request_size_mb`) and rate limit on
  `/api/auth/login` + `/api/admin/bootstrap` + `/oauth/register` + `/oauth/token`
  (5/60s). Auth limits and the per-agent tool quota (`agent_tool_calls_per_minute`,
  0 = unlimited) share Postgres fixed-window counters (`rate_limit_counters`,
  alembic `0002`; atomic upsert via `security/rate_limit.py`, opportunistic
  expiry cleanup on hit) — no per-process limiter state. Grant-cache changes
  broadcast on `mcp_gateway_policy_grants` NOTIFY (`proxy/rbac.py`
  `notify_grant_cache_invalidated` + `GrantCacheNotifier` LISTENer);
  `rbac_cache_ttl` (default 30s) is the backstop when NOTIFY is missed.
- Admin UI state/a11y: shared `DataTable`/`ResourceCard`/`StatCard` (from the
  `@jakeperalta7/ui-components` package via `@ui`) accept `error`/`onRetry`; `Field` auto-wires label/id/`aria-describedby`;
  list and stat surfaces distinguish loading, empty, error, and populated states; tables carry
  screen-reader captions.

## Observability & HA
- Prometheus metrics (`metrics.py`) are always served at `/metrics` (no auth). HTTP metrics use a raw
  ASGI middleware (`middleware/metrics.py`) so the `/mcp/{guid}` streams are untouched, label
  `endpoint` with the route template, and exclude `/metrics`/static.
- OpenTelemetry (`telemetry.py`) auto-instruments FastAPI/SQLAlchemy/HTTPX/asyncio/logging and exports
  OTLP when `otel_exporter_otlp_endpoint` is set in Settings (traces dropped when unset — there is
  deliberately no console exporter). Protocol
  is `otel_exporter_otlp_protocol` (grpc|http); resource label is `environment`. Never read raw env
  in telemetry code.
- Audit writer is multi-replica safe: every replica inserts into ClickHouse, owns a per-replica
  JSONL spool (`mcp_gateway_audit_spool-{REPLICA_ID}.jsonl`), and drains that file independently
  every 30s (no cluster-wide leader). Replay renames the active file to `.draining-<uuid>`,
  checkpoints rows, and recovers any leftover draining file at startup (`audit/clickhouse.py`).
  Replay is at-least-once, so inserts must stay idempotent. HTTP metrics can be scraped per replica.
- HITL approvals scale across replicas via Postgres `LISTEN/NOTIFY` on `mcp_gateway_approvals`
  (`proxy/approval_notifier.py`); waiters subscribe to an `asyncio.Event` with a 1s fallback poll, and
  the decision endpoints `pg_notify` before commit plus wake local waiters directly.
- Admin audit query API (`api/audit_log.py`): `GET /api/admin/audit/columns` + `POST
  /api/admin/audit/query`. Ad-hoc SQL is admin-only, a single read-only SELECT/WITH over unqualified
  `audit_logs` (table whitelist + function denylist); user LIMIT/OFFSET/comments are rejected and
  the query is always wrapped in an outer 1000-row cap. Audit rows retain full tool arguments by
  explicit decision, so ClickHouse must use least-privilege roles and restricted access.

## Agent auth
- `agent_auth_mode`: `api_key` (default; keys `mcpk_...`) or `oauth2` (OIDC JWT; agent
  `auth_type=oidc`). OIDC requires an enabled owner and binds to immutable `sub` via
  `Agent.oidc_subject` (then owner subject; `preferred_username` only as legacy fallback). Set it in
  the first-run wizard or Settings; shipped compose no longer hard-codes oauth2 via env.
- OAuth2 also serves RFC 9728 protected-resource metadata; when `oidc_client_id` is set the gateway acts
  as an **AS facade** intercepting DCR/authorize/token (avoids per-connection Keycloak clients). It
  accepts only the exact configured redirect URI (HTTPS or RFC 8252 loopback), requires code flow,
  `state` and PKCE S256, and rate-limits `/oauth/register` + `/oauth/token`.

## MCP catalog
- Shipped `src/mcp_gateway/mcps/catalog_data/*.yaml` seed a fresh DB once; wheel packages the YAMLs.
  Afterwards `mcp_catalog_entries` is authoritative and CRUD happens through `/api/admin/mcp-catalog`;
  the UI lists available MCPs under **MCPs → Catalog** for adding to a workspace. Deletes are
  tombstones, so seeded entries stay deleted.
- `mcps/catalog.py` holds the schema plus the in-process `CATALOG` snapshot; `mcps/catalog_store.py`
  owns validation, global revision/`409` conflicts, tombstones, and `pg_notify('mcp_gateway_catalog')`
  hot reload. The app lifespan starts the catalog stores (and preloads the catalog) before serving.
- Rules: API keys are 2–100 lowercase letters/digits/hyphens/underscores and immutable; unknown fields
  rejected (`extra="forbid"`; read-only GET metadata accepted and ignored); a `secret` env var may not
  declare a `default`; `transport: http` requires `container_port`; env names must be unique.
- Fields: `image`, `command`, `env[{name,description,required,default,secret}]`, `persistent`+`data_path`,
  `tool_annotations`, `transport`, `container_port`, `path`, `publish`, `network`, `headers`.
- Deleting a catalog key referenced by an MCP returns `409`. Env *values* live on the MCP, not in
  the catalog; `container_json` snapshots mask every env value (keys kept, values blank), secret or
  not.
- Invalid shipped files are logged and skipped (one bad entry can't stop startup).
- Images float on `:latest` by design. Upstream drift is accepted and tracked out of band
  (Poznote `has_update` check + post-bump re-verify), not by pinning.
  `docker_default_pull_policy` defaults to `missing`, so an existing `:latest` is never
  re-pulled — bump by removing the local image or changing the pull policy. Pin an exact tag/digest
  per catalog entry where reproducibility matters.

## Frontend registries
- `web/src/lib/routes.json` is the primary route, sidebar, and workspace-scope manifest.
  `web/src/router.tsx` keeps literal typed paths for link inference; `routes.ts` derives nav defs and
  workspace scope, and `pnpm check:routes` fails on orphan nav entries, missing route declarations,
  or dead workspace paths.
- `web/src/api/openapi.json` and `web/src/api/generated/operations.json` are generated by
  `scripts/export_openapi.py` from the composable routers, without services. `scripts/check_architecture.py --api`
  fails on snapshot drift; `web/src/api/api-surface.json` names operations intentionally outside the
  SPA (`backendOnly`, each with a reason) and `pnpm check:api` fails on ad-hoc `queryKey` literals,
  endpoint wrappers that resolve to no operation, or stale allowlist entries. All cache keys come
  from `web/src/api/query-keys.ts`.
- Simple CRUD pages use `web/src/components/ui/resource-manager.tsx` with a descriptor that owns only
  labels, columns, dialogs, and messages; Trusted CAs is the reference implementation. Pages that
  still own the legacy dialog/delete state must be listed with a reason in `web/src/resources.json`;
  `pnpm check:resources` fails on unregistered legacy pages or stale opt-outs.
- Icon registries in `web/src/lib/icons.ts` stay authoritative for names; `web/src/lib/mcp-icons.json`
  aliases shipped catalog keys to MCP icons. `pnpm check:icons` is the fast registry→file gate and
  `pnpm check:icons:coverage` adds unused-SVG, catalog-coverage, and alias-target checks.

## Docs
- Project documentation is plain Markdown under `docs/content/`, organized in section folders
  (`getting-started/`, `architecture/`, `operations/`, `security/`, `mcp-catalog/`, `development/`).
  Vite globs `docs/content/**/*.md` (in `web/src/docs/content.ts`) and renders at `/docs` — inside
  the admin shell when signed in, in a public shell otherwise. No separate docs container or build;
  a docs change needs a web rebuild (`pnpm build` / `docker compose up -d --build app`).
- Each page declares `title`, `section`, and a unique integer `order` in frontmatter;
  `web/src/docs/content.ts` and `nav.ts` derive slugs, sidebar groups, and the search index from the
  glob. `pnpm check:docs` fails on missing metadata or duplicate slugs/orders. `section/index.md` is
  the section landing page at `/docs/section`. Relative `*.md` links are
  resolved against the current page's directory by `web/src/docs/markdown.tsx`; MkDocs-only syntax
  (admonitions, tabs) is not supported, but GFM tables/task lists and code highlighting are.
- The docs live at the repo-root `docs/content/`; the Docker frontend stage copies it to
  `/build/docs/content` so the relative Vite glob still resolves.
- **Keep `docs/content/` current in the same change as the code it documents** — stale docs = stale
  decisions. Never put real tokens in docs; use placeholders (`<catalog env>`, `<data volume token>`).
  Everything under `docs/content/` ships in the public web bundle.

## Conventions
- Ruff: line-length 100, target py314, rules `E,F,I,UP,B` (`B008` ignored). Modules use
  `from __future__ import annotations`.
- Frontend: strict TS (+ `noUnusedLocals`/`noUnusedParameters`); Tailwind 4 CSS-first
  (`@tailwindcss/vite`; `index.css` imports the shared tokens/theme and declares `@source`);
  Radix UI + TanStack Router/Query. Shared UI primitives/layouts/tokens live in the
  `@jakeperalta7/ui-components` npm package (exact pin `2.0.0`, public
  registry, no install auth) and are imported via `@ui`; app-specific pieces stay in
  `web/src/components`. `vite.config.ts` aliases/dedupes React and shared peers so a
  stray second React instance cannot be loaded.
  `web/tsconfig.json` and `web/biome.json` extend the ui-components `tooling/` bases;
  because `biome.json` is strict JSON (no comments), its deviations from the base are
  recorded here: `quoteStyle: "double"` is retained (the base targets single quotes;
  adopting that is the separate reformat wave, not done here),
  `security.noDangerouslySetInnerHtml` stays `error`, and
  `correctness.noComponentHookFactories`/`useParseIntRadix` stay `warn`.
  The theme storage key stays the legacy `mcp-gateway:theme` (recorded exception:
  the shipped pre-paint script has no legacy-key fallback, so renaming would drop
  stored preferences; see `web/vite.config.ts`). `pnpm check:icons:canonical`
  additionally runs the shared ui-components icon check from the installed package; the
  local `check:icons` (registry plus `<Icon>` usage validation) and
  `check:icons:coverage` remain unchanged. The `web/icons` Git submodule is separate and
  stays a submodule.
- OIDC issuer/secret and all other app settings live in Postgres and are entered in the UI.
  Bootstrap is environment-only: `MCP_GATEWAY_DATABASE_URL` + `MCP_GATEWAY_MASTER_KEY`
  (generate with `python -m mcp_gateway.bootstrap --generate`; rotate with
  `MCP_GATEWAY_MASTER_KEY`/`MCP_GATEWAY_NEW_MASTER_KEY` + `--rewrap`, never argv keys).
  `.env` is git-ignored; `.env.example` holds generic placeholders only. `compose.yaml`
  assembles the DSN from Postgres env vars and fail-fasts on unset `MCP_GATEWAY_MASTER_KEY`;
  otherwise it offers no env-based runtime configuration fallback.

## Toolchain baseline and exceptions

The ecosystem baseline is recorded in the hub's `docs/toolchain-baseline.md`
(XAPP-09/EAB-8). This repo's pin ledger is `docs/toolchain.md`, enforced by
`tests/static/test_version_trains.py`; dependency updates use the Renovate
groups in `.github/renovate.json` (`python`, `node`, `pnpm`, `postgres`,
`uv`, `setup-node`, `github-actions`, `docker`, plus the repo-specific
`fastmcp + mcp` and `opentelemetry` groups).

Exceptions from the ecosystem baseline:

- `setup-uv action`: both backend jobs pin
  `v9.0.0@c771a70e6277c0a99b617c7a806ffedaca235ff9` instead of the canonical
  `v10.4.2@36300bab3f61b84e19f32b6bd26b7897f3c7e951`; retires when both jobs
  move (also tracked in `docs/toolchain.md`).
- `Python floor`: `requires-python = ">=3.14"` while CI and the image run
  3.15; the floor is a compatibility promise, not the runtime.

The exact Postgres patch tag and digest, Node patch tag and Python patch tag
are per-app pins inside the baseline majors; `docs/toolchain.md` records them.
