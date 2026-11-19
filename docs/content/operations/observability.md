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
| `gateway_audit_write_total` | counter | `status` (`ok`/`spooled`) | Audit inserts vs spooled rows |
| `gateway_audit_write_duration_seconds` | histogram | — | Audit insert latency |
| `gateway_audit_spool_size` | gauge | — | Buffered audit rows awaiting relay |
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

### MCP connection phases

Every connection attempt records `preflight`, `image_pull`, `run`,
`initialize` and `list_tools` separately. A slow `image_pull` is therefore
distinguishable from a slow downstream `initialize` in dashboards.

## OpenTelemetry traces

Set an OTLP endpoint to ship spans to a collector:

```env
GATEWAY_OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4317
GATEWAY_OTEL_EXPORTER_OTLP_PROTOCOL=grpc   # grpc (default) | http
GATEWAY_ENVIRONMENT=production
```

When no endpoint is set, spans are written to the console — convenient for
local development, noisy in production.

Auto-instrumentation covers FastAPI, SQLAlchemy (async), HTTPX, asyncio and
logging. Custom helpers in `src/mcp_gateway/telemetry.py` add:

| Span | When |
| --- | --- |
| `mcp.phase.<phase>` | One per MCP connection phase, with `duration_ms` |
| `tool.call.<tool>` | One per proxied tool call, with `status` and `duration_ms` |

The resource carries `service.name`, `service.version` and
`deployment.environment`. Trace ids are also attached to structured logs
(`trace_id` audit column) and propagated through HTTPX outbound calls.

## Logs

Logs are structured key/value records with an event name plus `trace_id`,
`mcp_id`, `tool`, `approval_id`, and similar context. The logging instrumentor
adds the active trace id when tracing is enabled.

## Related scaling behaviour

- **Audit writer** — every replica can insert; only the Postgres advisory-lock
  leader drains the local JSONL spool.
- **HITL approvals** — decisions are broadcast with Postgres `NOTIFY` on
  `mcp_gateway_approvals`, so a decision served by any replica wakes the
  waiting call immediately. A 1-second fallback poll bounds missed
  notifications.

## See also

- [Configuration](configuration.md)
- [Database](database.md)
- [HITL approvals](../security/approvals.md)
