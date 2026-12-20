"""Consumer plugins for the mcp-gateway-client backed admin MCP.

``ReadOnlyGuard`` is the client-seam half of the read-only gate: tool
registration already hides write tools, and this plugin refuses any operation
that is not a safe method or a read-scope operation when it still reaches the
client. It is declared required with
``PluginChain.build(required={"read_only_guard"})`` so removing it is a
configuration error instead of a silent loss of the gate.

The API server's scope enforcement remains the authorization boundary; this
guard is defense in depth (hub ADR 0022).
"""

from __future__ import annotations

from mcp_gateway_client.plugins.base import Plugin, PluginChain, PluginSlot, RequestContext

from . import runtime

READ_ONLY_GUARD_ID = "read_only_guard"

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})


class ReadOnlyGuard(Plugin):
    """Refuse write requests at the client seam unless writes are enabled.

    It raises :class:`gateway_admin_mcp.runtime.GatewayAdminMcpError``
    (``READ_ONLY``) through ``runtime.ensure_writes_allowed``; the chain wraps
    plugin failures in ``PluginError`` and the runtime unwraps the coded cause.
    """

    id = READ_ONLY_GUARD_ID
    slot = PluginSlot.OBSERVABILITY
    protected = False
    best_effort = False

    def before_request(self, ctx: RequestContext) -> None:
        # Gate on the operation's scope, not the HTTP method alone: the two
        # MCP diagnostics (preflight/test) are POSTs the gateway scope registry
        # classifies as read, so the default read-only mode must let them reach
        # the transport. Everything with write scope still needs both switches.
        if ctx.method.upper() in _SAFE_METHODS:
            return
        if ctx.operation.required_scope == "read":
            return
        runtime.ensure_writes_allowed()


def consumer_plugins() -> tuple[Plugin, ...]:
    """The consumer plugin list, validated against the required set."""
    chain = PluginChain.build([ReadOnlyGuard()], required=frozenset({READ_ONLY_GUARD_ID}))
    return chain.plugins


__all__ = ["READ_ONLY_GUARD_ID", "ReadOnlyGuard", "consumer_plugins"]
