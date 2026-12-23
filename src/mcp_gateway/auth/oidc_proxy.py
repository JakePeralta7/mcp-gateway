"""OIDC Authorization Server facade for MCP clients.

When ``oidc_client_id`` is set in Settings, the gateway acts as a thin proxy
between MCP clients and the upstream OIDC provider. This eliminates Dynamic
Client Registration (DCR) spam — every client receives the same pre-registered
``client_id`` instead of creating a new provider client per connection. All
provider endpoints are read from ``/.well-known/openid-configuration``.

The gateway serves:
- ``/.well-known/oauth-authorization-server`` — AS metadata (proxied from the
  provider, with gateway-facing URLs rewritten)
- ``POST /oauth/register`` — DCR interception (returns pre-registered creds)
- ``GET /oauth/authorize`` — redirects browser to the provider's authorize URL
- ``POST /oauth/token`` — proxies token exchange to the provider's token URL
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlencode, urlparse

import httpx
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response

from mcp_gateway.auth.oidc_discovery import DiscoveryError, OidcDiscovery
from mcp_gateway.auth.resource_binding import ResourceError, ResourcePolicy
from mcp_gateway.config import validate_config_snapshot
from mcp_gateway.security.tls import oidc_ssl_verify

logger = logging.getLogger(__name__)

#: Re-binds a validated upstream access token to a resource (agent URL or the
#: PRM root) and returns the replacement bearer, or None to keep the upstream
#: token. Implemented at the composition root; never receives logging.
TokenExchanger = Callable[[str, str], Awaitable[str | None]]


def _verify(ssl_verify: bool | str | None, configured: bool) -> bool | str:
    """Resolve deferred TLS verification (None -> trusted-CA bundle/configured)."""
    return oidc_ssl_verify(configured) if ssl_verify is None else ssl_verify


# ---------------------------------------------------------------------------
# OAuth request validation
# ---------------------------------------------------------------------------


def _oauth_error(
    description: str, status_code: int = 400, *, error: str = "invalid_request"
) -> JSONResponse:
    """Return a standards-shaped OAuth error instead of an HTML redirect."""
    return JSONResponse(
        {"error": error, "error_description": description},
        status_code=status_code,
    )


def _validated_resource(
    values: list[str], policy: ResourcePolicy | None
) -> tuple[str | None, JSONResponse | None]:
    """Validate ``resource`` parameters, returning the target or an error."""
    if policy is None:
        return None, None
    try:
        return policy.select(values), None
    except ResourceError as exc:
        return None, _oauth_error(str(exc), error=exc.error)


def _is_loopback_uri(uri: str) -> bool:
    """RFC 8252 loopback redirect: http is allowed only on a loopback host."""
    parsed = urlparse(uri)
    return (
        parsed.scheme == "http"
        and parsed.hostname in {"127.0.0.1", "::1", "localhost"}
        and not parsed.username
        and not parsed.password
    )


def valid_redirect_uri(candidate: str, expected: str) -> bool:
    """Only accept the exact configured redirect URI over HTTPS or loopback HTTP.

    Reflecting a client-supplied ``redirect_uri`` turns the AS facade into an
    open redirect and enables confused-deputy token theft. The configured value
    is the single source of truth; non-loopback plaintext HTTP is rejected even
    if an operator mistakenly configures it. The whole string must match, so a
    query component in a configured URI is safe to accept — config does.
    """
    if not candidate or not expected or candidate != expected:
        return False
    # Config is the source of truth for what an operator may set. Reuse its
    # validator so a value accepted at config-write time is never rejected here
    # for a reason config itself would have caught. The remaining checks below
    # are facade-specific (no reflected/open-redirect URI).
    try:
        validate_config_snapshot(
            {
                "agent_auth_mode": "oauth2",
                "oidc_issuer_url": "https://config.invalid",
                "oidc_client_id": "config-check",
                "oidc_redirect_uri": "https://admin.invalid/callback",
                "oidc_agent_redirect_uri": expected,
            }
        )
    except ValueError:
        return False
    parsed = urlparse(candidate)
    if parsed.username or parsed.password:
        return False
    if parsed.scheme == "https":
        return bool(parsed.hostname)
    return _is_loopback_uri(candidate)


# ---------------------------------------------------------------------------
# AS metadata
# ---------------------------------------------------------------------------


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

    # The gateway intercepts the upstream response at /oauth/callback and
    # re-issues `iss` as the facade issuer before redirecting to the client, so
    # RFC 9207 checks see the issuer advertised here.
    result["authorization_response_iss_parameter_supported"] = True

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
    ssl_verify: bool | str | None = None,
    ssl_verify_default: bool = True,
    discovery: OidcDiscovery | None = None,
):
    """Return a Starlette route handler for ``/.well-known/oauth-authorization-server``."""
    loader = discovery or OidcDiscovery(
        issuer_url, ssl_verify=ssl_verify, ssl_verify_default=ssl_verify_default
    )

    async def handler(request: Request) -> Response:
        try:
            doc = await loader.get()
        except DiscoveryError as exc:
            logger.error("Failed to load OIDC discovery from %s: %s", issuer_url, exc)
            return JSONResponse(
                {"error": "server_error", "error_description": "Failed to fetch upstream metadata"},
                status_code=502,
            )

        rewritten = _rewrite_metadata_urls(doc.metadata, gateway_base_url)
        return JSONResponse(rewritten)

    return handler


# ---------------------------------------------------------------------------
# DCR interception
# ---------------------------------------------------------------------------


def dcr_endpoint(client_id: str, redirect_uri: str):
    """Return a Starlette route handler for ``POST /oauth/register``.

    Returns the pre-registered ``client_id`` and the configured redirect URI.
    Client-supplied redirect URIs are validated but never reflected, which
    eliminates Keycloak client spam without creating an open redirect.
    """

    async def handler(request: Request) -> Response:
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001 - unparseable body is treated as empty below
            body = {}
        if not isinstance(body, dict):
            body = {}

        supplied = body.get("redirect_uris") or []
        if isinstance(supplied, str):
            supplied = [supplied]
        if not isinstance(supplied, list) or any(not isinstance(uri, str) for uri in supplied):
            return _oauth_error("redirect_uris must be a list of strings")
        if any(not valid_redirect_uri(uri, redirect_uri) for uri in supplied):
            return _oauth_error("redirect_uri is not allowed")

        logger.info(
            "DCR intercepted: client_name=%r, redirect_uris=%s",
            body.get("client_name"),
            supplied,
        )

        return JSONResponse(
            {
                "client_id": client_id,
                "client_name": "mcp-gateway",
                "redirect_uris": [redirect_uri],
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "code_challenge_methods_supported": ["S256"],
                "token_endpoint_auth_method": "none",
            },
            status_code=201,
        )

    return handler


# ---------------------------------------------------------------------------
# Authorize redirect
# ---------------------------------------------------------------------------


def authorize_endpoint(
    issuer_url: str,
    client_id: str,
    redirect_uri: str,
    *,
    upstream_redirect_uri: str | None = None,
    resource_policy: ResourcePolicy | None = None,
    ssl_verify: bool | str | None = None,
    ssl_verify_default: bool = True,
    discovery: OidcDiscovery | None = None,
):
    """Return a Starlette route handler for ``GET /oauth/authorize``.

    Redirects the browser to the upstream authorization endpoint after
    validating the exact client redirect URI, response type, state and PKCE
    challenge. The upstream request uses ``upstream_redirect_uri`` so the
    provider's response lands at the gateway callback, which can rewrite the
    RFC 9207 ``iss`` parameter to the facade issuer.
    """
    loader = discovery or OidcDiscovery(
        issuer_url, ssl_verify=ssl_verify, ssl_verify_default=ssl_verify_default
    )

    async def handler(request: Request) -> Response:
        params = dict(request.query_params)

        if not valid_redirect_uri(params.get("redirect_uri", ""), redirect_uri):
            return _oauth_error("redirect_uri is not allowed")
        if params.get("response_type") != "code":
            return _oauth_error("response_type must be code")
        if not params.get("state"):
            return _oauth_error("state is required")
        code_challenge = params.get("code_challenge", "")
        if not code_challenge or len(code_challenge) < 43:
            return _oauth_error("PKCE code_challenge is required")
        if params.get("code_challenge_method", "S256") != "S256":
            return _oauth_error("code_challenge_method must be S256")

        # RFC 8707: resource indicators must name this gateway's protected
        # resource (PRM root) or one of its agent endpoints. They are still
        # consumed at the facade and never forwarded to the provider.
        _resource, resource_error = _validated_resource(
            request.query_params.getlist("resource"), resource_policy
        )
        if resource_error is not None:
            return resource_error

        try:
            authorization_endpoint = (await loader.get()).authorization_endpoint
        except DiscoveryError as exc:
            logger.error("Failed to load OIDC discovery from %s: %s", issuer_url, exc)
            return _oauth_error("Failed to resolve the authorization server", status_code=502)

        upstream_params: dict[str, str | list[str]] = {
            "client_id": client_id,
            "response_type": "code",
            "redirect_uri": upstream_redirect_uri or redirect_uri,
            "scope": params.get("scope", "openid"),
            "state": params["state"],
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
        }
        # The OIDC nonce must reach the provider. RFC 8707 resource indicators
        # target the gateway's own MCP resource; OIDC providers such as Pocket
        # ID reject unknown resource values, so consume them at the facade
        # instead of forwarding them upstream.
        nonce = request.query_params.getlist("nonce")
        if len(nonce) == 1:
            upstream_params["nonce"] = nonce[0]
        elif nonce:
            upstream_params["nonce"] = nonce

        separator = "&" if "?" in authorization_endpoint else "?"
        auth_url = f"{authorization_endpoint}{separator}{urlencode(upstream_params, doseq=True)}"
        logger.info("Authorize redirect → %s", auth_url[:200])

        return RedirectResponse(url=auth_url, status_code=302)

    return handler


# ---------------------------------------------------------------------------
# Gateway callback (RFC 9207 issuer rewriting)
# ---------------------------------------------------------------------------


def callback_endpoint(
    issuer_url: str,
    client_redirect_uri: str,
    gateway_base_url: str,
):
    """Return a handler for the fixed upstream callback at ``/oauth/callback``.

    The provider sends its own ``iss`` in the authorization response. Clients
    of the facade expect ``iss`` to be the facade issuer (RFC 9207), so this
    handler validates the upstream issuer, drops it, and re-issues the response
    to the configured client callback with ``iss`` set to the gateway. The
    destination is always the configured URI — never a client-supplied value.
    """

    async def handler(request: Request) -> Response:
        params = dict(request.query_params)

        upstream_iss = params.get("iss")
        if upstream_iss and upstream_iss.rstrip("/") != issuer_url.rstrip("/"):
            logger.warning(
                "Rejected authorization response from unexpected issuer %r", upstream_iss
            )
            return _oauth_error("issuer mismatch in authorization response", status_code=400)

        forward: dict[str, str | list[str]]
        if params.get("error"):
            forward = {"error": params["error"]}
            for key in ("error_description", "error_uri", "state", "nonce", "resource"):
                values = request.query_params.getlist(key)
                if len(values) == 1:
                    forward[key] = values[0]
                elif values:
                    forward[key] = values
        else:
            code = params.get("code")
            if not code:
                return _oauth_error("missing authorization code")
            forward = {"code": code, "iss": gateway_base_url.rstrip("/")}
            for key in ("state", "scope", "nonce", "resource"):
                values = request.query_params.getlist(key)
                if len(values) == 1:
                    forward[key] = values[0]
                elif values:
                    forward[key] = values

        separator = "&" if "?" in client_redirect_uri else "?"
        return RedirectResponse(
            url=f"{client_redirect_uri}{separator}{urlencode(forward, doseq=True)}",
            status_code=302,
        )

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
    redirect_uri: str,
    resource_policy: ResourcePolicy | None = None,
    exchange_token: TokenExchanger | None = None,
    ssl_verify: bool | str | None = None,
    ssl_verify_default: bool = True,
    discovery: OidcDiscovery | None = None,
    upstream_redirect_uri: str | None = None,
):
    """Return a Starlette route handler for ``POST /oauth/token``.

    Proxies the token exchange to the upstream endpoint from the issuer's
    discovery document, injecting the pre-registered ``client_id`` /
    ``client_secret`` so the provider accepts the confidential client grant.
    The MCP client never sees the secret. ``redirect_uri`` is validated against
    the configured client callback; the provider sees ``upstream_redirect_uri``
    so it matches the authorize request that reached the gateway callback.

    ``resource`` values are validated against the gateway's resource policy.
    When one is present and ``exchange_token`` is supplied, a successful
    upstream response has its ``access_token`` replaced by a gateway-minted
    token bound to that resource (per-agent binding).
    """
    loader = discovery or OidcDiscovery(
        issuer_url, ssl_verify=ssl_verify, ssl_verify_default=ssl_verify_default
    )

    async def handler(request: Request) -> Response:
        raw_body = await request.body()
        content_type = request.headers.get("content-type", "application/x-www-form-urlencoded")

        # Parse form body and inject confidential client credentials.
        # If the MCP client already sent a client_id, override it with
        # the pre-registered gateway client_id.
        from urllib.parse import parse_qs, urlencode

        params = parse_qs(raw_body.decode(), keep_blank_values=True)

        def first(name: str) -> str:
            values = params.get(name)
            return values[0] if values else ""

        supplied_client_id = first("client_id")
        if supplied_client_id and supplied_client_id != client_id:
            return _oauth_error("unknown client_id", status_code=401)

        resource, resource_error = _validated_resource(params.get("resource", []), resource_policy)
        if resource_error is not None:
            return resource_error

        grant_type = first("grant_type")
        if grant_type == "authorization_code":
            code_verifier = first("code_verifier")
            if len(code_verifier) < 43:
                return _oauth_error("PKCE code_verifier is required")
            if not valid_redirect_uri(first("redirect_uri"), redirect_uri):
                return _oauth_error("redirect_uri is not allowed")
        elif grant_type == "refresh_token":
            # PKCE applies to the initial code exchange, not refresh grants.
            pass
        else:
            return _oauth_error("unsupported grant_type")

        try:
            token_url = (await loader.get()).token_endpoint
        except DiscoveryError as exc:
            logger.error("Failed to load OIDC discovery from %s: %s", issuer_url, exc)
            return _oauth_error("Failed to resolve the authorization server", status_code=502)

        parsed = urlparse(token_url)
        fwd_headers = {
            "X-Forwarded-Proto": parsed.scheme or "https",
            "X-Forwarded-Host": parsed.hostname or "",
            "X-Forwarded-Port": str(parsed.port or (443 if parsed.scheme == "https" else 80)),
        }

        # Override only the credentials and callback; every other client field
        # (including nonce) goes upstream unchanged. RFC 8707 `resource`
        # indicators name the gateway resource and are consumed at the facade:
        # OIDC providers may reject unknown resource values at the token
        # endpoint, so never forward them (they were validated above).
        params["client_id"] = [client_id]
        params["client_secret"] = [client_secret]
        if upstream_redirect_uri and "redirect_uri" in params:
            params["redirect_uri"] = [upstream_redirect_uri]
        params.pop("resource", None)
        body = urlencode(params, doseq=True).encode()

        logger.debug("Token proxy → %s (client_id=%s)", token_url, client_id)

        async with httpx.AsyncClient(
            timeout=10.0, verify=_verify(ssl_verify, ssl_verify_default)
        ) as client:
            resp = await client.post(
                token_url,
                content=body,
                headers={**fwd_headers, "Content-Type": content_type},
            )

        content = resp.content
        if resource is not None and exchange_token is not None and 200 <= resp.status_code < 300:
            content = await _rebind_access_token(resp.content, resource, exchange_token)

        # Filter hop-by-hop headers
        skip = {"transfer-encoding", "connection", "content-encoding", "content-length"}
        resp_headers = {k: v for k, v in resp.headers.items() if k.lower() not in skip}

        return Response(
            content=content,
            status_code=resp.status_code,
            headers=resp_headers,
            media_type=resp.headers.get("content-type", "application/json"),
        )

    return handler


async def _rebind_access_token(
    content: bytes, resource: str, exchange_token: TokenExchanger
) -> bytes:
    """Replace a successful token response's bearer with a resource-bound one.

    Any failure (non-JSON body, no access token, exchange error) returns the
    upstream body unchanged: minting is a hardening layer, never a reason to
    break a working token exchange. Tokens are never logged.
    """
    try:
        payload = json.loads(content)
    except ValueError:
        return content
    if not isinstance(payload, dict) or not isinstance(payload.get("access_token"), str):
        return content
    try:
        minted = await exchange_token(payload["access_token"], resource)
    except Exception:  # noqa: BLE001 - keep the upstream token on any mint failure
        logger.warning("Resource-bound token exchange failed; returning upstream token")
        return content
    if not minted:
        return content
    payload["access_token"] = minted
    return json.dumps(payload).encode()
