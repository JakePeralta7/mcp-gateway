---
title: "Observability"
section: "Operations"
order: 10
---

# Observability

The gateway exposes Prometheus metrics and exports OpenTelemetry traces. Both
are enabled at startup; neither requires a sidecar.

## Prometheus metrics

Scrape `GET /metrics` (unauthenticated, plain Prometheus text format). The
endpoint is always available, even while ClickHouse or an MCP is down.

| Metric | Type | Labels | Meaning |
| --- | --- | --- | --- |
| `gateway_tool_call_total` | counter | `workspace`, `mcp`, `tool`, `status` | Proxied tool calls |
| `gateway_tool_call_duration_seconds` | histogram | `workspace`, `mcp`, `tool`, `status` | Tool call latency |
| `gateway_cache_hit_total` | counter | `workspace`, `mcp` | Tool-response cache hits |
| `gateway_cache_miss_total` | counter | `workspace`, `mcp` | Tool-response cache misses |
| `gateway_grant_cache_hit_total` | counter | `workspace` | RBAC grant cache hits |
| `gateway_grant_cache_miss_total` | counter | `workspace` | RBAC grant cache misses |
| `gateway_mcp_phase_duration_seconds` | histogram | `workspace`, `mcp`, `phase`, `status` | Connection phases |
| `gateway_mcp_status` | gauge | `workspace`, `mcp` | 1 connected, 0 stopped, -1 error |
| `gateway_mcp_connection_events_total` | counter | `workspace`, `mcp`, `event`, `status` | Lifecycle events |
| `gateway_mcp_leases_owned` | gauge | `owner` | MCP runtimes leased by this replica |
| `gateway_mcp_non_owner_responses_total` | counter | `workspace` | Retryable 503s from another replica owning the runtime |
| `gateway_notifier_healthy` | gauge | `channel` | LISTEN connection health (`1`/`0`) |
| `gateway_notifier_reconnects_total` | counter | `channel` | LISTEN reconnect attempts |
| `gateway_audit_write_total` | counter | `status` (`ok`/`spooled`) | Audit inserts vs spooled rows |
| `gateway_audit_write_duration_seconds` | histogram | — | Audit insert latency |
| `gateway_audit_spool_size` | gauge | — | Pending audit spool events awaiting relay (pending count) |
| `gateway_audit_spool_bytes` | gauge | — | Pending audit spool bytes awaiting relay (incremental counters, no body reads) |
| `gateway_audit_spool_oldest_age_seconds` | gauge | — | Age of the oldest pending spool event (0 when empty) |
| `gateway_audit_spool_write_failures_total` | counter | — | Spool appends that failed to persist (row lost; never reported as spooled) |
| `gateway_audit_spool_replay_success_total` | counter | — | Spool rows replayed into ClickHouse |
| `gateway_audit_spool_replay_failure_total` | counter | — | Failed spool replay insert attempts (incl. a quarantined row's final attempt) |
| `gateway_audit_spool_quarantined_total` | counter | — | Poison spool rows moved to `<spool>.dead` after 5 failed replay attempts |
| `gateway_audit_spool_dropped_total` | counter | — | Spool rows dropped by the `audit_spool_max_mb` cap (oldest first) |
| `gateway_audit_spool_dead_dropped_total` | counter | — | Quarantined (`.dead`) spool rows dropped by the `audit_spool_max_mb` cap budget (oldest first; .dead is sacrificed before active rows) |
| `gateway_audit_spool_bad_lines_total` | counter | — | Malformed JSON lines skipped during spool replay |
| `gateway_audit_breaker_spooled_total` | counter | — | Rows spooled without a ClickHouse attempt while the circuit breaker was open (30s window after a failed insert) |
| `gateway_audit_schema_drift_issues` | gauge | — | `audit_logs` schema drift issues at last schema ensure (0 = in sync); > 0 with a type mismatch means writes spool until the column type is fixed and the gateway is restarted (drift rechecks only at startup ensure) |
| `gateway_hitl_approval_total` | counter | `workspace`, `status` | HITL decisions |
| `gateway_hitl_approval_duration_seconds` | histogram | `workspace`, `status` | Approver wait time |
| `gateway_agent_auth_total` | counter | `mode`, `status` | Agent authentication |
| `gateway_http_requests_total` | counter | `method`, `endpoint`, `status` | HTTP requests |
| `gateway_http_request_duration_seconds` | histogram | `method`, `endpoint` | HTTP latency (time to first byte) |

`endpoint` is the route template (`/api/admin/mcps/{id}`), not the raw path, and
`/metrics` itself plus static assets are excluded, so scrape traffic never
inflates the HTTP series.

Tool-call and MCP labels are bounded by configuration (workspace/MCP slugs and
tool names), so cardinality stays proportional to the catalog rather than to
traffic.

### Audit spool pending state and alerts

The audit spool gauges (`gateway_audit_spool_size`,
`gateway_audit_spool_bytes`, `gateway_audit_spool_oldest_age_seconds`) are
process-local (one spool file per replica) and carry no labels. They are
published from incremental in-memory counters at every spool mutation seam
(append, drain outcome, cap drop, crash-recovery fold) and recomputed on
every 30-second relay tick — including ticks where the writer is degraded
and never reaches the drain — so oldest-age advances even with no write
traffic. A `/metrics` scrape only reads registry values; it never scans the
spool directory or reads spool bodies. Emission failures are swallowed
(logged at debug) and never break the audit write path.

Successful audit list/query responses carry the same pending state as an
additive `spool_pending` object (`pending_events`, `pending_bytes`,
`oldest_age_seconds`) when the spool is non-empty or the writer is degraded,
and omit it when clean. This is a visibility bound, not a merged read:
spooled events are **not** merged into audit results — they become visible
only after replay, within one relay tick (30s) of ClickHouse recovery.
While the writer is degraded the audit APIs still return `503` exactly as
before. `/readyz` carries the matching writer-health leg (see
[Database](database.md#audit-readiness-leg)).

Suggested alert thresholds (the repo ships no rules pipeline — copy the
snippet into your own Prometheus/Alertmanager):

| Signal | Warning | Critical | Rationale |
| --- | --- | --- | --- |
| `gateway_audit_spool_oldest_age_seconds` | `> 120` for 2m | `> 600` for 5m | Relay tick is 30s; a healthy store drains within a tick of recovery, so 120s = 4 missed ticks and 600s = 20 missed ticks |
| `gateway_audit_spool_size` | `> 1000` for 5m | `> 10000` for 5m | Secondary signal (traffic-volume dependent); age above is primary |
| `increase(gateway_audit_spool_write_failures_total[5m])` | `> 0` | `> 0` over 15m (sustained) | Any failed append loses its row outright |
| `increase(gateway_audit_spool_replay_failure_total[5m])` | `> 5` | `> 50` | Retries run once per 30s tick and a poison row quarantines after 5 attempts, so repeated failures mean ClickHouse/schema trouble, not a transient blip |

```yaml
groups:
  - name: gateway-audit-spool
    rules:
      - alert: AuditSpoolOldestAgeWarning
        expr: gateway_audit_spool_oldest_age_seconds > 120
        for: 2m
        labels:
          severity: warning
        annotations:
          summary: "Oldest spooled audit event is stuck ({{ $value }}s)"
          description: "Spool replay is not draining; check ClickHouse and spool metrics."
      - alert: AuditSpoolOldestAgeCritical
        expr: gateway_audit_spool_oldest_age_seconds > 600
        for: 5m
        labels:
          severity: critical
        annotations:
          summary: "Oldest spooled audit event critically stuck ({{ $value }}s)"
          description: "Audit rows are invisible in the viewer until replay; see troubleshooting."
      - alert: AuditSpoolPendingWarning
        expr: gateway_audit_spool_size > 1000
        for: 5m
        labels:
          severity: warning
        annotations:
          summary: "Audit spool backlog growing ({{ $value }} events pending)"
      - alert: AuditSpoolPendingCritical
        expr: gateway_audit_spool_size > 10000
        for: 5m
        labels:
          severity: critical
        annotations:
          summary: "Audit spool backlog critical ({{ $value }} events pending)"
      - alert: AuditSpoolWriteFailures
        expr: increase(gateway_audit_spool_write_failures_total[5m]) > 0
        for: 0m
        labels:
          severity: warning
        annotations:
          summary: "Audit spool writes failing; rows are being lost"
      - alert: AuditSpoolReplayFailures
        expr: increase(gateway_audit_spool_replay_failure_total[5m]) > 50
        for: 5m
        labels:
          severity: critical
        annotations:
          summary: "Audit spool replay failing repeatedly"
```

### MCP connection phases

Every connection attempt records `preflight`, `image_pull`, `run`,
`initialize` and `list_tools` separately. A slow `image_pull` is therefore
distinguishable from a slow downstream `initialize` in dashboards.

## OpenTelemetry traces

Set an OTLP endpoint in **Settings → Monitoring & audit** (stored in Postgres,
not in an environment variable) to ship spans to a collector. The shipped Compose
stack includes a Jaeger all-in-one service on `mcp-gateway-net`:

| Setting | Value for the shipped Jaeger |
| --- | --- |
| `otel_exporter_otlp_endpoint` | `http://jaeger:4318/v1/traces` |
| `otel_exporter_otlp_protocol` | `http` |

Both settings require a gateway restart. Jaeger's UI is at
`http://localhost:16686`; the OTLP receiver is internal to the Compose network
(4317 gRPC, 4318 HTTP) unless you publish those ports yourself.

When no endpoint is set, spans are still created (instrumentation and the
Prometheus reader stay active) but nothing is exported. There is deliberately
no console exporter: serialising every span to stdout saturates a CPU core
under HTTPX/SQLAlchemy/asyncio auto-instrumentation.

Auto-instrumentation covers FastAPI, SQLAlchemy (async), HTTPX, asyncio and
logging. It is initialized before the FastAPI app is constructed, and its
Prometheus reader publishes OTel instruments to the same registry as the gateway
metrics above, so all series appear on `/metrics`. Custom helpers in
`src/mcp_gateway/telemetry.py` add:

| Span | When |
| --- | --- |
| `mcp.phase.<phase>` | One per MCP connection phase, with `duration_ms` |
| `tool.call.<tool>` | One per proxied tool call, with `status` and `duration_ms` |

The resource carries `service.name`, `service.version` and
`deployment.environment`. Trace ids are also attached to structured logs
(`trace_id` audit column) and propagated through HTTPX outbound calls.

Every HTTP request — admin API or agent `/mcp/{guid}` — carries one
request-scoped audit context. Middleware captures client IP, user agent, trace
id and MCP session id from the ASGI scope; authentication (or the public
skill-catalog token / HITL approval entry point) binds the actor onto that same
context. Audit call sites supply only operation-specific fields, so identity
columns cannot drift between the API and MCP paths.

Each operation is registered once in `mcp_gateway.audit.schema.DATASETS`: the
dataset/category/action/object facets, object identity promotion, and viewer
summary all come from that same `EventSpec`. The viewer no longer branches on
operation prefixes, and `scripts/check_architecture.py --audit` fails when a
call site records an unregistered operation or a registered operation has no
summary path.

## Logs

Logs are one JSON object per line (stderr, plus uvicorn's access lines on
stdout) with the shared fleet field set: RFC 3339 UTC `timestamp`, `level`,
`logger`, `service` (`mcp-gateway`), `version`, and `message`, plus `trace_id`
and `request_id` while a request is being handled, caller `extra=` fields
(context such as `mcp_id` or `approval_id` rides along there),
`exception`/`stack` when present, and the OTEL trace-context fields
(`otelTraceID`, `otelSpanID`, `otelTraceSampled`, `otelServiceName`) when the
logging instrumentor stamped a valid span. Credential-shaped values are
redacted at the source (message, extras, and exception text); the one
exception is the first-admin setup-token line logged once per boot while
setup is pending, which is how the operator retrieves the token. There is no
plain-text opt-out setting: `log_level` only chooses verbosity.

## Related scaling behaviour

- **Config and catalog** — every replica listens for Postgres `NOTIFY`, polls
  the singleton revision rows as a correctness fallback, and exports listener
  health/reconnect metrics. Notifications are the fast path; polling converges
  a snapshot after a lost notification or a long LISTEN outage.
- **MCP runtime ownership** — a 30-second Postgres lease makes one replica the
  owner of each MCP's container and local session. The owner renews it on every
  5-second reconcile tick. A request reaching another replica gets `503` with
  `Retry-After: 5` and the owner hint; point your load balancer at the owner or
  retry until the lease is re-elected.
- **Audit writer** — every replica inserts directly, keeps its own spool file,
  and drains it independently every 30 seconds; there is no cluster-wide drain
  leader. Spool replay renames the active file to `.draining-<uuid>` first,
  checkpoints successful rows, and folds any leftover draining file back in at
  startup. Replay is at-least-once, so ClickHouse inserts must stay idempotent.
- **HITL approvals** — decisions are broadcast with Postgres `NOTIFY` on
  `mcp_gateway_approvals`, so a decision served by any replica wakes the
  waiting call immediately. A 1-second fallback poll bounds missed
  notifications.

## See also

- [Configuration](configuration.md)
- [Database](database.md)
- [HITL approvals](../security/approvals.md)
