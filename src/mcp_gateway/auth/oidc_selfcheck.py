"""Startup diagnostics for the OIDC / AS-facade configuration.

The documented OpenCode auth loop is a configuration mismatch that only shows
up later as a generic 401: the provider stamps a different ``aud`` than
``oidc_audience``, the issuer URL disagrees with discovery, a requested scope
is not advertised, or the token endpoint rejects the facade's
``client_secret_post``. This module loads discovery once at startup and logs a
clear warning for each finding. It is advisory only: findings never block
startup, and no secret or token is ever read or logged.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence

from mcp_gateway.auth.oidc_discovery import OidcDiscovery

logger = logging.getLogger(__name__)

#: Legacy shipped default for ``oidc_audience`` before the facade accepted the
#: client id as an audience too.
LEGACY_DEFAULT_AUDIENCE = "mcp-gateway"

#: Bound on the startup discovery fetch so an unreachable IdP cannot stall boot.
SELF_CHECK_TIMEOUT_SECONDS = 5.0


def _metadata_list(metadata: dict, key: str) -> list[str]:
    value = metadata.get(key)
    if isinstance(value, list):
        return [item for item in value if isinstance(item, str)]
    return []


async def collect_oidc_warnings(
    *,
    discovery: OidcDiscovery,
    issuer_url: str,
    client_id: str,
    audiences: Sequence[str],
    requested_scopes: Sequence[str],
    facade_enabled: bool,
    client_secret_configured: bool,
    deadline_seconds: float = SELF_CHECK_TIMEOUT_SECONDS,
) -> list[str]:
    """Return human-readable findings for a suspicious OIDC configuration."""
    try:
        doc = await asyncio.wait_for(discovery.get(), timeout=deadline_seconds)
    except Exception as exc:  # noqa: BLE001 - advisory check, never fatal
        # Best-effort: an unreachable or invalid discovery document is itself
        # worth one warning, but startup continues and later requests surface
        # the real error. Only the issuer URL (not secret) is included.
        return [f"could not load discovery from {issuer_url!r}: {exc}"]

    warnings: list[str] = []
    metadata = doc.metadata
    expected_issuer = issuer_url.rstrip("/")
    if doc.issuer.rstrip("/") != expected_issuer:
        warnings.append(
            f"discovery issuer {doc.issuer!r} does not match oidc_issuer_url "
            f"{expected_issuer!r}; every OIDC request will fail issuer validation"
        )

    if facade_enabled:
        if not audiences:
            warnings.append(
                "AS facade is enabled but no accepted audience is configured; "
                "set oidc_audience to the value your IdP puts in the access-token "
                "aud claim (often oidc_client_id)"
            )
        elif client_id and client_id not in audiences:
            warnings.append(
                f"oidc_client_id {client_id!r} is not among the accepted audiences "
                f"{list(audiences)!r}; tokens carrying aud={client_id!r} will be "
                "rejected with audience_mismatch"
            )
        if (
            LEGACY_DEFAULT_AUDIENCE in audiences
            and client_id
            and client_id != LEGACY_DEFAULT_AUDIENCE
        ):
            warnings.append(
                "oidc_audience is still the legacy default "
                f"{LEGACY_DEFAULT_AUDIENCE!r}; the facade now also accepts "
                f"oidc_client_id {client_id!r}, but if your IdP issues a third "
                "audience value agent auth will fail with audience_mismatch"
            )
        auth_methods = _metadata_list(metadata, "token_endpoint_auth_methods_supported")
        if client_secret_configured and auth_methods and "client_secret_post" not in auth_methods:
            warnings.append(
                "the token endpoint does not advertise client_secret_post "
                f"(supported: {auth_methods!r}) but the facade sends the client "
                "secret in the request body; token exchange may fail"
            )

    advertised_scopes = set(_metadata_list(metadata, "scopes_supported"))
    if advertised_scopes:
        for scope in requested_scopes:
            if scope not in advertised_scopes:
                warnings.append(
                    f"scope {scope!r} is requested by the MCP 401 challenge but the "
                    "issuer does not advertise it in scopes_supported"
                )
    return warnings


async def run_oidc_self_check(
    *,
    discovery: OidcDiscovery,
    issuer_url: str,
    client_id: str,
    audiences: Sequence[str],
    requested_scopes: Sequence[str],
    facade_enabled: bool,
    client_secret_configured: bool,
    deadline_seconds: float = SELF_CHECK_TIMEOUT_SECONDS,
) -> list[str]:
    """Collect and log OIDC findings at warning level; returns them for tests."""
    warnings = await collect_oidc_warnings(
        discovery=discovery,
        issuer_url=issuer_url,
        client_id=client_id,
        audiences=audiences,
        requested_scopes=requested_scopes,
        facade_enabled=facade_enabled,
        client_secret_configured=client_secret_configured,
        deadline_seconds=deadline_seconds,
    )
    for warning in warnings:
        logger.warning("OIDC configuration self-check: %s", warning)
    if not warnings:
        logger.info("OIDC configuration self-check passed")
    return warnings
