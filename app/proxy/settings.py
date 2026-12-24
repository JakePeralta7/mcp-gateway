"""Value object for the settings threaded through the agent proxy hot path."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any


@dataclass(frozen=True)
class ProxySettings:
    """Immutable snapshot of the settings used by the tool-call path.

    Bundles the values formerly threaded one-by-one through
    ``build_gateway_server`` → ``GatewayServer`` → ``Gatekeeper``.
    """

    cache_ttl_seconds: float = 30.0
    public_base_url: str = ""
    tool_exposure_mode: str = "full"
    tool_search_strategy: str = "bm25"
    tool_search_max_results: int = 5
    tool_search_min_tools: int = 0
    tool_search_always_visible: str = ""
    tool_search_result_format: str = "json"
    hitl_timeout_seconds: float = 300.0
    # Startup snapshot fallback for the per-agent quota; at runtime the
    # gatekeeper prefers the hot-reloaded DB value when the config store is
    # loaded (the key is restart_required=False).
    agent_tool_calls_per_minute: int = 0


def resolve_proxy_settings(base: ProxySettings | None, **legacy: Any) -> ProxySettings:
    """Apply non-``None`` keyword overrides (old call signatures) to a snapshot."""
    resolved = base or ProxySettings()
    overrides = {key: value for key, value in legacy.items() if value is not None}
    return replace(resolved, **overrides) if overrides else resolved
