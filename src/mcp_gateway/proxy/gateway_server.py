"""The agent-facing MCP gateway server.

Builds an `mcp` low-level Server whose `tools/list` is RBAC-filtered per agent
and whose `tools/call` is handled by the Gatekeeper (RBAC gate + response
cache), recording audit log entries. The authenticated agent identity arrives
from the HTTP middleware via `current_principal` and the shared audit request
context (see proxy/http_transport.py and middleware/audit_context.py).
"""

from __future__ import annotations

import asyncio
import base64
import contextvars
import json
import logging
import time
from typing import Any

import mcp.types as types
from mcp.server.lowlevel.server import NotificationOptions, Server
from mcp.server.models import InitializationOptions
from mcp.server.subscriptions import (
    ListenHandler,
    PromptsListChanged,
    ResourcesListChanged,
    ToolsListChanged,
)
from mcp.shared.exceptions import MCPError
from mcp.types.version import MODERN_PROTOCOL_VERSIONS
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mcp_gateway.config import settings as app_settings
from mcp_gateway.mcps.manager import McpManager
from mcp_gateway.mcps.primitives import (
    InvalidPromptNameError,
    InvalidResourceUriError,
    is_namespaceable_uri,
    namespace_resource_uri,
    parse_namespaced_uri,
    template_matches,
)
from mcp_gateway.metrics import record_tool_call
from mcp_gateway.proxy.audit import details, hash_args, record_audit
from mcp_gateway.proxy.cache import TTLCache
from mcp_gateway.proxy.gatekeeper import Gatekeeper, ToolCallOutcome, _error_result
from mcp_gateway.proxy.list_changed import (
    LIST_CHANGED_COALESCE_WINDOW_SECONDS,
    ListChangedNotifier,
    PrincipalTaggedBus,
    Sender,
    session_key,
)
from mcp_gateway.proxy.rbac import AgentPrincipal
from mcp_gateway.proxy.resource_subscriptions import ResourceSubscriptionRegistry
from mcp_gateway.proxy.settings import ProxySettings, resolve_proxy_settings
from mcp_gateway.proxy.tools_list import (
    PROMPTS_LIST_PAGE_SIZE,
    RESOURCES_LIST_PAGE_SIZE,
    TOOLS_LIST_PAGE_SIZE,
    CursorCodec,
    InvalidCursorError,
    finalize_tools_page,
    paginate_items,
    paginate_prompts,
    paginate_resources,
    paginate_tools,
    prompts_cursor_codec,
    resources_cursor_codec,
)
from mcp_gateway.telemetry import record_tool_call_span

logger = logging.getLogger(__name__)

current_principal: contextvars.ContextVar[AgentPrincipal | None] = contextvars.ContextVar(
    "mcp_principal", default=None
)


class _GatewayLowlevelServer(Server):
    """Low-level server that honestly advertises ``tools.listChanged``.

    The SDK derives the legacy capability from ``NotificationOptions``
    threaded through ``create_initialization_options`` (default: no
    list_changed), and the modern (2026-07-28) capability from whether a
    ``subscriptions/listen`` handler is served. This server always emits
    list_changed (standalone stream for legacy sessions, listen streams
    for modern ones), so the legacy flag is forced on here; the modern
    flag follows from the listen handler registration in ``GatewayServer``.
    Declaring the capability the gateway does not deliver would be a
    protocol lie in the other direction -- the sender paths are pinned by
    the FastMCP contract tests.
    """

    def create_initialization_options(
        self,
        notification_options: NotificationOptions | None = None,
        experimental_capabilities: dict[str, dict[str, Any]] | None = None,
        extensions: dict[str, dict[str, Any]] | None = None,
    ) -> InitializationOptions:
        forced = NotificationOptions(
            # Prompts/resources list_changed are emitted by this gateway
            # (legacy standalone + modern listen streams), so both legacy
            # flags are forced on exactly like tools_changed (T30b/T31
            # honesty -- registering the handlers without this would
            # advertise listChanged=False while actually emitting).
            prompts_changed=True,
            resources_changed=True,
            tools_changed=True,
        )
        return super().create_initialization_options(
            forced,
            experimental_capabilities,
            extensions if extensions is not None else self.extensions,
        )

    def get_capabilities(
        self,
        notification_options: NotificationOptions | None = None,
        experimental_capabilities: dict[str, dict[str, Any]] | None = None,
        extensions: dict[str, dict[str, Any]] | None = None,
        *,
        protocol_version: str | None = None,
    ) -> types.ServerCapabilities:
        """Per-era honest capabilities for the resources primitive (T30b).

        The SDK derives the modern (2026-07-28) resources capability from
        listen-stream service alone: serving subscriptions/listen flips
        BOTH listChanged and subscribe on (mcp/server/lowlevel/server.py
        get_capabilities, the trap T29 section 2.1 documented). This
        gateway genuinely emits resources list_changed on listen streams,
        so listChanged=True is honest at the modern era -- but modern
        subscribe means resourceSubscriptions-filtered update delivery on
        listen streams, which is NOT implemented (agent subscriptions are
        the legacy subscribe/unsubscribe wire methods, unreachable at the
        modern era: the runner surface-validates them away with -32601
        before any handler runs). The modern capability therefore forces
        subscribe=False. Legacy derivation is untouched: subscribe follows
        the registered legacy subscribe handler (implemented), and
        list_changed follows the forced NotificationOptions above.

        Prompts need no such override: the modern prompts capability has
        no subscribe flag, its listChanged derives from the same listen
        handler, and this gateway genuinely emits PromptsListChanged on
        listen streams (T31) -- so the SDK derivation is honest as-is.
        """
        capabilities = super().get_capabilities(
            notification_options,
            experimental_capabilities,
            extensions,
            protocol_version=protocol_version,
        )
        if protocol_version in MODERN_PROTOCOL_VERSIONS and capabilities.resources is not None:
            capabilities = capabilities.model_copy(
                update={"resources": capabilities.resources.model_copy(update={"subscribe": False})}
            )
        return capabilities


