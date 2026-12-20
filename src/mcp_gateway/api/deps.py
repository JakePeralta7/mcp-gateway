"""Request-scoped dependencies shared by the API routers."""

from __future__ import annotations

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mcp_gateway.auth.runtime import AuthRuntime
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


def get_auth_runtime(
    snapshot: RuntimeSnapshot = Depends(get_runtime_snapshot),
) -> AuthRuntime:
    """Return the auth/security policy values for this request's revision.

    Cookie, session, CSRF and OIDC helpers take this object explicitly instead
    of reading the process ``settings`` singleton, so a request sees one
    consistent revision and tests override one dependency.
    """
    return AuthRuntime.from_reader(snapshot)


def get_session_factory() -> async_sessionmaker[AsyncSession] | None:
    """The process session factory for independent writes (rate limiting).

    An explicit provider so routers never import the mutable module global
    directly and tests can override it like every other dependency.
    """
    from mcp_gateway.db.session import session_factory

    return session_factory
