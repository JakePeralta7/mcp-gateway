"""The agent-facing MCP gateway server.

Builds an `mcp` low-level Server whose `tools/list` is RBAC-filtered per agent
and whose `tools/call` is handled by the Gatekeeper (RBAC gate + response
cache), recording audit log entries. The authenticated agent identity arrives
from the HTTP middleware via `current_principal` and the shared audit request
context (see proxy/http_transport.py and middleware/audit_context.py).
"""

from __future__ import annotations

import contextvars
import json
import logging
import time
from typing import Any

import mcp.types as types
from mcp.server.lowlevel.server import NotificationOptions, Server
from mcp.server.models import InitializationOptions
from mcp.server.subscriptions import ListenHandler, ToolsListChanged
from mcp.shared.exceptions import MCPError
from mcp.types.version import MODERN_PROTOCOL_VERSIONS
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from mcp_gateway.config import settings as app_settings
from mcp_gateway.mcps.manager import McpManager
from mcp_gateway.metrics import record_tool_call
from mcp_gateway.proxy.audit import details, record_audit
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
from mcp_gateway.proxy.settings import ProxySettings, resolve_proxy_settings
from mcp_gateway.proxy.tools_list import (
    TOOLS_LIST_PAGE_SIZE,
    CursorCodec,
    InvalidCursorError,
    finalize_tools_page,
    paginate_tools,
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
        options = notification_options or NotificationOptions()
        forced = NotificationOptions(
            prompts_changed=options.prompts_changed,
            resources_changed=options.resources_changed,
            tools_changed=True,
        )
        return super().create_initialization_options(
            forced,
            experimental_capabilities,
            extensions if extensions is not None else self.extensions,
        )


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
        list_changed_coalesce_window_seconds: float = LIST_CHANGED_COALESCE_WINDOW_SECONDS,
        **legacy: Any,  # old keyword arguments stay supported
    ) -> None:
        if tools_list_page_size < 1:
            raise ValueError(f"tools_list_page_size must be >= 1, got {tools_list_page_size}")
        self.manager = manager
        self.db_factory = db_factory
        self._tools_list_page_size = tools_list_page_size
        # Cursor signing key, resolved lazily at encode/decode time (the
        # security/approval_tokens.py pattern: read the secret at call
        # time, never snapshot it at construction): derived from the
        # persisted approval_secret whenever settings carries one (shared
        # across replicas, survives restarts, rotation fails closed),
        # else the process-wide random fallback from proxy/tools_list.
        # An explicit cursor_key (tests) pins one fixed key instead.
        self._cursor_codec = CursorCodec(
            cursor_key,
            secret_provider=(
                None if cursor_key is not None else lambda: app_settings.approval_secret or None
            ),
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
            dedupe_window_seconds=list_changed_coalesce_window_seconds,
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
        list_changed_coalesce_window_seconds=list_changed_coalesce_window_seconds,
        **legacy,
    )
