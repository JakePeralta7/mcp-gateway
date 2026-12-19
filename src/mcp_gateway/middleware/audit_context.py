"""Request-scoped audit identity middleware."""

from __future__ import annotations

from collections.abc import Awaitable, Callable

from starlette.types import Receive, Scope, Send

from mcp_gateway.audit.record import audit_request_context

CallableNext = Callable[[Scope, Receive, Send], Awaitable[None]]


class AuditContextMiddleware:
    """Establish the transport half of the audit context for every request.

    Pure ASGI (not ``BaseHTTPMiddleware``) so the context is visible to the
    mounted MCP transport and to FastAPI dependency/auth handlers alike.
    """

    def __init__(self, app: CallableNext, *, trusted_proxies: str = "") -> None:
        self.app = app
        # Injected by the middleware registry from the composition root; the
        # safe default trusts no proxy (the direct peer wins).
        self.trusted_proxies = trusted_proxies

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        with audit_request_context(scope, trusted_proxies=self.trusted_proxies):
            await self.app(scope, receive, send)
