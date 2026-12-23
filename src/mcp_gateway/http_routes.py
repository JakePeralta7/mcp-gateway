"""Non-router HTTP routes registered directly on the gateway app.

``/metrics`` and the OAuth2 protected-resource / AS-facade route family are
plain Starlette handlers built from factories in their feature modules, so
they cannot be composition features (which include ``APIRouter`` instances).
This module is their single registration home: route predicates come from
the auth registry, handler construction stays in ``auth.oidc_proxy`` /
``auth.oauth_metadata``, and ``main.py`` only passes the settings snapshot.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from mcp_gateway.auth.oauth_metadata import prm_endpoint
from mcp_gateway.auth.oidc_proxy import (
    TokenExchanger,
    as_metadata_endpoint,
    authorize_endpoint,
    callback_endpoint,
    dcr_endpoint,
    token_endpoint,
)
from mcp_gateway.auth.registry import as_facade_enabled, oauth_routes_enabled
from mcp_gateway.auth.resource_binding import ResourcePolicy
from mcp_gateway.metrics import metrics_endpoint

if TYPE_CHECKING:
    from fastapi import FastAPI

    from mcp_gateway.auth.oidc_discovery import OidcDiscovery


@dataclass(frozen=True)
class HttpRouteContext:
    """Settings snapshot the OAuth route family is built from."""

    agent_auth_mode: str
    oidc_issuer_url: str
    oidc_client_id: str
    oidc_client_secret: str
    oidc_agent_redirect_uri: str
    oidc_ssl_verify: bool
    resource_base: str
    prm_url: str
    oidc_discovery: OidcDiscovery | None = None
    #: Optional per-agent binding hook for the facade token endpoint.
    token_exchanger: TokenExchanger | None = None


def register_http_routes(app: FastAPI, context: HttpRouteContext) -> None:
    """Register ``/metrics`` and (when configured) the OAuth route family."""
    # Prometheus metrics endpoint (public, no auth)
    app.add_route("/metrics", metrics_endpoint, methods=["GET"])

    auth_context = {
        "agent_auth_mode": context.agent_auth_mode,
        "oidc_issuer_url": context.oidc_issuer_url,
        "oidc_client_id": context.oidc_client_id,
    }
    if not oauth_routes_enabled(auth_context):
        return

    resource_base = context.resource_base
    resource_policy = ResourcePolicy(resource_base)
    # When the AS facade is active, point authorization_servers at the
    # gateway so MCP clients talk to us for discovery/DCR/authorize.
    as_servers = [resource_base] if as_facade_enabled(auth_context) else [context.oidc_issuer_url]

    app.add_route(
        context.prm_url,
        prm_endpoint(
            resource_url=resource_policy.prm_resource,
            authorization_servers=as_servers,
            scopes_supported=["openid", "profile", "email"],
        ),
    )

    if not as_facade_enabled(auth_context):
        return

    # OIDC AS facade endpoints — intercept DCR, proxy authorize/token.
    # MCP clients use the dedicated loopback callback; admin UI login keeps
    # its own oidc_redirect_uri.
    # Fixed callback registered with the provider: it receives the
    # upstream authorization response so the facade can rewrite `iss`
    # before handing the code to the MCP client's loopback listener.
    upstream_redirect_uri = f"{resource_base}/oauth/callback"
    app.add_route(
        "/.well-known/oauth-authorization-server",
        as_metadata_endpoint(
            issuer_url=context.oidc_issuer_url,
            gateway_base_url=resource_base,
            client_id=context.oidc_client_id,
            ssl_verify_default=context.oidc_ssl_verify,
            discovery=context.oidc_discovery,
        ),
    )
    app.add_route(
        "/oauth/register",
        dcr_endpoint(
            client_id=context.oidc_client_id,
            redirect_uri=context.oidc_agent_redirect_uri,
        ),
        methods=["POST"],
    )
    app.add_route(
        "/oauth/authorize",
        authorize_endpoint(
            issuer_url=context.oidc_issuer_url,
            client_id=context.oidc_client_id,
            redirect_uri=context.oidc_agent_redirect_uri,
            upstream_redirect_uri=upstream_redirect_uri,
            resource_policy=resource_policy,
            ssl_verify_default=context.oidc_ssl_verify,
            discovery=context.oidc_discovery,
        ),
        methods=["GET"],
    )
    app.add_route(
        "/oauth/callback",
        callback_endpoint(
            issuer_url=context.oidc_issuer_url,
            client_redirect_uri=context.oidc_agent_redirect_uri,
            gateway_base_url=resource_base,
        ),
        methods=["GET"],
    )
    app.add_route(
        "/oauth/token",
        token_endpoint(
            issuer_url=context.oidc_issuer_url,
            gateway_public_url=resource_base,
            client_id=context.oidc_client_id,
            client_secret=context.oidc_client_secret,
            redirect_uri=context.oidc_agent_redirect_uri,
            upstream_redirect_uri=upstream_redirect_uri,
            resource_policy=resource_policy,
            exchange_token=context.token_exchanger,
            ssl_verify_default=context.oidc_ssl_verify,
            discovery=context.oidc_discovery,
        ),
        methods=["POST"],
    )
