"""Gateway-side OIDC/JWKS TLS trust.

Owns the trust bundle used by the gateway's own outbound OIDC HTTP clients.
Container-side CA bundle and path/env handling lives in ``mcps.ca_bundle``;
this module knows nothing about MCP containers.
"""

from __future__ import annotations

#: Host-side bundle currently trusted by the gateway's own OIDC HTTP clients.
#: Set at startup and whenever trusted CAs are added/removed. This is separate
#: from the manager's container-side path so OIDC calls can resolve it at
#: request time (routes are built before the lifespan loads the DB).
_gateway_ca_bundle: str | None = None


def set_gateway_ca_bundle(path: str | None) -> None:
    """Remember the bundle used by the gateway's own OIDC/JWKS TLS clients."""
    global _gateway_ca_bundle
    _gateway_ca_bundle = path


def oidc_ssl_verify(configured: bool) -> bool | str:
    """TLS verification for the gateway's OIDC HTTP clients.

    Trusted CAs from the database are honoured for login, token exchange and
    AS metadata too, not just for JWT/JWKS validation and MCP containers. A
    bundle path is returned when one is active; otherwise the caller-provided
    configured boolean applies (never the process settings singleton).
    """
    return _gateway_ca_bundle or configured


def resolve_oidc_ssl_verify(ssl_verify: bool | str | None, configured: bool) -> bool | str:
    """Resolve deferred TLS verification (None -> trusted-CA bundle/configured)."""
    return oidc_ssl_verify(configured) if ssl_verify is None else ssl_verify
