"""Audit read tools: structured filters only, never ad-hoc SQL.

``POST /api/admin/audit/query`` (the ad-hoc SQL endpoint) is deliberately
absent; the public contract does not expose it and hub ADR 0022 forbids it.
"""

from __future__ import annotations

from typing import Any

from gateway_admin_mcp import runtime
from gateway_admin_mcp.allowlist import read_tool
from gateway_admin_mcp.helpers import _shared
from gateway_admin_mcp.results import ListResult
from gateway_admin_mcp.schema import Limit, Page


@read_tool("admin_list_audit")
@runtime.gateway_errors
def admin_list_audit(
    page: Page = 1,
    limit: Limit = 50,
    workspace_id: int | None = None,
    actor_type: str | None = None,
    actor_id: str | None = None,
    operation: str | None = None,
    status: str | None = None,
    severity: str | None = None,
    dataset: str | None = None,
    category: str | None = None,
    action: str | None = None,
    mcp_id: int | None = None,
    tool: str | None = None,
    ts_from: int | None = None,
    ts_to: int | None = None,
) -> ListResult:
    """List audit rows with structured filters (no ad-hoc SQL)."""
    return _shared.paged(
        "getAdminAudit",
        query={
            "workspace_id": workspace_id,
            "actor_type": actor_type,
            "actor_id": actor_id,
            "operation": operation,
            "status": status,
            "severity": severity,
            "dataset": dataset,
            "category": category,
            "action": action,
            "mcp_id": mcp_id,
            "tool": tool,
            "ts_from": ts_from,
            "ts_to": ts_to,
        },
        page=page,
        limit=limit,
    )


@read_tool("admin_audit_columns")
@runtime.gateway_errors
def admin_audit_columns() -> dict[str, Any]:
    """List the columns available for audit filtering."""
    return _shared.one("getAdminAuditColumns")
