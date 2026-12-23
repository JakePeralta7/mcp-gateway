"""RFC 8707 resource indicators and gateway-minted per-agent tokens.

The OIDC AS facade validates the ``resource`` parameter against the gateway's
protected resource (the PRM ``resource`` value) or a per-agent endpoint URL,
and can exchange a validated upstream access token for a short-lived,
gateway-signed token bound to that resource. The agent edge then accepts a
gateway token only for the agent its ``aud``/``agent`` claims name, which
closes the gap where one owner token authenticated every agent of that owner.

Gateway tokens are opaque to MCP clients (they are simply the ``access_token``
returned by the facade) and carry a fixed ``mcpgt_`` prefix so the agent edge
can tell them apart from upstream JWTs without guessing from unverified
headers. They are HS256 JWTs signed with a key derived from the deployment
master key; rotating the master key invalidates outstanding short-lived
tokens, which clients recover from by refreshing.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

from joserfc import jwt
from joserfc.jwk import OctKey

#: Fixed marker for gateway-minted agent tokens. Kept distinct from the
#: configurable API-key prefix (``agent_key_prefix``, ``mcpk_`` by default).
AGENT_TOKEN_PREFIX = "mcpgt_"

#: Token type header for the minted JWT (RFC 9068-style access token).
_AGENT_TOKEN_TYP = "at+jwt"

#: Clock skew tolerated when validating minted tokens.
_CLAIM_LEEWAY = 60

#: A single path segment naming an agent GUID. Agent GUIDs are UUIDs, but the
#: policy stays permissive about the exact alphabet: the agent lookup is the
#: real authority and a token minted for an unknown GUID simply never matches.
_AGENT_SEGMENT = re.compile(r"^[A-Za-z0-9._~-]{1,64}$")


class ResourceError(ValueError):
    """A ``resource`` parameter the gateway cannot serve (RFC 8707 §2)."""

    def __init__(self, message: str, *, error: str = "invalid_target") -> None:
        super().__init__(message)
        self.error = error


class AgentTokenError(Exception):
    """A gateway-minted token that is missing, malformed, or not trusted."""


def derive_agent_token_key(master_key: bytes) -> bytes:
    """Derive the minted-token signing key from the deployment master key.

    Domain-separated so the same master key never signs two different token
    families with the same key material.
    """
    return hashlib.sha256(b"mcp-gateway/agent-token/v1\x00" + master_key).digest()


def normalize_resource(value: str) -> str:
    """Canonical form used for comparison: trimmed, no trailing slash."""
    return value.strip().rstrip("/")


def _effective_port(scheme: str, port: int | None) -> int:
    """Default port for a scheme so ``https://host:443`` and ``https://host`` match."""
    if port is not None:
        return port
    if scheme == "https":
        return 443
    if scheme == "http":
        return 80
    return 0


def audience_values(claims: dict[str, Any]) -> list[str]:
    """Normalize a JWT ``aud`` claim (string or list) to a list of strings."""
    aud = claims.get("aud")
    if isinstance(aud, str):
        return [normalize_resource(aud)]
    if isinstance(aud, list):
        return [normalize_resource(item) for item in aud if isinstance(item, str)]
    return []


