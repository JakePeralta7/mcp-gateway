"""FastAPI application factory: mounts the admin API, the agent-facing MCP
endpoint, and the frontend (static or Vite proxy)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from sqlalchemy import select
from starlette.routing import Route

from mcp_gateway import __version__
from mcp_gateway.api import (
    agents,
    audit_log,
    cache_control,
    groups,
    health,
    mcps,
    policies,
    trusted_cas,
    user_resources,
    user_workspaces,
    workspaces,
)
from mcp_gateway.api import (
    settings as settings_api,
)
from mcp_gateway.api.admin_auth import router as admin_auth_router
from mcp_gateway.api.approvals import router as approvals_router
from mcp_gateway.api.user_agents import router as user_agents_router
from mcp_gateway.audit.clickhouse import ClickHouseAuditWriter, set_writer
from mcp_gateway.auth.jwt_validator import JWTValidator
from mcp_gateway.auth.oauth_metadata import prm_endpoint
from mcp_gateway.auth.oidc_auth import router as oidc_auth_router
from mcp_gateway.auth.oidc_proxy import (
    as_metadata_endpoint,
    authorize_endpoint,
    dcr_endpoint,
    token_endpoint,
)
from mcp_gateway.auth.sessions import purge_expired_sessions
from mcp_gateway.config import settings
from mcp_gateway.db.models import TrustedCA
from mcp_gateway.frontend import router as frontend_router
from mcp_gateway.mcps.ca_bundle import write_ca_bundle
from mcp_gateway.mcps.manager import McpManager
from mcp_gateway.mcps.runtime import ContainerRuntime, get_runtime
from mcp_gateway.metrics import metrics_endpoint
from mcp_gateway.middleware.metrics import MetricsMiddleware
from mcp_gateway.middleware.trace_id import TraceIDMiddleware
from mcp_gateway.proxy.approval_notifier import notifier
from mcp_gateway.proxy.cache import TTLCache
from mcp_gateway.proxy.gateway_server import build_gateway_server
from mcp_gateway.proxy.http_transport import build_mcp_http_app
from mcp_gateway.proxy.settings import ProxySettings
from mcp_gateway.security.middleware import RateLimitMiddleware, RequestSizeLimitMiddleware
from mcp_gateway.security.transport_security import TransportSecurityMiddleware
from mcp_gateway.telemetry import init_telemetry, shutdown_telemetry

logger = logging.getLogger(__name__)


def create_app(container_runtime: ContainerRuntime | None = None) -> FastAPI:
    from mcp_gateway.db.session import (  # per-app (tests swap the engine)
        engine,
        init_db,
        session_factory,
    )

    if container_runtime is None:
        container_runtime = get_runtime()
    manager = McpManager(runtime=container_runtime)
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
    )
    gateway_server = build_gateway_server(
        manager, session_factory, cache=tool_cache, settings=proxy_settings
    )

    # Build the JWT validator if OAuth2 mode is configured.
    jwt_validator: JWTValidator | None = None
    prm_url = "/.well-known/oauth-protected-resource"
    if settings.agent_auth_mode == "oauth2" and settings.oidc_issuer_url:
        jwt_validator = JWTValidator(
            issuer_url=settings.oidc_issuer_url,
            audience=settings.oidc_audience,
            jwks_cache_ttl=settings.oidc_jwks_cache_ttl,
            ssl_verify=settings.oidc_ssl_verify,
        )

    mcp_http_app = build_mcp_http_app(
        gateway_server,
        session_factory,
        jwt_validator=jwt_validator,
        prm_url=prm_url,
        public_base_url=resource_base,
    )

    async def _session_purge_loop() -> None:
        # Drop expired/revoked sessions even when no request triggers the
        # lazy purge (M3). Errors must not kill the loop.
        while True:
            await asyncio.sleep(900)
            assert session_factory is not None
            try:
                async with session_factory() as db:
                    await purge_expired_sessions(db)
            except Exception:
                logger.exception("Periodic session purge failed")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Initialize OpenTelemetry (tracing + metrics)
        init_telemetry()
        logger.info("OpenTelemetry initialized")

        await init_db()
        assert session_factory is not None

        # Listen for cross-replica HITL approval decisions (fail-open).
        assert engine is not None
        await notifier.start(engine)

        # Initialise ClickHouse audit writer (fail-open: app starts even if CH is down).
        import tempfile
        from pathlib import Path

        spool_dir = settings.audit_spool_dir or tempfile.gettempdir()
        ch_writer = ClickHouseAuditWriter(
            url=settings.clickhouse_url,
            database=settings.clickhouse_database,
            spool_path=Path(spool_dir) / "mcp_gateway_audit_spool.jsonl",
            session_factory=session_factory,
        )
        await ch_writer.init()
        set_writer(ch_writer)

        async with session_factory() as db:
            await purge_expired_sessions(db)
            # Load trusted CAs once: they feed both the gateway's own OIDC TLS
            # context and the CA bundle mounted into MCP containers.
            cas = (await db.execute(select(TrustedCA))).scalars().all()
            if cas:
                logger.info("Loaded %d trusted CA(s) from database", len(cas))
            if jwt_validator is not None:
                if cas:
                    ca_bundle_path = write_ca_bundle(cas)
                    if ca_bundle_path:
                        jwt_validator.set_ssl_verify(ca_bundle_path)
                elif not settings.oidc_ssl_verify:
                    pass  # SSL verify already disabled
            manager.set_ca_bundle_path(write_ca_bundle(cas))
        await manager.start()

        purge_task = asyncio.create_task(_session_purge_loop())
        ch_writer.start_leadership_task()
        session_manager = StreamableHTTPSessionManager(gateway_server.server)
        mcp_http_app.state.mcp_app.session_manager = session_manager
        app.state.manager = manager
        try:
            async with session_manager.run():
                yield
        finally:
            purge_task.cancel()
            await ch_writer.stop_leadership_task()
            with contextlib.suppress(asyncio.CancelledError):
                await purge_task
            if jwt_validator is not None:
                await jwt_validator.close()
            await manager.shutdown()
            await ch_writer.close()
            set_writer(None)
            await notifier.stop()
            # Shutdown OpenTelemetry
            shutdown_telemetry()
            logger.info("OpenTelemetry shutdown complete")

    # Swagger/ReDoc are moved off /docs, which now serves the project docs.
    app = FastAPI(
        title="mcp-gateway",
        version=__version__,
        lifespan=lifespan,
        docs_url="/api/swagger",
        redoc_url="/api/redoc",
    )
    app.state.manager = manager
    app.state.tool_cache = tool_cache

    # Security middleware: rate limiting and request size validation
    # Add middlewares in reverse order (last added runs first)
    app.add_middleware(
        RateLimitMiddleware,
        requests_per_window=5,
        window_seconds=60,
        endpoints=[
            "/api/auth/login",
            "/api/admin/bootstrap",
        ],
    )
    app.add_middleware(
        RequestSizeLimitMiddleware,
        max_size_bytes=settings.max_request_size_mb * 1024 * 1024,
    )
    app.add_middleware(TransportSecurityMiddleware)
    app.add_middleware(TraceIDMiddleware)
    # Outermost so it measures everything (including the MCP stream route).
    app.add_middleware(MetricsMiddleware)

    # Agent-facing MCP endpoint (Streamable HTTP, Bearer agent API keys).
    # Registered as a Starlette Route (not a Mount) because Starlette's Mount
    # only matches "/mcp/..." and misses the bare "/mcp" the spec uses.
    # The route takes a GUID path parameter so the middleware can identify the agent.
    # PATCH/OPTIONS are listed too so they are handled here (by the transport,
    # which rejects them) instead of falling through to the unauthenticated
    # frontend catch-all route.
    app.router.routes.insert(
        0,
        Route(
            "/mcp/{agent_guid}",
            endpoint=mcp_http_app,
            methods=["GET", "POST", "DELETE", "PATCH", "OPTIONS"],
        ),
    )

    # Admin API (session-cookie auth) + health + frontend.
    app.include_router(health.router)
    # Prometheus metrics endpoint (public, no auth)
    app.add_route("/metrics", metrics_endpoint, methods=["GET"])
    app.include_router(admin_auth_router)
    app.include_router(oidc_auth_router)
    app.include_router(mcps.router)
    app.include_router(agents.router)
    app.include_router(policies.router)
    # Mount specific settings sub-resources before the generic "/{key}" routes
    # in settings_api, otherwise GET /api/admin/settings/trusted-cas is captured
    # by get_setting() and returns 404.
    app.include_router(trusted_cas.router)
    app.include_router(settings_api.router)
    app.include_router(approvals_router)
    app.include_router(audit_log.router)
    app.include_router(workspaces.router)
    app.include_router(groups.router)
    app.include_router(user_workspaces.router)
    app.include_router(user_resources.router)
    app.include_router(cache_control.router)
    app.include_router(user_agents_router)

    # RFC 9728 Protected Resource Metadata — only in OAuth2 mode.
    if settings.agent_auth_mode == "oauth2" and settings.oidc_issuer_url:
        # When the AS facade is active (oidc_client_id set), point
        # authorization_servers at the gateway so MCP clients talk to
        # us for discovery/DCR/authorize instead of going to Keycloak.
        if settings.oidc_client_id:
            as_servers = [resource_base]
        else:
            as_servers = [settings.oidc_issuer_url]

        app.add_route(
            prm_url,
            prm_endpoint(
                resource_url=resource_base + "/mcp",
                authorization_servers=as_servers,
                scopes_supported=["openid", "profile", "email"],
            ),
        )

        # OIDC AS facade endpoints — intercept DCR, proxy authorize/token.
        if settings.oidc_client_id:
            app.add_route(
                "/.well-known/oauth-authorization-server",
                as_metadata_endpoint(
                    issuer_url=settings.oidc_issuer_url,
                    gateway_base_url=resource_base,
                    client_id=settings.oidc_client_id,
                    ssl_verify=settings.oidc_ssl_verify,
                ),
            )
            app.add_route(
                "/oauth/register",
                dcr_endpoint(client_id=settings.oidc_client_id),
                methods=["POST"],
            )
            app.add_route(
                "/oauth/authorize",
                authorize_endpoint(
                    issuer_url=settings.oidc_issuer_url,
                    client_id=settings.oidc_client_id,
                ),
                methods=["GET"],
            )
            app.add_route(
                "/oauth/token",
                token_endpoint(
                    issuer_url=settings.oidc_issuer_url,
                    gateway_public_url=resource_base,
                    client_id=settings.oidc_client_id,
                    client_secret=settings.oidc_client_secret,
                    ssl_verify=settings.oidc_ssl_verify,
                ),
                methods=["POST"],
            )

    app.include_router(frontend_router)  # catch-all: must be last

    return app


app = create_app()


def main() -> None:
    import uvicorn

    uvicorn.run(
        "mcp_gateway.main:app",
        host=settings.host,
        port=settings.port,
        log_level=settings.log_level,
    )


if __name__ == "__main__":
    main()
