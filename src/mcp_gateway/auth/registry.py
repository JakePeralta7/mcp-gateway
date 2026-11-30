"""Authentication mode registry and OAuth route policy.

This module declares which agent identity types have strategies and when the
OAuth/AS-facade route family is available. Strategy construction and route
handlers remain in their own modules.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

from mcp_gateway.db.enums import AuthType

AgentAuthType = Literal["api_key", "oidc", "oauth2"]

#: Every persisted ``Agent.auth_type`` value must have a strategy.
AUTH_STRATEGIES: dict[str, str] = {
    "api_key": "mcp_gateway.proxy.auth_strategies.ApiKeyStrategy",
    "oidc": "mcp_gateway.proxy.auth_strategies.OidcStrategy",
    # Legacy alias retained by ``AuthType.OAUTH2``; same behaviour as oidc.
    "oauth2": "mcp_gateway.proxy.auth_strategies.OidcStrategy",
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


def strategy_class_path(auth_type: str) -> str:
    try:
        return AUTH_STRATEGIES[str(auth_type).strip().lower()]
    except KeyError as exc:
        raise UnknownAuthStrategyError(f"unknown agent auth type: {auth_type!r}") from exc


def oauth_routes_enabled(values: Mapping[str, Any]) -> bool:
    """OAuth2 routes require a global mode and an issuer to validate against."""
    return str(values.get("agent_auth_mode", "")).lower() == "oauth2" and bool(
        values.get("oidc_issuer_url")
    )


def as_facade_enabled(values: Mapping[str, Any]) -> bool:
    """The AS facade additionally requires the pre-registered client id."""
    return oauth_routes_enabled(values) and bool(values.get("oidc_client_id"))
