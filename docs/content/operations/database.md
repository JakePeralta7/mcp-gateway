# Database

## Migrations

The ORM owns the schema (`src/mcp_gateway/db/models.py`) and Alembic materializes it.

At startup the app runs `alembic upgrade head`, serialized by a Postgres advisory
lock. `0001_initial_schema` builds the database from empty; later revisions add
groups/workspace sharing, DB-backed config/catalog, and MCP runtime leases.
`0005_mcp_runtime_leases` is the current head.

### Creating a migration

```bash
uv run alembic revision --autogenerate -m "describe change"
uv run alembic upgrade head
```

Add a revision for every model change; deployments auto-migrate on boot.

### Enum handling

Models use `create_type=False` for enums. The e2e test `conftest.py` drops and
recreates Postgres enum types from the ORM metadata per test — new enums need no
fixture edit.

The test `tests/e2e/test_migrations.py` re-checks the real migration path
(empty→head, `compare_metadata` drift guard, single head), so keep migrations in
sync with the models.

## Backup

### Postgres (primary data)

```bash
# Dump
docker exec -t mcp-gateway-db-1 pg_dump -U gateway gateway > backup.sql

# Restore
cat backup.sql | docker exec -i mcp-gateway-db-1 psql -U gateway gateway
```

Or use `pg_dump`/`pg_restore` with custom format for large databases.

### ClickHouse (audit log)

```bash
# ClickHouse doesn't have a simple dump/restore.
# For backup, replicate to another ClickHouse or use:
# clickhouse-backup (https://github.com/AlexAkulov/clickhouse-backup)
```

Audit rows are retained forever (no TTL). Plan storage accordingly. They include
the **complete tool-call arguments**, so treat ClickHouse as a sensitive store.

### Least-privilege ClickHouse roles

The ad-hoc query API is admin-only and every statement is wrapped in a 1000-row
cap, but application guards are not a substitute for database grants. In
production, avoid the `default` account and create separate identities:

```sql
CREATE USER IF NOT EXISTS gateway_bootstrap;
GRANT CREATE, ALTER ON gateway.* TO gateway_bootstrap;

CREATE USER IF NOT EXISTS gateway_writer;
GRANT INSERT, SELECT ON gateway.audit_logs TO gateway_writer;

CREATE USER IF NOT EXISTS gateway_reader;
GRANT SELECT ON gateway.audit_logs TO gateway_reader;
```

`gateway_bootstrap` is for one-time schema creation/upgrade only. Steady-state
replicas need `INSERT` to write and `SELECT` on `id` to skip already-written rows
when replaying spooled audit events; the audit viewer needs only `SELECT`.
Neither steady-state role needs `ALTER`, `TRUNCATE`, `DROP`, or access to
`system.*`. The gateway currently runs idempotent
`CREATE TABLE IF NOT EXISTS` / `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` during
startup, so the boot identity still needs bootstrap rights until that schema
bootstrap is moved to an explicit migration step. The shipped compose stack uses
a single local account for simplicity; external deployments should map these
roles through an authenticating proxy or per-identity ClickHouse credentials.

## Test databases

The e2e suite uses separate test databases:

| Database | URL (default) |
|----------|---------------|
| Postgres | `postgresql+asyncpg://gateway:gateway@127.0.0.1:5433/gateway_test` |
| ClickHouse | `http://127.0.0.1:8123` (database `gateway_test`) |

Start them with:

```bash
docker compose up -d db clickhouse
```

The test `conftest.py` drops/recreates the schema, recreates enum types from the
models, and stamps the Alembic head per test.

## Connection pooling

The app uses SQLAlchemy's async engine with a pool. Tuning (via runtime settings
at `/api/admin/settings`):

| Setting | Default |
|---------|---------|
| `db_retry_max_attempts` | 3 |
| `db_retry_base_delay_ms` | 100 |
| `db_retry_max_delay_ms` | 5000 |

## Multi-replica deployments

The gateway can run more than one replica against the same Postgres and
ClickHouse:

- **Migrations** are serialised by a Postgres advisory lock, so every replica
  can safely run `alembic upgrade head` at startup.
- **Audit writes** are independent per replica. Each replica drains only its
  own JSONL spool every 30 seconds; a dead replica cannot block replay of the
  survivors' spools. Replay is at-least-once, so inserts are idempotent.
- **HITL approvals** use Postgres `LISTEN/NOTIFY` (`mcp_gateway_approvals`), so
  an approval decided on one replica wakes the blocked call on another. The
  fallback poll is one second.

Each replica keeps its own in-process tool cache and grant cache; both are
TTL-bounded, so a stale entry expires rather than needing cross-replica
coordination.

## See also

- [Operations overview](index.md)
- [Configuration reference](configuration.md)
- [Observability](observability.md)
- [Troubleshooting](troubleshooting.md)