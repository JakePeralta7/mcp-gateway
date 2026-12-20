"""Tool-cache read tool.

Cache statistics are read-only. Flushing the cache is a gateway-wide
operational action with cross-tenant impact, not a resource mutation, so the
admin MCP deliberately does not expose ``deleteAdminCache``.
"""

from __future__ import annotations

from typing import Any

from gateway_admin_mcp import runtime
from gateway_admin_mcp.allowlist import read_tool
from gateway_admin_mcp.helpers import _shared
from gateway_admin_mcp.schema import WorkspaceId


@read_tool("admin_cache_stats")
@runtime.gateway_errors
def admin_cache_stats(workspace_id: WorkspaceId) -> dict[str, Any]:
    """Tool-cache statistics for a workspace."""
    return _shared.one("getAdminCache", query={"workspace_id": workspace_id})
