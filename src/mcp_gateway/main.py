"""FastAPI application factory: mounts the admin API, the agent-facing MCP
endpoint, and the frontend (static or Vite proxy)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.routing import Mount

from mcp_gateway import __version__
from mcp_gateway.audit.clickhouse import ClickHouseAuditWriter, set_writer
from mcp_gateway.auth.jwt_validator import JWTValidator
from mcp_gateway.auth.oauth_metadata import prm_endpoint
from mcp_gateway.auth.oidc_discovery import OidcDiscovery
from mcp_gateway.auth.oidc_proxy import (
    as_metadata_endpoint,
    authorize_endpoint,
    callback_endpoint,
    dcr_endpoint,
    token_endpoint,
)
from mcp_gateway.auth.registry import as_facade_enabled, oauth_routes_enabled
from mcp_gateway.auth.sessions import purge_expired_sessions
from mcp_gateway.composition import MCP_FIRST, include_features
from mcp_gateway.config import bootstrap, settings
from mcp_gateway.config_notifier import notifiers as resource_notifiers
from mcp_gateway.config_store import ConfigStore, reload_on_notification
from mcp_gateway.db.models import TrustedCA
from mcp_gateway.db.retention import run_retention_sweep
from mcp_gateway.db.revisioned import REVISIONED_RESOURCES
from mcp_gateway.mcps.ca_bundle import set_gateway_ca_bundle, write_ca_bundle
from mcp_gateway.mcps.catalog_store import catalog_store, reload_on_catalog_notification
from mcp_gateway.mcps.leases import mcp_id_for_namespace, non_owner_hint
from mcp_gateway.mcps.manager import McpManager
from mcp_gateway.mcps.runtime import ContainerRuntime, get_runtime
from mcp_gateway.metrics import metrics_endpoint
from mcp_gateway.middleware.registry import apply_middlewares
from mcp_gateway.proxy.approval_notifier import notifier
from mcp_gateway.proxy.cache import TTLCache
from mcp_gateway.proxy.gateway_server import build_gateway_server
from mcp_gateway.proxy.http_transport import AgentAuthMiddleware
from mcp_gateway.proxy.rbac import grant_notifier
from mcp_gateway.proxy.settings import ProxySettings
from mcp_gateway.runtime_identity import REPLICA_ID
from mcp_gateway.skills.catalog_store import (
    reload_on_skill_catalog_notification,
    skill_catalog_store,
)
from mcp_gateway.telemetry import init_telemetry

logger = logging.getLogger(__name__)

# The bootstrap contract is the only out-of-band config input. Configure the
# store once at import so API handlers always have a snapshot available.
ConfigStore.configure(bootstrap.master_key)


def _preload_config() -> None:
    """Load DB config before the app is built.

    Startup-bound components (middleware, JWT validator, ProxySettings, runtime
    selection) snapshot ``settings`` inside :func:`create_app`. Reading the
    database here — rather than only in the lifespan — makes a restart apply
    every ``restart_required`` change consistently across replicas.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        raise RuntimeError(
            "create_app() must be called outside a running event loop so DB config can be "
            "preloaded before startup-bound components are built"
        )

    async def _load() -> None:
        from mcp_gateway.db.session import engine, init_db, session_factory

        await init_db()
        assert session_factory is not None
        await ConfigStore.instance().start(session_factory)
        await catalog_store.start(session_factory)
        await skill_catalog_store.start(session_factory)
        # asyncio.run owns a temporary event loop. asyncpg pools bind their
        # connections to it, so release them before uvicorn's lifespan loop
        # reuses this engine; otherwise startup fails with "attached to a
        # different loop".
        assert engine is not None
        await engine.dispose()

    asyncio.run(_load())


