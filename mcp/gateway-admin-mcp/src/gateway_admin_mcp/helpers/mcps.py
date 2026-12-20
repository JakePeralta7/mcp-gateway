"""MCP read tools: inventory, detail, events, preflight and test.

Preflight/test are POSTs but read-only diagnostics (the token scope registry
classifies them as ``read``), so they are annotated ``READ_ONLY`` and never
require confirmation. MCP configuration writes are not in the public token
contract and are therefore not exposed.
"""

from __future__ import annotations

from typing import Any

from gateway_admin_mcp import runtime
from gateway_admin_mcp.allowlist import read_tool
from gateway_admin_mcp.helpers import _shared
from gateway_admin_mcp.results import ListResult
from gateway_admin_mcp.schema import Limit, McpId, Page, WorkspaceId


@read_tool("admin_list_mcps")
@runtime.gateway_errors
def admin_list_mcps(workspace_id: WorkspaceId, page: Page = 1, limit: Limit = 50) -> ListResult:
    """List the MCPs configured in a workspace (admin view)."""
    return _shared.paged(
        "getAdminMcps",
        query={"workspace_id": workspace_id},
        page=page,
        limit=limit,
    )


@read_tool("admin_get_mcp")
@runtime.gateway_errors
def admin_get_mcp(mcp_id: McpId) -> dict[str, Any]:
    """Get one MCP's configuration (secrets stay masked by the API)."""
    return _shared.one("getAdminMcpsByMcpId", path_params={"mcp_id": mcp_id})


@read_tool("admin_list_mcp_events")
@runtime.gateway_errors
def admin_list_mcp_events(mcp_id: McpId, page: Page = 1, limit: Limit = 50) -> ListResult:
    """List an MCP's lifecycle events (server supports a limit only)."""
    return _shared.paged(
        "getAdminMcpsByMcpIdEvents",
        path_params={"mcp_id": mcp_id},
        page=page,
        limit=limit,
    )


@read_tool("admin_preflight_mcp")
@runtime.gateway_errors
def admin_preflight_mcp(mcp_id: McpId) -> dict[str, Any]:
    """Run a read-only preflight check for an MCP."""
    return _shared.one("postAdminMcpsByMcpIdPreflight", path_params={"mcp_id": mcp_id})


@read_tool("admin_test_mcp")
@runtime.gateway_errors
def admin_test_mcp(mcp_id: McpId) -> dict[str, Any]:
    """Run a read-only connectivity test for an MCP."""
    return _shared.one("postAdminMcpsByMcpIdTest", path_params={"mcp_id": mcp_id})