class GatewayServer:
    def __init__(
        self,
        manager: McpManager,
        db_factory: async_sessionmaker[AsyncSession],
        cache: TTLCache | None = None,
        *,
        settings: ProxySettings | None = None,
        cursor_key: bytes | None = None,
        tools_list_page_size: int = TOOLS_LIST_PAGE_SIZE,
        resources_list_page_size: int = RESOURCES_LIST_PAGE_SIZE,
        prompts_list_page_size: int = PROMPTS_LIST_PAGE_SIZE,
        list_changed_coalesce_window_seconds: float = LIST_CHANGED_COALESCE_WINDOW_SECONDS,
        **legacy: Any,  # old keyword arguments stay supported
    ) -> None:
        if tools_list_page_size < 1:
            raise ValueError(f"tools_list_page_size must be >= 1, got {tools_list_page_size}")
        if resources_list_page_size < 1:
            raise ValueError(
                f"resources_list_page_size must be >= 1, got {resources_list_page_size}"
            )
        if prompts_list_page_size < 1:
            raise ValueError(f"prompts_list_page_size must be >= 1, got {prompts_list_page_size}")
        self.manager = manager
        self.db_factory = db_factory
        self._tools_list_page_size = tools_list_page_size
        self._resources_list_page_size = resources_list_page_size
        self._prompts_list_page_size = prompts_list_page_size
        # Cursor signing key, resolved lazily at encode/decode time (the
        # security/approval_tokens.py pattern: read the secret at call
        # time, never snapshot it at construction): derived from the
        # persisted approval_secret whenever settings carries one (shared
        # across replicas, survives restarts, rotation fails closed),
        # else the process-wide random fallback from proxy/tools_list.
        # An explicit cursor_key (tests) pins one fixed key instead.
        _secret_provider = (
            None if cursor_key is not None else lambda: app_settings.approval_secret or None
        )
        self._cursor_codec = CursorCodec(cursor_key, secret_provider=_secret_provider)
        # Resources/templates lists paginate under their own signing domain
        # (T30a substrate): a tools cursor can never validate here.
        self._resources_cursor_codec = resources_cursor_codec(
            cursor_key, secret_provider=_secret_provider
        )
        # Prompts list paginates under its own domain-separated codec
        # (T30a substrate): a tools/resources cursor can never validate.
        self._prompts_cursor_codec = prompts_cursor_codec(
            cursor_key, secret_provider=_secret_provider
        )
        self.gatekeeper = Gatekeeper(
            manager,
            db_factory,
            cache,
            settings=resolve_proxy_settings(settings, **legacy),
        )
        # Per-session tools/list_changed emission (T27b). The notifier
        # diffs each registered session's RBAC-filtered visible set
        # (recomputed through the gatekeeper) against the set it last
        # listed; the manager fires the hook below whenever its
        # lease-owned handle tool sets may have moved. Sessions live and
        # die with this replica's connections -- no cross-replica fan-out.
        self._list_changed_bus = PrincipalTaggedBus(
            principal_provider=current_principal.get,
        )
        self._list_changed = ListChangedNotifier(
            self._visible_names,
            coalesce_window_seconds=list_changed_coalesce_window_seconds,
        )
        # Register the manager seam when the manager supports it (unit
        # fakes predate the hook and simply never fire it).
        set_hook = getattr(manager, "set_tools_changed_hook", None)
        if callable(set_hook):
            set_hook(self._on_manager_tools_changed)
        # Resources serving (T30b): a second ListChangedNotifier over the
        # visible namespaced-URI set (same seams as tools), plus the
        # subscription registry with downstream refcounting. The manager
        # fires both new hooks; fakes predating them simply never fire.
        self._resources_list_changed = ListChangedNotifier(
            self._visible_resource_names,
            coalesce_window_seconds=list_changed_coalesce_window_seconds,
        )
        self._resource_subscriptions = ResourceSubscriptionRegistry()
        set_resources_hook = getattr(manager, "set_resources_changed_hook", None)
        if callable(set_resources_hook):
            set_resources_hook(self._on_manager_resources_changed)
        set_updated_hook = getattr(manager, "set_resource_updated_hook", None)
        if callable(set_updated_hook):
            set_updated_hook(self._on_downstream_resource_updated)
        # Prompts serving (T31): a third ListChangedNotifier over the
        # visible namespaced prompt-name set (same seams as tools and
        # resources). The manager fires the prompts hook from the same
        # seams; fakes predating it simply never fire.
        self._prompts_list_changed = ListChangedNotifier(
            self._visible_prompt_names,
            coalesce_window_seconds=list_changed_coalesce_window_seconds,
        )
        set_prompts_hook = getattr(manager, "set_prompts_changed_hook", None)
        if callable(set_prompts_hook):
            set_prompts_hook(self._on_manager_prompts_changed)

        async def _call_tool(
            _ctx: Any, params: types.CallToolRequestParams
        ) -> types.CallToolResult:
            name = params.name
            arguments = params.arguments or {}
            principal = current_principal.get()
            if principal is None:
                return _error_result("unauthenticated")
            # A calling session joins the list_changed registry (no
            # baseline yet unless it listed first -- see list_changed).
            self._register_session(_ctx, principal)

            started = time.perf_counter()
            outcome = await self.gatekeeper.call_tool(
                principal,
                name,
                arguments,
                protocol_version=getattr(_ctx, "protocol_version", None),
            )
            latency_ms = int((time.perf_counter() - started) * 1000)

            await self._record_call_audit(
                principal,
                outcome,
                arguments=arguments,
                latency_ms=latency_ms,
            )
            return outcome.result

        self.server = _GatewayLowlevelServer(
            "mcp-gateway",
            version="0.1.0",
            on_list_tools=self._list_tools,
            on_call_tool=_call_tool,
            # Resources serving (T30b). The legacy subscribe/unsubscribe
            # handlers are reachable only from legacy clients (the modern
            # runner rejects those methods before dispatch); the modern
            # capability is forced subscribe=False in _GatewayLowlevelServer
            # because modern subscription delivery is not implemented.
            on_list_resources=self._list_resources,
            on_list_resource_templates=self._list_resource_templates,
            on_read_resource=self._read_resource,
            on_subscribe_resource=self._subscribe_resource,
            on_unsubscribe_resource=self._unsubscribe_resource,
            # Prompts serving (T31): same handlers serve both eras (the
            # SDK sieve strips modern-only result fields for legacy
            # clients; GetPromptResult carries no cache hints at all).
            on_list_prompts=self._list_prompts,
            on_get_prompt=self._get_prompt,
            # Modern-era (2026-07-28) change delivery: clients open a
            # subscriptions/listen stream instead of receiving bare
            # notifications on a standalone channel (the SDK drops those
            # at this era). Serving the handler also flips the modern
            # tools.listChanged capability on.
            on_subscriptions_listen=ListenHandler(self._list_changed_bus),
        )

    async def _list_tools(
        self, _ctx: Any, _params: types.PaginatedRequestParams | None
    ) -> types.ListToolsResult:
        """RBAC-filtered, deterministically ordered, cursor-paginated list.

        The negotiated protocol version rides on the request context
        (``ServerRequestContext.protocol_version`` in the installed SDK);
        unknown/missing versions gate conservatively to the legacy shape.
        Result-level ``ttlMs``/``cacheScope`` are set here for modern
        clients and sieved off the wire for legacy ones by the SDK's
        per-version serializer; per-tool ``_meta`` hints are stripped
        here for legacy clients (see proxy/tools_list). An invalid or
        foreign cursor is a coded -32602, never a silent full list.
        """
        principal = current_principal.get()
        tools, ttl_ms, cache_scope = await self.gatekeeper.list_catalog(principal)
        if principal is not None:
            # Baseline this session with the full (pre-pagination) set it
            # is about to walk; a later refetch rebaselines and suppresses
            # any pending notification for the same change.
            self._register_session(_ctx, principal, visible=[tool.name for tool in tools])
        cursor = _params.cursor if _params is not None else None
        try:
            page, next_cursor = paginate_tools(
                tools,
                cursor,
                codec=self._cursor_codec,
                page_size=self._tools_list_page_size,
            )
        except InvalidCursorError:
            raise MCPError(code=types.INVALID_PARAMS, message="invalid cursor") from None
        page = finalize_tools_page(page, protocol_version=getattr(_ctx, "protocol_version", None))
        return types.ListToolsResult(
            tools=page, next_cursor=next_cursor, ttl_ms=ttl_ms, cache_scope=cache_scope
        )

    # -- resources serving (T30b) ------------------------------------------

    async def _list_resources(
        self, _ctx: Any, _params: types.PaginatedRequestParams | None
    ) -> types.ListResourcesResult:
        """Visible namespaced resources with T27a pagination/hint semantics.

        Search-mode principals see an empty list (substrate zeroing); the
        result-level ttlMs/cacheScope aggregate the contributing handles
        hints (minimum TTL, always private) and the SDK sieve strips them
        for legacy clients. An invalid cursor is a coded -32602.
        """
        await self._sweep_resource_subscriptions()
        principal = current_principal.get()
        (
            resources,
            templates,
            ttl_ms,
            cache_scope,
            _t_ttl,
            _t_scope,
        ) = await self.gatekeeper.list_resources_with_hints(principal)
        if principal is not None:
            self._register_resource_session(
                _ctx,
                principal,
                visible=[r.uri for r in resources] + [t.uri_template for t in templates],
            )
        cursor = _params.cursor if _params is not None else None
        try:
            page, next_cursor = paginate_resources(
                resources,
                cursor,
                codec=self._resources_cursor_codec,
                page_size=self._resources_list_page_size,
            )
        except InvalidCursorError:
            raise MCPError(code=types.INVALID_PARAMS, message="invalid cursor") from None
        return types.ListResourcesResult(
            resources=page, next_cursor=next_cursor, ttl_ms=ttl_ms, cache_scope=cache_scope
        )

    async def _list_resource_templates(
        self, _ctx: Any, _params: types.PaginatedRequestParams | None
    ) -> types.ListResourceTemplatesResult:
        """Visible namespaced templates; same cursor/hint contract as list."""
        await self._sweep_resource_subscriptions()
        principal = current_principal.get()
        (
            resources,
            templates,
            _r_ttl,
            _r_scope,
            ttl_ms,
            cache_scope,
        ) = await self.gatekeeper.list_resources_with_hints(principal)
        if principal is not None:
            self._register_resource_session(
                _ctx,
                principal,
                visible=[r.uri for r in resources] + [t.uri_template for t in templates],
            )
        cursor = _params.cursor if _params is not None else None
        try:
            page, next_cursor = paginate_items(
                templates,
                cursor,
                codec=self._resources_cursor_codec,
                page_size=self._resources_list_page_size,
                key=lambda template: template.uri_template,
            )
        except InvalidCursorError:
            raise MCPError(code=types.INVALID_PARAMS, message="invalid cursor") from None
        return types.ListResourceTemplatesResult(
            resource_templates=page,
            next_cursor=next_cursor,
            ttl_ms=ttl_ms,
            cache_scope=cache_scope,
        )

    async def _is_visible_resource(self, principal: AgentPrincipal, namespaced_uri: str) -> bool:
        """Read-time visibility recheck (never a list-time snapshot).

        True when the namespaced URI is in the principal freshly computed
        visible set: a static resource, or a stripped original matching one
        of the OWNER templates (template_matches; vars match one non-slash
        segment -- the ledgered phase-1 limitation). Template ownership is
        structural: only templates whose namespaced owner slugs equal the
        requested URI owner slugs may authorize -- a same-shaped template
        on another (granted) MCP must never authorize this owner's URI
        (cross-owner leak, fix round 1).
        """
        resources, templates, *_hints = await self.gatekeeper.list_resources_with_hints(principal)
        if any(resource.uri == namespaced_uri for resource in resources):
            return True
        parsed = parse_namespaced_uri(namespaced_uri)
        if parsed is None:
            return False
        for template in templates:
            template_parsed = parse_namespaced_uri(template.uri_template)
            if template_parsed is None:
                continue
            if (template_parsed.ws_slug, template_parsed.mcp_slug) != (
                parsed.ws_slug,
                parsed.mcp_slug,
            ):
                continue
            if template_matches(template_parsed.original_uri, parsed.original_uri):
                return True
        return False

    async def _read_resource(
        self, _ctx: Any, params: types.ReadResourceRequestParams
    ) -> types.ReadResourceResult:
        """resources/read with fail-closed resolution and FastMCP-shaped errors.

        Mapping (T29 section 2.3 conventions):
        * malformed / unknown-handle / workspace-mismatch URI
          -> -32602 "invalid resource uri", data {"uri": namespaced}
        * not visible at read time (incl. search mode, grant revoked)
          -> -32602 "resource not found", data {"uri": namespaced}
          (indistinguishable from absence: no visibility oracle)
        * downstream not-found (MCPError -32602)
          -> -32602 "resource not found", data {"uri": namespaced}
        * other downstream MCPError / exception / InputRequiredResult /
          disconnected handle -> -32603, data {"uri": namespaced}
        Every outcome is audited (namespaced URI + byte count, never bodies).
        """
        namespaced_uri = params.uri
        principal = current_principal.get()
        started = time.perf_counter()

        def _latency() -> int:
            return int((time.perf_counter() - started) * 1000)

        await self._sweep_resource_subscriptions()
        if principal is None:
            raise MCPError(
                code=types.INVALID_PARAMS,
                message="unauthenticated",
                data={"uri": namespaced_uri},
            )
        self._register_resource_session(_ctx, principal)
        self._touch_subscription_session(_ctx)
        try:
            handle, original_uri = self.gatekeeper.resolve_resource_owner(principal, namespaced_uri)
        except InvalidResourceUriError as exc:
            await self._record_read_audit(
                principal,
                outcome="denied",
                reason=exc.reason,
                handle=None,
                namespaced_uri=namespaced_uri,
                latency_ms=_latency(),
            )
            raise MCPError(
                code=types.INVALID_PARAMS,
                message="invalid resource uri",
                data={"uri": namespaced_uri},
            ) from None
        if not await self._is_visible_resource(principal, namespaced_uri):
            await self._record_read_audit(
                principal,
                outcome="denied",
                reason="not_visible",
                handle=handle,
                namespaced_uri=namespaced_uri,
                latency_ms=_latency(),
            )
            raise MCPError(
                code=types.INVALID_PARAMS,
                message="resource not found",
                data={"uri": namespaced_uri},
            )
        if not handle.connected or handle.session is None:
            await self._record_read_audit(
                principal,
                outcome="unavailable",
                reason="mcp_unavailable",
                handle=handle,
                namespaced_uri=namespaced_uri,
                latency_ms=_latency(),
            )
            raise MCPError(
                code=types.INTERNAL_ERROR,
                message="mcp unavailable",
                data={"uri": namespaced_uri},
            )
        try:
            downstream = await self.manager.read_resource(handle, original_uri)
        except MCPError as exc:
            if exc.code == types.INVALID_PARAMS:
                await self._record_read_audit(
                    principal,
                    outcome="unavailable",
                    reason="downstream_not_found",
                    handle=handle,
                    namespaced_uri=namespaced_uri,
                    latency_ms=_latency(),
                )
                raise MCPError(
                    code=types.INVALID_PARAMS,
                    message="resource not found",
                    data={"uri": namespaced_uri},
                ) from None
            logger.warning("downstream resource read failed", exc_info=True)
            await self._record_read_audit(
                principal,
                outcome="unavailable",
                reason="downstream_error",
                handle=handle,
                namespaced_uri=namespaced_uri,
                latency_ms=_latency(),
            )
            raise MCPError(
                code=types.INTERNAL_ERROR,
                message="resource read failed",
                data={"uri": namespaced_uri},
            ) from None
        except Exception:  # noqa: BLE001 - downstream faults surface coded, never raw
            logger.warning("downstream resource read failed", exc_info=True)
            await self._record_read_audit(
                principal,
                outcome="unavailable",
                reason="downstream_error",
                handle=handle,
                namespaced_uri=namespaced_uri,
                latency_ms=_latency(),
            )
            raise MCPError(
                code=types.INTERNAL_ERROR,
                message="resource read failed",
                data={"uri": namespaced_uri},
            ) from None
        if isinstance(downstream, types.InputRequiredResult):
            await self._record_read_audit(
                principal,
                outcome="unavailable",
                reason="input_required",
                handle=handle,
                namespaced_uri=namespaced_uri,
                latency_ms=_latency(),
            )
            raise MCPError(
                code=types.INTERNAL_ERROR,
                message="input required is not supported",
                data={"uri": namespaced_uri},
            )
        contents = []
        for content in downstream.contents:
            content_uri = str(content.uri)
            if is_namespaceable_uri(content_uri):
                content = content.model_copy(
                    update={"uri": namespace_resource_uri(handle.ws_slug, handle.slug, content_uri)}
                )
            contents.append(content)
        result = types.ReadResourceResult(
            contents=contents,
            ttl_ms=max(0, downstream.ttl_ms or 0),
            cache_scope="private",
        )
        await self._record_read_audit(
            principal,
            outcome="ok",
            reason=None,
            handle=handle,
            namespaced_uri=namespaced_uri,
            latency_ms=_latency(),
            result=result,
        )
        return result

    async def _subscribe_resource(
        self, _ctx: Any, params: types.SubscribeRequestParams
    ) -> types.EmptyResult:
        """Legacy resources/subscribe with downstream refcounting.

        Auditing choice: subscribe/unsubscribe are debug-logged only (no
        audit rows) -- subscription churn is high-volume session state, not
        data egress; reads carry the audit trail. Denials are coded exactly
        like reads (invalid URI / not-found) so subscribe cannot be used as
        a visibility oracle either.
        """
        namespaced_uri = params.uri
        principal = current_principal.get()
        await self._sweep_resource_subscriptions()
        if principal is None:
            logger.debug("resource subscribe without principal denied")
            raise MCPError(
                code=types.INVALID_PARAMS,
                message="unauthenticated",
                data={"uri": namespaced_uri},
            )
        try:
            handle, original_uri = self.gatekeeper.resolve_resource_owner(principal, namespaced_uri)
        except InvalidResourceUriError as exc:
            logger.debug("resource subscribe denied: %s", exc.reason)
            raise MCPError(
                code=types.INVALID_PARAMS,
                message="invalid resource uri",
                data={"uri": namespaced_uri},
            ) from None
        if not await self._is_visible_resource(principal, namespaced_uri):
            logger.debug("resource subscribe denied: not visible")
            raise MCPError(
                code=types.INVALID_PARAMS,
                message="resource not found",
                data={"uri": namespaced_uri},
            )
        session = getattr(_ctx, "session", None)
        if session is None:
            raise MCPError(
                code=types.INTERNAL_ERROR,
                message="session unavailable",
                data={"uri": namespaced_uri},
            )
        key = session_key(session)

        async def _sender(uri: str) -> None:
            await session.send_resource_updated(uri)

        first = self._resource_subscriptions.acquire(
            key,
            principal,
            _sender,
            namespaced_uri=namespaced_uri,
            mcp_id=handle.mcp.id,
            original_uri=original_uri,
        )
        if first:
            try:
                await self.manager.downstream_subscribe_resource(handle, original_uri)
            except Exception:  # noqa: BLE001 - roll back and surface coded
                logger.warning("downstream resource subscribe failed", exc_info=True)
                self._resource_subscriptions.release(key, namespaced_uri=namespaced_uri)
                raise MCPError(
                    code=types.INTERNAL_ERROR,
                    message="downstream subscribe failed",
                    data={"uri": namespaced_uri},
                ) from None
        self._register_resource_session(_ctx, principal)
        logger.debug("resource subscribed: %s", namespaced_uri)
        return types.EmptyResult()

    async def _unsubscribe_resource(
        self, _ctx: Any, params: types.UnsubscribeRequestParams
    ) -> types.EmptyResult:
        """Legacy resources/unsubscribe; idempotent, releases at refcount zero."""
        namespaced_uri = params.uri
        principal = current_principal.get()
        await self._sweep_resource_subscriptions()
        if principal is None:
            raise MCPError(
                code=types.INVALID_PARAMS,
                message="unauthenticated",
                data={"uri": namespaced_uri},
            )
        session = getattr(_ctx, "session", None)
        if session is not None:
            released = self._resource_subscriptions.release(
                session_key(session), namespaced_uri=namespaced_uri
            )
            await self._release_downstream_subscriptions(released)
        logger.debug("resource unsubscribed: %s", namespaced_uri)
        return types.EmptyResult()

    async def _sweep_resource_subscriptions(self) -> None:
        """Forward TTL-eviction downstream releases (dead-session cleanup)."""
        released = self._resource_subscriptions.sweep()
        if released:
            await self._release_downstream_subscriptions(released)

    async def _release_downstream_subscriptions(self, keys: list[tuple[int, str]]) -> None:
        for mcp_id, original_uri in keys:
            handle_fn = getattr(self.manager, "handle", None)
            handle = handle_fn(mcp_id) if callable(handle_fn) else None
            if handle is None:
                logger.debug("resource subscription release for unknown mcp %s skipped", mcp_id)
                continue
            try:
                await self.manager.downstream_unsubscribe_resource(handle, original_uri)
            except Exception:  # noqa: BLE001 - release is best-effort at the edge too
                logger.warning("downstream resource unsubscribe failed", exc_info=True)

    def _touch_subscription_session(self, ctx: Any) -> None:
        session = getattr(ctx, "session", None)
        if session is not None:
            try:
                self._resource_subscriptions.touch(session_key(session))
            except Exception:  # noqa: BLE001 - touch must never fail a read
                logger.debug("subscription touch failed", exc_info=True)

    def _on_downstream_resource_updated(self, handle: Any, original_uri: str) -> None:
        """Manager hook (sync): schedule the namespaced fan-out off the tee."""
        try:
            asyncio.create_task(self._forward_resource_updated(handle, original_uri))
        except RuntimeError:
            logger.debug("resource updated hook without a running loop; dropping")

    async def _forward_resource_updated(self, handle: Any, original_uri: str) -> None:
        namespaced_uri = namespace_resource_uri(handle.ws_slug, handle.slug, original_uri)
        released = await self._resource_subscriptions.notify_updated(
            namespaced_uri, authorize=self._authorize_subscription
        )
        await self._release_downstream_subscriptions(released)

    async def _authorize_subscription(self, principal: AgentPrincipal, namespaced_uri: str) -> bool:
        return await self._is_visible_resource(principal, namespaced_uri)

    async def _visible_resource_names(self, principal: AgentPrincipal) -> list[str]:
        """Current visible resource URIs + templates (notifier provider)."""
        resources, templates, *_hints = await self.gatekeeper.list_resources_with_hints(principal)
        return [r.uri for r in resources] + [t.uri_template for t in templates]

    def _resource_sender_for(self, ctx: Any, principal: AgentPrincipal) -> Sender:
        """Build the send callable for one resources/list_changed session."""
        protocol_version = getattr(ctx, "protocol_version", None)
        if protocol_version in MODERN_PROTOCOL_VERSIONS:
            bus = self._list_changed_bus
            principal_key = (principal.agent_id, principal.workspace_id)

            async def _send_modern() -> None:
                await bus.publish_for(principal_key, ResourcesListChanged())

            return _send_modern
        session = ctx.session

        async def _send_legacy() -> None:
            await session.send_resource_list_changed()

        return _send_legacy

    def _register_resource_session(
        self, ctx: Any, principal: AgentPrincipal, *, visible: list[str] | None = None
    ) -> None:
        """Attach this request connection to the resources notifier (best-effort)."""
        self._touch_subscription_session(ctx)
        session = getattr(ctx, "session", None)
        if session is None:
            return
        try:
            self._resources_list_changed.register(
                session_key(session),
                principal,
                self._resource_sender_for(ctx, principal),
                visible=visible,
            )
        except Exception:  # noqa: BLE001 - registration must never fail a request
            logger.debug("resources list_changed registration failed", exc_info=True)

    def _on_manager_resources_changed(self) -> None:
        """Manager hook: lease-owned handle resource sets may have changed."""
        self._resources_list_changed.schedule_check()

    async def _record_read_audit(
        self,
        principal: AgentPrincipal,
        *,
        outcome: str,
        reason: str | None,
        handle: Any,
        namespaced_uri: str,
        latency_ms: int,
        result: Any = None,
    ) -> None:
        """Audit one resources/read outcome (URI + byte count, never bodies)."""
        if outcome == "denied":
            operation, status = "resource_read_denied", "denied"
        elif outcome == "unavailable":
            operation, status = "resource_read_unavailable", "error"
        else:
            operation, status = "resource_read", outcome
        await record_audit(
            operation=operation,
            status=status,
            reason=reason,
            workspace_id=principal.workspace_id,
            details=details(
                mcp_id=handle.mcp.id if handle is not None else None,
                mcp_name=handle.mcp.name if handle is not None else None,
                uri=namespaced_uri,
                uri_hash=hash_args({"uri": namespaced_uri}),
                duration_ms=(latency_ms if operation == "resource_read" else None),
                result_bytes=(_result_bytes(result) if operation == "resource_read" else None),
                arguments={"uri": namespaced_uri},
            ),
        )

    # -- prompts serving (T31) ------------------------------------------

    async def _list_prompts(
        self, _ctx: Any, _params: types.PaginatedRequestParams | None
    ) -> types.ListPromptsResult:
        """Session-visible namespaced prompts with substrate pagination.

        Visibility is the T30a phase-1 rule (owner-advertised prompts
        behind the whole-MCP wildcard grant/workspace gate, search mode
        zeroed) via ``gatekeeper.list_visible_prompts``; definitions pass
        through from the captured inventory with no downstream call.
        Prompts carry no captured cache hints (T30a), so the result
        advertises 0/private. An invalid cursor is a coded -32602.
        """
        principal = current_principal.get()
        prompts = await self.gatekeeper.list_visible_prompts(principal)
        if principal is not None:
            self._register_prompt_session(
                _ctx, principal, visible=[prompt.name for prompt in prompts]
            )
        cursor = _params.cursor if _params is not None else None
        try:
            page, next_cursor = paginate_prompts(
                prompts,
                cursor,
                codec=self._prompts_cursor_codec,
                page_size=self._prompts_list_page_size,
            )
        except InvalidCursorError:
            raise MCPError(code=types.INVALID_PARAMS, message="invalid cursor") from None
        return types.ListPromptsResult(
            prompts=page, next_cursor=next_cursor, ttl_ms=0, cache_scope="private"
        )

    async def _get_prompt(
        self, _ctx: Any, params: types.GetPromptRequestParams
    ) -> types.GetPromptResult:
        """prompts/get with rechecked visibility and the G20 embedded gate.

        Mapping (T30b conventions, mirrored from resources/read):
        * malformed / unknown-handle / workspace-mismatch name
          -> -32602 "invalid prompt name", data {"name": namespaced}
        * not visible at call time (search mode, grant revoked)
          -> -32602 "prompt not found", data {"name": namespaced}
          (indistinguishable from absence: no visibility oracle;
          downstream is never called in this case)
        * downstream -32602 (unknown prompt / bad arguments downstream)
          -> -32602 "prompt not found", data {"name": namespaced}
        * G20 embedded/linked gate failure (see
          ``_rewrite_embedded_contents``)
          -> -32602 "prompt contains inaccessible embedded resource",
          data {"name": namespaced, "uri": offending}
        * other downstream MCPError / exception / InputRequiredResult /
          disconnected handle -> -32603, data {"name": namespaced}
        Every outcome is audited (namespaced name + embedded URIs/byte
        counts, never message bodies); prompts/list is not audited.
        """
        namespaced_name = params.name
        arguments = params.arguments
        principal = current_principal.get()
        started = time.perf_counter()

        def _latency() -> int:
            return int((time.perf_counter() - started) * 1000)

        if principal is None:
            raise MCPError(
                code=types.INVALID_PARAMS,
                message="unauthenticated",
                data={"name": namespaced_name},
            )
        self._register_prompt_session(_ctx, principal)
        try:
            handle, native_name = self.gatekeeper.resolve_prompt_owner(principal, namespaced_name)
        except InvalidPromptNameError as exc:
            await self._record_prompt_audit(
                principal,
                outcome="denied",
                reason=exc.reason,
                handle=None,
                namespaced_name=namespaced_name,
                arguments=arguments,
                latency_ms=_latency(),
            )
            raise MCPError(
                code=types.INVALID_PARAMS,
                message="invalid prompt name",
                data={"name": namespaced_name},
            ) from None
        visible_names = {
            prompt.name for prompt in await self.gatekeeper.list_visible_prompts(principal)
        }
        if namespaced_name not in visible_names:
            await self._record_prompt_audit(
                principal,
                outcome="denied",
                reason="not_visible",
                handle=handle,
                namespaced_name=namespaced_name,
                arguments=arguments,
                latency_ms=_latency(),
            )
            raise MCPError(
                code=types.INVALID_PARAMS,
                message="prompt not found",
                data={"name": namespaced_name},
            )
        if not handle.connected or handle.session is None:
            await self._record_prompt_audit(
                principal,
                outcome="unavailable",
                reason="mcp_unavailable",
                handle=handle,
                namespaced_name=namespaced_name,
                arguments=arguments,
                latency_ms=_latency(),
            )
            raise MCPError(
                code=types.INTERNAL_ERROR,
                message="mcp unavailable",
                data={"name": namespaced_name},
            )
        try:
            downstream = await self.manager.get_prompt(handle, native_name, arguments)
        except MCPError as exc:
            if exc.code == types.INVALID_PARAMS:
                await self._record_prompt_audit(
                    principal,
                    outcome="unavailable",
                    reason="downstream_not_found",
                    handle=handle,
                    namespaced_name=namespaced_name,
                    arguments=arguments,
                    latency_ms=_latency(),
                )
                raise MCPError(
                    code=types.INVALID_PARAMS,
                    message="prompt not found",
                    data={"name": namespaced_name},
                ) from None
            logger.warning("downstream prompt get failed", exc_info=True)
            await self._record_prompt_audit(
                principal,
                outcome="unavailable",
                reason="downstream_error",
                handle=handle,
                namespaced_name=namespaced_name,
                arguments=arguments,
                latency_ms=_latency(),
            )
            raise MCPError(
                code=types.INTERNAL_ERROR,
                message="prompt get failed",
                data={"name": namespaced_name},
            ) from None
        except Exception:  # noqa: BLE001 - downstream faults surface coded, never raw
            logger.warning("downstream prompt get failed", exc_info=True)
            await self._record_prompt_audit(
                principal,
                outcome="unavailable",
                reason="downstream_error",
                handle=handle,
                namespaced_name=namespaced_name,
                arguments=arguments,
                latency_ms=_latency(),
            )
            raise MCPError(
                code=types.INTERNAL_ERROR,
                message="prompt get failed",
                data={"name": namespaced_name},
            ) from None
        if isinstance(downstream, types.InputRequiredResult):
            await self._record_prompt_audit(
                principal,
                outcome="unavailable",
                reason="input_required",
                handle=handle,
                namespaced_name=namespaced_name,
                arguments=arguments,
                latency_ms=_latency(),
            )
            raise MCPError(
                code=types.INTERNAL_ERROR,
                message="input required is not supported",
                data={"name": namespaced_name},
            )
        try:
            messages, embedded = await self._rewrite_embedded_contents(
                principal, handle, downstream.messages
            )
        except _PromptEmbeddedDenied as exc:
            await self._record_prompt_audit(
                principal,
                outcome="denied",
                reason=exc.reason,
                handle=handle,
                namespaced_name=namespaced_name,
                arguments=arguments,
                latency_ms=_latency(),
                embedded=exc.embedded,
                offending_uri=exc.offending_uri,
            )
            raise MCPError(
                code=types.INVALID_PARAMS,
                message="prompt contains inaccessible embedded resource",
                data={"name": namespaced_name, "uri": exc.offending_uri},
            ) from None
        result = types.GetPromptResult(
            description=downstream.description,
            messages=messages,
            result_type=downstream.result_type,
        )
        await self._record_prompt_audit(
            principal,
            outcome="ok",
            reason=None,
            handle=handle,
            namespaced_name=namespaced_name,
            arguments=arguments,
            latency_ms=_latency(),
            result=result,
            embedded=embedded,
        )
        return result

    @staticmethod
    def _embedded_candidate(handle: Any, raw_uri: str) -> tuple[str, str]:
        """Resolve one downstream embedded/linked URI to (candidate, original).

        Owner-pair rule (the T30b template fix, applied to prompt
        results): a bare original URI is owned by the prompt's handle
        (rendering is server-local), but an already-namespaced URI
        claiming a different owner is cross-owner and denied outright --
        even when that other owner is visible to the caller. A
        same-owner namespaced URI is unwrapped idempotently. Schemeless
        originals cannot be rewritten for read-back and are denied.
        """
        parsed = parse_namespaced_uri(raw_uri)
        if parsed is not None:
            if (parsed.ws_slug, parsed.mcp_slug) != (handle.ws_slug, handle.slug):
                raise _PromptEmbeddedDenied("embedded_cross_owner", raw_uri)
            original_uri = parsed.original_uri
        else:
            original_uri = raw_uri
        if not is_namespaceable_uri(original_uri):
            raise _PromptEmbeddedDenied("embedded_not_namespaceable", raw_uri)
        candidate = namespace_resource_uri(handle.ws_slug, handle.slug, original_uri)
        return candidate, original_uri

    @staticmethod
    def _embedded_candidate_visible(
        resources: list[types.Resource],
        templates: list[types.ResourceTemplate],
        handle: Any,
        candidate: str,
        original_uri: str,
    ) -> bool:
        """Owner-pair visibility over a freshly fetched visible set.

        True when the namespaced candidate is a visible static resource,
        or the stripped original matches one of the PROMPT OWNER's
        visible templates (templates owned by other MCPs never
        authorize, exactly like ``_is_visible_resource``). The visible
        sets already carry the grant/workspace/capability/search gates
        from ``list_resources_with_hints``.
        """
        if any(resource.uri == candidate for resource in resources):
            return True
        for template in templates:
            template_parsed = parse_namespaced_uri(template.uri_template)
            if template_parsed is None:
                continue
            if (template_parsed.ws_slug, template_parsed.mcp_slug) != (
                handle.ws_slug,
                handle.slug,
            ):
                continue
            if template_matches(template_parsed.original_uri, original_uri):
                return True
        return False

    async def _rewrite_embedded_contents(
        self,
        principal: AgentPrincipal,
        handle: Any,
        messages: list[types.PromptMessage],
    ) -> tuple[list[types.PromptMessage], list[tuple[str, int, str]]]:
        """Walk every message content under the G20 embedded gate.

        Text/image/audio contents pass through untouched. Every
        EmbeddedResource/ResourceLink URI must resolve to the prompt
        owner's namespace (owner-pair rule), be namespaceable, and pass
        the resources/read visibility rule at call time; accepted URIs
        are rewritten with the prompt owner's prefix for read-back. Any
        failure rejects the whole get (fail-closed, no silent strip).
        Returns the rewritten messages plus (namespaced_uri, byte_count,
        kind) rows for auditing -- bodies are never returned here.
        """
        rewritten: list[types.PromptMessage] = []
        embedded: list[tuple[str, int, str]] = []
        visible: tuple[list[types.Resource], list[types.ResourceTemplate]] | None = None
        try:
            for message in messages:
                content = message.content
                if isinstance(content, types.EmbeddedResource):
                    raw_uri = str(content.resource.uri)
                    candidate, original_uri = self._embedded_candidate(handle, raw_uri)
                    if visible is None:
                        (
                            resources,
                            templates,
                            *_hints,
                        ) = await self.gatekeeper.list_resources_with_hints(principal)
                        visible = (resources, templates)
                    if not self._embedded_candidate_visible(
                        visible[0], visible[1], handle, candidate, original_uri
                    ):
                        raise _PromptEmbeddedDenied("embedded_not_visible", candidate)
                    embedded.append((candidate, _embedded_byte_count(content.resource), "embedded"))
                    new_resource = content.resource.model_copy(update={"uri": candidate})
                    new_embedded = content.model_copy(update={"resource": new_resource})
                    rewritten.append(message.model_copy(update={"content": new_embedded}))
                elif isinstance(content, types.ResourceLink):
                    raw_uri = str(content.uri)
                    candidate, original_uri = self._embedded_candidate(handle, raw_uri)
                    if visible is None:
                        (
                            resources,
                            templates,
                            *_hints,
                        ) = await self.gatekeeper.list_resources_with_hints(principal)
                        visible = (resources, templates)
                    if not self._embedded_candidate_visible(
                        visible[0], visible[1], handle, candidate, original_uri
                    ):
                        raise _PromptEmbeddedDenied("embedded_not_visible", candidate)
                    size = content.size
                    byte_count = size if isinstance(size, int) and size >= 0 else 0
                    embedded.append((candidate, byte_count, "link"))
                    new_link = content.model_copy(update={"uri": candidate})
                    rewritten.append(message.model_copy(update={"content": new_link}))
                else:
                    rewritten.append(message)
        except _PromptEmbeddedDenied as exc:
            exc.embedded = list(embedded)
            raise
        return rewritten, embedded

    async def _visible_prompt_names(self, principal: AgentPrincipal) -> list[str]:
        """Current visible prompt names (notifier provider)."""
        prompts = await self.gatekeeper.list_visible_prompts(principal)
        return [prompt.name for prompt in prompts]

    def _prompt_sender_for(self, ctx: Any, principal: AgentPrincipal) -> Sender:
        """Build the send callable for one prompts/list_changed session."""
        protocol_version = getattr(ctx, "protocol_version", None)
        if protocol_version in MODERN_PROTOCOL_VERSIONS:
            bus = self._list_changed_bus
            principal_key = (principal.agent_id, principal.workspace_id)

            async def _send_modern() -> None:
                await bus.publish_for(principal_key, PromptsListChanged())

            return _send_modern
        session = ctx.session

        async def _send_legacy() -> None:
            await session.send_prompt_list_changed()

        return _send_legacy

    def _register_prompt_session(
        self, ctx: Any, principal: AgentPrincipal, *, visible: list[str] | None = None
    ) -> None:
        """Attach this request connection to the prompts notifier (best-effort)."""
        session = getattr(ctx, "session", None)
        if session is None:
            return
        try:
            self._prompts_list_changed.register(
                session_key(session),
                principal,
                self._prompt_sender_for(ctx, principal),
                visible=visible,
            )
        except Exception:  # noqa: BLE001 - registration must never fail a request
            logger.debug("prompts list_changed registration failed", exc_info=True)

    def _on_manager_prompts_changed(self) -> None:
        """Manager hook: lease-owned handle prompt sets may have changed."""
        self._prompts_list_changed.schedule_check()

    async def _record_prompt_audit(
        self,
        principal: AgentPrincipal,
        *,
        outcome: str,
        reason: str | None,
        handle: Any,
        namespaced_name: str,
        arguments: dict[str, str] | None,
        latency_ms: int,
        result: Any = None,
        embedded: list[tuple[str, int, str]] | None = None,
        offending_uri: str | None = None,
    ) -> None:
        """Audit one prompts/get outcome (never message bodies, T29 4.3).

        Success rows enumerate the namespaced embedded/linked URIs with
        per-item byte counts (plus the serialized result size, like
        resource reads); G20 denials additionally name the offending URI
        and its hash. ``details`` drops None values, so outcomes with no
        embedded content carry no embedded keys.
        """
        if outcome == "denied":
            operation, status = "prompt_get_denied", "denied"
        elif outcome == "unavailable":
            operation, status = "prompt_get_unavailable", "error"
        else:
            operation, status = "prompt_get", outcome
        await record_audit(
            operation=operation,
            status=status,
            reason=reason,
            workspace_id=principal.workspace_id,
            details=details(
                mcp_id=handle.mcp.id if handle is not None else None,
                mcp_name=handle.mcp.name if handle is not None else None,
                prompt=namespaced_name,
                prompt_hash=hash_args({"name": namespaced_name}),
                duration_ms=(latency_ms if operation == "prompt_get" else None),
                result_bytes=(_result_bytes(result) if operation == "prompt_get" else None),
                embedded_uris=([uri for uri, _bytes, _kind in embedded] if embedded else None),
                embedded_byte_counts=(
                    [count for _uri, count, _kind in embedded] if embedded else None
                ),
                embedded_total_bytes=(
                    sum(count for _uri, count, _kind in embedded) if embedded else None
                ),
                offending_uri=offending_uri,
                offending_uri_hash=(
                    hash_args({"uri": offending_uri}) if offending_uri is not None else None
                ),
                arguments={"name": namespaced_name, "arguments": arguments},
            ),
        )

    # -- tools/list_changed session registry (T27b) ----------------------

    async def _visible_names(self, principal: AgentPrincipal) -> list[str]:
        """Current visible tool names for one principal (notifier provider).

        Recomputed through the gatekeeper, so lease ownership, handle
        tools, grants, and search-mode exposure all apply exactly as they
        do for a fresh tools/list.
        """
        tools, _ttl_ms, _cache_scope = await self.gatekeeper.list_catalog(principal)
        return [tool.name for tool in tools]

    def _sender_for(self, ctx: Any, principal: AgentPrincipal) -> Sender:
        """Build the send callable for one request context.

        Modern-era sessions (2026-07-28) receive change events on the
        ``subscriptions/listen`` streams they opened, filtered to their
        principal by the tagged bus; legacy sessions receive the bare
        notification on their connection's standalone stream via the
        session's typed helper.
        """
        protocol_version = getattr(ctx, "protocol_version", None)
        if protocol_version in MODERN_PROTOCOL_VERSIONS:
            bus = self._list_changed_bus
            principal_key = (principal.agent_id, principal.workspace_id)

            async def _send_modern() -> None:
                await bus.publish_for(principal_key, ToolsListChanged())

            return _send_modern
        session = ctx.session

        async def _send_legacy() -> None:
            await session.send_tool_list_changed()

        return _send_legacy

    def _register_session(
        self, ctx: Any, principal: AgentPrincipal, *, visible: list[str] | None = None
    ) -> None:
        """Attach this request's connection to the list_changed registry.

        Best-effort by construction: contexts without a session (unit
        fakes) and any sender-building failure leave the request path
        untouched -- registration is an optimisation for idle sessions,
        never a precondition for serving tools/list or tools/call.
        """
        session = getattr(ctx, "session", None)
        if session is None:
            return
        try:
            self._list_changed.register(
                session_key(session),
                principal,
                self._sender_for(ctx, principal),
                visible=visible,
            )
        except Exception:  # noqa: BLE001 - registration must never fail a request
            logger.debug("list_changed session registration failed", exc_info=True)

    def _on_manager_tools_changed(self) -> None:
        """Manager hook: lease-owned handle tool sets may have changed.

        Synchronous scheduling only -- the notifier coalesces bursts and
        isolates per-session send failures, so the manager loop never
        waits on a client.
        """
        self._list_changed.schedule_check()

    async def flush_list_changed_notifications(self) -> None:
        """Await pending list_changed checks (tests / shutdown drain)."""
        await self._list_changed.flush()
        await self._resources_list_changed.flush()
        await self._prompts_list_changed.flush()

    async def _record_call_audit(
        self,
        principal: AgentPrincipal,
        outcome: ToolCallOutcome,
        *,
        arguments: dict[str, Any],
        latency_ms: int,
    ) -> None:
        if outcome.status == "denied":
            operation, status = "tool_call_denied", "denied"
        elif outcome.status == "unavailable":
            operation, status = "tool_call_unavailable", "error"
        else:
            operation, status = "tool_call", outcome.status
        mcp_name = None
        ws_label = str(principal.workspace_id or "")
        mcp_label = ""
        if outcome.mcp_id is not None:
            handle = self.manager.handle(outcome.mcp_id)
            if handle is not None:
                mcp_name = handle.mcp.name
                ws_label = handle.ws_slug or ws_label
                mcp_label = handle.slug

        record_tool_call(
            workspace=ws_label,
            mcp=mcp_label,
            tool=outcome.tool or "unknown",
            status=outcome.status,
            duration=latency_ms / 1000,
        )
        record_tool_call_span(
            workspace=ws_label,
            mcp=mcp_name or mcp_label,
            tool=outcome.tool or "unknown",
            status=outcome.status,
            duration_ms=latency_ms,
            attributes={"cached": outcome.cached},
        )

        await record_audit(
            operation=operation,
            status=status,
            reason=outcome.reason,
            workspace_id=principal.workspace_id,
            details=details(
                mcp_id=outcome.mcp_id,
                mcp_name=mcp_name,
                tool=outcome.tool,
                duration_ms=(latency_ms if operation == "tool_call" else None),
                args_hash=outcome.args_hash,
                cached=outcome.cached,
                result_bytes=(_result_bytes(outcome.result) if operation == "tool_call" else None),
                policy_version=outcome.policy_version,
                tool_class=outcome.tool_class,
                hitl_confirm_fallback=(True if outcome.hitl_confirm_fallback else None),
                arguments=arguments,
            ),
        )


