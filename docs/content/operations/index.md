---
title: "Operations"
section: "Operations"
order: 8
---

# Operations

## Compose stack

`docker compose up -d --build` starts:

| Service | Purpose | Host port |
| --- | --- | --- |
| `app` | FastAPI gateway + admin UI + docs | `8001` → `8000` |
| `db` | Postgres | `5433` → `5432` |
| `clickhouse` | Audit store | `8123` |
| `jaeger` | OTLP collector + trace UI | `16686` (UI) |
| `socket-proxy` | Allow-listed Docker API | internal only |

## Quick reference

| Task | Command |
|------|---------|
| Start stack | `docker compose up -d --build` |
| View logs | `docker compose logs -f app` |
| Health check | `curl http://localhost:8001/healthz` |
| Force MCP reconnect | `POST /api/admin/mcps/{id}/reconnect` |
| Pull MCP image | `POST /api/admin/mcps/{id}/pull-image` |
| View MCP logs | `GET /api/admin/mcps/{id}/container-logs` |

## Key topics

- [Configuration](configuration.md) — UI/Postgres configuration reference
- [Observability](observability.md) — Prometheus metrics and OpenTelemetry traces
- [Database](database.md) — migrations, backup, restore
- [Troubleshooting](troubleshooting.md) — common issues and fixes

## Audit fail-open

Audit writes go to ClickHouse only. Every operation is bounded by a 5-second
timeout because the client's retry/DNS behavior can otherwise stall a request.
If ClickHouse is unavailable:

1. Rows are spooled as JSONL to `audit_spool_dir` (created on startup when
   missing).
2. A background relay drains the spool every 30 seconds once ClickHouse
   recovers. Replay dedup-checks ids against ClickHouse in batches and
   checkpoints its byte offset, so a crash mid-drain resumes without
   duplicating rows. A row that keeps failing is retried across drains and
   quarantined to a `<spool>.dead` file after 5 failed attempts instead of
   blocking the queue forever; malformed spool lines are skipped and
   counted. Set `audit_spool_max_mb` (> 0) to cap spool growth during a
   long outage: the oldest rows are then dropped (loud log + metric).
3. The app still boots (compose uses `service_started`, not
   `service_healthy`), and the audit viewer returns `503`.
4. A failed insert opens a circuit breaker for 30 seconds: rows then spool
   immediately without attempting ClickHouse (counted in
   `gateway_audit_breaker_spooled_total`), and one half-open probe is allowed
   after the window. An outage therefore costs at most one 5-second stall
   per 30-second window, not one per row.

At startup the writer also verifies the `audit_logs` schema against
`system.columns` (names and types; TTL is handled separately). Missing
columns are added automatically. A column whose type differs is never
auto-modified (narrowing could destroy data): the writer logs
`clickhouse_audit_schema_drift`, sets `gateway_audit_schema_drift_issues`,
keeps serving reads, and spools writes until an operator fixes the type with
`ALTER TABLE audit_logs MODIFY COLUMN ...` **and restarts the gateway** —
drift is rechecked only when the schema is ensured at startup, so the
latched state does not clear on its own.

By default there is no TTL: audit rows are retained forever. Set
`audit_retention_days` (> 0) to apply a ClickHouse TTL at startup; returning it
to `0` does not remove an existing TTL (run `ALTER TABLE audit_logs REMOVE TTL`
manually). `audit_arguments_mode=keys_hash` additionally reduces tool-call
arguments in audit rows to keys + hash only.

## Documentation

The docs pages are Markdown in `docs/content/`, bundled into the web app and
served at `/docs`. They render inside the admin UI when you are signed in and
in a public shell otherwise, so editing them means rebuilding the frontend
(`docker compose up -d --build app`, or `pnpm build` for a bare-metal deploy).

Add a page by creating `docs/content/<section>/<page>.md` with frontmatter
(`title`, `section`, unique `order`) — that is all. The nav
(`web/src/docs/nav.ts`) is generated from the frontmatter; do not hand-edit it.