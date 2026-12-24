"""``Cache-Control: no-store`` for token-authenticated responses (hub ADR 0022).

The auth dependency marks request state (``auth_method = "token"``) only after
a bearer token has been validated and authorized. This raw-ASGI middleware
sits outside routing and stamps the response start, so every token-
authenticated response -- success or canonical error envelope -- is
uncacheable, without touching session-cookie or agent ``/mcp`` responses
(the agent data plane authenticates with ``mcpk_`` keys, not REST tokens).
"""

from __future__ import annotations

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send


class NoStoreMiddleware:
    """Add ``Cache-Control: no-store`` to token-authenticated HTTP responses."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_no_store(message: Message) -> None:
            if message["type"] == "http.response.start":
                state = scope.get("state") or {}
                if state.get("auth_method") == "token":
                    headers = MutableHeaders(scope=message)
                    headers["Cache-Control"] = "no-store"
            await send(message)

        await self.app(scope, receive, send_no_store)
