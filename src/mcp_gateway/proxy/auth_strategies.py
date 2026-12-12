"""Authentication strategies for agent authentication.

Implements Strategy pattern to allow swappable auth mechanisms.
"""

from __future__ import annotations

from importlib import import_module
from typing import Protocol

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mcp_gateway.auth.jwt_validator import JWTValidator
from mcp_gateway.auth.registry import (
    UnknownAuthStrategyError,
    strategy_class_path,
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
        self._strategies: dict[str, AuthStrategy] = {"api_key": ApiKeyStrategy()}

    def get_strategy(self, auth_type: str) -> AuthStrategy:
        """Resolve a registered strategy; unknown identity types fail fast."""
        normalized = str(auth_type).strip().lower()
        if cached := self._strategies.get(normalized):
            return cached

        class_path = strategy_class_path(normalized)
        module_name, _, class_name = class_path.rpartition(".")
        strategy_class = getattr(import_module(module_name), class_name)
        strategy: AuthStrategy
        if strategy_class is OidcStrategy:
            strategy = OidcStrategy(self.jwt_validator, self.db_factory)
        elif strategy_class is ApiKeyStrategy:
            strategy = ApiKeyStrategy()
        else:
            raise UnknownAuthStrategyError(f"unsupported strategy class: {class_path}")
        self._strategies[normalized] = strategy
        return strategy
