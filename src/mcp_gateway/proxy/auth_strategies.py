"""Authentication strategies for agent authentication.

Implements Strategy pattern to allow swappable auth mechanisms.
"""

from __future__ import annotations

from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mcp_gateway.auth.jwt_validator import JWTValidator
from mcp_gateway.auth.registry import (
    AUTH_STRATEGIES,
    UnknownAuthStrategyError,
    validate_auth_registry,
)
from mcp_gateway.db.models import Agent, User


class AuthStrategy(Protocol):
    """Protocol for authentication strategies."""

    async def authenticate(self, agent: Agent, token: str) -> bool:
        """Validate credentials for an agent."""
        ...


class ApiKeyStrategy:
    """API key authentication using HMAC comparison."""

    async def authenticate(self, agent: Agent, token: str) -> bool:
        import hmac

        from mcp_gateway.auth.keys import hash_token

        return hmac.compare_digest(agent.api_key_hash or "", hash_token(token))


class OidcStrategy:
    """OIDC/JWT authentication validating against upstream IdP."""

    def __init__(
        self,
        jwt_validator: JWTValidator | None,
        db_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        self.validator = jwt_validator
        self.db_factory = db_factory

    async def authenticate(self, agent: Agent, token: str) -> bool:
        if self.validator is None:
            return False

        try:
            claims = await self.validator.validate(token)
        except Exception:  # noqa: BLE001 - any validation error means unauthenticated
            return False

        if agent.owner_user_id is None:
            return False

        async with self.db_factory() as db:
            owner = await db.get(User, agent.owner_user_id)
            if owner is None or not owner.enabled:
                return False
            owner_subject = owner.oidc_subject

        # The JWT `sub` claim is the immutable identity anchor. Prefer a subject
        # bound to the agent, then the owner's; only fall back to the legacy
        # username comparison for users that have no subject recorded.
        expected_subject = agent.oidc_subject or owner_subject
        token_subject = claims.get("sub")
        if expected_subject:
            return token_subject == expected_subject

        jwt_username = claims.get("preferred_username") or token_subject or ""
        return jwt_username == owner.username


class AuthStrategyFactory:
    """Factory for creating auth strategies based on agent auth_type."""

    def __init__(
        self,
        jwt_validator: JWTValidator | None,
        db_factory: async_sessionmaker[AsyncSession],
    ) -> None:
        self.jwt_validator = jwt_validator
        self.db_factory = db_factory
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
                f"unknown agent auth type: {auth_type!r}. "
                f"Registered auth strategies: {registered}"
            ) from exc
        strategy = factory(self.jwt_validator, self.db_factory)
        self._strategies[normalized] = strategy
        return strategy
