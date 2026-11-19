"""The agent-facing MCP gateway server.

Builds an `mcp` low-level Server whose `tools/list` is RBAC-filtered per agent
and whose `tools/call` is handled by the Gatekeeper (RBAC gate + response
cache), recording audit log entries. The authenticated agent identity arrives
from the HTTP middleware via the `current_principal` context variable (see
proxy/http_transport.py).
"""

from __future__ import annotations

import contextvars
import json
import time
from typing import Any

import mcp.types as types
from mcp.server.lowlevel.server import Server

from mcp_gateway.mcps.manager import McpManager
from mcp_gateway.metrics import record_tool_call
from mcp_gateway.proxy.audit import AuditContext, details, record_audit
from mcp_gateway.proxy.cache import TTLCache
from mcp_gateway.proxy.gatekeeper import Gatekeeper, ToolCallOutcome, _error_result
from mcp_gateway.proxy.rbac import AgentPrincipal
from mcp_gateway.proxy.settings import ProxySettings, resolve_proxy_settings
from mcp_gateway.telemetry import record_tool_call_span

current_principal: contextvars.ContextVar[AgentPrincipal | None] = contextvars.ContextVar(
    "mcp_principal", default=None
)
current_request_info: contextvars.ContextVar[dict[str, str | None] | None] = contextvars.ContextVar(
    "mcp_request_info", default=None
)


class GatewayServer:
    def __init__(
        self,
        manager: McpManager,
        db_factory: Any,
        cache: TTLCache | None = None,
        *,
        settings: ProxySettings | None = None,
        **legacy: Any,  # old keyword arguments stay supported
    ) -> None:
        self.manager = manager
        self.db_factory = db_factory
        self.gatekeeper = Gatekeeper(
            manager,
            db_factory,
            cache,
            settings=resolve_proxy_settings(settings, **legacy),
        )
        self.server = Server("mcp-gateway", version="0.1.0")
        self._register_handlers()

    # -- handlers ---------------------------------------------------------

    def _register_handlers(self) -> None:
        @self.server.list_tools()
        async def _list_tools(_req: types.ListToolsRequest) -> list[types.Tool]:
            return await self.gatekeeper.list_tools(current_principal.get())

        async def _call_tool(req: types.CallToolRequest) -> types.ServerResult:
            name = req.params.name
            arguments = req.params.arguments or {}
            principal = current_principal.get()
            info = current_request_info.get() or {"ip": None, "user_agent": None}
            if principal is None:
                return _error_result("unauthenticated")

            started = time.perf_counter()
            outcome = await self.gatekeeper.call_tool(principal, info, name, arguments)
            latency_ms = int((time.perf_counter() - started) * 1000)

            async with self.db_factory() as db:
                await self._record_call_audit(
                    db,
                    principal,
                    info,
                    outcome,
                    arguments=arguments,
                    latency_ms=latency_ms,
                )
            return outcome.result

        self.server.request_handlers[types.CallToolRequest] = _call_tool

    async def _record_call_audit(
        self,
        db: Any,
        principal: AgentPrincipal,
        info: dict[str, str | None],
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
        ctx = AuditContext(
            actor_type="agent",
            actor_id=str(principal.agent_id),
            actor_name=principal.agent_name,
            ip=info.get("ip"),
            user_agent=info.get("user_agent"),
            mcp_session_id=info.get("mcp_session_id"),
        )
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
            ctx=ctx,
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
                result_bytes=(
                    _result_bytes(outcome.result) if operation == "tool_call" else None
                ),
                policy_version=outcome.policy_version,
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
    db_factory: Any,
    cache: TTLCache | None = None,
    *,
    settings: ProxySettings | None = None,
    **legacy: Any,
) -> GatewayServer:
    return GatewayServer(manager, db_factory, cache, settings=settings, **legacy)
