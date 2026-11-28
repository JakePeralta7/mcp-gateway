# Testing

The e2e suite uses the **real `DockerContainerRuntime`** — there is no fake
runtime. Tests spin up real containers, talk to real Postgres and ClickHouse.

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

## Running tests

```bash
# Full suite
uv run pytest

# Single test
uv run pytest tests/e2e/test_mcp_endpoint.py::test_initialize_and_tools_list

# With verbose output
uv run pytest -v -s

# Specific marker
uv run pytest -m e2e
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
  tests/e2e/test_tool_search.py \
  tests/e2e/test_audit.py::test_tool_call_recorded \
  tests/e2e/test_migrations.py \
  tests/e2e/test_telemetry_wiring.py
```

Keep `uv run pytest` available for nightly/manual full-suite runs; do not change
`testpaths` to make the reduced set the default. Add a test to this command
whenever an upgraded dependency changes a code path it does not already cover.

## Test infrastructure

`conftest.py` does per-test:

1. Drops tables and Postgres enum types, then recreates enums **derived from ORM
   metadata** (models use `create_type=False`; new enums need no fixture edit)
2. `create_all()`s tables and stamps the current Alembic head (so the app's
   startup migration is a no-op)
3. Recreates ClickHouse `audit_logs` from the production DDL, truncates it, and
   removes stale JSONL spool rows

The autouse fixture applies to every file under `tests/e2e/`, including the
config-validation tests.

`tests/e2e/test_migrations.py` re-checks the real migration path:
- Empty → head
- `compare_metadata` drift guard (models vs. migrations)
- Single linear Alembic head

`tests/e2e/test_ha_safety.py` covers multi-replica invariants: runtime leases,
crash-safe audit spool replay, and config/catalog `NOTIFY` convergence after a
remote write.

Keep models and migrations in sync; `0001_initial_schema` is the baseline,
`0002_groups_and_source_group` adds groups, `0003_config_store` adds DB config,
`0004_mcp_catalog` adds the catalog, and `0005_mcp_runtime_leases` is the
current head. The suite also upgrades a populated `0002` database to head and
checks that legacy settings and workspace rows survive.

## Test configuration

The suite writes a temporary `bootstrap.toml` with the test Postgres DSN and a
fixed master key, then seeds the DB config rows directly:

- `frontend_mode = "dist"`
- `agent_auth_mode = "api_key"`
- `mcp_heartbeat_interval_seconds = 1`
- ClickHouse URL/database and audit spool directory pointing at the test stack

No `GATEWAY_*` application variables are used, so a developer's local files
cannot leak OAuth2 settings into the suite.

## Writing tests

- Tests live in `tests/e2e/`; `asyncio_mode = auto` and
  `asyncio_default_fixture_loop_scope = "fixture-scope"` are set in `pyproject.toml`
- Fixtures: `app`, `client`, `audit_rows_from_clickhouse`
- Helpers: `bootstrap_and_login`, `create_workspace`, `create_oidc_user`,
  `login_oidc_user`
- Assert audit rows via `/api/admin/audit` or `audit_rows_from_clickhouse`,
  not via `record_audit` (which writes them)

## Debugging

```bash
# Run single test with output
uv run pytest tests/e2e/test_mcp_endpoint.py::test_initialize_and_tools_list -v -s --tb=long

# Inspect test database after failure (conftest cleans up, so add a breakpoint)
```

## See also

- [Development overview](index.md)
- [Operations → Database](../operations/database.md)