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

Keep models and migrations in sync; `0001_initial_schema` is the baseline and
`0002_groups_and_source_group` is the current head.

## Test configuration

The test suite force-sets:

```env
GATEWAY_FRONTEND_MODE=dist
GATEWAY_AGENT_AUTH_MODE=api_key
GATEWAY_MCP_HEARTBEAT_INTERVAL_SECONDS=1
```

So a dev `.env` can't leak OAuth2 settings into tests.

## Writing tests

- Tests live in `tests/e2e/`; `asyncio_mode = auto` is set in `pyproject.toml`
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