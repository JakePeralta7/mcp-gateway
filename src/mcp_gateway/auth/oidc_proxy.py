"""OIDC Authorization Server facade for MCP clients.

When ``GATEWAY_OIDC_CLIENT_ID`` is set, the gateway acts as a thin proxy
between MCP clients and the upstream OIDC provider (Keycloak).  This
eliminates Dynamic Client Registration (DCR) spam — every client receives
the same pre-registered ``client_id`` instead of creating a new Keycloak
client per connection.

The gateway serves:
- ``/.well-known/oauth-authorization-server`` — AS metadata (proxied from
  Keycloak, with URLs rewritten to point to the gateway)
- ``POST /oauth/register`` — DCR interception (returns pre-registered creds)
- ``GET /oauth/authorize`` — redirects browser to Keycloak login
- ``POST /oauth/token`` — proxies token exchange to Keycloak
"""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urlencode, urlparse

import httpx
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# AS metadata
# ---------------------------------------------------------------------------


def _oidc_discovery_url(issuer: str) -> str:
    """Build the OIDC Discovery URL for an issuer (Keycloak-style)."""
    return f"{issuer.rstrip('/')}/.well-known/openid-configuration"


async def _fetch_keycloak_metadata(issuer: str, ssl_verify: bool = True) -> dict[str, Any]:
    """Fetch and return Keycloak's OIDC Discovery document."""
    url = _oidc_discovery_url(issuer)
    async with httpx.AsyncClient(timeout=10.0, verify=ssl_verify) as client:
        resp = await client.get(url)
        resp.raise_for_status()
        return resp.json()


def _rewrite_metadata_urls(
    metadata: dict[str, Any],
    gateway_base: str,
    *,
    rewrite_authorize: bool = True,
    rewrite_register: bool = True,
) -> dict[str, Any]:
    """Rewrite upstream OIDC metadata URLs to point to the gateway."""
    gw = gateway_base.rstrip("/")
    result = dict(metadata)

    # Issuer → gateway
    result["issuer"] = gw

    # Authorization endpoint → gateway proxy
    if rewrite_authorize:
        result["authorization_endpoint"] = f"{gw}/oauth/authorize"

    # Registration endpoint → gateway proxy
    if rewrite_register:
        result["registration_endpoint"] = f"{gw}/oauth/register"

    # Token endpoint → gateway proxy (gateway injects client_secret)
    result["token_endpoint"] = f"{gw}/oauth/token"

    # Remove fields that might confuse clients
    result.pop("introspection_endpoint", None)
    result.pop("end_session_endpoint", None)
    result.pop("revocation_endpoint", None)

    return result


def as_metadata_endpoint(
    issuer_url: str,
    gateway_base_url: str,
    *,
    client_id: str = "",
    ssl_verify: bool = True,
):
    """Return a Starlette route handler for ``/.well-known/oauth-authorization-server``."""

    async def handler(request: Request) -> Response:
        try:
            metadata = await _fetch_keycloak_metadata(issuer_url, ssl_verify=ssl_verify)
        except Exception as exc:
            logger.error("Failed to fetch OIDC metadata from %s: %s", issuer_url, exc)
            return JSONResponse(
                {"error": "server_error", "error_description": "Failed to fetch upstream metadata"},
                status_code=502,
            )

        rewritten = _rewrite_metadata_urls(metadata, gateway_base_url)
        return JSONResponse(rewritten)

    return handler


# ---------------------------------------------------------------------------
# DCR interception
# ---------------------------------------------------------------------------


def dcr_endpoint(client_id: str):
    """Return a Starlette route handler for ``POST /oauth/register``.

    Returns the pre-registered ``client_id`` every time, ignoring the
    DCR payload's ``client_name``.  This eliminates Keycloak client spam.
    """

    async def handler(request: Request) -> Response:
        body = await request.json()
        redirect_uris = body.get("redirect_uris", [])

        logger.info(
            "DCR intercepted: client_name=%r, redirect_uris=%s",
            body.get("client_name"),
            redirect_uris,
        )

        return JSONResponse(
            {
                "client_id": client_id,
                "client_name": "mcp-gateway",
                "redirect_uris": redirect_uris,
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "token_endpoint_auth_method": "none",
            },
            status_code=201,
        )

    return handler


