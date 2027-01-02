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
  CI provides digest-pinned Postgres and ClickHouse service containers plus the
  runner's Docker daemon (see [CI e2e gating](#ci-e2e-gating)). The real-PG
  backup/restore round-trip in `tests/e2e/test_backup.py` also needs matching
  PG19 `pg_dump`/`pg_restore` client tools; CI runs it in the dedicated
  `backup-restore` job rather than the e2e jobs.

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

`uv run python tools/verify.py` runs every service-free/local CI step in CI
order (backend and frontend workflows), stopping at the first failure; its
generic argv runner and throwaway PostgreSQL context come from the exact-pinned
`quoin-devtools` package while the gateway keeps its command table,
`GATEWAY_TEST_DATABASE_URL` handling and `compose.yaml` image selection.
The e2e jobs additionally need ClickHouse and the Docker container runtime
(which `verify.py` does not provision), so their explicitly named steps are
excluded from parity and pinned by `tests/static/test_ci_parity.py` and
`tests/static/test_ci_integrity.py`. `tests/static/test_ci_parity.py` fails
when the workflows and `tools/verify.py` drift apart. `tools/bump_version.py` uses the exact-pinned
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

### CI e2e gating

Browser E2E critical journeys live in `web/e2e/` (Playwright, pinned
`@playwright/test` in `web/pnpm-lock.yaml`), with the journey/operation manifest
in `web/e2e/journeys.json` (operation ids validated against
`web/src/api/operation-ids.json`) mapped by the suite-health contract-surface gate.
They run in the visible `.github/workflows/browser-e2e.yml` job against a real
gateway serving the built SPA (`pnpm build` + `uvicorn app.main:app`, fresh
Postgres/ClickHouse service containers, boot-minted setup token exported as
`E2E_SETUP_TOKEN`). Run locally with the same env vars:
`E2E_SETUP_TOKEN=... E2E_BASE_URL=http://127.0.0.1:8001 pnpm -C web exec playwright test`.
The upstream Playwright MCP surface test (`tests/e2e/test_playwright_mcp.py`)
is marked `@pytest.mark.slow` and runs only in the scheduled `e2e-full` lane
because it depends on the external `mcp/playwright:latest` image.

The `Backend` workflow provisions digest-pinned Postgres and ClickHouse service
containers (the same images as `compose.yaml`, with
`CLICKHOUSE_DEFAULT_ACCESS_MANAGEMENT=1` so the passwordless default user
accepts network connections) and uses the runner's Docker daemon for the real
`DockerContainerRuntime`. On push, pull request, and the reusable release gate,
the visible `E2E <suite> (gating)` matrix runs the security-critical suites:

| Suite | Modules |
| --- | --- |
| `auth` | `test_auth.py`, `test_api_tokens.py`, `test_mcp_endpoint.py`, `test_oauth.py`, `test_oidc_groups_gate.py`, `test_setup.py`, `test_setup_token.py`, `test_user_auth_audit.py` |
| `security` | `test_security.py`, `test_secret_env.py`, `test_config_core.py`, `test_trusted_cas.py`, `test_user_agent_self_service.py`, `test_user_resource_access.py` |
| `rbac` | `test_rbac.py`, `test_user_group_workspaces.py`, `test_policies.py`, `test_workspaces.py` |
| `hitl` | `test_hitl_approvals.py`, `test_hitl_recheck.py`, `test_approval_expiry_cas.py`, `test_approval_notifier.py` |
| `ha` | `test_ha_safety.py`, `test_rate_limits.py` |
| `audit` | `test_audit.py`, `test_audit_filters.py`, `test_audit_gaps.py`, `test_audit_query.py`, `test_audit_drift.py`, `test_retention.py` |
| `catalog` | `test_catalog_management.py`, `test_catalog_revisions.py`, `test_skill_catalog.py` |

Each suite is a separate check that fails on regression and can be required
independently in branch protection. The nightly `schedule` (03:17 UTC) and
manual `workflow_dispatch` run `E2E full suite (scheduled)`, which executes the
whole `tests/e2e` tree (including the Playwright, agent/MCP lifecycle, cache,
metrics, and generic container suites) after pre-pulling the catalog images.
The migration job stays separate and runs on every event. The real-Postgres
backup/restore round-trip lives in `tests/e2e/test_backup.py` and runs on every
event in its own visible `Real-PG backup/restore round-trip` job: it provisions
the digest-pinned PostgreSQL 19 service, installs matching-major
`postgresql-client-19` tools from PGDG, and verifies the manifest hash, restored
Alembic stamp, rows, and encrypted secret/env values. The test is fail-closed
(missing prerequisites fail, never skip); the nightly full e2e run deliberately
ignores that module because the e2e job does not install the client tools.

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

## Suite health ratchets (hub ADR 0023)

The suite-right-sizing baseline, thresholds, invariants register,
quarantine register and contract-surface map live in
[`docs/development/suite-health.md`](../../development/suite-health.md) and
[`docs/development/suite-health.json`](../../development/suite-health.json).
`tests/static/test_suite_health.py` runs the validation
(`uv run python scripts/check_suite_health.py --check`) in CI and
`tools/verify.py`; it enforces the runtime budget, slow lane, owner+expiry
quarantine rules, invariant test existence, contract-surface test map and the
new-test justification gate (new tests need a behaviour/failure docstring and
an observable assertion, checked against the resolved `origin/main`
merge-base). The static suite runtime is additionally enforced by a
`pytest_sessionfinish` hook in `tests/conftest.py` against the JSON budget.

Mutation floors for the 3-5 critical modules are configured in
`pyproject.toml` `[tool.mutmut]`; mutate with
`uv run --with mutmut mutmut run`. Diff coverage is a staged local gate (not
yet wired into CI/verify) checked from a coverage JSON report with
`uv run python scripts/check_suite_health.py --diff-coverage origin/main coverage.json`
(80% of changed executable lines; fails closed for any included changed file
missing from the report, including non-Python web files). Existing gates
(public API contract, pins, CI parity/integrity, version trains, golden MCP
snapshots, migration and backup-restore jobs) are unchanged.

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

# Real-PG backup/restore round-trip (needs GATEWAY_TEST_DATABASE_URL and PG19
# pg_dump/pg_restore on PATH; missing prerequisites fail, never skip)
uv run pytest tests/e2e/test_backup.py -q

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