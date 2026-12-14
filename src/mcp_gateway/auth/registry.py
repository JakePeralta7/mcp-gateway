"""Authentication mode registry and OAuth route policy.

This module declares which agent identity types have strategies and when the
OAuth/AS-facade route family is available. Strategy construction and route
handlers remain in their own modules.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any, Literal

from mcp_gateway.db.enums import AuthType

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from mcp_gateway.auth.jwt_validator import JWTValidator
    from mcp_gateway.proxy.auth_strategies import AuthStrategy

AgentAuthType = Literal["api_key", "oidc", "oauth2"]

#: Construction callable for one registered auth strategy. The factory in
#: ``proxy/auth_strategies.py`` resolves strategies solely through this
#: registry, so registering a new strategy never edits the factory.
StrategyFactory = Callable[
    ["JWTValidator | None", "async_sessionmaker[AsyncSession]"], "AuthStrategy"
]


def make_api_key_strategy(
    _jwt_validator: JWTValidator | None,
    _db_factory: async_sessionmaker[AsyncSession],
) -> AuthStrategy:
    from mcp_gateway.proxy.auth_strategies import ApiKeyStrategy

    return ApiKeyStrategy()


def make_oidc_strategy(
    jwt_validator: JWTValidator | None,
    db_factory: async_sessionmaker[AsyncSession],
) -> AuthStrategy:
    from mcp_gateway.proxy.auth_strategies import OidcStrategy

    return OidcStrategy(jwt_validator, db_factory)


#: Every persisted ``Agent.auth_type`` value must have a strategy factory.
AUTH_STRATEGIES: dict[str, StrategyFactory] = {
    "api_key": make_api_key_strategy,
    "oidc": make_oidc_strategy,
    # Legacy alias retained by ``AuthType.OAUTH2``; same behaviour as oidc.
    "oauth2": make_oidc_strategy,
}

GLOBAL_AUTH_MODES: frozenset[str] = frozenset({"api_key", "oauth2"})


class UnknownAuthStrategyError(ValueError):
    """Raised when a persisted identity type has no registered strategy."""


def agent_auth_types() -> frozenset[str]:
    return frozenset(AUTH_STRATEGIES)


def validate_auth_registry() -> None:
    persisted = frozenset(member.value for member in AuthType)
    if missing := sorted(persisted - agent_auth_types()):
        raise RuntimeError(f"no auth strategy registered for: {', '.join(missing)}")
    for name, factory in AUTH_STRATEGIES.items():
        if not callable(factory):
            raise RuntimeError(f"auth strategy {name!r} is not a factory callable")


def strategy_factory(auth_type: str) -> StrategyFactory:
    normalized = str(auth_type).strip().lower()
    try:
        return AUTH_STRATEGIES[normalized]
    except KeyError as exc:
        registered = ", ".join(sorted(AUTH_STRATEGIES))
        raise UnknownAuthStrategyError(
            f"unknown agent auth type: {auth_type!r}. "
            f"Registered auth strategies: {registered}"
        ) from exc


def oauth_routes_enabled(values: Mapping[str, Any]) -> bool:
    """OAuth2 routes require a global mode and an issuer to validate against."""
    return str(values.get("agent_auth_mode", "")).lower() == "oauth2" and bool(
        values.get("oidc_issuer_url")
    )


def as_facade_enabled(values: Mapping[str, Any]) -> bool:
    """The AS facade additionally requires the pre-registered client id."""
    return oauth_routes_enabled(values) and bool(values.get("oidc_client_id"))
