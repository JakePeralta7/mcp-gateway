---
title: "Database"
section: "Operations"
order: 11
---

# Database

## Migrations

The ORM owns the schema (`src/mcp_gateway/db/models.py`) and Alembic materializes it.

At startup the app runs `alembic upgrade head`, serialized by a Postgres advisory
lock. `0001_initial_schema` is the sole baseline and builds the whole database
from empty; later model changes add new revisions.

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
docker compose exec -T db pg_dump -U gateway gateway > backup.sql

# Restore
cat backup.sql | docker compose exec -T db psql -U gateway gateway
```

> **Warning:** the shipped Compose stack uses the local-development defaults
> `gateway` / `gateway` for Postgres (see `compose.yaml` and
> `bootstrap.toml.example`). Change the password — in `POSTGRES_PASSWORD`,
> `bootstrap.toml`, and anywhere the DSN is copied — before any production or
> shared deployment.

Or use `pg_dump`/`pg_restore` with custom format for large databases.

### ClickHouse (audit log)

```bash
# ClickHouse doesn't have a simple dump/restore.
# For backup, replicate to another ClickHouse or use:
# clickhouse-backup (https://github.com/AlexAkulov/clickhouse-backup)
```

Audit rows are retained forever by default (`audit_retention_days=0`). Setting
`audit_retention_days` to a positive number applies a ClickHouse table TTL
(`ts + INTERVAL n DAY`) at schema ensure on startup, so old monthly partitions
expire automatically; setting it back to `0` does **not** remove an existing
TTL — run `ALTER TABLE audit_logs REMOVE TTL` manually. By default rows include
the **complete tool-call arguments** (`audit_arguments_mode=full`); set it to
`keys_hash` to store only argument keys plus their hash instead. Either way,
treat ClickHouse as a sensitive store. Decided HITL approvals likewise purge
their stored arguments after `approval_retention_days` (default off), and the
audit spool directory/files are created owner-only (`0700`/`0600`) where the
platform supports mode bits.

### Least-privilege ClickHouse roles

The ad-hoc query API is admin-only and every statement is wrapped in a 1000-row
cap, but application guards are not a substitute for database grants. In
production, avoid the `default` account. The gateway authenticates with one
identity — `clickhouse_user` / `clickhouse_password` in Settings (empty user =
the server default user, empty password = a passwordless account) — and that
single identity currently serves schema bootstrap at startup, audit writes,
spool-replay duplicate checks, and the admin audit viewer queries. Create the
roles and grants below as a ClickHouse admin (replace the `<...-password>`
placeholders; never commit real values):

```sql
-- One-time provisioning / DDL identity.
CREATE USER IF NOT EXISTS gateway_bootstrap
  IDENTIFIED WITH sha256_password BY '<bootstrap-password>';
GRANT CREATE DATABASE ON *.* TO gateway_bootstrap;
GRANT CREATE, ALTER, INSERT, SELECT ON gateway.audit_logs TO gateway_bootstrap;
GRANT SELECT ON system.columns TO gateway_bootstrap;

-- Steady-state gateway identity: configure this pair in Settings
-- (clickhouse_user=gateway_writer, clickhouse_password=<writer-password>).
CREATE USER IF NOT EXISTS gateway_writer
  IDENTIFIED WITH sha256_password BY '<writer-password>';
GRANT CREATE DATABASE ON *.* TO gateway_writer;
GRANT CREATE, ALTER, INSERT, SELECT ON gateway.audit_logs TO gateway_writer;
GRANT SELECT ON system.columns TO gateway_writer;

-- Read-only identity for direct/BI access to audit_logs.
CREATE USER IF NOT EXISTS gateway_reader
  IDENTIFIED WITH sha256_password BY '<reader-password>';
GRANT SELECT ON gateway.audit_logs TO gateway_reader;
```

Why the steady-state identity also carries DDL today: every replica, at
startup and on relay recovery, runs `CREATE DATABASE IF NOT EXISTS`,
`CREATE TABLE IF NOT EXISTS`, a `system.columns` lookup, and idempotent
`ALTER TABLE ... ADD COLUMN IF NOT EXISTS` — and replays spooled rows with a
`SELECT ... WHERE id = ...` duplicate check before inserting. Until that
schema bootstrap moves to an explicit migration step, the configured identity
needs those grants or the writer stays degraded and spools to disk forever
(fail-open, but no rows reach ClickHouse). No role above needs `TRUNCATE` or
`DROP`. The gateway viewer shares the configured writer identity rather than
`gateway_reader`; giving the viewer its own credential is future work, so on
the gateway side the audit-query SQL guard (single read-only SELECT over the
unqualified `audit_logs` table, dollar-quoted heredocs rejected) remains the
boundary for ad-hoc queries.

For a fresh Compose volume you can also set the `default` user's password via
the host environment (`CLICKHOUSE_PASSWORD=... docker compose up -d`), which
the shipped `compose.yaml` passes to the ClickHouse service only. The
entrypoint applies it on first init only — existing volumes ignore it — and
the gateway does not read it: set `clickhouse_password` in Settings to match.
The shipped stack otherwise uses the passwordless local default bound to
loopback; do not expose it beyond that.

## Test databases

The e2e suite uses separate test databases:

| Database | URL (default) |
|----------|---------------|
| Postgres | `postgresql+asyncpg://gateway:gateway@127.0.0.1:5433/gateway_test` |
| ClickHouse | `http://127.0.0.1:8123` (database `gateway_test`) |

These `gateway`/`gateway` credentials are local-test defaults bound to
loopback only — never reuse them outside a disposable test stack (see the
production warning under [Backup](#backup) above).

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