@dataclass(frozen=True)
class ResourcePolicy:
    """The single MCP resource this gateway serves, plus its agent endpoints.

    ``base_url`` is the gateway's public base URL (no trailing slash); the
    protected resource is ``<base_url>/mcp`` (what the PRM advertises) and each
    agent endpoint is ``<base_url>/mcp/{agent_guid}``.
    """

    base_url: str
    prm_path: str = "/mcp"

    def __post_init__(self) -> None:
        object.__setattr__(self, "base_url", self.base_url.rstrip("/"))

    @property
    def prm_resource(self) -> str:
        return f"{self.base_url}{self.prm_path}"

    def _base_parts(self) -> tuple[str, str, int]:
        parsed = urlparse(self.base_url)
        scheme = parsed.scheme.lower()
        return scheme, (parsed.hostname or "").lower(), _effective_port(scheme, parsed.port)

    def classify(self, value: str) -> tuple[str, str | None]:
        """Return ``("prm", None)`` or ``("agent", guid)`` for a resource value.

        Raises :class:`ResourceError` for anything this gateway does not serve
        (another origin, a path outside ``/mcp``, query/fragment, credentials,
        or a multi-segment path).
        """
        normalized = normalize_resource(value)
        if not normalized:
            raise ResourceError("resource must be a non-empty absolute URI")
        parsed = urlparse(normalized)
        if parsed.username or parsed.password:
            raise ResourceError("resource must not carry userinfo")
        if parsed.query or parsed.fragment:
            raise ResourceError("resource must not carry a query or fragment")
        scheme, host, port = self._base_parts()
        parsed_scheme = parsed.scheme.lower()
        if (
            parsed_scheme != scheme
            or (parsed.hostname or "").lower() != host
            or _effective_port(parsed_scheme, parsed.port) != port
        ):
            raise ResourceError("resource is not served by this gateway")
        path = parsed.path.rstrip("/")
        if path == self.prm_path:
            return "prm", None
        prefix = f"{self.prm_path}/"
        if path.startswith(prefix):
            segment = path[len(prefix) :]
            if _AGENT_SEGMENT.fullmatch(segment):
                return "agent", segment.lower()
        raise ResourceError("resource is not served by this gateway")

    def agent_guid(self, value: str) -> str | None:
        kind, guid = self.classify(value)
        return guid if kind == "agent" else None

    def select(self, values: list[str]) -> str | None:
        """Validate every ``resource`` value and return the single target.

        Absent values return ``None`` (legacy clients keep owner-level
        binding). RFC 8707 allows several resource indicators, but this gateway
        serves one resource per authorization, so distinct values are rejected
        as ``invalid_target``; exact duplicates collapse to one.
        """
        normalized = {normalize_resource(value) for value in values if value.strip()}
        if not normalized:
            if any(not value.strip() for value in values):
                raise ResourceError("resource must be a non-empty absolute URI")
            return None
        if len(normalized) > 1:
            raise ResourceError("multiple distinct resource values are not supported")
        target = normalized.pop()
        self.classify(target)
        return target


class AgentTokenIssuer:
    """Mint and validate short-lived tokens bound to one MCP resource.

    A minted token keeps the upstream subject (so owner identity checks still
    apply) and adds the resource as ``aud`` plus the named agent GUID as an
    ``agent`` claim when the resource is a per-agent endpoint.
    """

    def __init__(self, key: bytes, *, issuer: str, ttl_seconds: int = 3600) -> None:
        self._key = OctKey.import_key(key)
        self.issuer = normalize_resource(issuer)
        self.ttl_seconds = ttl_seconds

    @classmethod
    def from_master_key(
        cls, master_key: bytes, *, issuer: str, ttl_seconds: int = 3600
    ) -> AgentTokenIssuer:
        return cls(derive_agent_token_key(master_key), issuer=issuer, ttl_seconds=ttl_seconds)

    def looks_like(self, token: str) -> bool:
        return token.startswith(AGENT_TOKEN_PREFIX)

    def mint(
        self,
        *,
        subject: str,
        resource: str,
        agent_guid: str | None = None,
        upstream_expires_at: int | float | None = None,
        now: int | None = None,
    ) -> str:
        issued_at = int(now if now is not None else time.time())
        expires_at = issued_at + self.ttl_seconds
        if isinstance(upstream_expires_at, int | float) and upstream_expires_at > issued_at:
            expires_at = min(expires_at, int(upstream_expires_at))
        claims: dict[str, Any] = {
            "iss": self.issuer,
            "aud": normalize_resource(resource),
            "sub": subject,
            "iat": issued_at,
            "exp": expires_at,
            "jti": secrets.token_urlsafe(16),
        }
        if agent_guid:
            claims["agent"] = agent_guid.lower()
        return AGENT_TOKEN_PREFIX + jwt.encode(
            {"alg": "HS256", "typ": _AGENT_TOKEN_TYP}, claims, self._key
        )

    def validate(self, token: str, *, now: int | None = None) -> dict[str, Any]:
        """Verify a minted token and return its claims.

        Raises :class:`AgentTokenError` for a wrong prefix, bad signature,
        wrong issuer, missing subject, or expired token. Never echoes the
        token itself in the error.
        """
        if not self.looks_like(token):
            raise AgentTokenError("not a gateway agent token")
        try:
            decoded = jwt.decode(token[len(AGENT_TOKEN_PREFIX) :], self._key, ["HS256"])
        except Exception as exc:  # noqa: BLE001 - any decode failure is untrusted
            raise AgentTokenError("gateway agent token failed signature validation") from exc
        claims = dict(decoded.claims)
        if normalize_resource(str(claims.get("iss", ""))) != self.issuer:
            raise AgentTokenError("gateway agent token issuer mismatch")
        subject = claims.get("sub")
        if not isinstance(subject, str) or not subject:
            raise AgentTokenError("gateway agent token has no subject")
        expires_at = claims.get("exp")
        current = now if now is not None else int(time.time())
        if not isinstance(expires_at, int | float) or expires_at < current - _CLAIM_LEEWAY:
            raise AgentTokenError("gateway agent token expired")
        return claims
