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

from mcp_gateway.error_handlers import error_response
from mcp_gateway.middleware.trace_id import get_request_id

logger = logging.getLogger(__name__)


class TransportSecurityMiddleware(BaseHTTPMiddleware):
    """Validate Origin and Host headers on MCP endpoints."""

    def __init__(
        self,
        app: Callable,
        *,
        allowed_origins: list[str],
        allowed_hosts: list[str],
        mcp_path_prefix: str = "/mcp/",
    ) -> None:
        # Origin/Host policy is injected by the composition root (middleware
        # registry) so this module never reads the process settings singleton.
        super().__init__(app)
        self.allowed_origins = allowed_origins
        self.allowed_hosts = allowed_hosts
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
                return error_response(
                    403,
                    "Invalid Origin header",
                    code="invalid_origin",
                    request_id=get_request_id(request) or None,
                    instance=request.url.path,
                    extra={"error": "forbidden"},
                )

        # Host validation
        host = request.headers.get("host")
        if host:
            # Extract host without port for comparison (bracket-aware, so
            # "[::1]:8000" yields "::1" rather than "[").
            host_no_port = self._host_without_port(host)
            host_matches = any(
                self._host_matches(host, allowed)
                or self._host_matches(host_no_port, self._allowed_without_port(allowed))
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
                return error_response(
                    403,
                    "Invalid Host header",
                    code="invalid_host",
                    request_id=get_request_id(request) or None,
                    instance=request.url.path,
                    extra={"error": "forbidden"},
                )

        return await call_next(request)

    @staticmethod
    def _host_without_port(host: str) -> str:
        """Return *host* without any ``:port`` suffix, IPv6-bracket aware.

        ``"[::1]:8000"`` -> ``"::1"`` and ``"[::1]"`` -> ``"::1"``; a plain
        ``"example.com:8000"`` -> ``"example.com"``. A bare IPv6 literal
        without brackets (``"::1"``) has no unambiguous port to strip, so it
        is returned unchanged, as is a malformed bracketed host.
        """
        if host.startswith("["):
            end = host.find("]")
            if end == -1:
                return host
            return host[1:end]
        if host.count(":") == 1:
            return host.split(":", 1)[0]
        return host

    @staticmethod
    def _allowed_without_port(allowed_host: str) -> str:
        """No-port form of an allowed-host entry for the bracketed case.

        ``"[::1]"`` (bracketed, no port) compares as ``"::1"`` so it matches
        any port, mirroring a bare ``"localhost"`` entry. Entries that carry
        a port (``"localhost:8000"``, ``"[::1]:8000"``) are returned
        unchanged, preserving their port-specific meaning.
        """
        if allowed_host.startswith("[") and allowed_host.endswith("]"):
            return allowed_host[1:-1]
        return allowed_host

    @staticmethod
    def _host_matches(request_host: str, allowed_host: str) -> bool:
        """Check if request host matches allowed host pattern.

        Supports exact match and wildcard subdomain (e.g., *.example.com).
        """
        if allowed_host.startswith("*."):
            suffix = allowed_host[1:]  # ".example.com"
            return request_host == suffix[1:] or request_host.endswith(suffix)
        return request_host == allowed_host
