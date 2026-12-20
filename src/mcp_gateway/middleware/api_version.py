"""Additive ``/api/v1`` public prefix (hub ADR 0022).

The public programmatic contract is versioned under ``/api/v1``. Existing
routers stay registered under ``/api`` so the admin UI, session routes and
every current caller keep their exact paths; this pure-ASGI middleware
rewrites ``/api/v1/...`` onto ``/api/...`` before routing, so both prefixes
reach the same handler with the same response. It deliberately never touches
``/mcp``, ``/oauth`` or ``/.well-known`` paths.
"""

from __future__ import annotations

from starlette.types import ASGIApp, Receive, Scope, Send

API_PREFIX = "/api"
API_VERSION_PREFIX = "/api/v1"


def versioned_path(path: str) -> str | None:
    """The internal path for an ``/api/v1`` path, or None when not versioned."""
    if path == API_VERSION_PREFIX:
        return API_PREFIX
    if path.startswith(API_VERSION_PREFIX + "/"):
        return API_PREFIX + path[len(API_VERSION_PREFIX) :]
    return None


class ApiVersionMiddleware:
    """Rewrite the additive ``/api/v1`` prefix to the canonical router path."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            rewritten = versioned_path(scope.get("path", ""))
            if rewritten is not None:
                scope = dict(scope)
                scope["path"] = rewritten
                scope["raw_path"] = rewritten.encode("latin-1")
        await self.app(scope, receive, send)
