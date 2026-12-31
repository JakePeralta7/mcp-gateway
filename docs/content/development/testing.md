---
title: "Testing"
section: "Development"
order: 26
---

# Testing

Tests are split in two layers:

- `tests/static/` is service-free: Ruff, architecture/registry checks, and pure
  unit tests run everywhere, including CI.
- `tests/e2e/` uses the **real `DockerContainerRuntime`** — there is no fake
  runtime. Tests spin up real containers, talk to real Postgres and ClickHouse.

Run the service-free layer with:

```bash
uv run ruff check .
uv run python scripts/check_architecture.py --all
uv run pytest tests/static -q
```

Each architecture checker has a deliberately failing synthetic probe in
`tests/static/test_architecture.py`. A registry check that cannot fail is not a
gate. Pre-commit hooks are deliberately not used; the same commands gate every
push/PR in CI, so run them locally before committing.

`uv run python tools/verify.py` runs every CI step locally in CI order
(backend and frontend workflows), stopping at the first failure; its generic
argv runner and throwaway PostgreSQL context come from the exact-pinned
`quoin-devtools` package while the gateway keeps its command table,
`GATEWAY_TEST_DATABASE_URL` handling and `compose.yaml` image selection.
`tests/static/test_ci_parity.py` fails when the workflows and
`tools/verify.py` drift apart. `tools/bump_version.py` uses the exact-pinned
`quoin-devtools` package (`quoin_devtools.versioning`) for its generic
target-map/parity/bump helpers while keeping the gateway's three version
sources, strict `X.Y.Z` explicit-version rule and CLI output/exit codes.
Explicit versions are canonicalized through the shared PEP 440 parser before
comparison/display/writes, and shared parity problems are printed before a
failing check; the release workflow pip-installs the same exact pin before
running its version check because that job uses setup-python rather than the
locked uv project.
The Alembic migration suite
(`tests/e2e/test_migrations.py`) runs in CI as its own job against a real
Postgres service container; locally, `tools/verify.py` provisions a
throwaway digest-pinned Postgres for that step unless
`GATEWAY_TEST_DATABASE_URL` is set.

Frontend gates run from `web/` without a browser or backend service:

```bash
pnpm typecheck
pnpm check:api            # OpenAPI descriptors, wrappers, query keys
pnpm check:docs           # frontmatter, slugs, generated nav
pnpm check:icons          # literal Icon usage names exist in the registry
pnpm check:icons:canonical # registry references have SVG files
pnpm check:icons:coverage # file/registry/catalog alias symmetry
pnpm check:resources      # CRUD descriptor or reviewed opt-out
pnpm check:routes         # route manifest vs router, sidebar, workspace scope
pnpm check:tokens         # shared UI token usage
pnpm check:contrast       # accent contrast gate (light + dark)
pnpm build
```

Regenerate backend API artifacts with `uv run python scripts/export_openapi.py`
after changing a route; `--check` and `--api` fail on stale snapshots. The
exporters delegate deterministic rendering/freshness, operation iteration,
unreferenced-schema pruning and operation-ID/security validation to the
exact-pinned `quoin-devtools` package (`quoin_devtools.openapi`) while keeping
the gateway's composition, bootstrap, security and public allowlist policies;
the standalone client's codegen, contract and wheel-check scripts use
`quoin_devtools.client` with an exact dev pin in `clients/python/pyproject.toml`.
The checker scripts are also manually probed: introduce a synthetic violation,
observe the named failure, revert, and confirm green again before merging.

## Prerequisites

```bash
# Start test databases
docker compose up -d db clickhouse
```

| Database | URL (default) |
|----------|---------------|
| Postgres | `postgresql+asyncpg://gateway:gateway@127.0.0.1:5433/gateway_test` |
| ClickHouse | `http://127.0.0.1:8123` (database `gateway_test`) |

Override with `GATEWAY_TEST_DATABASE_URL` and `GATEWAY_TEST_CLICKHOUSE_URL`.
The Postgres DSN is normalized to `postgresql+asyncpg` and guarded: because the
e2e reset drops/recreates every table and the migration tests drop the `public`
schema, the database name must end in `_test` unless
`GATEWAY_TEST_ALLOW_DESTRUCTIVE=1` explicitly acknowledges destruction (the
documented default applies only when `GATEWAY_TEST_DATABASE_URL` is unset; an
empty value, non-`_test` name or non-PostgreSQL URL fails closed, and errors
never echo credentials). URL normalization, the destructive-name guard and SQL
identifier quoting come from exact-pinned `quoin-devtools`
(`quoin_devtools.pytest_helpers`/`quoin_devtools.testing`); fixtures, isolation
and the ClickHouse reset remain host-owned.

## Running tests

```bash
# Full suite (service-free tests + e2e)
uv run pytest

# Service-free tests only
uv run pytest tests/static -q

# Service-bound e2e only
uv run pytest -m e2e

# Single test
uv run pytest tests/e2e/test_mcp_endpoint.py::test_initialize_and_tools_list

# With verbose output
uv run pytest -v -s
```

## Fast validation for dependency upgrades

