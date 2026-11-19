"""OAuth 2.0 Protected Resource Metadata (RFC 9728).

Serves the ``/.well-known/oauth-protected-resource`` endpoint that MCP clients
use to discover the authorization server associated with this gateway.
"""

from __future__ import annotations

from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse


def protected_resource_metadata(
    resource_url: str,
    authorization_servers: list[str],
    scopes_supported: list[str] | None = None,
) -> dict[str, Any]:
    """Build an RFC 9728 Protected Resource Metadata document."""
    doc: dict[str, Any] = {
        "resource": resource_url,
        "authorization_servers": authorization_servers,
        "bearer_methods_supported": ["header"],
    }
    if scopes_supported:
        doc["scopes_supported"] = scopes_supported
    return doc


def prm_endpoint(
    resource_url: str,
    authorization_servers: list[str],
    scopes_supported: list[str] | None = None,
):
    """Return a Starlette route handler that serves the PRM document."""

    async def handler(request: Request) -> JSONResponse:
        doc = protected_resource_metadata(
            resource_url=resource_url,
            authorization_servers=authorization_servers,
            scopes_supported=scopes_supported,
        )
        return JSONResponse(doc)

    return handler
