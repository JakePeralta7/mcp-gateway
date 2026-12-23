"""Application builders extracted from ``create_app``.

``main.create_app`` orchestrates construction; the pieces that wire routes,
middleware, catalog lifecycle, and the lifespan live here, driven by the
registries (``CATALOG_DOMAINS``, ``REVISIONED_RESOURCES``, middleware specs)
so adding a catalog domain never touches ``main.py``.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import tempfile
from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mcp_gateway.audit.clickhouse import ClickHouseAuditWriter, set_writer
from mcp_gateway.auth.bootstrap import ensure_setup_token_minted
from mcp_gateway.auth.sessions import purge_expired_sessions
from mcp_gateway.catalog_registry import CATALOG_DOMAINS
from mcp_gateway.config import settings
from mcp_gateway.config_notifier import notifiers as resource_notifiers
from mcp_gateway.config_store import ConfigStore, reload_on_notification
from mcp_gateway.db.models import TrustedCA
from mcp_gateway.db.retention import run_retention_sweep
from mcp_gateway.db.revisioned import REVISIONED_RESOURCES
from mcp_gateway.mcps.ca_bundle import set_gateway_ca_bundle, write_ca_bundle
from mcp_gateway.mcps.leases import mcp_id_for_namespace, non_owner_hint
from mcp_gateway.mcps.primitives import parse_namespaced_tool_name, parse_namespaced_uri
from mcp_gateway.middleware.registry import apply_agent_auth
from mcp_gateway.proxy.approval_notifier import notifier
from mcp_gateway.proxy.rbac import grant_notifier
from mcp_gateway.runtime_identity import REPLICA_ID

if TYPE_CHECKING:
    from fastapi import FastAPI
    from starlette.applications import Starlette

    from mcp_gateway.auth.jwt_validator import JWTValidator
    from mcp_gateway.auth.oidc_discovery import OidcDiscovery
    from mcp_gateway.auth.resource_binding import AgentTokenIssuer
    from mcp_gateway.mcps.manager import McpManager
    from mcp_gateway.proxy.gateway_server import GatewayServer

logger = logging.getLogger(__name__)


def catalog_store_objects() -> dict[str, Any]:
    """Resolve every catalog-domain store from ``CATALOG_DOMAINS``."""
    return {
        spec.name: getattr(import_module(spec.store_module), spec.store_attr)
        for spec in CATALOG_DOMAINS.values()
    }


async def start_catalog_stores(session_factory: Any) -> None:
    """Start every catalog-domain store in registry order."""
    for store in catalog_store_objects().values():
        await store.start(session_factory)


async def preload_runtime_config() -> None:
    """Load the DB config snapshot before the serving app is constructed.

    The serving entrypoint (``mcp_gateway.main:app``) runs this inside the
    server's own event loop, before ``create_app()``. Construction-bound
    settings (OAuth routes/validator, ``ProxySettings``, runtime selection,
    telemetry, request size) snapshot ``settings`` while the app is built, so a
    ``restart_required`` change only takes effect on restart when the DB values
    are applied first.

    ``create_app()`` itself stays database-free for tests/scripts; direct
    callers get the same load from the app lifespan. ``init_db`` and the store
    starts therefore run twice per boot (here and in the lifespan), matching
    the pre-split behavior; they are not literal no-ops on the second call but
    reload-only and re-entrant (no tasks or resources are spawned). Unlike the
    old import-time preload this runs in the server's loop, so the engine is
    NOT disposed.
    """
    from mcp_gateway.db import session as db_session

    db_session.ensure_engine_configured()
    await db_session.init_db()
    if db_session.session_factory is None:
        raise RuntimeError("session_factory is not configured")
    await ConfigStore.instance().start(db_session.session_factory)

    # The engine was configured at startup from the bootstrap DSN + Settings
    # defaults (only the bootstrap DSN is known then). Now that the DB snapshot
    # is loaded, rebuild it when the pool knobs differ so construction and the
    # lifespan use the configured pool. Same block as the lifespan; dispose only
    # the previous engine.
    if db_session.pool_reconfigure_pending():
        previous_engine = db_session.engine
        db_session.configure_engine()
        if previous_engine is not None:
            await previous_engine.dispose()
        if db_session.session_factory is None:
            raise RuntimeError("session_factory is not configured")

    await start_catalog_stores(db_session.session_factory)


def build_resource_reloaders(
    *, config_store: Any, manager: McpManager | None = None
) -> dict[str, Callable[[int], Awaitable[None]]]:
    """Map every revisioned resource to its NOTIFY reload handler.

    Catalog reloaders are derived from ``CATALOG_DOMAINS`` (store + reload
    function per domain); a domain marked ``reconcile_on_reload`` also ticks
    the manager so existing MCPs pick up launch-spec changes immediately.
    """

    async def _reload_config(revision: int) -> None:
        await reload_on_notification(config_store, revision)

    resource_reloaders: dict[str, Callable[[int], Awaitable[None]]] = {
        "config": _reload_config,
    }
    for spec in CATALOG_DOMAINS.values():
        store = getattr(import_module(spec.store_module), spec.store_attr)
        reload_fn: Callable[[Any, int], Awaitable[None]] = getattr(
            import_module(spec.store_module), spec.reload_attr
        )
        reconcile = spec.reconcile_on_reload

        def _make_handler(
            store: Any = store,
            reload_fn: Callable[[Any, int], Awaitable[None]] = reload_fn,
            reconcile: bool = reconcile,
        ) -> Callable[[int], Awaitable[None]]:
            async def handler(revision: int) -> None:
                await reload_fn(store, revision)
                if reconcile and manager is not None:
                    # A catalog change alters launch specs; reconcile so
                    # existing MCPs pick up the new entry without waiting
                    # for the next 5s tick.
                    await manager.tick()

            return handler

        resource_reloaders[spec.revision] = _make_handler()
    return resource_reloaders


def make_owner_hint(
    manager: McpManager, session_factory: Any
) -> Callable[[int, str | None], Awaitable[str | None]]:
    """Build the non-owner hint callback used by the MCP sub-app auth."""

    async def _mcp_id_for_tool(
        tool_name: str | None, workspace_id: int | None = None
    ) -> int | None:
        # Namespaced tool names are ``{ws_slug}__{mcp_slug}__{tool}``.
        if not tool_name:
            return None
        if tool_name.startswith("gw."):
            parsed = parse_namespaced_uri(tool_name)
            if parsed is None:
                return None
            ws_slug, mcp_slug_ = parsed.ws_slug, parsed.mcp_slug
        else:
            parsed_tool = parse_namespaced_tool_name(tool_name)
            if parsed_tool is None:
                return None
            ws_slug, mcp_slug_ = parsed_tool.ws_slug, parsed_tool.mcp_slug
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
        return await non_owner_hint(session_factory, workspace_id, REPLICA_ID, mcp_id=mcp_id)

    return _owner_hint


def build_mcp_starlette_app(
    *,
    gateway_server: GatewayServer,
    session_factory: Any,
    jwt_validator: JWTValidator | None,
    prm_url: str,
    public_base_url: str,
    owner_hint: Callable[[int, str | None], Awaitable[str | None]],
    agent_token_issuer: AgentTokenIssuer | None = None,
) -> Starlette:
    """Build the agent-facing MCP sub-app (mounted at ``/mcp`` by main)."""
    # Create FastMCP server and replace its internal server with gateway's server
    from fastmcp import FastMCP

    fastmcp_server = FastMCP("mcp-gateway", version="0.1.0")
    # Replace the internal low-level server with our gateway server
    # which already has the correct on_list_tools and on_call_tool handlers
    fastmcp_server._mcp_server = gateway_server.server  # type: ignore[assignment]

    # Create Starlette app with FastMCP's built-in Streamable HTTP transport
    # Path is relative to mount point, so use /{agent_guid}
    # Sessionful (stateless_http=False, T27b): tools/list_changed can only
    # reach a client between requests on its session's standalone stream
    # (legacy era) or subscriptions/listen stream (modern era). In the
    # SDK's stateless mode each request gets a throwaway connection whose
    # outbound channel drops standalone notifications by construction, so
    # per-session emission would silently no-op. Session state is
    # per-replica in-memory (as are the manager's lease-owned sessions);
    # a client whose session id lands on the wrong replica gets the
    # SDK's 404 and re-initializes there.
    mcp_starlette_app = fastmcp_server.http_app(
        path="/{agent_guid}",
        transport="streamable-http",
        stateless_http=False,
    )
    # Agent-facing MCP endpoint (Streamable HTTP, Bearer agent API keys).
    # Middleware comes from the registry (target "mcp").
    apply_agent_auth(
        mcp_starlette_app,
        db_factory=session_factory,
        jwt_validator=jwt_validator,
        prm_url=prm_url,
        public_base_url=public_base_url,
        owner_hint=owner_hint,
        agent_token_issuer=agent_token_issuer,
    )
    return mcp_starlette_app


async def _session_purge_loop(session_factory: Any) -> None:
    # Drop expired/revoked sessions even when no request triggers the
    # lazy purge (M3). Errors must not kill the loop.
    while True:
        await asyncio.sleep(900)
        if session_factory is None:
            raise RuntimeError("session_factory is not configured")
        try:
            async with session_factory() as db:
                await purge_expired_sessions(db)
        except Exception:
            logger.exception("Periodic session purge failed")


async def _run_retention_sweep(db: AsyncSession, store: ConfigStore | None = None) -> None:
    # Retention knobs are hot-reloadable (restart_required=False): read the
    # effective DB value each sweep so a Settings change applies without a
    # restart, falling back to the startup settings snapshot. The lifespan
    # passes the store it already started; direct callers may pass none.
    def _days(key: str, fallback: int) -> int:
        value = store.get_effective(key, fallback) if store is not None else fallback
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return fallback
        return int(value)

    await run_retention_sweep(
        db,
        approval_retention_days=_days("approval_retention_days", settings.approval_retention_days),
        connection_event_retention_days=_days(
            "connection_event_retention_days", settings.connection_event_retention_days
        ),
    )


async def _retention_loop(session_factory: Any, store: ConfigStore | None) -> None:
    # Same cadence/shape as the session purge loop. The sweeps are bulk
    # UPDATE/DELETEs, so concurrent runs on other replicas are harmless.
    while True:
        await asyncio.sleep(900)
        if session_factory is None:
            raise RuntimeError("session_factory is not configured")
        try:
            async with session_factory() as db:
                await _run_retention_sweep(db, store)
        except Exception:
            logger.exception("Periodic retention purge failed")


def _init_audit_writer() -> ClickHouseAuditWriter:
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
            logger.exception("audit_spool_dir_create_failed", extra={"dir": spool_dir})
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
    return ClickHouseAuditWriter(
        url=settings.clickhouse_url,
        database=settings.clickhouse_database,
        spool_path=Path(spool_dir) / f"mcp_gateway_audit_spool-{REPLICA_ID}.jsonl",
        user=settings.clickhouse_user,
        password=settings.clickhouse_password,
        bootstrap_user=settings.clickhouse_bootstrap_user,
        bootstrap_password=settings.clickhouse_bootstrap_password,
        writer_user=settings.clickhouse_writer_user,
        writer_password=settings.clickhouse_writer_password,
        reader_user=settings.clickhouse_reader_user,
        reader_password=settings.clickhouse_reader_password,
        retention_days=settings.audit_retention_days,
        arguments_mode=settings.audit_arguments_mode,
        spool_max_bytes=settings.audit_spool_max_mb * 1024 * 1024,
    )


def assert_mcp_first_route(app: FastAPI) -> None:
    """Fail startup unless the MCP mount precedes every application route.

    FastAPI's constructor pre-registers its OpenAPI route (the interactive
    docs URLs are disabled), so the
    mount cannot literally be route zero via ``app.mount``; those framework
    paths are disjoint from ``/mcp`` and are allowed to precede it. Nothing
    application-owned (metrics, OAuth, features, frontend) may come first.
    """
    from starlette.routing import Mount

    framework_paths = {
        path
        for path in (app.openapi_url, app.docs_url, app.redoc_url, "/docs/oauth2-redirect")
        if path
    }
    routes = app.router.routes
    mount_index = next(
        (
            index
            for index, route in enumerate(routes)
            if isinstance(route, Mount) and route.path == "/mcp"
        ),
        None,
    )
    if mount_index is None:
        raise RuntimeError("MCP transport mount (/mcp) is missing")
    preceding = [getattr(route, "path", None) for route in routes[:mount_index]]
    if not all(path in framework_paths for path in preceding):
        raise RuntimeError(
            f"MCP mount must precede every application route; preceded by {preceding!r}"
        )


def build_lifespan(
    *,
    manager: McpManager,
    mcp_starlette_app: Starlette,
    jwt_validator: JWTValidator | None,
    oidc_discovery: OidcDiscovery | None,
    session_factory: Any,
    engine: Any,
    init_db: Callable[[], Awaitable[None]],
    oidc_self_check: Callable[[], Awaitable[None]] | None = None,
) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    """Build the gateway lifespan (startup/shutdown sequence lives here).

    Two entrypoints exist. The serving entrypoint (``mcp_gateway.main:app``)
    first runs :func:`preload_runtime_config` in the server loop, then builds
    the app, so construction-bound consumers already see DB values; its
    lifespan then repeats the load (idempotent/reload-only) and owns the rest
    of the startup. Direct ``create_app()`` callers (tests, scripts) have no
    preload, so this lifespan is the only place their DB config is applied.

    Startup owns every database side effect: migration (``init_db``), the
    config snapshot load (which applies DB values to the Settings singleton),
    catalog store starts, and engine pool reconfiguration. Construction
    (``create_app``) never connects, so importing the module is safe without a
    reachable database; uvicorn does not accept requests until this startup
    completes.
    """

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        assert_mcp_first_route(app)
        await init_db()
        # Locals (not the captured parameters) so pool reconfiguration below
        # can rebind what the rest of the lifespan uses.
        active_factory = session_factory
        active_engine = engine
        if active_factory is None:
            raise RuntimeError("session_factory is not configured")

        # Seed/load the DB-backed config snapshot. This must happen after the
        # migration so app_config/app_secrets/config_state exist.
        store = ConfigStore.instance()
        await store.start(active_factory)

        # The engine was configured at startup from the bootstrap DSN +
        # Settings defaults (only the bootstrap DSN is known then). Now that the
        # DB snapshot is loaded, rebuild it when the pool knobs differ so they
        # are not dead config. The serving entrypoint already did this in
        # preload, so on that path this is a no-op; it remains for direct
        # create_app() callers, whose components captured the startup factory
        # before this point.
        # dispose() only closes checked-in connections, so the old engine
        # stays usable for those captured references.
        from mcp_gateway.db import session as db_session

        if db_session.pool_reconfigure_pending():
            previous_engine = db_session.engine
            db_session.configure_engine()
            if previous_engine is not None:
                await previous_engine.dispose()
            active_engine = db_session.engine
            active_factory = db_session.session_factory
            if active_factory is None:
                raise RuntimeError("session_factory is not configured")

        await start_catalog_stores(active_factory)

        # Rotate-mint the DB-backed first-admin setup token on every
        # startup while bootstrap is pending (no admin exists): each boot
        # replaces the hash and resets the attempt budget, so tokens from
        # previous boots are dead and the latest boot's log line wins.
        # This is the only mint site: the serving preload does not mint,
        # so the plaintext ``setup_token=`` line is logged exactly once
        # per boot, here, before the server accepts requests. Minting
        # shares the bootstrap advisory lock; with multiple replicas each
        # boot still rotates (last boot wins) — single-instance is the
        # supported topology for first-admin setup.
        async with active_factory() as db:
            await ensure_setup_token_minted(db)

        resource_reloaders = build_resource_reloaders(config_store=store, manager=manager)

        def _subscribe(name: str) -> Callable[[int], Awaitable[None]]:
            async def handler(revision: int) -> None:
                await resource_reloaders[name](revision)

            resource_notifiers[name].subscribe(handler)
            return handler

        resource_handlers = {
            spec.name: _subscribe(spec.name) for spec in REVISIONED_RESOURCES.values()
        }

        # Listen for cross-replica config/catalog changes and approval decisions (fail-open).
        if active_engine is None:
            raise RuntimeError("engine is not configured")
        for resource_notifier in resource_notifiers.values():
            await resource_notifier.start(active_engine)
        await notifier.start(active_engine)
        await grant_notifier.start(active_engine)

        # Initialise ClickHouse audit writer (fail-open: app starts even if CH is down).
        ch_writer = _init_audit_writer()
        await ch_writer.init()
        set_writer(ch_writer)

        async with active_factory() as db:
            await purge_expired_sessions(db)
            await _run_retention_sweep(db, store)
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
        # Best-effort diagnostics after the CA bundle is available: warn about
        # audience/issuer/scope configuration that will produce 401 loops.
        # Never blocks startup.
        if oidc_self_check is not None:
            try:
                await oidc_self_check()
            except Exception:  # noqa: BLE001 - diagnostics must never stop the app
                logger.exception("OIDC configuration self-check failed")
        logger.info("About to call manager.start()")
        await manager.start()
        logger.info("manager.start() completed")

        purge_task = asyncio.create_task(_session_purge_loop(active_factory))
        logger.info("purge_task created")
        retention_task = asyncio.create_task(_retention_loop(active_factory, store))
        logger.info("retention_task created")
        # Git-backed skill sources: one poll loop; each source sync takes a
        # Postgres advisory lock so replicas never sync the same source twice.
        from mcp_gateway.skills.source_sync import skill_source_sync_loop

        skill_sync_task = asyncio.create_task(
            skill_source_sync_loop(active_factory, store.master_key)
        )
        logger.info("skill_sync_task created")
        ch_writer.start_relay_task()
        logger.info("ch_writer.start_relay_task() completed")
        app.state.mcp_starlette_app = mcp_starlette_app
        app.state.manager = manager
        logger.info("About to enter mcp_starlette_app lifespan")
        try:
            async with mcp_starlette_app.lifespan(app):  # type: ignore[attr-defined]
                logger.info("mcp_starlette_app lifespan yielded, app is running")
                yield
            logger.info("mcp_starlette_app lifespan exited")
        finally:
            purge_task.cancel()
            retention_task.cancel()
            skill_sync_task.cancel()
            await ch_writer.stop_relay_task()
            with contextlib.suppress(asyncio.CancelledError):
                await purge_task
            with contextlib.suppress(asyncio.CancelledError):
                await retention_task
            with contextlib.suppress(asyncio.CancelledError):
                await skill_sync_task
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

    return lifespan