# ---------------------------------------------------------------------------
# Authorize redirect
# ---------------------------------------------------------------------------


def authorize_endpoint(issuer_url: str, client_id: str):
    """Return a Starlette route handler for ``GET /oauth/authorize``.

    Redirects the browser to the upstream authorization endpoint with
    the pre-registered ``client_id``.
    """

    async def handler(request: Request) -> Response:
        params = dict(request.query_params)

        kc_params: dict[str, str] = {
            "client_id": client_id,
            "response_type": params.get("response_type", "code"),
            "redirect_uri": params.get("redirect_uri", ""),
            "scope": params.get("scope", "openid"),
            "state": params.get("state", ""),
        }
        # Forward PKCE parameters
        for key in ("code_challenge", "code_challenge_method"):
            if key in params:
                kc_params[key] = params[key]

        auth_url = f"{issuer_url.rstrip('/')}/protocol/openid-connect/auth?{urlencode(kc_params)}"
        logger.info("Authorize redirect → %s", auth_url[:200])

        return RedirectResponse(url=auth_url, status_code=302)

    return handler


# ---------------------------------------------------------------------------
# Token proxy
# ---------------------------------------------------------------------------

_FORWARD_HEADERS = {
    "X-Forwarded-Proto": "https",
    "X-Forwarded-Host": "",
    "X-Forwarded-Port": "443",
}


def token_endpoint(
    issuer_url: str,
    gateway_public_url: str,
    *,
    client_id: str,
    client_secret: str,
    ssl_verify: bool = True,
):
    """Return a Starlette route handler for ``POST /oauth/token``.

    Proxies the token exchange to the upstream Keycloak endpoint,
    injecting the pre-registered ``client_id`` / ``client_secret`` so
    Keycloak accepts the confidential client grant.  The MCP client
    never sees the secret.
    """
    kc_base = f"{issuer_url.rstrip('/')}/protocol/openid-connect/token"

    # Derive the Keycloak external hostname from the issuer URL
    parsed = urlparse(issuer_url)
    kc_host = parsed.hostname or ""
    kc_port = str(parsed.port or (443 if parsed.scheme == "https" else 80))

    fwd_headers = {
        "X-Forwarded-Proto": parsed.scheme or "https",
        "X-Forwarded-Host": kc_host,
        "X-Forwarded-Port": kc_port,
    }

    async def handler(request: Request) -> Response:
        raw_body = await request.body()
        content_type = request.headers.get("content-type", "application/x-www-form-urlencoded")

        # Parse form body and inject confidential client credentials.
        # If the MCP client already sent a client_id, override it with
        # the pre-registered gateway client_id.
        from urllib.parse import parse_qs, urlencode

        params = parse_qs(raw_body.decode(), keep_blank_values=True)
        flat = {k: v[0] for k, v in params.items()}
        flat["client_id"] = client_id
        flat["client_secret"] = client_secret
        body = urlencode(flat).encode()

        logger.debug("Token proxy → %s (client_id=%s)", kc_base, client_id)

        async with httpx.AsyncClient(timeout=10.0, verify=ssl_verify) as client:
            resp = await client.post(
                kc_base,
                content=body,
                headers={**fwd_headers, "Content-Type": content_type},
            )

        # Filter hop-by-hop headers
        skip = {"transfer-encoding", "connection", "content-encoding", "content-length"}
        resp_headers = {k: v for k, v in resp.headers.items() if k.lower() not in skip}

        return Response(
            content=resp.content,
            status_code=resp.status_code,
            headers=resp_headers,
            media_type=resp.headers.get("content-type", "application/json"),
        )

    return handler
