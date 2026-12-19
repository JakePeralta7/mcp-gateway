"""Request-scoped dependencies shared by the API routers."""

from __future__ import annotations

from mcp_gateway.config_store import ConfigStore


def get_config_store() -> ConfigStore:
    """Return the runtime config store for this request.

    The process-wide singleton stays the composition default, but routers
    depend on this provider so an app (or a test) can override it with
    ``app.dependency_overrides`` instead of patching module globals.
    """
    return ConfigStore.instance()