def create_app(container_runtime: ContainerRuntime | None = None) -> FastAPI:
    from mcp_gateway.db.session import (  # per-app (tests swap the engine)
        engine,
        init_db,
        session_factory,
    )

    # Load DB config before initialising telemetry: the OTLP exporter choice
    # (none vs gRPC/HTTP) is decided at init time from the settings singleton.
    _preload_config()

    # The import-time engine was built from Settings defaults, before the DB
    # overlay existed. Rebuild it when the loaded pool knobs differ so a
    # restart-required pool change actually applies; explicit-poolclass
    # engines (tests) are left alone. Rebind the locals every component and
    # the lifespan below capture.
    from mcp_gateway.db import session as _db_session

    if _db_session.pool_reconfigure_pending():
        _db_session.configure_engine()
        from mcp_gateway.db.session import engine, session_factory  # noqa: F401 - rebind

    # Instrument FastAPI before its first instance is constructed. Doing this in
    # the lifespan would miss framework auto-instrumentation entirely.
    init_telemetry()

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
        agent_tool_calls_per_minute=settings.agent_tool_calls_per_minute,
    )
    gateway_server = build_gateway_server(
        manager, session_factory, cache=tool_cache, settings=proxy_settings
    )

    # Build the JWT validator if OAuth2 mode is configured.
    jwt_validator: JWTValidator | None = None
    oidc_discovery: OidcDiscovery | None = None
    prm_url = "/.well-known/oauth-protected-resource"
    if settings.agent_auth_mode == "oauth2" and settings.oidc_issuer_url:
        oidc_discovery = OidcDiscovery(
            settings.oidc_issuer_url,
            cache_ttl=settings.oidc_jwks_cache_ttl,
            ssl_verify=None,  # resolved at request time from the trusted CA bundle
        )
        jwt_validator = JWTValidator(
            issuer_url=settings.oidc_issuer_url,
            audience=settings.oidc_audience,
            jwks_cache_ttl=settings.oidc_jwks_cache_ttl,
            ssl_verify=settings.oidc_ssl_verify,
            discovery=oidc_discovery,
        )

    async def _mcp_id_for_tool(
        tool_name: str | None, workspace_id: int | None = None
    ) -> int | None:
        # Namespaced tool names are ``{ws_slug}__{mcp_slug}__{tool}``.
        if not tool_name:
            return None
        parts = tool_name.split("__", 2)
        if len(parts) < 3:
            return None
        ws_slug, mcp_slug_, _ = parts
        # The replica serving the request may not own this MCP, so it has no
        # local handle. Resolve the target from the DB for a per-MCP hint
        # instead of falling back to the ambiguous workspace-level check.
        if session_factory is not None:
            mcp_id = await mcp_id_for_namespace(
                session_factory, ws_slug, mcp_slug_, workspace_id=workspace_id
            )
            if mcp_id is not None:
                return mcp_id
        # Unit/startup paths can have handles before the DB is reachable.
        handle = manager.handle_by_namespace(ws_slug, mcp_slug_)
        return handle.mcp.id if handle is not None else None

    async def _owner_hint(workspace_id: int, tool_name: str | None = None) -> str | None:
        mcp_id = await _mcp_id_for_tool(tool_name, workspace_id)
        return await non_owner_hint(
            session_factory, workspace_id, REPLICA_ID, mcp_id=mcp_id
        )

    # Create FastMCP server and replace its internal server with gateway's server
    from fastmcp import FastMCP
    fastmcp_server = FastMCP("mcp-gateway", version="0.1.0")
    # Replace the internal low-level server with our gateway server
    # which already has the correct on_list_tools and on_call_tool handlers
    fastmcp_server._mcp_server = gateway_server.server  # type: ignore[assignment]
    
    # Create Starlette app with FastMCP's built-in Streamable HTTP transport
    # Path is relative to mount point, so use /{agent_guid}
    mcp_starlette_app = fastmcp_server.http_app(
        path="/{agent_guid}",
        transport="streamable-http",
        stateless_http=True,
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

    async def _run_retention_sweep(db: AsyncSession) -> None:
        # Retention knobs are hot-reloadable (restart_required=False): read the
        # effective DB value each sweep so a Settings change applies without a
        # restart, falling back to the preloaded settings snapshot.
        try:
            store = ConfigStore.instance()
        except RuntimeError:
            store = None

        def _days(key: str, fallback: int) -> int:
            value = store.get_effective(key, fallback) if store is not None else fallback
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                return fallback
            return int(value)

        await run_retention_sweep(
            db,
            approval_retention_days=_days(
                "approval_retention_days", settings.approval_retention_days
            ),
            connection_event_retention_days=_days(
                "connection_event_retention_days", settings.connection_event_retention_days
            ),
        )

    async def _retention_loop() -> None:
        # Same cadence/shape as the session purge loop. The sweeps are bulk
        # UPDATE/DELETEs, so concurrent runs on other replicas are harmless.
        while True:
            await asyncio.sleep(900)
            assert session_factory is not None
            try:
                async with session_factory() as db:
                    await _run_retention_sweep(db)
            except Exception:
                logger.exception("Periodic retention purge failed")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await init_db()
        assert session_factory is not None

        # Seed/load the DB-backed config snapshot. This must happen after the
        # migration so app_config/app_secrets/config_state exist.
        store = ConfigStore.instance()
        await store.start(session_factory)
        await catalog_store.start(session_factory)
        await skill_catalog_store.start(session_factory)

        async def _reload_config(revision: int) -> None:
            await reload_on_notification(store, revision)

        async def _reload_catalog(revision: int) -> None:
            await reload_on_catalog_notification(catalog_store, revision)
            # A catalog change alters launch specs; reconcile so existing MCPs
            # pick up the new entry without waiting for the next 5s tick.
            await manager.tick()

        async def _reload_skill_catalog(revision: int) -> None:
            await reload_on_skill_catalog_notification(skill_catalog_store, revision)

        resource_reloaders = {
            "config": _reload_config,
            "catalog": _reload_catalog,
            "skill_catalog": _reload_skill_catalog,
        }

        def _subscribe(name: str) -> Callable[[int], Awaitable[None]]:
            async def handler(revision: int) -> None:
                await resource_reloaders[name](revision)

            resource_notifiers[name].subscribe(handler)
            return handler

        resource_handlers = {
            spec.name: _subscribe(spec.name) for spec in REVISIONED_RESOURCES.values()
        }

        # Listen for cross-replica config/catalog changes and approval decisions (fail-open).
        assert engine is not None
        for resource_notifier in resource_notifiers.values():
            await resource_notifier.start(engine)
        await notifier.start(engine)
        await grant_notifier.start(engine)

        # Initialise ClickHouse audit writer (fail-open: app starts even if CH is down).
        import tempfile
        from pathlib import Path

        spool_dir = settings.audit_spool_dir
        if spool_dir:
            # Create the configured spool directory instead of silently
            # falling back to the shared OS temp dir (rows would be stranded
            # across restarts/containers). Tempdir is only a fallback when
            # creation actually fails, and that failure is logged loudly.
            spool_path_dir = Path(spool_dir)
            dir_existed = spool_path_dir.is_dir()
            try:
                spool_path_dir.mkdir(parents=True, exist_ok=True)
            except OSError:
                logger.exception(
                    "audit_spool_dir_create_failed", extra={"dir": spool_dir}
                )
                spool_dir = tempfile.gettempdir()
            else:
                if not dir_existed:
                    # Rows can carry full tool arguments: a spool directory
                    # we create is private (0700). Existing directories are
                    # left alone (see SpoolRelay).
                    try:
                        os.chmod(spool_path_dir, 0o700)
                    except OSError:
                        logger.debug("audit_spool_dir_chmod_failed", exc_info=True)
        else:
            spool_dir = tempfile.gettempdir()
        ch_writer = ClickHouseAuditWriter(
            url=settings.clickhouse_url,
            database=settings.clickhouse_database,
            spool_path=Path(spool_dir) / f"mcp_gateway_audit_spool-{REPLICA_ID}.jsonl",
            user=settings.clickhouse_user,
            password=settings.clickhouse_password,
            retention_days=settings.audit_retention_days,
            arguments_mode=settings.audit_arguments_mode,
            spool_max_bytes=settings.audit_spool_max_mb * 1024 * 1024,
        )
        await ch_writer.init()
        set_writer(ch_writer)

        async with session_factory() as db:
            await purge_expired_sessions(db)
            await _run_retention_sweep(db)
            # Load trusted CAs once: they feed both the gateway's own OIDC TLS
            # context and the CA bundle mounted into MCP containers.
            cas = (await db.execute(select(TrustedCA))).scalars().all()
            if cas:
                logger.info("Loaded %d trusted CA(s) from database", len(cas))
            ca_bundle_path = write_ca_bundle(cas)
            set_gateway_ca_bundle(ca_bundle_path)
            if jwt_validator is not None and ca_bundle_path:
                jwt_validator.set_ssl_verify(ca_bundle_path)
            manager.set_ca_bundle_path(ca_bundle_path)
        logger.info("About to call manager.start()")
        await manager.start()
        logger.info("manager.start() completed")

        purge_task = asyncio.create_task(_session_purge_loop())
        logger.info("purge_task created")
        retention_task = asyncio.create_task(_retention_loop())
        logger.info("retention_task created")
        ch_writer.start_relay_task()
        logger.info("ch_writer.start_relay_task() completed")
        app.state.mcp_starlette_app = mcp_starlette_app
        app.state.manager = manager
        logger.info("About to enter mcp_starlette_app lifespan")
        try:
            async with mcp_starlette_app.lifespan(app):
                logger.info("mcp_starlette_app lifespan yielded, app is running")
                yield
            logger.info("mcp_starlette_app lifespan exited")
        finally:
            purge_task.cancel()
            retention_task.cancel()
            await ch_writer.stop_relay_task()
            with contextlib.suppress(asyncio.CancelledError):
                await purge_task
            with contextlib.suppress(asyncio.CancelledError):
                await retention_task
            if jwt_validator is not None:
                await jwt_validator.close()
            if oidc_discovery is not None:
                await oidc_discovery.close()
            await manager.shutdown()
            await ch_writer.close()
            set_writer(None)
            for name, handler in resource_handlers.items():
                resource_notifiers[name].unsubscribe(handler)
            for resource_notifier in resource_notifiers.values():
                await resource_notifier.stop()
            await notifier.stop()
            await grant_notifier.stop()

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
    app.state.jwt_validator = jwt_validator

    # Security middleware: order, rate limits, and exclusions come from the registry.
    # The rate limiter counts in Postgres via this app's session factory.
    apply_middlewares(
        app,
        max_request_size_bytes=settings.max_request_size_mb * 1024 * 1024,
        db_factory=session_factory,
    )

    # Agent-facing MCP endpoint (Streamable HTTP, Bearer agent API keys).
    # Using FastMCP's built-in http_app() with Streamable HTTP transport.
    # The app is mounted with auth middleware at /mcp/{agent_guid}.
    mcp_starlette_app.add_middleware(
        AgentAuthMiddleware,
        db_factory=session_factory,
        jwt_validator=jwt_validator,
        prm_url=prm_url,
        public_base_url=resource_base,
        owner_hint=_owner_hint,
    )
    # MCP mount is the explicit first route; see composition.MCP_FIRST.
    app.router.routes.insert(0, Mount("/mcp", app=mcp_starlette_app))
    assert MCP_FIRST == "mcp_first"  # named sentinel, checked by --composition

    # Prometheus metrics endpoint (public, no auth)
    app.add_route("/metrics", metrics_endpoint, methods=["GET"])

    # RFC 9728 Protected Resource Metadata — only in OAuth2 mode. Route
    # predicates come from the auth registry, not ad-hoc conditionals here.
    auth_context = {
        "agent_auth_mode": settings.agent_auth_mode,
        "oidc_issuer_url": settings.oidc_issuer_url,
        "oidc_client_id": settings.oidc_client_id,
    }
    if oauth_routes_enabled(auth_context):
        # When the AS facade is active, point authorization_servers at the
        # gateway so MCP clients talk to us for discovery/DCR/authorize.
        as_servers = (
            [resource_base] if as_facade_enabled(auth_context) else [settings.oidc_issuer_url]
        )

        app.add_route(
            prm_url,
            prm_endpoint(
                resource_url=resource_base + "/mcp",
                authorization_servers=as_servers,
                scopes_supported=["openid", "profile", "email"],
            ),
        )

        # OIDC AS facade endpoints — intercept DCR, proxy authorize/token.
        # MCP clients use the dedicated loopback callback; admin UI login keeps
        # its own oidc_redirect_uri.
        if as_facade_enabled(auth_context):
            # Fixed callback registered with the provider: it receives the
            # upstream authorization response so the facade can rewrite `iss`
            # before handing the code to the MCP client's loopback listener.
            upstream_redirect_uri = f"{resource_base}/oauth/callback"
            app.add_route(
                "/.well-known/oauth-authorization-server",
                as_metadata_endpoint(
                    issuer_url=settings.oidc_issuer_url,
                    gateway_base_url=resource_base,
                    client_id=settings.oidc_client_id,
                    discovery=oidc_discovery,
                ),
            )
            app.add_route(
                "/oauth/register",
                dcr_endpoint(
                    client_id=settings.oidc_client_id,
                    redirect_uri=settings.oidc_agent_redirect_uri,
                ),
                methods=["POST"],
            )
            app.add_route(
                "/oauth/authorize",
                authorize_endpoint(
                    issuer_url=settings.oidc_issuer_url,
                    client_id=settings.oidc_client_id,
                    redirect_uri=settings.oidc_agent_redirect_uri,
                    upstream_redirect_uri=upstream_redirect_uri,
                    discovery=oidc_discovery,
                ),
                methods=["GET"],
            )
            app.add_route(
                "/oauth/callback",
                callback_endpoint(
                    issuer_url=settings.oidc_issuer_url,
                    client_redirect_uri=settings.oidc_agent_redirect_uri,
                    gateway_base_url=resource_base,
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
                    redirect_uri=settings.oidc_agent_redirect_uri,
                    upstream_redirect_uri=upstream_redirect_uri,
                    discovery=oidc_discovery,
                ),
                methods=["POST"],
            )

    # Admin API, public skill catalog, and health come from the feature registry.
    # The frontend catch-all is the last registered feature.
    include_features(app)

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
