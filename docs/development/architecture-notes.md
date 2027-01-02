# Architecture and contributor notes

This document holds the detailed implementation notes for the mcp-gateway
application. The root `AGENTS.md` is the concise map and command reference;
user-facing documentation lives under `docs/content/`.

## Tests and architecture notes
- Suite health (hub ADR 0023): `docs/development/suite-health.md` +
  `docs/development/suite-health.json` record the baseline, runtime budget (enforced by a
  `tests/conftest.py` static-suite hook), slow lane, flake/quarantine owner+expiry rules,
  diff-coverage threshold, critical-module mutation floors (`[tool.mutmut]` in
  `pyproject.toml`), invariants register, contract-surface map and new-test gate; the
  service-free checks run via `scripts/check_suite_health.py --check` from
  `tests/static/test_suite_health.py`. Existing contract/architecture/CI-integrity gates are
  unchanged.
- `tests/static/` runs without services and holds architecture/registry checks; CI runs it on
  every push/PR together with Ruff and `scripts/check_architecture.py`. `tools/verify.py` keeps
  the gateway `COMMANDS` table and `GATEWAY_TEST_DATABASE_URL`/`compose.yaml` policy while the
  generic argv runner and throwaway PostgreSQL context come from exact-pinned
  `quoin-devtools` (`quoin_devtools.verify`). CI also runs a visible per-suite e2e gating matrix
  (`auth`, `security`, `rbac`, `hitl`, `ha`, `audit`, `catalog`) on push/PR/release with
  digest-pinned Postgres + ClickHouse service containers and the runner Docker daemon; its
  explicitly named steps are excluded from verify parity and pinned by
  `tests/static/test_ci_integrity.py`. The nightly schedule and manual dispatch run the full
  `tests/e2e` tree after pre-pulling catalog images.
- Version bookkeeping (`tools/bump_version.py`) keeps the gateway's three-source target map
  (PEP 440 `pyproject.toml` canonical plus SemVer `app/__init__.py` and `web/package.json`
  mirrors), strict plain-`X.Y.Z` explicit-version rule and CLI output/exit codes while generic
  target/check/bump/atomic-rollback helpers come from exact-pinned `quoin-devtools`
  (`quoin_devtools.versioning`); explicit versions are canonicalized with the shared PEP 440
  parser (`01.02.03` -> `1.2.3`) before comparison/display/writes, shared parity problems are
  printed before failing `check`/post-bump errors, and `--dry-run`/`bump(..., dry_run=True)`
  reports plans without writing. `.github/workflows/release.yml` pip-installs
  `quoin-devtools==0.1.0` before running
  `check` because that job uses setup-python rather than the locked uv project;
  `tests/static/test_ci_integrity.py` guards the install-before-check ordering.
- Service-free OpenAPI and client tooling helpers come from exact-pinned
  `quoin-devtools`: `scripts/export_openapi.py` and `scripts/export_public_api.py` delegate
  deterministic rendering/freshness, operation iteration, unreferenced-schema pruning and
  operation-ID/security validation to `quoin_devtools.openapi` while keeping router composition,
  bootstrap env, security policy, committed descriptor order, public allowlist/path remap and the
  fail-closed unknown-schema check. The standalone client's `scripts/generate_models.py`,
  `scripts/check_openapi_contract.py` and `scripts/check_wheel.py` use `quoin_devtools.client`
  codegen/contract/distribution helpers while keeping its paths, generator options, registry,
  contract policy and distribution metadata (the client dev group pins the same exact package).
- E2E tests run the **real `DockerContainerRuntime`** and need a running Docker daemon plus
  Postgres and ClickHouse (`testpaths = tests/static, tests/e2e`, marker `e2e`). There is no fake
  runtime. CI provisions both services and runs the gating matrix described above; the scheduled
  full job runs `tests/e2e` and pre-pulls `mcp/everything:latest`, `mcp/fetch:latest`, and
  `mcp/playwright:latest` (movable tag-only catalog images). ClickHouse service env must set
  `CLICKHOUSE_DEFAULT_ACCESS_MANAGEMENT=1` (as compose does); otherwise the image disables
  network login for its default user and the conftest reset cannot connect.
- Test DB DSN: `GATEWAY_TEST_DATABASE_URL`, default
  `postgresql+asyncpg://gateway:gateway@127.0.0.1:5433/gateway_test`, normalized to
  `postgresql+asyncpg` and held by the shared `quoin-devtools` destructive-name guard
  (database name must end in `_test` unless `GATEWAY_TEST_ALLOW_DESTRUCTIVE=1`; empty or
  non-PostgreSQL values fail closed without echoing credentials). Start it with
  `docker compose up -d db` (host :5433; init SQL creates `gateway_test`).
