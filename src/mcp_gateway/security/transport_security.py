"""Transport security middleware for Streamable HTTP endpoints.

Validates Origin and Host headers per MCP Streamable HTTP specification
and RFC 9728. Rejects requests with invalid origins/hosts.

Host matching (exact entries plus ``*.`` wildcard subdomains) and Origin
allowlist normalization come from the shared ``quoin-net`` package
(ADR 0019); the gateway keeps its allowlists, its MCP-path scoping and its
JSON error responses.
"""

from __future__ import annotations

import logging
from collections.abc import Callable

from quoin_net import host_matches, origin_allowed, parse_host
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

        # Origin validation (browser clients). An absent Origin is allowed:
        # non-browser clients do not send one. The allowlist is exact (no
        # wildcard); entries and the request are compared as normalized
        # (scheme, host, effective port) tuples.
        origin = request.headers.get("origin")
        if origin and not origin_allowed(origin, self.allowed_origins):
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
            )

        # Host validation
        host = request.headers.get("host")
        if host and not host_matches(host, self.allowed_hosts):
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
            )

        return await call_next(request)

    @staticmethod
    def _host_without_port(host: str) -> str:
        """Return *host* without any ``:port`` suffix, IPv6-bracket aware.

        Kept as the documented gateway helper (and pinned by
        tests/static/test_security_unit.py); the bracket-aware parsing itself
        is quoin-net's ``parse_host``. ``"[::1]:8000"`` -> ``"::1"`` and
        ``"[::1]"`` -> ``"::1"``; ``"example.com:8000"`` -> ``"example.com"``.
        A bare IPv6 literal without brackets (``"::1"``) has no unambiguous
        port to strip, so it is returned unchanged, as is a malformed
        bracketed host.
        """
        parsed = parse_host(host)
        return parsed.host if parsed is not None else host
