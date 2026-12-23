"""FastAPI application factory: mounts the admin API, the agent-facing MCP
endpoint, and the frontend (static or Vite proxy).

Importing this module is database-free. The serving entrypoint (``app``) is a
:class:`ServingApp` wrapper: on lifespan startup it preloads the DB config
snapshot in the server's own loop and only then constructs the app, so
construction-bound consumers see ``restart_required`` values on restart.
``create_app()`` stays directly callable by tests/scripts (no preload; its
lifespan loads the config for them).

This module only orchestrates construction. Route inclusion, middleware,
the MCP sub-app, non-router HTTP routes, catalog lifecycle, and the
lifespan are owned by their registries/builders (``composition``,
``middleware.registry``, ``app_factory``, ``http_routes``); the architecture
checks ban direct ``include_router``/``add_middleware``/``add_route``/
``mount``/route-list mutation here outside the allow-listed MCP mount.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from fastapi import FastAPI
from starlette.types import Receive, Scope, Send

from mcp_gateway import __version__
from mcp_gateway.api.deps import get_config_store
from mcp_gateway.app_factory import (
    build_lifespan,
    build_mcp_starlette_app,
    make_owner_hint,
    preload_runtime_config,
)
from mcp_gateway.auth.jwt_validator import InvalidTokenError, JWTValidator
from mcp_gateway.auth.oidc_discovery import OidcDiscovery
from mcp_gateway.auth.oidc_selfcheck import run_oidc_self_check
from mcp_gateway.auth.registry import effective_oidc_audiences
from mcp_gateway.auth.resource_binding import AgentTokenIssuer, ResourcePolicy
from mcp_gateway.auth.runtime import AuthRuntime
from mcp_gateway.composition import include_features
from mcp_gateway.config import bootstrap, settings
from mcp_gateway.config_store import ConfigStore
from mcp_gateway.error_handlers import register_error_handlers
from mcp_gateway.http_routes import HttpRouteContext, register_http_routes
from mcp_gateway.logging_config import configure_logging, uvicorn_log_config
from mcp_gateway.mcps.manager import McpManager
from mcp_gateway.mcps.runtime import ContainerRuntime, get_runtime
from mcp_gateway.middleware.registry import apply_middlewares
from mcp_gateway.proxy.cache import TTLCache
from mcp_gateway.proxy.gateway_server import build_gateway_server
from mcp_gateway.proxy.settings import ProxySettings
from mcp_gateway.telemetry import init_telemetry

logger = logging.getLogger(__name__)

# The bootstrap contract is the only out-of-band config input. Configure the
# store once at import so API handlers always have a snapshot available; this
# is pure in-memory state (no database access). The database-backed snapshot is
# loaded by the ServingApp preload (serving) or the app lifespan (direct
# create_app callers), both before uvicorn accepts requests.
ConfigStore.configure(bootstrap.master_key)

# Install JSON logging before anything can emit. create_app() re-applies
# it (the serving path preloads the DB config first, so log_level is the
# DB value there), and installing ahead of init_telemetry keeps the OTEL
# logging instrumentor's basicConfig from adding a plain-text handler
# alongside the JSON one. The bare ``uvicorn`` CLI configures its own
# plain handlers before importing this module; install_json_logging
# routes those through the JSON formatter in place.
configure_logging(settings.log_level)


def create_app(container_runtime: ContainerRuntime | None = None) -> FastAPI:
    from mcp_gateway.db import session as db_session  # per-app (tests swap the engine)

    # Explicit engine setup at the lifecycle entrypoint: importing a db module
    # no longer builds one as a side effect.
    db_session.ensure_engine_configured()
    engine = db_session.engine
    init_db = db_session.init_db
    session_factory = db_session.session_factory

    # No database access here: components are built from the in-process
    # Settings snapshot so importing this module works without Postgres. The
    # lifespan owns init_db + config/catalog loading and refreshes Settings
    # before the server accepts requests.
    configure_logging(settings.log_level)
    init_telemetry()

    # One explicit auth/security policy snapshot for the composition root:
    # middlewares and startup-bound clients get values from it instead of
    # reading the process settings singleton at request time.
    auth_runtime = AuthRuntime.from_settings(settings)

    def auth_runtime_provider() -> AuthRuntime:
        """Per-request auth policy from the loaded config snapshot.

        The CSRF middleware outlives app construction, and direct
        ``create_app()` callers load the DB config only in the lifespan, so
        the middleware resolves the same snapshot the request handlers use.
        """
        return AuthRuntime.from_reader(get_config_store().runtime_snapshot())

    if container_runtime is None:
        container_runtime = get_runtime()
    manager = McpManager(runtime=container_runtime, session_factory=session_factory)
    tool_cache = TTLCache(
        max_entries=settings.tool_cache_max_entries,
        default_ttl_seconds=settings.tool_cache_ttl_seconds,
    )

    resource_base = (
        settings.public_base_url.rstrip("/")
        if settings.public_base_url
        else f"http://{settings.host}:{settings.port}"
    )

    proxy_settings = ProxySettings(
        cache_ttl_seconds=settings.tool_cache_ttl_seconds,
        public_base_url=resource_base,
        tool_exposure_mode=settings.tool_exposure_mode,
        tool_search_strategy=settings.tool_search_strategy,
        tool_search_max_results=settings.tool_search_max_results,
        tool_search_min_tools=settings.tool_search_min_tools,
        tool_search_always_visible=settings.tool_search_always_visible,
        tool_search_result_format=settings.tool_search_result_format,
        hitl_timeout_seconds=settings.hitl_timeout_seconds,
        agent_tool_calls_per_minute=settings.agent_tool_calls_per_minute,
    )
    if session_factory is None:
        raise RuntimeError("session_factory is not configured")
    gateway_server = build_gateway_server(
        manager,
        session_factory,
        cache=tool_cache,
        settings=proxy_settings,
        # Lazy request-time config source for hot-reloadable proxy knobs; the
        # provider is the API-layer seam, so no module below composition
        # reaches the process singleton directly.
        config_reader_provider=get_config_store,
    )

    # Build the JWT validator if OAuth2 mode is configured.
    jwt_validator: JWTValidator | None = None
    oidc_discovery: OidcDiscovery | None = None
    agent_token_issuer: AgentTokenIssuer | None = None
    token_exchanger: Callable[[str, str], Awaitable[str | None]] | None = None
    prm_url = "/.well-known/oauth-protected-resource"
    facade_enabled = bool(settings.oidc_client_id)
    resource_policy = ResourcePolicy(resource_base)
    # The AS facade may receive tokens whose ``aud`` is the pre-registered
    # client id instead of ``oidc_audience``; accept both in facade mode so a
    # legacy audience default no longer causes the documented 401 loop.
    oidc_audiences = effective_oidc_audiences(
        settings.oidc_audience, settings.oidc_client_id, facade_enabled=facade_enabled
    )
    if settings.agent_auth_mode == "oauth2" and settings.oidc_issuer_url:
        oidc_discovery = OidcDiscovery(
            settings.oidc_issuer_url,
            cache_ttl=settings.oidc_jwks_cache_ttl,
            ssl_verify=None,  # resolved at request time from the trusted CA bundle
            ssl_verify_default=settings.oidc_ssl_verify,
        )
        jwt_validator = JWTValidator(
            issuer_url=settings.oidc_issuer_url,
            audience=oidc_audiences or settings.oidc_audience,
            jwks_cache_ttl=settings.oidc_jwks_cache_ttl,
            ssl_verify=settings.oidc_ssl_verify,
            ssl_verify_default=settings.oidc_ssl_verify,
            discovery=oidc_discovery,
        )
    if jwt_validator is not None and facade_enabled:
        agent_token_issuer = AgentTokenIssuer.from_master_key(
            bootstrap.master_key, issuer=resource_base
        )

        async def token_exchanger(upstream_token: str, resource: str) -> str | None:
            """Bind a validated upstream token to one MCP resource.

            The upstream token is validated with the same validator the agent
            edge uses; only its subject/expiry are copied into the minted
            token. Never logs token material.
            """
            issuer = agent_token_issuer
            validator = jwt_validator
            if issuer is None or validator is None:
                return None
            try:
                claims = await validator.validate(upstream_token)
            except InvalidTokenError as exc:
                logger.warning(
                    "Not minting a resource-bound agent token: upstream token "
                    "failed validation (%s)",
                    exc.reason,
                )
                return None
            subject = claims.get("sub")
            if not isinstance(subject, str) or not subject:
                return None
            return issuer.mint(
                subject=subject,
                resource=resource,
                agent_guid=resource_policy.agent_guid(resource),
                upstream_expires_at=claims.get("exp"),
            )

    async def oidc_self_check() -> None:
        """Best-effort startup diagnostics for the OIDC/facade configuration."""
        if oidc_discovery is None:
            return
        await run_oidc_self_check(
            discovery=oidc_discovery,
            issuer_url=settings.oidc_issuer_url,
            client_id=settings.oidc_client_id,
            audiences=effective_oidc_audiences(
                settings.oidc_audience,
                settings.oidc_client_id,
                facade_enabled=bool(settings.oidc_client_id),
            ),
            requested_scopes=("openid", "profile", "email"),
            facade_enabled=bool(settings.oidc_client_id),
            client_secret_configured=bool(settings.oidc_client_secret),
        )

    owner_hint = make_owner_hint(manager, session_factory)
    mcp_starlette_app = build_mcp_starlette_app(
        gateway_server=gateway_server,
        session_factory=session_factory,
        jwt_validator=jwt_validator,
        prm_url=prm_url,
        public_base_url=resource_base,
        owner_hint=owner_hint,
        agent_token_issuer=agent_token_issuer,
    )
    lifespan = build_lifespan(
        manager=manager,
        mcp_starlette_app=mcp_starlette_app,
        jwt_validator=jwt_validator,
        oidc_discovery=oidc_discovery,
        oidc_self_check=oidc_self_check,
        session_factory=session_factory,
        engine=engine,
        init_db=init_db,
    )

    # Interactive Swagger/ReDoc UIs are not served at runtime; the OpenAPI
    # schema stays available at /openapi.json and the build-time snapshot is
    # exported service-free by scripts/export_openapi.py.
    app = FastAPI(
        title="mcp-gateway",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
    )
    register_error_handlers(app)
    app.state.manager = manager
    app.state.tool_cache = tool_cache
    app.state.jwt_validator = jwt_validator

    # Security middleware: order, rate limits, and exclusions come from the registry.
    # The rate limiter counts in Postgres via this app's session factory.
    apply_middlewares(
        app,
        max_request_size_bytes=settings.max_request_size_mb * 1024 * 1024,
        auth_runtime=auth_runtime,
        auth_runtime_provider=auth_runtime_provider,
        db_factory=session_factory,
    )

    # Agent-facing MCP endpoint (Streamable HTTP, Bearer agent API keys).
    # Mounted before every application route registration (only FastAPI's
    # own OpenAPI route precedes it); the lifespan asserts this at startup
    # (see composition.MCP_FIRST, and the single allow-listed mount in
    # scripts/architecture/composition.py).
    app.mount("/mcp", app=mcp_starlette_app)

    # Prometheus metrics + OAuth2/PRM/AS-facade routes (http_routes registry).
    register_http_routes(
        app,
        HttpRouteContext(
            agent_auth_mode=settings.agent_auth_mode,
            oidc_issuer_url=settings.oidc_issuer_url,
            oidc_client_id=settings.oidc_client_id,
            oidc_client_secret=settings.oidc_client_secret,
            oidc_agent_redirect_uri=settings.oidc_agent_redirect_uri,
            oidc_ssl_verify=settings.oidc_ssl_verify,
            resource_base=resource_base,
            prm_url=prm_url,
            oidc_discovery=oidc_discovery,
            token_exchanger=token_exchanger,
        ),
    )

    # Admin API, public skill catalog, and health come from the feature registry.
    # The frontend catch-all is the last registered feature.
    include_features(app)

    return app


class ServingApp:
    """ASGI entrypoint: load the DB config snapshot, then construct the app once.

    Uvicorn calls this with the lifespan scope first, so the preload runs in
    the server's own loop before any request is served (and before
    ``create_app`` snapshots ``settings`` into construction-bound consumers).
    The constructed app then handles the lifespan/requests as usual.
    """

    def __init__(self) -> None:
        self._app: FastAPI | None = None
        self._lock = asyncio.Lock()

    @property
    def app(self) -> FastAPI:
        """The constructed app; raises until the first ASGI call built it."""
        if self._app is None:
            raise RuntimeError("application has not been constructed yet")
        return self._app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        app = self._app
        if app is None:
            async with self._lock:
                app = self._app
                if app is None:
                    await preload_runtime_config()
                    app = create_app()
                    self._app = app
        await app(scope, receive, send)


def create_serving_app() -> ServingApp:
    return ServingApp()


app = create_serving_app()


def main() -> None:
    import uvicorn

    uvicorn.run(
        "mcp_gateway.main:app",
        host=settings.host,
        port=settings.port,
        log_config=uvicorn_log_config(),
        log_level=settings.log_level,
        # ADR 0019: the gateway's ProxyHeadersMiddleware (trusted_proxies
        # policy) is the single forwarded-header resolver; uvicorn must not
        # layer its own implicit 127.0.0.1 trust over it. The Dockerfile CMD
        # passes --no-proxy-headers for the shipped entrypoint.
        proxy_headers=False,
    )


if __name__ == "__main__":
    main()
