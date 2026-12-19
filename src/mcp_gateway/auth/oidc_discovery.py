"""OIDC discovery document loading for the gateway's OAuth flows.

The issuer's ``.well-known/openid-configuration`` document is the source of
truth for JWKS, authorization and token endpoint URLs. Deriving those from the
issuer with Keycloak-specific paths breaks with any other provider (for example
Pocket ID). A single cached loader is shared by the JWT validator and the
authorization-server facade so all paths agree.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

import httpx

from mcp_gateway.security.tls import oidc_ssl_verify

logger = logging.getLogger(__name__)

DEFAULT_DISCOVERY_CACHE_TTL = 300


class DiscoveryError(Exception):
    """Raised when the issuer discovery document is unusable."""


@dataclass(frozen=True)
class OidcDiscoveryDoc:
    """The validated subset of the discovery document used by the gateway."""

    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str
    metadata: dict[str, Any]


class OidcDiscovery:
    """Fetch and cache ``{issuer}/.well-known/openid-configuration``."""

    def __init__(
        self,
        issuer_url: str,
        *,
        cache_ttl: int = DEFAULT_DISCOVERY_CACHE_TTL,
        ssl_verify: bool | str | None = None,
        ssl_verify_default: bool = True,
    ) -> None:
        self.issuer_url = issuer_url.rstrip("/")
        self.cache_ttl = cache_ttl
        # None means "resolve at request time" so trusted CAs loaded during
        # startup are honoured without rebuilding the validator/facade.
        # ``ssl_verify_default`` is the configured fallback injected by the
        # composition root; it never reads the process settings singleton.
        self.ssl_verify = ssl_verify
        self.ssl_verify_default = ssl_verify_default
        self._doc: OidcDiscoveryDoc | None = None
        self._fetched_at = 0.0
        self._http: httpx.AsyncClient | None = None

    def set_ssl_verify(self, ssl_verify: bool | str | None) -> None:
        """Update TLS verification and drop the cached HTTP client."""
        if self.ssl_verify == ssl_verify:
            return
        self.ssl_verify = ssl_verify
        self._http = None

    async def _get_http(self) -> httpx.AsyncClient:
        if self._http is None or self._http.is_closed:
            verify = (
                oidc_ssl_verify(self.ssl_verify_default)
                if self.ssl_verify is None
                else self.ssl_verify
            )
            self._http = httpx.AsyncClient(timeout=10.0, verify=verify)
        return self._http

    async def get(self, *, force: bool = False) -> OidcDiscoveryDoc:
        """Return cached discovery data, fetching it on the first call.

        ``force`` bypasses the cache (used by the JWT validator when a token
        fails against the cached JWKS, in case the provider rotated both its
        signing keys and the ``jwks_uri`` that serves them).
        """
        now = time.monotonic()
        if not force and self._doc is not None and now - self._fetched_at < self.cache_ttl:
            return self._doc

        url = f"{self.issuer_url}/.well-known/openid-configuration"
        try:
            response = await (await self._get_http()).get(url)
            response.raise_for_status()
            metadata = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise DiscoveryError(f"Failed to fetch OIDC discovery from {url}: {exc}") from exc

        if not isinstance(metadata, dict):
            raise DiscoveryError(f"Invalid OIDC discovery document from {url}")

        issuer = metadata.get("issuer")
        if not isinstance(issuer, str) or issuer.rstrip("/") != self.issuer_url:
            raise DiscoveryError(
                f"OIDC discovery issuer mismatch: expected {self.issuer_url!r}, got {issuer!r}"
            )

        missing = [
            key
            for key in ("authorization_endpoint", "token_endpoint", "jwks_uri")
            if not isinstance(metadata.get(key), str) or not metadata[key]
        ]
        if missing:
            raise DiscoveryError(f"OIDC discovery document is missing {', '.join(missing)}")

        doc = OidcDiscoveryDoc(
            issuer=issuer,
            authorization_endpoint=metadata["authorization_endpoint"],
            token_endpoint=metadata["token_endpoint"],
            jwks_uri=metadata["jwks_uri"],
            metadata=metadata,
        )
        self._doc = doc
        self._fetched_at = now
        logger.debug("Loaded OIDC discovery for %s", self.issuer_url)
        return doc

    async def close(self) -> None:
        """Close the HTTP client. Safe to call more than once."""
        if self._http is not None and not self._http.is_closed:
            await self._http.aclose()
        self._http = None
