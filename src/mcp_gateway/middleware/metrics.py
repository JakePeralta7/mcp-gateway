"""HTTP request metrics middleware.

Records a Prometheus counter and latency histogram for every request. The
``endpoint`` label uses the matched route template (e.g. ``/api/admin/mcps/{id}``)
rather than the raw path, so cardinality stays bounded by the API surface
instead of by resource ids. Scrapes of ``/metrics`` itself and static assets are
skipped so the instrumentation cannot feed on its own traffic.

The RED pair, route-template resolution, skip-prefix handling, time-to-first-
byte measurement and fail-open/500 semantics are quoin-metrics' raw-ASGI
middleware (ADR 0021); this subclass only binds the gateway's metric pair and
its skip prefixes (which stay owned by the middleware registry). It is raw
ASGI rather than ``BaseHTTPMiddleware`` so the long-lived MCP ``/mcp/{guid}``
streams are untouched.
"""

from __future__ import annotations

from quoin_metrics import MetricsMiddleware as QuoinMetricsMiddleware
from starlette.types import ASGIApp

from mcp_gateway.metrics import http_metrics
from mcp_gateway.middleware.registry import METRICS_SKIP_PREFIXES


class MetricsMiddleware(QuoinMetricsMiddleware):
    """Emit request count/latency metrics with a bounded label set."""

    def __init__(self, app: ASGIApp) -> None:
        super().__init__(app, http_metrics, skip_prefixes=METRICS_SKIP_PREFIXES)
