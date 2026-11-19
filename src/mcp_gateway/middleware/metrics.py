"""HTTP request metrics middleware.

Records a Prometheus counter and latency histogram for every request. The
``endpoint`` label uses the matched route template (e.g. ``/api/admin/mcps/{id}``)
rather than the raw path, so cardinality stays bounded by the API surface
instead of by resource ids. Scrapes of ``/metrics`` itself and static assets are
skipped so the instrumentation cannot feed on its own traffic.

Implemented as raw ASGI middleware rather than ``BaseHTTPMiddleware`` so the
long-lived MCP ``/mcp/{guid}`` streams are untouched. Latency is measured until
the response *starts* (time to first byte), which keeps SSE sessions from
skewing the histogram for the whole duration of the stream.
"""

from __future__ import annotations

import time

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from mcp_gateway.metrics import record_http_request

#: Paths whose traffic is not interesting for API latency dashboards.
_SKIP_PREFIXES = ("/metrics", "/assets/", "/favicon", "/static/")


class MetricsMiddleware:
    """Emit request count/latency metrics with a bounded label set."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        started = time.perf_counter()
        recorded = False

        async def send_wrapper(message: Message) -> None:
            nonlocal recorded
            if message["type"] == "http.response.start" and not recorded:
                recorded = True
                if not scope["path"].startswith(_SKIP_PREFIXES):
                    record_http_request(
                        scope["method"],
                        _endpoint(scope),
                        message["status"],
                        time.perf_counter() - started,
                    )
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:
            if not recorded:
                recorded = True
                record_http_request(
                    scope["method"], _endpoint(scope), 500, time.perf_counter() - started
                )
            raise


def _endpoint(scope: Scope) -> str:
    """Route template for the request, or ``unmatched`` for 404s."""
    route = scope.get("route")
    path = getattr(route, "path", None)
    return path or "unmatched"