class _PromptEmbeddedDenied(Exception):
    """G20 gate rejection for one embedded/linked URI (fail-closed, T31).

    Carries the machine-readable ``reason`` (embedded_cross_owner /
    embedded_not_namespaceable / embedded_not_visible), the offending URI
    as reported to the agent in the coded error ``data`` (the namespaced
    candidate for visibility failures, the raw URI otherwise), and the
    (namespaced_uri, byte_count, kind) rows already accepted before the
    failure, for the denial audit row.
    """

    def __init__(self, reason: str, offending_uri: str) -> None:
        super().__init__(reason)
        self.reason = reason
        self.offending_uri = offending_uri
        self.embedded: list[tuple[str, int, str]] = []


def _embedded_byte_count(resource: Any) -> int:
    """Egress size of one embedded resource body (never the body itself).

    Text contents count their UTF-8 length; blob contents count the
    decoded base64 length (the raw string length when undecodable).
    """
    if isinstance(resource, types.TextResourceContents):
        return len(resource.text.encode("utf-8"))
    if isinstance(resource, types.BlobResourceContents):
        blob = resource.blob
        if isinstance(blob, bytes):
            return len(blob)
        try:
            return len(base64.b64decode(blob, validate=True))
        except Exception:  # noqa: BLE001 - size is best-effort, like _result_bytes
            return len(str(blob).encode("utf-8"))
    return 0


