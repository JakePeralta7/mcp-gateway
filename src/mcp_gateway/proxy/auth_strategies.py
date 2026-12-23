"""Authentication strategies for agent authentication.

Implements Strategy pattern to allow swappable auth mechanisms.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mcp_gateway.auth.jwt_validator import InvalidTokenError, JWTValidator
from mcp_gateway.auth.registry import (
    AUTH_STRATEGIES,
    StrategyContext,
    UnknownAuthStrategyError,
    validate_auth_registry,
)
from mcp_gateway.auth.resource_binding import (
    AgentTokenError,
    AgentTokenIssuer,
    audience_values,
    normalize_resource,
)
from mcp_gateway.db.models import Agent, User


@dataclass(frozen=True)
class AuthOutcome:
    """Result of one authentication attempt.

    ``reason`` is a bounded machine-readable code (``audience_mismatch``,
    ``subject_mismatch``, ...) used for the metric label and 401 body. It never
    contains token material.
    """

    ok: bool
    reason: str = ""

    @classmethod
    def success(cls) -> AuthOutcome:
        return cls(True, "ok")

    @classmethod
    def failure(cls, reason: str) -> AuthOutcome:
        return cls(False, reason)

    def __bool__(self) -> bool:
        return self.ok


class AuthStrategy(Protocol):
    """Protocol for authentication strategies.

    ``AuthOutcome`` keeps the reason for a rejection; legacy third-party
    strategies returning a plain bool stay supported (the middleware coerces
    them, without a reason).
    """

    async def authenticate(self, agent: Agent, token: str) -> AuthOutcome | bool:
        """Validate credentials for an agent."""
        ...


class ApiKeyStrategy:
    """API key authentication using HMAC comparison."""

    async def authenticate(self, agent: Agent, token: str) -> AuthOutcome:
        import hmac

        from mcp_gateway.auth.keys import hash_token

        if hmac.compare_digest(agent.api_key_hash or "", hash_token(token)):
            return AuthOutcome.success()
        return AuthOutcome.failure("invalid_api_key")


class OidcStrategy:
    """OIDC/JWT authentication validating against upstream IdP.

    Two bearer shapes are accepted on the agent edge:

    - upstream IdP JWTs (legacy/owner-level binding), and
    - gateway-minted ``mcpgt_`` tokens whose ``aud``/``agent`` claims bind
      them to exactly one MCP resource. A minted token is always validated
      with the gateway key and never falls back to upstream validation.
    """

    def __init__(
        self,
        jwt_validator: JWTValidator | None,
        db_factory: async_sessionmaker[AsyncSession],
        *,
        gateway_base_url: str = "",
        agent_token_issuer: AgentTokenIssuer | None = None,
    ) -> None:
        self.validator = jwt_validator
        self.db_factory = db_factory
        self.gateway_base_url = gateway_base_url.rstrip("/")
        self.agent_token_issuer = agent_token_issuer

    def _agent_resource(self, agent: Agent) -> str | None:
        if not self.gateway_base_url or not agent.guid:
            return None
        return f"{self.gateway_base_url}/mcp/{agent.guid}"

    def _bound_resource_ok(self, agent: Agent, claims: dict) -> bool:
        """A minted token must name this agent, or the owner-level PRM root."""
        audiences = audience_values(claims)
        if not audiences:
            return False
        named_agent = claims.get("agent")
        agent_guid = (agent.guid or "").lower()
        if isinstance(named_agent, str) and named_agent:
            # Explicit per-agent claim wins: never accept it for another agent.
            return bool(agent_guid) and named_agent.lower() == agent_guid
        resource = self._agent_resource(agent)
        if resource is not None and normalize_resource(resource) in audiences:
            return True
        # The PRM root is the owner-level resource (no per-agent information
        # was available at mint time); it deliberately keeps the legacy
        # owner/subject contract rather than pretending to be per-agent.
        prm_resource = normalize_resource(f"{self.gateway_base_url}/mcp")
        return prm_resource in audiences

    async def authenticate(self, agent: Agent, token: str) -> AuthOutcome:
        claims: dict = {}
        issuer = self.agent_token_issuer
        if issuer is not None and issuer.looks_like(token):
            # Minted tokens are validated only with the gateway key: a
            # malformed one must never fall back to upstream validation.
            try:
                claims = issuer.validate(token)
            except AgentTokenError:
                return AuthOutcome.failure("agent_token_invalid")
            if not self._bound_resource_ok(agent, claims):
                return AuthOutcome.failure("resource_mismatch")
        else:
            if self.validator is None:
                return AuthOutcome.failure("oidc_not_configured")
            try:
                claims = await self.validator.validate(token)
            except InvalidTokenError as exc:
                return AuthOutcome.failure(exc.reason)
            except Exception:  # noqa: BLE001 - any other validation error is unauthenticated
                return AuthOutcome.failure("invalid_token")

        if agent.owner_user_id is None:
            return AuthOutcome.failure("agent_without_owner")

        async with self.db_factory() as db:
            owner = await db.get(User, agent.owner_user_id)
            if owner is None or not owner.enabled:
                return AuthOutcome.failure("owner_disabled")
            owner_subject = owner.oidc_subject

        # The JWT `sub` claim is the immutable identity anchor. Prefer a subject
        # bound to the agent, then the owner's; only fall back to the legacy
        # username comparison for users that have no subject recorded.
        expected_subject = agent.oidc_subject or owner_subject
        token_subject = claims.get("sub")
        if expected_subject:
            if token_subject == expected_subject:
                return AuthOutcome.success()
            return AuthOutcome.failure("subject_mismatch")

        jwt_username = claims.get("preferred_username") or token_subject or ""
        if jwt_username == owner.username:
            return AuthOutcome.success()
        return AuthOutcome.failure("subject_mismatch")


class AuthStrategyFactory:
    """Factory for creating auth strategies based on agent auth_type."""

    def __init__(
        self,
        jwt_validator: JWTValidator | None,
        db_factory: async_sessionmaker[AsyncSession],
        *,
        gateway_base_url: str = "",
        agent_token_issuer: AgentTokenIssuer | None = None,
    ) -> None:
        self.context = StrategyContext(
            jwt_validator=jwt_validator,
            db_factory=db_factory,
            gateway_base_url=gateway_base_url,
            agent_token_issuer=agent_token_issuer,
        )
        validate_auth_registry()
        self._strategies: dict[str, AuthStrategy] = {}

    def get_strategy(self, auth_type: str) -> AuthStrategy:
        """Resolve a registered strategy; unknown identity types fail fast.

        Construction lives in the factory callable stored in
        ``AUTH_STRATEGIES`` (see ``auth/registry.py``), so this factory
        never branches on the concrete strategy class.
        """
        normalized = str(auth_type).strip().lower()
        if cached := self._strategies.get(normalized):
            return cached
        try:
            factory = AUTH_STRATEGIES[normalized]
        except KeyError as exc:
            registered = ", ".join(sorted(AUTH_STRATEGIES))
            raise UnknownAuthStrategyError(
                f"unknown agent auth type: {auth_type!r}. Registered auth strategies: {registered}"
            ) from exc
        strategy = factory(self.context)
        self._strategies[normalized] = strategy
        return strategy