- Test ClickHouse: `GATEWAY_TEST_CLICKHOUSE_URL`, default `http://127.0.0.1:8123`, database
  `gateway_test` (conftest truncates `audit_logs` per test). Start it with
  `docker compose up -d clickhouse`.
- `conftest.py` sets `MCP_GATEWAY_DATABASE_URL` (test DSN) and `MCP_GATEWAY_MASTER_KEY`
  (fixed test key) in the environment. No `GATEWAY_*` application env vars exist. It seeds DB
  config overrides (`frontend_mode=dist`, `agent_auth_mode=api_key`, 1s heartbeat, test audit
  store),
  re-checks the live `current_database()` name against the shared guard, drops/recreates
  Postgres enum types **derived from ORM metadata** (models use `create_type=False`,
  identifiers quoted by the shared helper), `create_all`s and stamps the current Alembic
  head. New enums need no fixture edit. The guard, URL normalization and quoting come from
  exact-pinned `quoin-devtools` (`quoin_devtools.pytest_helpers`/`quoin_devtools.testing`);
  the gated real-PG backup test reuses the same guard/normalization and quotes its scratch
  database identifiers; it now lives in `tests/e2e/test_backup.py`, runs fail-closed (missing
  prerequisites fail, never skip) in the dedicated CI `backup-restore` job with a digest-pinned
  PostgreSQL 19 service and matching-major `pg_dump`/`pg_restore`, and is explicitly ignored by
  the nightly full e2e run because the e2e jobs do not install the client tools.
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
  are scrubbed when spawning the docker CLI (`env_scrub.py`) so secrets/venv never reach MCP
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
  the serving entrypoint (`app.main:app`) preloads the DB config snapshot on lifespan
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
  channel, derived poller SQL, and row-locked revision helpers; `db/revisioned_store.py` composes
  those primitives into the shared revision/lock/reload/CRUD snapshot-store base subclassed by
  both catalog stores (`mcps/catalog_store.py`, `skills/catalog_store.py`); all notifier instances
  and lifecycle loops derive from `REVISIONED_RESOURCES`. Catalog notifications trigger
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
  broadcast on `mcp_gateway_policy_grants` NOTIFY (`grants.py`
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
- Logging/redaction/request-id (`logging_config.py`, `logging_redaction.py`, `middleware/trace_id.py`) are built
  on the exact-pinned `quoin-web` package: the host `JsonFormatter` adds `trace_id`/OTEL fields the shared
  formatter lacks, the host `RedactionPolicy`/`LogExemption` keeps only the exact setup-token exemption, and
  `TraceIDMiddleware` wraps `quoin_web.RequestIdMiddleware` to add the established `x-trace-id` resolution while
  reusing shared request-id validation/filter/header/error-bridge behavior. The two app-owned unhandled-exception
  log lines record only method/route-template/exception class (no raw path, traceback or exception text); the
  re-raised exception can still be logged with traceback by uvicorn's server-level ASGI handler outside the app.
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
  (`approval_notifier.py`); waiters subscribe to an `asyncio.Event` with a 1s fallback poll, and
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
- Shipped `app/mcps/catalog_data/*.yaml` seed a fresh DB once; wheel packages the YAMLs.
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
- Catalog image references are tag-only (`repo:tag`, explicit tag, no `@sha256` digest pin),
  so **Pull image** (`pull_policy=always`) fetches the current movable tag; `clickhouse` and
  `github` use version tags, other entries stay on `:latest`. Upstream drift is accepted and
  tracked out of band (Poznote `has_update` check + post-bump re-verify), not by pinning.
  `docker_default_pull_policy` defaults to `missing`, so an existing image is never re-pulled
  on launch unless the policy is changed to `always` or **Pull image** is used.

## Frontend registries
- `web/src/lib/routes.json` is the primary route, sidebar, and workspace-scope manifest.
  `web/src/router.tsx` keeps literal typed paths for link inference; `routes.ts` derives nav defs and
  workspace scope, and `pnpm check:routes` fails on orphan nav entries, missing route declarations,
  or dead workspace paths.
- `web/src/api/openapi.json` and `web/src/api/generated/operations.json` are generated by
  `scripts/export_openapi.py` from the composable routers, without services. `scripts/check_architecture.py --api`
  fails on snapshot drift; `web/src/api/api-surface.json` names operations intentionally outside the
  SPA (`backendOnly`, each with a reason) and `pnpm check:api` fails on endpoint wrappers that
  resolve to no operation or stale allowlist entries, and runs the shared
  `@jakeperalta7/ui-components/tooling/check-query-keys.mjs` guard for ad-hoc `queryKey` literals.
  All cache keys come from `web/src/api/query-keys.ts`.
- `web/src/architecture.test.ts` source-scans production modules (tests excluded) and enforces
  `lib` never importing `api`/`pages`/`components`/`contexts` or React/UI modules, `api`/`components`/
  `contexts` never importing `pages`, pages never importing another page directory, and acyclic
  runtime imports (type-only cycles are reported separately). Existing exceptions live in its
  allowlist with `owner`, `reason`, and `removeBy`; stale, expired, or malformed entries fail.
- Simple CRUD pages use `web/src/components/ui/resource-manager.tsx` with a descriptor that owns only
  labels, columns, dialogs, and messages; Trusted CAs is the reference implementation. Pages that
  still own the legacy dialog/delete state must be listed with a reason in `web/src/resources.json`;
  `pnpm check:resources` fails on unregistered legacy pages or stale opt-outs.
- Icon registries in `web/src/lib/icons.ts` stay authoritative for names; `web/src/lib/mcp-icons.json`
  aliases shipped catalog keys to MCP icons. `pnpm check:icons` validates literal `<Icon>` usage
  against the registry, `pnpm check:icons:canonical` verifies registry references exist as files, and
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

## Programmatic API access and admin MCP

Hub ADRs live only in the master hub (`docs/decisions/`), not in this repo.
The gateway implementation profiles are hub ADR 0033 (programmatic API access,
building on hub ADRs 0022/0014) and hub ADR 0042 (external admin MCP, building
on hub ADRs 0022/0027 and the catalog-digest gating in hub ADR 0005).

- **API tokens.** `app/db/models.py` defines one `api_tokens` table owned by
  exactly one principal (nullable `admin_user_id`/`user_id` foreign keys plus
  `ck_api_tokens_exactly_one_owner`); migration `0009_api_tokens.py`. Tokens
  use the `mcpapi_` prefix plus 32 random bytes and store only the SHA-256 hex
  digest (unique index) with a 15-character display prefix. Operation scope
  classification is pinned in `app/auth/token_scope_registry.json` (read-only
  overrides for MCP preflight/test POSTs; `POST /api/admin/audit/query` is
  always forbidden; no `admin` scope). The forbidden-family and principal-split
  matrix is enforced in the CSRF middleware (`app/middleware/csrf.py`), the
  auth dependency (`app/auth/dependencies.py`) and the token router
  (`app/api/tokens.py`). Create/rotate use the Postgres fixed-window counters
  (10/minute per principal; 20 active tokens per principal) and emit audit
  events carrying id/name/prefix/scopes only. Full policy lives in
  `docs/content/security/index.md` and `docs/content/api.md`.
- **Public contract.** `/api/v1` is an additive path-rewrite middleware
  (`app/middleware/api_version.py`) over the existing `/api` routers.
  `app/api/public_contract.py` owns the allowlist and public operation IDs
  exported to `contracts/openapi-v1.json` (bearer auth only) and pinned by
  `contracts/operation-ids.json`; the internal UI snapshot pins its operation
  IDs in `web/src/api/operation-ids.json` and declares both `bearerAuth` and
  `sessionCookie`.
- **Admin MCP.** `mcp/gateway-admin-mcp` is a separate external stdio server
  over `mcp-gateway-client` (never mounted at `/mcp/{agent_guid}` and absent
  from the gateway catalog by default). `allowlist.py` maps every tool to
  exactly one public operation (everything except `deleteAdminCache`), and
  writes require both `MCP_GATEWAY_READ_ONLY=false` and
  `MCP_GATEWAY_TOKEN_WRITE_SCOPE=true` plus the client-seam `ReadOnlyGuard`;
  see `mcp/gateway-admin-mcp/README.md`.

## Documented deviations and exceptions

- `web/icons` remains a Git submodule (Icons repo, pinned in `.gitmodules`)
  rather than a copied asset; Docker/CI checkouts populate it.
- `app/` is a flat deployable package (module name `app`) rather than
  `src/<package>/`; `clients/python` and `mcp/gateway-admin-mcp` are the
  publishable `src/<package>/` + `py.typed` projects and keep independent
  manifests/lockfiles/tests/CHANGELOGs.
- `contracts/openapi-v1.json` is the canonical public API contract;
  `web/src/api/openapi.json` + `web/src/api/generated/operations.json` are the
  generated internal admin-UI snapshot (not a second public contract).
- `requirements.lock` is a generated CI/verification artifact and stays
  gitignored (never committed); `uv.lock` per uv project is the committed lock.