def _result_bytes(result: Any) -> int | None:
    """Serialized size of a tool result, for cost/volume analysis."""
    try:
        return len(json.dumps(result.model_dump(mode="json"), default=str))
    except Exception:  # noqa: BLE001  (size is best-effort)
        return None


def build_gateway_server(
    manager: McpManager,
    db_factory: async_sessionmaker[AsyncSession],
    cache: TTLCache | None = None,
    *,
    settings: ProxySettings | None = None,
    cursor_key: bytes | None = None,
    tools_list_page_size: int = TOOLS_LIST_PAGE_SIZE,
    resources_list_page_size: int = RESOURCES_LIST_PAGE_SIZE,
    prompts_list_page_size: int = PROMPTS_LIST_PAGE_SIZE,
    list_changed_coalesce_window_seconds: float = LIST_CHANGED_COALESCE_WINDOW_SECONDS,
    **legacy: Any,
) -> GatewayServer:
    return GatewayServer(
        manager,
        db_factory,
        cache,
        settings=settings,
        cursor_key=cursor_key,
        tools_list_page_size=tools_list_page_size,
        resources_list_page_size=resources_list_page_size,
        prompts_list_page_size=prompts_list_page_size,
        list_changed_coalesce_window_seconds=list_changed_coalesce_window_seconds,
        **legacy,
    )
