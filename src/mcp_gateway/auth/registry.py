"""Authentication mode registry and OAuth route policy.

This module declares which agent identity types have strategies and when the
OAuth/AS-facade route family is available. Strategy construction and route
handlers remain in their own modules.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from mcp_gateway.db.enums import AuthType

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    from mcp_gateway.auth.jwt_validator import JWTValidator
    from mcp_gateway.auth.resource_binding import AgentTokenIssuer
    from mcp_gateway.proxy.auth_strategies import AuthStrategy

AgentAuthType = Literal["api_key", "oidc", "oauth2"]


@dataclass(frozen=True)
class StrategyContext:
    """Values every auth-strategy factory receives.

    ``gateway_base_url`` and ``agent_token_issuer`` enable per-agent binding
    for gateway-minted tokens; they are optional so API-key-only and test
    constructions stay unchanged.
    """

    jwt_validator: JWTValidator | None
    db_factory: async_sessionmaker[AsyncSession]
    gateway_base_url: str = ""
    agent_token_issuer: AgentTokenIssuer | None = None


#: Construction callable for one registered auth strategy. The factory in
#: ``proxy/auth_strategies.py`` resolves strategies solely through this
#: registry, so registering a new strategy never edits the factory.
StrategyFactory = Callable[[StrategyContext], "AuthStrategy"]


def make_api_key_strategy(_context: StrategyContext) -> AuthStrategy:
    from mcp_gateway.proxy.auth_strategies import ApiKeyStrategy

    return ApiKeyStrategy()


def make_oidc_strategy(context: StrategyContext) -> AuthStrategy:
    from mcp_gateway.proxy.auth_strategies import OidcStrategy

    return OidcStrategy(
        context.jwt_validator,
        context.db_factory,
        gateway_base_url=context.gateway_base_url,
        agent_token_issuer=context.agent_token_issuer,
    )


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
            f"unknown agent auth type: {auth_type!r}. Registered auth strategies: {registered}"
        ) from exc


def oauth_routes_enabled(values: Mapping[str, Any]) -> bool:
    """OAuth2 routes require a global mode and an issuer to validate against."""
    return str(values.get("agent_auth_mode", "")).lower() == "oauth2" and bool(
        values.get("oidc_issuer_url")
    )


def as_facade_enabled(values: Mapping[str, Any]) -> bool:
    """The AS facade additionally requires the pre-registered client id."""
    return oauth_routes_enabled(values) and bool(values.get("oidc_client_id"))


def effective_oidc_audiences(
    oidc_audience: str, oidc_client_id: str, *, facade_enabled: bool
) -> tuple[str, ...]:
    """Accepted JWT audiences, in priority order.

    In AS-facade mode the provider may stamp either the configured audience or
    the pre-registered client id into ``aud`` (depending on its audience
    mapper), so both are accepted. This is the back-compatible fix for the
    documented 401 loop: an operator who left ``oidc_audience`` at its legacy
    ``mcp-gateway`` default keeps working, and one whose IdP issues the client
    id starts working without a restart-required config edit.
    """
    values: list[str] = []
    audience = (oidc_audience or "").strip()
    if audience:
        values.append(audience)
    client_id = (oidc_client_id or "").strip()
    if facade_enabled and client_id and client_id not in values:
        values.append(client_id)
    return tuple(values)
