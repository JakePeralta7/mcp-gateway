"""Prometheus metrics for mcp-gateway.

Provides a `/metrics` endpoint and core metrics for observability.
"""

from __future__ import annotations

from prometheus_client import Counter, Gauge, Histogram
from prometheus_client.core import CollectorRegistry
from quoin_metrics import HttpMetrics, render
from starlette.responses import Response

# Create a dedicated registry for this application
registry = CollectorRegistry()

# Tool call metrics
gateway_tool_call_duration_seconds = Histogram(
    "gateway_tool_call_duration_seconds",
    "Duration of tool calls proxied through the gateway",
    ["workspace", "mcp", "tool", "status"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
    registry=registry,
)

gateway_tool_call_total = Counter(
    "gateway_tool_call_total",
    "Total number of tool calls proxied through the gateway",
    ["workspace", "mcp", "tool", "status"],
    registry=registry,
)

# Cache metrics
gateway_cache_hit_total = Counter(
    "gateway_cache_hit_total",
    "Total number of tool cache hits",
    ["workspace", "mcp"],
    registry=registry,
)

gateway_cache_miss_total = Counter(
    "gateway_cache_miss_total",
    "Total number of tool cache misses",
    ["workspace", "mcp"],
    registry=registry,
)

gateway_grant_cache_hit_total = Counter(
    "gateway_grant_cache_hit_total",
    "Total number of grant cache hits",
    ["workspace"],
    registry=registry,
)

gateway_grant_cache_miss_total = Counter(
    "gateway_grant_cache_miss_total",
    "Total number of grant cache misses",
    ["workspace"],
    registry=registry,
)

# list_changed fan-out metrics (proxy/list_changed.py). "primitive" is
# tools/resources/prompts. visibility_queries counts DB-backed recomputes
# actually started; coalesced counts ticks served by the per-principal cache
# or an in-flight single-flight join instead.
gateway_list_changed_visibility_queries_total = Counter(
    "gateway_list_changed_visibility_queries_total",
    "DB-backed visible-set recomputes started for list_changed diffing",
    ["primitive"],
    registry=registry,
)

gateway_list_changed_visibility_coalesced_total = Counter(
    "gateway_list_changed_visibility_coalesced_total",
    "list_changed recomputes served without a new DB query",
    ["primitive", "reason"],
    registry=registry,
)

gateway_list_changed_notifications_total = Counter(
    "gateway_list_changed_notifications_total",
    "list_changed notifications successfully sent to client sessions",
    ["primitive"],
    registry=registry,
)

gateway_list_changed_sessions = Gauge(
    "gateway_list_changed_sessions",
    "Registered client sessions tracked for list_changed diffing",
    ["primitive"],
    registry=registry,
)

# MCP status metrics
gateway_mcp_status = Gauge(
    "gateway_mcp_status",
    "Current status of MCP connections (1=connected, 0=disconnected, -1=error)",
    ["workspace", "mcp"],
    registry=registry,
)

gateway_mcp_connection_events_total = Counter(
    "gateway_mcp_connection_events_total",
    "Total number of MCP connection lifecycle events",
    ["workspace", "mcp", "event", "status"],
    registry=registry,
)

# Audit metrics
gateway_audit_spool_size = Gauge(
    "gateway_audit_spool_size",
    "Number of audit log entries in the spool waiting for ClickHouse",
    registry=registry,
)

gateway_audit_spool_bytes = Gauge(
    "gateway_audit_spool_bytes",
    "Bytes of audit log entries in the spool waiting for ClickHouse",
    registry=registry,
)

gateway_audit_spool_oldest_age_seconds = Gauge(
    "gateway_audit_spool_oldest_age_seconds",
    "Age in seconds of the oldest audit entry waiting in the spool (0 when empty)",
    registry=registry,
)

gateway_audit_spool_write_failures_total = Counter(
    "gateway_audit_spool_write_failures_total",
    "Audit spool appends that failed to persist (the row is lost, never reported spooled)",
    registry=registry,
)

gateway_audit_spool_replay_success_total = Counter(
    "gateway_audit_spool_replay_success_total",
    "Audit spool rows successfully replayed into ClickHouse",
    registry=registry,
)

gateway_audit_spool_replay_failure_total = Counter(
    "gateway_audit_spool_replay_failure_total",
    "Failed audit spool replay insert attempts (incl. a quarantined row's final attempt)",
    registry=registry,
)

gateway_audit_write_total = Counter(
    "gateway_audit_write_total",
    "Total number of audit log write attempts",
    ["status"],
    registry=registry,
)

gateway_audit_spool_quarantined_total = Counter(
    "gateway_audit_spool_quarantined_total",
    "Audit spool rows quarantined to the .dead file after repeated replay failures",
    registry=registry,
)

gateway_audit_spool_dropped_total = Counter(
    "gateway_audit_spool_dropped_total",
    "Audit spool rows dropped by the spool byte cap (oldest first)",
    registry=registry,
)

gateway_audit_spool_dead_dropped_total = Counter(
    "gateway_audit_spool_dead_dropped_total",
    "Quarantined (.dead) spool rows dropped by the spool byte cap (oldest first)",
    registry=registry,
)

gateway_audit_spool_bad_lines_total = Counter(
    "gateway_audit_spool_bad_lines_total",
    "Malformed JSON lines skipped during audit spool replay",
    registry=registry,
)

gateway_audit_write_duration_seconds = Histogram(
    "gateway_audit_write_duration_seconds",
    "Duration of audit log writes to ClickHouse",
    buckets=(0.001, 0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0),
    registry=registry,
)

gateway_audit_breaker_spooled_total = Counter(
    "gateway_audit_breaker_spooled_total",
    "Audit rows spooled without a ClickHouse attempt because the circuit breaker was open",
    registry=registry,
)

gateway_audit_schema_drift_issues = Gauge(
    "gateway_audit_schema_drift_issues",
    "audit_logs schema drift issues detected at last schema ensure (0 = in sync); "
    "type mismatches spool writes until an operator fixes the column type",
    registry=registry,
)

# Cross-replica change listeners
gateway_notifier_healthy = Gauge(
    "gateway_notifier_healthy",
    "Whether the Postgres LISTEN connection is healthy (1) or degraded (0)",
    ["channel"],
    registry=registry,
)

gateway_notifier_reconnects_total = Counter(
    "gateway_notifier_reconnects_total",
    "Number of LISTEN connection reconnects",
    ["channel"],
    registry=registry,
)

# Multi-replica MCP runtime ownership
gateway_mcp_leases_owned = Gauge(
    "gateway_mcp_leases_owned",
    "Number of MCP runtime leases owned by this replica",
    ["owner"],
    registry=registry,
)

gateway_mcp_non_owner_responses_total = Counter(
    "gateway_mcp_non_owner_responses_total",
    "Agent requests rejected with a retryable non-owner response",
    ["workspace"],
    registry=registry,
)

# HITL metrics
gateway_hitl_approval_duration_seconds = Histogram(
    "gateway_hitl_approval_duration_seconds",
    "Time a tool call waited for a HITL approval decision",
    ["workspace", "status"],
    buckets=(1.0, 5.0, 10.0, 30.0, 60.0, 300.0, 600.0, 1800.0, 3600.0),
    registry=registry,
)

gateway_hitl_approval_total = Counter(
    "gateway_hitl_approval_total",
    "Total number of HITL approval requests",
    ["workspace", "status"],
    registry=registry,
)

# MCP phase timing metrics
gateway_mcp_phase_duration_seconds = Histogram(
    "gateway_mcp_phase_duration_seconds",
    "Duration of MCP connection phases",
    ["workspace", "mcp", "phase", "status"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0, 60.0),
    registry=registry,
)

# Agent auth metrics
gateway_agent_auth_total = Counter(
    "gateway_agent_auth_total",
    "Total number of agent authentication attempts",
    ["mode", "status"],
    registry=registry,
)

# HTTP request metrics: the fleet RED pair from quoin-metrics (ADR 0021).
# Prefix and label names reproduce the gateway's existing series exactly
# (`gateway_http_requests_total` and `gateway_http_request_duration_seconds`
# with `endpoint` as the route-template label); the fleet bucket set equals
# the gateway's historical buckets. The aliases keep the module attributes
# stable for existing callers.
http_metrics = HttpMetrics("gateway", registry, route_label="endpoint")
gateway_http_requests_total = http_metrics.requests
gateway_http_request_duration_seconds = http_metrics.duration


def metrics_endpoint(request=None) -> Response:  # request is injected by Starlette
    """Return Prometheus metrics in text format."""
    content, content_type = render(registry)
    return Response(content=content, media_type=content_type)


def record_tool_call(
    workspace: str,
    mcp: str,
    tool: str,
    status: str,
    duration: float,
) -> None:
    """Record a tool call metric."""
    gateway_tool_call_duration_seconds.labels(
        workspace=workspace, mcp=mcp, tool=tool, status=status
    ).observe(duration)
    gateway_tool_call_total.labels(workspace=workspace, mcp=mcp, tool=tool, status=status).inc()


def record_cache_hit(workspace: str, mcp: str) -> None:
    """Record a tool cache hit."""
    gateway_cache_hit_total.labels(workspace=workspace, mcp=mcp).inc()


def record_cache_miss(workspace: str, mcp: str) -> None:
    """Record a tool cache miss."""
    gateway_cache_miss_total.labels(workspace=workspace, mcp=mcp).inc()


def record_grant_cache_hit(workspace: str) -> None:
    """Record a grant cache hit."""
    gateway_grant_cache_hit_total.labels(workspace=workspace).inc()


def record_grant_cache_miss(workspace: str) -> None:
    """Record a grant cache miss."""
    gateway_grant_cache_miss_total.labels(workspace=workspace).inc()


def record_list_changed_visibility_query(primitive: str) -> None:
    """Count one DB-backed visible-set recompute."""
    gateway_list_changed_visibility_queries_total.labels(primitive=primitive).inc()


def record_list_changed_visibility_coalesced(primitive: str, reason: str) -> None:
    """Count one recompute avoided by the cache or a single-flight join."""
    gateway_list_changed_visibility_coalesced_total.labels(primitive=primitive, reason=reason).inc()


def record_list_changed_notification(primitive: str) -> None:
    """Count one list_changed notification sent to a client session."""
    gateway_list_changed_notifications_total.labels(primitive=primitive).inc()


def record_list_changed_sessions(primitive: str, count: int) -> None:
    """Set the registered-session gauge for one primitive."""
    gateway_list_changed_sessions.labels(primitive=primitive).set(max(0, count))


def set_mcp_status(workspace: str, mcp: str, status: int) -> None:
    """Set MCP connection status (1=connected, 0=disconnected, -1=error)."""
    gateway_mcp_status.labels(workspace=workspace, mcp=mcp).set(status)


def record_mcp_connection_event(workspace: str, mcp: str, event: str, status: str) -> None:
    """Record an MCP connection lifecycle event."""
    gateway_mcp_connection_events_total.labels(
        workspace=workspace, mcp=mcp, event=event, status=status
    ).inc()


def set_audit_spool_size(size: int) -> None:
    """Set the audit spool pending-events gauge."""
    gateway_audit_spool_size.set(max(0, size))


def set_audit_spool_state(
    pending_events: int, pending_bytes: int, oldest_age_seconds: float
) -> None:
    """Set the audit spool gauges from a cached snapshot (no labels, bounded).

    Called at spool mutation seams and on the relay tick only, so a
    ``/metrics`` scrape reads registry values and never scans the spool.
    The pending-events gauge is the legacy ``gateway_audit_spool_size``.
    """
    gateway_audit_spool_size.set(max(0, pending_events))
    gateway_audit_spool_bytes.set(max(0, pending_bytes))
    gateway_audit_spool_oldest_age_seconds.set(max(0.0, oldest_age_seconds))


def record_audit_spool_write_failure() -> None:
    """Count one audit spool append that failed to persist its row."""
    gateway_audit_spool_write_failures_total.inc()


def record_audit_spool_replay_success(count: int = 1) -> None:
    """Count audit spool rows replayed into ClickHouse."""
    gateway_audit_spool_replay_success_total.inc(max(0, count))


def record_audit_spool_replay_failure(count: int = 1) -> None:
    """Count failed audit spool replay insert attempts."""
    gateway_audit_spool_replay_failure_total.inc(max(0, count))


def record_audit_spool_quarantined() -> None:
    """Count one poison spool row quarantined to the .dead file."""
    gateway_audit_spool_quarantined_total.inc()


def record_audit_spool_dropped(count: int) -> None:
    """Count spool rows dropped by the byte cap (oldest first)."""
    gateway_audit_spool_dropped_total.inc(max(0, count))


def record_audit_spool_dead_dropped(count: int) -> None:
    """Count quarantined (.dead) rows dropped by the byte cap (oldest first)."""
    gateway_audit_spool_dead_dropped_total.inc(max(0, count))


def record_audit_spool_bad_line() -> None:
    """Count one malformed JSON line skipped during spool replay."""
    gateway_audit_spool_bad_lines_total.inc()


def record_audit_write(status: str, duration: float) -> None:
    """Record an audit write attempt."""
    gateway_audit_write_total.labels(status=status).inc()
    gateway_audit_write_duration_seconds.observe(duration)


def record_audit_breaker_spooled() -> None:
    """Count one row spooled by the open circuit breaker (no CH attempt made)."""
    gateway_audit_breaker_spooled_total.inc()


def set_audit_schema_drift_issues(count: int) -> None:
    """Set the audit_logs schema drift issue count from the last schema ensure."""
    gateway_audit_schema_drift_issues.set(max(0, count))


def set_notifier_healthy(channel: str, healthy: bool) -> None:
    """Record the health of a Postgres LISTEN connection."""
    gateway_notifier_healthy.labels(channel=channel).set(1 if healthy else 0)


def record_notifier_reconnect(channel: str) -> None:
    """Record a LISTEN reconnect attempt."""
    gateway_notifier_reconnects_total.labels(channel=channel).inc()


def set_owned_leases(owner: str, count: int) -> None:
    """Record how many MCP runtimes this replica currently owns."""
    gateway_mcp_leases_owned.labels(owner=owner).set(count)


def record_non_owner_response(workspace: str) -> None:
    """Record a retryable 503 caused by another replica owning the MCP runtime."""
    gateway_mcp_non_owner_responses_total.labels(workspace=workspace).inc()


def record_hitl_approval(workspace: str, status: str, duration: float) -> None:
    """Record an HITL approval resolution."""
    gateway_hitl_approval_duration_seconds.labels(workspace=workspace, status=status).observe(
        duration
    )
    gateway_hitl_approval_total.labels(workspace=workspace, status=status).inc()


def record_mcp_phase(workspace: str, mcp: str, phase: str, status: str, duration: float) -> None:
    """Record an MCP connection phase duration."""
    gateway_mcp_phase_duration_seconds.labels(
        workspace=workspace, mcp=mcp, phase=phase, status=status
    ).observe(duration)


def record_agent_auth(mode: str, status: str) -> None:
    """Record an agent authentication attempt."""
    gateway_agent_auth_total.labels(mode=mode, status=status).inc()


def record_http_request(method: str, endpoint: str, status: int, duration: float) -> None:
    """Record an HTTP request through the shared RED pair (fail-open)."""
    http_metrics.record(method, endpoint, status, duration)
