"""Group read tools: inventory, detail and members.

Group identity mutations are not in the public token contract (EAB-78 refuses
unsafe methods on /admin/groups), so they are not exposed.
"""

from __future__ import annotations

from typing import Any

from gateway_admin_mcp import runtime
from gateway_admin_mcp.allowlist import read_tool
from gateway_admin_mcp.helpers import _shared
from gateway_admin_mcp.results import ListResult
from gateway_admin_mcp.schema import GroupId, Limit, Page


@read_tool("admin_list_groups")
@runtime.gateway_errors
def admin_list_groups(page: Page = 1, limit: Limit = 50) -> ListResult:
    """List every group on the instance."""
    return _shared.paged("getAdminGroups", page=page, limit=limit)


@read_tool("admin_get_group")
@runtime.gateway_errors
def admin_get_group(group_id: GroupId) -> dict[str, Any]:
    """Get one group by id."""
    return _shared.one("getAdminGroupsByGroupId", path_params={"group_id": group_id})


@read_tool("admin_list_group_members")
@runtime.gateway_errors
def admin_list_group_members(group_id: GroupId, page: Page = 1, limit: Limit = 50) -> ListResult:
    """List a group's members."""
    return _shared.paged(
        "getAdminGroupsByGroupIdMembers",
        path_params={"group_id": group_id},
        page=page,
        limit=limit,
    )