The full suite is slow (real containers plus per-test database reset), so use
this reduced set for dependency bumps. It covers bootstrap, the agent-facing
MCP protocol, tool search/proxy calls, audit recording, migrations, and
telemetry wiring:

```bash
uv run pytest -q --tb=short \
  tests/e2e/test_setup.py::test_bootstrap_is_atomic_and_issues_session \
  tests/e2e/test_mcp_endpoint.py \
  tests/static/test_tool_search.py \
  tests/e2e/test_audit.py::test_tool_call_recorded \
  tests/e2e/test_migrations.py \
  tests/e2e/test_metrics.py
```

Keep `uv run pytest` available for nightly/manual full-suite runs; do not change
`testpaths` to make the reduced set the default. Add a test to this command
whenever an upgraded dependency changes a code path it does not already cover.

## Test infrastructure

The `fresh_db` fixture in `tests/e2e/conftest.py` does the per-test reset:

1. Re-checks the live connection's `current_database()` against the shared
   disposable-name guard before any destructive DDL
2. Drops tables and Postgres enum types (quoted via the shared identifier
   helper), then recreates enums **derived from ORM metadata** (models use
   `create_type=False`; new enums need no fixture edit)
3. `create_all()`s tables and stamps the current Alembic head (so the app's
   startup migration is a no-op)
4. Recreates ClickHouse `audit_logs` from the production DDL, truncates it, and
   removes stale JSONL spool rows

`fresh_db` is **not autouse**: `app`/`client` depend on it transitively, and
tests that use the database without the app request it directly. Service-free
tests in `tests/static/` never pay for a reset.

`tests/e2e/test_migrations.py` re-checks the real migration path:
- Empty → head
- `compare_metadata` drift guard (models vs. migrations)
- Single linear Alembic head

`tests/e2e/test_ha_safety.py` covers multi-replica invariants: runtime leases,
crash-safe audit spool replay, and config/catalog `NOTIFY` convergence after a
remote write.

Keep models and migrations in sync; `0001_initial_schema` is the full baseline
that builds the database from empty, and every later model change adds a new
revision. The suite proves an empty database upgrades to exactly the ORM schema
and that the migration history has a single head.

## Test configuration

The suite sets `MCP_GATEWAY_DATABASE_URL` (the guarded/normalized test Postgres
DSN) and `MCP_GATEWAY_MASTER_KEY` (fixed test key) in the environment, then
seeds the DB config rows directly:

- `frontend_mode = "dist"`
- `agent_auth_mode = "api_key"`
- `mcp_heartbeat_interval_seconds = 1`
- ClickHouse URL/database and audit spool directory pointing at the test stack

No `GATEWAY_*` application variables are used, so a developer's local files
cannot leak OAuth2 settings into the suite.

## Writing tests

- Service-free tests live in `tests/static/`; e2e tests live in `tests/e2e/`
- `asyncio_mode = auto` and `asyncio_default_fixture_loop_scope = "fixture-scope"`
  are set in `pyproject.toml`
- E2E fixtures: `app`, `client`, `audit_rows_from_clickhouse`
- E2E helpers: `bootstrap_and_login`, `create_workspace`, `create_oidc_user`,
  `login_oidc_user`
- Assert audit rows via `/api/admin/audit` or `audit_rows_from_clickhouse`,
  not via `record_audit` (which writes them)
- `scripts/check_architecture.py --api` keeps the service-free OpenAPI snapshot
  and generated operation descriptors aligned with `composition.py`
- `scripts/check_architecture.py --audit` enforces both the operation registry
  and request identity on every push/PR: recorded operations and `DATASETS` must
  match exactly, every registered operation must have a supported summary path,
  and a `record_audit` call must be reachable from an authenticated route or MCP
  entry point (or be an explicitly reviewed public/system identity event)
- `scripts/check_architecture.py --config` keeps the config registry aligned
  with `Settings` and the API view: keys, types, defaults, section labels, wizard
  metadata, and single-field validation must have one owner
- `--auth`, `--catalogs`, `--composition`, and `--middleware` enforce the
  strategy, catalog, route, and middleware registries: no silent fallbacks,
  orphan routers, duplicate priorities, or auth routes without rate limits
- `scripts/check_architecture.py --boundaries` enforces `app.auth` does not
  import the `mcps` trust helpers (use `app.security.tls`) or `app.api`, and
  that `app.api` and `app.proxy` do not import each other (shared request
  providers, grants, and notifiers live in neutral top-level modules)
- `scripts/check_architecture.py --resources` keeps the revisioned snapshot
  seams aligned: notifier instances, poller SQL, revision helpers, and reload
  hooks must match `REVISIONED_RESOURCES` with no hardcoded channel/table SQL
- `tests/e2e/test_audit_gaps.py` keeps the service-bound runtime assertions;
  `tests/static/test_architecture.py` keeps the static checks and their failure
  probes

## Debugging

```bash
# Run single test with output
uv run pytest tests/e2e/test_mcp_endpoint.py::test_initialize_and_tools_list -v -s --tb=long

# Inspect test database after failure (conftest cleans up, so add a breakpoint)
```

## See also

- [Development overview](index.md)
- [Operations → Database](../operations/database.md)