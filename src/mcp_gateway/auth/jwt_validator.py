"""JWT validation for OAuth 2.1 / MCP spec.

Validates access tokens issued by an external OIDC provider using JWKS-based
signature verification, issuer/audience checks, and expiration validation.  The
JWKS URI comes from the provider's discovery document. The gateway acts as the
*resource server* — it never issues tokens, only validates them.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Sequence
from typing import Any

import httpx
from joserfc.errors import BadSignatureError, InvalidKeyIdError
from joserfc.jwk import KeySet
from joserfc.jwt import decode

from mcp_gateway.auth.oidc_discovery import DiscoveryError, OidcDiscovery
from mcp_gateway.security.tls import oidc_ssl_verify

logger = logging.getLogger(__name__)

# Tolerated clock skew for exp/nbf/iat comparisons, in seconds.
_CLAIM_LEEWAY = 60.0

# Minimum interval between forced JWKS refetches triggered by a token that
# fails against the cached keys (unknown kid or bad signature). Key rotation
# recovers within seconds, but attacker tokens spraying unknown kids cannot
# turn validation failures into discovery fetches more than once per window.
_JWKS_REFETCH_MIN_INTERVAL = 30.0


def _cache_control_max_age(headers: httpx.Headers) -> int | None:
    """Return the ``Cache-Control: max-age`` directive, if present and valid."""
    for directive in headers.get("cache-control", "").split(","):
        name, separator, value = directive.partition("=")
        if separator and name.strip().lower() == "max-age":
            try:
                return max(0, int(value.strip().strip('"')))
            except ValueError:
                return None
    return None


class InvalidTokenError(Exception):
    """Raised when a JWT fails validation.

    ``reason`` is a small, bounded machine-readable code (never token content)
    used by the agent-auth metric and 401 body so an operator can tell an
    audience mismatch from an expired or badly signed token.
    """

    def __init__(self, message: str, *, reason: str = "invalid_token") -> None:
        super().__init__(message)
        self.reason = reason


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
        audience: str | Sequence[str],
        jwks_cache_ttl: int = 3600,
        ssl_verify: bool | str | None = True,
        ssl_verify_default: bool = True,
        jwks_uri: str | None = None,
        discovery: OidcDiscovery | None = None,
    ) -> None:
        self.issuer_url = issuer_url.rstrip("/")
        # Several accepted audiences matter in AS-facade mode: the upstream
        # provider may put either the gateway's configured audience or the
        # pre-registered client id in ``aud`` depending on its mappers. An
        # empty configured audience still rejects every token (fail closed).
        if isinstance(audience, str):
            self.audiences: tuple[str, ...] = (audience,) if audience else ()
        else:
            self.audiences = tuple(value for value in audience if value)
        # Kept for callers that inspect the primary configured audience.
        self.audience = self.audiences[0] if self.audiences else ""
        self.jwks_cache_ttl = jwks_cache_ttl
        self.ssl_verify = ssl_verify
        # Configured fallback injected by the composition root for the
        # deferred (None) TLS-resolution path; never a global lookup.
        self.ssl_verify_default = ssl_verify_default
        self._jwks_uri = jwks_uri
        self._discovery = discovery or OidcDiscovery(
            issuer_url,
            cache_ttl=jwks_cache_ttl,
            ssl_verify=ssl_verify,
            ssl_verify_default=ssl_verify_default,
        )
        self._owns_discovery = discovery is None

        self._jwks: KeySet | None = None
        self._jwks_fetched_at: float = 0.0
        # Effective TTL for the cached JWKS: the configured TTL, shortened by
        # a Cache-Control max-age when the issuer sends one (never extended).
        self._jwks_effective_ttl = float(jwks_cache_ttl)
        self._last_refetch_at: float | None = None
        # Lazily bound to the running loop (see ConfigStore._lock_for_current_loop):
        # validators are constructed synchronously but awaited on one loop.
        self._fetch_lock: asyncio.Lock | None = None
        self._fetch_lock_loop: asyncio.AbstractEventLoop | None = None
        self._http: httpx.AsyncClient | None = None

    async def _get_http(self) -> httpx.AsyncClient:
        if self._http is None or self._http.is_closed:
            verify = (
                oidc_ssl_verify(self.ssl_verify_default)
                if self.ssl_verify is None
                else self.ssl_verify
            )
            self._http = httpx.AsyncClient(timeout=10.0, verify=verify)
        return self._http

    def _get_fetch_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._fetch_lock is None or self._fetch_lock_loop is not loop:
            self._fetch_lock = asyncio.Lock()
            self._fetch_lock_loop = loop
        return self._fetch_lock

    def _fresh_cached_jwks(self) -> KeySet | None:
        if (
            self._jwks is not None
            and (time.monotonic() - self._jwks_fetched_at) < self._jwks_effective_ttl
        ):
            return self._jwks
        return None

    async def _fetch_jwks(self, *, force: bool = False) -> KeySet:
        """Return the cached JWKS, fetching it when stale or when forced.

        A forced fetch (triggered by a token failing against the cached keys,
        e.g. after the issuer rotated signing keys) is single-flight — all
        concurrent callers share one fetch — and rate-limited to at most one
        refetch per ``_JWKS_REFETCH_MIN_INTERVAL`` window, so unknown-kid
        spray cannot amplify into discovery fetches. A rate-limited forced
        call returns the cached keys unchanged; the caller retries validation
        against them and fails closed if they still do not verify.
        """
        if not force:
            cached = self._fresh_cached_jwks()
            if cached is not None:
                return cached
        async with self._get_fetch_lock():
            cached = self._fresh_cached_jwks()
            if cached is not None and not force:
                return cached
            now = time.monotonic()
            if (
                force
                and self._jwks is not None
                and self._last_refetch_at is not None
                and now - self._last_refetch_at < _JWKS_REFETCH_MIN_INTERVAL
            ):
                logger.debug("JWKS refetch rate-limited; keeping cached keys")
                return self._jwks
            if force:
                # Stamp the attempt before fetching: a failing endpoint must
                # not be retried on every rejected token either.
                self._last_refetch_at = now
            return await self._fetch_jwks_uncached(force=force)

    async def _fetch_jwks_uncached(self, *, force: bool) -> KeySet:
        """Fetch the JWKS from the issuer and replace the cached key set."""
        jwks_uri = self._jwks_uri
        if not jwks_uri:
            try:
                if force and isinstance(self._discovery, OidcDiscovery):
                    doc = await self._discovery.get(force=True)
                else:
                    doc = await self._discovery.get()
                jwks_uri = doc.jwks_uri
            except DiscoveryError as exc:
                raise InvalidTokenError(f"Failed to load OIDC discovery: {exc}") from exc
        http = await self._get_http()
        try:
            resp = await http.get(jwks_uri)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise InvalidTokenError(f"Failed to fetch JWKS from {jwks_uri}: {exc}") from exc

        try:
            jwks_data = resp.json()
        except ValueError as exc:
            raise InvalidTokenError(f"Invalid JWKS data: {exc}") from exc
        try:
            key_set = KeySet.import_key_set(jwks_data)
        except Exception as exc:
            raise InvalidTokenError(f"Invalid JWKS data: {exc}") from exc

        self._jwks = key_set
        self._jwks_fetched_at = time.monotonic()
        max_age = _cache_control_max_age(resp.headers)
        self._jwks_effective_ttl = (
            float(self.jwks_cache_ttl)
            if max_age is None
            else min(float(self.jwks_cache_ttl), float(max_age))
        )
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
        except (BadSignatureError, InvalidKeyIdError) as exc:
            # The issuer may have rotated signing keys since the JWKS was
            # cached: one rate-limited refetch, then retry verification once.
            # A rate-limited refetch returns the cached keys unchanged, in
            # which case there is nothing new to retry against.
            refreshed = await self._fetch_jwks(force=True)
            if refreshed is key_set:
                raise InvalidTokenError(
                    f"JWT signature verification failed: {exc}", reason="signature_invalid"
                ) from exc
            try:
                decoded = decode(token, refreshed)
            except (BadSignatureError, InvalidKeyIdError) as retry_exc:
                raise InvalidTokenError(
                    f"JWT signature verification failed: {retry_exc}",
                    reason="signature_invalid",
                ) from retry_exc
            except Exception as retry_exc:
                raise InvalidTokenError(
                    f"Malformed JWT: {retry_exc}", reason="malformed_token"
                ) from retry_exc
        except Exception as exc:
            raise InvalidTokenError(f"Malformed JWT: {exc}", reason="malformed_token") from exc

        claims = dict(decoded.claims)
        now = time.time()

        # Issuer check
        iss = claims.get("iss")
        if iss != self.issuer_url:
            raise InvalidTokenError(
                f"Token issuer mismatch: expected {self.issuer_url!r}, got {iss!r}",
                reason="issuer_mismatch",
            )

        # Audience check — required. A token without aud cannot be shown to be
        # meant for this resource server, so it is rejected rather than trusted
        # (RFC 8725 §3.1.1); an empty configured audience means the validator
        # cannot check anything and must not pass tokens either. Any one of the
        # accepted audiences satisfies the check (AS-facade mode accepts the
        # configured audience and the pre-registered client id).
        if not self.audiences:
            raise InvalidTokenError(
                "No audience configured for JWT validation", reason="no_audience_configured"
            )
        aud = claims.get("aud")
        if aud is None:
            raise InvalidTokenError("Token has no audience claim (aud)", reason="audience_mismatch")
        if isinstance(aud, str):
            aud_list = [aud]
        elif isinstance(aud, list):
            aud_list = aud
        else:
            aud_list = []
        if not any(expected in aud_list for expected in self.audiences):
            raise InvalidTokenError(
                f"Token audience mismatch: expected one of {list(self.audiences)!r}, "
                f"got {aud_list!r}",
                reason="audience_mismatch",
            )

        # Expiration check — exp is required.
        exp = claims.get("exp")
        if exp is None:
            raise InvalidTokenError("Token has no expiration claim (exp)", reason="token_expired")
        if not isinstance(exp, int | float) or exp < now - _CLAIM_LEEWAY:
            raise InvalidTokenError("Token has expired", reason="token_expired")

        # Not-before / issued-at, when present (clock skew tolerated).
        nbf = claims.get("nbf")
        if nbf is not None and (not isinstance(nbf, int | float) or nbf > now + _CLAIM_LEEWAY):
            raise InvalidTokenError("Token is not yet valid (nbf)", reason="token_not_yet_valid")
        iat = claims.get("iat")
        if iat is not None and (not isinstance(iat, int | float) or iat > now + _CLAIM_LEEWAY):
            raise InvalidTokenError(
                "Token issued in the future (iat)", reason="token_not_yet_valid"
            )

        # Subject is the identity anchor for agent/user binding.
        sub = claims.get("sub")
        if not isinstance(sub, str) or not sub:
            raise InvalidTokenError("Token has no subject claim (sub)", reason="missing_subject")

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
