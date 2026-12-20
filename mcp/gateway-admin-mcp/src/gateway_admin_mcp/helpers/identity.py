"""Identity read tool: the principal behind the configured API token."""

from __future__ import annotations

from typing import Any

from gateway_admin_mcp import runtime
from gateway_admin_mcp.allowlist import read_tool
from gateway_admin_mcp.helpers import _shared


@read_tool("gateway_identity")
@runtime.gateway_errors
def gateway_identity() -> dict[str, Any]:
    """Who the API token belongs to (principal, role, workspace memberships)."""
    return _shared.one("getMe")
