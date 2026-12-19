"""Request-scoped dependencies shared by the API routers."""

from __future__ import annotations

from fastapi import Depends

from mcp_gateway.config_reader import RuntimeSnapshot
from mcp_gateway.config_store import ConfigStore


def get_config_store() -> ConfigStore:
    """Return the runtime config store for this request.

    The process-wide singleton stays the composition default, but routers
    depend on this provider so an app (or a test) can override it with
    ``app.dependency_overrides`` instead of patching module globals.
    """
    return ConfigStore.instance()


def get_runtime_snapshot(
    store: ConfigStore = Depends(get_config_store),
) -> RuntimeSnapshot:
    """Return one immutable config view for this request.

    FastAPI caches dependency results for the duration of a request, so every
    handler and sub-dependency that declares this dependency reads the same
    revision even if a NOTIFY reload lands while the request is in flight.
    """
    return store.runtime_snapshot()
