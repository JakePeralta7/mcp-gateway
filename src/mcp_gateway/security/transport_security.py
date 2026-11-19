"""Transport security middleware for Streamable HTTP endpoints.

Validates Origin and Host headers per MCP Streamable HTTP specification
and RFC 9728. Rejects requests with invalid origins/hosts.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from mcp_gateway.config import settings

logger = logging.getLogger(__name__)


class TransportSecurityMiddleware(BaseHTTPMiddleware):
    """Validate Origin and Host headers on MCP endpoints."""

    def __init__(
        self,
        app: Callable,
        *,
        allowed_origins: list[str] | None = None,
        allowed_hosts: list[str] | None = None,
        mcp_path_prefix: str = "/mcp/",
    ) -> None:
        super().__init__(app)
        self.allowed_origins = allowed_origins or settings.allowed_origins
        self.allowed_hosts = allowed_hosts or settings.allowed_hosts
        self.mcp_path_prefix = mcp_path_prefix

    async def dispatch(self, request: Request, call_next: Callable) -> JSONResponse:
        # Only enforce on MCP endpoints
        if not request.url.path.startswith(self.mcp_path_prefix):
            return await call_next(request)

        # Origin validation (browser clients)
        origin = request.headers.get("origin")
        if origin:
            if origin not in self.allowed_origins:
                logger.warning(
                    "invalid_origin_rejected",
                    extra={
                        "origin": origin,
                        "path": request.url.path,
                        "allowed": self.allowed_origins,
                    },
                )
                return JSONResponse(
                    {"error": "forbidden", "detail": "Invalid Origin header"},
                    status_code=403,
                )

        # Host validation
        host = request.headers.get("host")
        if host:
            # Extract host without port for comparison
            host_no_port = host.split(":")[0] if ":" in host else host
            host_matches = any(
                self._host_matches(host, allowed) or self._host_matches(host_no_port, allowed)
                for allowed in self.allowed_hosts
            )
            if not host_matches:
                logger.warning(
                    "invalid_host_rejected",
                    extra={
                        "host": host,
                        "path": request.url.path,
                        "allowed": self.allowed_hosts,
                    },
                )
                return JSONResponse(
                    {"error": "forbidden", "detail": "Invalid Host header"},
                    status_code=403,
                )

        return await call_next(request)

    @staticmethod
    def _host_matches(request_host: str, allowed_host: str) -> bool:
        """Check if request host matches allowed host pattern.

        Supports exact match and wildcard subdomain (e.g., *.example.com).
        """
        if allowed_host.startswith("*."):
            suffix = allowed_host[1:]  # ".example.com"
            return request_host == suffix[1:] or request_host.endswith(suffix)
        return request_host == allowed_host