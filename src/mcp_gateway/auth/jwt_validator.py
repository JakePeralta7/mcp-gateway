"""JWT validation for OAuth 2.1 / MCP spec.

Validates access tokens issued by an external OIDC provider using JWKS-based
signature verification, issuer/audience checks, and expiration validation.  The
JWKS URI comes from the provider's discovery document. The gateway acts as the
*resource server* — it never issues tokens, only validates them.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import httpx
from joserfc.errors import BadSignatureError
from joserfc.jwk import KeySet
from joserfc.jwt import decode

from mcp_gateway.auth.oidc_discovery import DiscoveryError, OidcDiscovery
from mcp_gateway.mcps.ca_bundle import oidc_ssl_verify

logger = logging.getLogger(__name__)

# Tolerated clock skew for exp/nbf/iat comparisons, in seconds.
_CLAIM_LEEWAY = 60.0


class InvalidTokenError(Exception):
    """Raised when a JWT fails validation."""


class JWTValidator:
    """Validate JWTs against an OIDC issuer's JWKS endpoint.

    Usage::

        validator = JWTValidator(
            issuer_url="https://keycloak.example.com/realms/my-realm",
            audience="mcp-gateway",
        )
        claims = await validator.validate(token_string)
        # claims["sub"], claims["realm_access"]["roles"], etc.
    """

    def __init__(
        self,
        issuer_url: str,
        audience: str,
        jwks_cache_ttl: int = 3600,
        ssl_verify: bool | str | None = True,
        jwks_uri: str | None = None,
        discovery: OidcDiscovery | None = None,
    ) -> None:
        self.issuer_url = issuer_url.rstrip("/")
        self.audience = audience
        self.jwks_cache_ttl = jwks_cache_ttl
        self.ssl_verify = ssl_verify
        self._jwks_uri = jwks_uri
        self._discovery = discovery or OidcDiscovery(
            issuer_url,
            cache_ttl=jwks_cache_ttl,
            ssl_verify=ssl_verify,
        )
        self._owns_discovery = discovery is None

        self._jwks: KeySet | None = None
        self._jwks_fetched_at: float = 0.0
        self._http: httpx.AsyncClient | None = None

    async def _get_http(self) -> httpx.AsyncClient:
        if self._http is None or self._http.is_closed:
            verify = oidc_ssl_verify() if self.ssl_verify is None else self.ssl_verify
            self._http = httpx.AsyncClient(timeout=10.0, verify=verify)
        return self._http

    async def _fetch_jwks(self) -> KeySet:
        """Fetch and cache the JWKS from the issuer."""
        now = time.monotonic()
        if self._jwks is not None and (now - self._jwks_fetched_at) < self.jwks_cache_ttl:
            return self._jwks

        jwks_uri = self._jwks_uri
        if not jwks_uri:
            try:
                jwks_uri = (await self._discovery.get()).jwks_uri
            except DiscoveryError as exc:
                raise InvalidTokenError(f"Failed to load OIDC discovery: {exc}") from exc
        http = await self._get_http()
        try:
            resp = await http.get(jwks_uri)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise InvalidTokenError(f"Failed to fetch JWKS from {jwks_uri}: {exc}") from exc

        jwks_data = resp.json()
        try:
            key_set = KeySet.import_key_set(jwks_data)
        except Exception as exc:
            raise InvalidTokenError(f"Invalid JWKS data: {exc}") from exc

        self._jwks = key_set
        self._jwks_fetched_at = now
        logger.debug("Fetched %d keys from JWKS endpoint", len(jwks_data.get("keys", [])))
        return key_set

    async def validate(self, token: str) -> dict[str, Any]:
        """Validate a JWT and return its claims.

        Checks performed (RFC 8725, fail-closed):
        - Signature verification against the issuer's JWKS
        - ``iss`` matches the configured issuer
        - ``aud`` is present and contains the configured audience
        - ``exp`` is present and in the future
        - ``nbf``/``iat`` (when present) are not in the future
        - ``sub`` is present and non-empty

        Raises ``InvalidTokenError`` on any failure.
        """
        key_set = await self._fetch_jwks()

        try:
            decoded = decode(token, key_set)
        except BadSignatureError as exc:
            raise InvalidTokenError(f"JWT signature verification failed: {exc}") from exc
        except Exception as exc:
            raise InvalidTokenError(f"Malformed JWT: {exc}") from exc

        claims = dict(decoded.claims)
        now = time.time()

        # Issuer check
        iss = claims.get("iss")
        if iss != self.issuer_url:
            raise InvalidTokenError(
                f"Token issuer mismatch: expected {self.issuer_url!r}, got {iss!r}"
            )

        # Audience check — required. A token without aud cannot be shown to be
        # meant for this resource server, so it is rejected rather than trusted
        # (RFC 8725 §3.1.1); an empty configured audience means the validator
        # cannot check anything and must not pass tokens either.
        if not self.audience:
            raise InvalidTokenError("No audience configured for JWT validation")
        aud = claims.get("aud")
        if aud is None:
            raise InvalidTokenError("Token has no audience claim (aud)")
        if isinstance(aud, str):
            aud_list = [aud]
        elif isinstance(aud, list):
            aud_list = aud
        else:
            aud_list = []
        if self.audience not in aud_list:
            raise InvalidTokenError(
                f"Token audience mismatch: expected {self.audience!r}, got {aud_list!r}"
            )

        # Expiration check — exp is required.
        exp = claims.get("exp")
        if exp is None:
            raise InvalidTokenError("Token has no expiration claim (exp)")
        if not isinstance(exp, int | float) or exp < now - _CLAIM_LEEWAY:
            raise InvalidTokenError("Token has expired")

        # Not-before / issued-at, when present (clock skew tolerated).
        nbf = claims.get("nbf")
        if nbf is not None and (not isinstance(nbf, int | float) or nbf > now + _CLAIM_LEEWAY):
            raise InvalidTokenError("Token is not yet valid (nbf)")
        iat = claims.get("iat")
        if iat is not None and (not isinstance(iat, int | float) or iat > now + _CLAIM_LEEWAY):
            raise InvalidTokenError("Token issued in the future (iat)")

        # Subject is the identity anchor for agent/user binding.
        sub = claims.get("sub")
        if not isinstance(sub, str) or not sub:
            raise InvalidTokenError("Token has no subject claim (sub)")

        return claims

    async def close(self) -> None:
        if self._http is not None and not self._http.is_closed:
            await self._http.aclose()
        if self._owns_discovery:
            await self._discovery.close()

    def set_ssl_verify(self, ssl_verify: bool | str) -> None:
        """Update SSL verification (bool or CA bundle path) and reset the HTTP client."""
        self.ssl_verify = ssl_verify
        self._http = None
        self._discovery.set_ssl_verify(ssl_verify)
