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

The `app` port is published on all host interfaces **intentionally**
(LAN-direct, decision D1): LAN clients reach the gateway at
`http://<host>:8001` directly. Only expose it on a trusted LAN, and read
[Security](../security/index.md) before exposing beyond the LAN - that
requires an HTTPS reverse proxy with `session_cookie_secure=true` and a
narrow `trusted_proxies`. The app container runs non-root (uid `10001`)
with a read-only rootfs (`cap_drop: [ALL]`, `no-new-privileges`); its
writable paths are the mounted volumes and a `/tmp` tmpfs.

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
- [Docker API proxy](docker-api-proxy.md) — the replaceable socket-proxy seam: contract, API surface, security requirements
- [Observability](observability.md) — Prometheus metrics and OpenTelemetry traces
- [Alerting and runbooks](alerting.md) — docs-only Prometheus rules for an operator-provided Prometheus, with runbooks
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
   counted. The spool is capped at `audit_spool_max_mb` MiB per replica
   (default 100; 0 = unbounded): beyond the cap during a long outage the
   oldest rows are dropped (loud log + metric).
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

By default audit rows are retained 90 days (`audit_retention_days=90`),
which applies a ClickHouse TTL (`ts + INTERVAL 90 DAY`) at startup. Setting
`audit_retention_days` to `0` is a deliberate retain-forever opt-out and does
not remove an existing TTL (run `ALTER TABLE audit_logs REMOVE TTL`
manually). Existing deployments keep their persisted value until an operator
sets 90 explicitly. `audit_arguments_mode=keys_hash` additionally reduces
tool-call arguments in audit rows to keys + hash only; the default `full`
mode (D7) stores complete arguments, bounded by the 90-day retention.

## Multi-replica deployments

Every replica is stateless against Postgres (config, catalog, leases,
rate-limit counters) and ClickHouse (audit rows). Per-replica in-memory
state is the audit spool file (named by replica identity, below) plus
the manager's lease-owned MCP sessions and the agent-facing transport
sessions: session ids are replica-local, a restart loses them all, and
clients must re-initialize (see
[routing](#routing-and-mcp-runtime-ownership)). The spool file is named by replica identity
(`mcp_gateway_audit_spool-{REPLICA_ID}.jsonl` in `audit_spool_dir`): each
replica flock-exclusive-locks its own spool file at startup, so two processes
accidentally sharing one `MCP_GATEWAY_REPLICA_ID` fail fast at boot instead
of corrupting each other's spool. Give every replica a distinct identity via
the `MCP_GATEWAY_REPLICA_ID` environment variable (or a distinct hostname —
the shipped compose pins `hostname: mcp-gateway`, so scaling the `app`
service as-is would collide).

Minimal second-replica override (`docker-compose.override.yml` next to the
shipped `compose.yaml`; deliberately kept as a docs snippet, not a shipped
file. It mirrors the `app` service definition - including the hardening
keys (`read_only`, `tmpfs`, `cap_drop`, `security_opt`) and the liveness
healthcheck - and `tests/static/test_container_hardening.py` fails if the
snippet and the shipped `app` service drift apart on those keys):

```yaml
services:
  app:
    environment:
      MCP_GATEWAY_REPLICA_ID: replica-1
  app-2:
    build: .
    image: mcp-gateway:latest
    hostname: mcp-gateway-2
    environment:
      DOCKER_HOST: tcp://socket-proxy:2375
      MCP_GATEWAY_DATABASE_URL: postgresql+asyncpg://${POSTGRES_USER:-gateway}:${POSTGRES_PASSWORD:-gateway}@db:5432/${POSTGRES_DB:-gateway}
      MCP_GATEWAY_MASTER_KEY: "${MCP_GATEWAY_MASTER_KEY:?Set MCP_GATEWAY_MASTER_KEY (see .env.example)}"
      MCP_GATEWAY_REPLICA_ID: replica-2
    # Same hardening as the shipped `app` service (Task 13): read-only
    # rootfs, /tmp tmpfs, no capabilities, no privilege escalation. The
    # pinned static test fails if these keys drift from compose.yaml.
    read_only: true
    tmpfs:
      - /tmp
    cap_drop:
      - ALL
    security_opt:
      - "no-new-privileges:true"
    healthcheck:
      test: ["CMD", "python3", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:80/healthz', timeout=4).read()"]
      interval: 30s
      timeout: 5s
      retries: 3
      start_period: 10s
    ports:
      - "8002:80"
    networks:
      - default
      - mcp-gateway-net
    volumes:
      - ca_bundle:/etc/mcp-gateway
      - audit_spool:/var/lib/mcp-gateway/spool
      - /var/lib/mcp-gateway/env:/var/lib/mcp-gateway/env
    depends_on:
      db:
        condition: service_healthy
      clickhouse:
        condition: service_started
      socket-proxy:
        condition: service_started
    restart: unless-stopped
```

### Routing and MCP runtime ownership

Ownership is **dynamic and per MCP**: whichever replica's reconcile tick
grabs an MCP's 30-second Postgres lease runs its container (the first tick
after an MCP is enabled typically leases the whole enabled set to one
replica). There is therefore no static load-balancer key that can guarantee
landing on the owner:

- Keying the balancer on the **agent GUID** (`/mcp/{agent_guid}`) is the
  recommended sticky key — and for legacy-handshake clients
  (<=2025-11-25) it is **required**, not merely recommended: their
  session ids exist only in the admitting replica's memory, so a
  non-sticky balancer turns every cross-replica hop into a
  `404 Session not found` (the client then re-initializes, which works
  at the transport level — pinned by ASGI contract tests — but churns
  sessions and loses any pushed `tools/list_changed`). Sticky-by-GUID
  also avoids that churn for lease ownership and, when the pinned
  replica owns the agent's MCPs, serves with no detour. Modern-era
  clients (2026-07-28) are exempt: single-exchange requests carry no
  session and need no affinity. A replica restart likewise drops all
  its sessions; affected clients re-initialize on whichever replica
  they land on next. But if the pinned replica is
  not the owner, guid-sticky retries alone will keep returning `503` until
  ownership moves (owner death + lease expiry re-election, at most ~30 s) —
  the balancer must be able to rehash/fail over rather than pin forever.
- A request that reaches a non-owner gets
  `503 mcp_runtime_owner_changed` with `Retry-After: 5` and an
  `X-Gateway-Owner` header naming the current owner. Clients should honour
  the retry delay and retry (ideally against a different backend selection);
  once routed to the owner — or after the lease is re-elected — the same
  request succeeds unchanged. `initialize`/`tools/list` on a non-owner whose
  workspace it does not own at all are rejected the same way.
- Gate balancer membership on `GET /readyz` (200 only when the database
  answers, the MCP manager has started, and the ClickHouse audit writer is
  not degraded — an `audit` leg of `not_configured` does not fail
  readiness; see the readiness table in [Database](database.md)), not
  `/healthz`, which is liveness-only and stays 200 while a replica is not
  yet able to serve.

## Documentation

The docs pages are Markdown in `docs/content/`, bundled into the web app and
served at `/docs`. They render inside the admin UI when you are signed in and
in a public shell otherwise, so editing them means rebuilding the frontend
(`docker compose up -d --build app`, or `pnpm build` for a bare-metal deploy).

Add a page by creating `docs/content/<section>/<page>.md` with frontmatter
(`title`, `section`, unique `order`) — that is all. The nav
(`web/src/docs/nav.ts`) is generated from the frontmatter; do not hand-edit it.