"""Workspace read tools plus workspace/member mutations.

Workspace and membership writes are part of the public token contract; the
destructive ones (unshare, remove member, transfer ownership) require
``confirm=true``.
"""

from __future__ import annotations

from typing import Any

from mcp_gateway_client.models import (
    ShareGroupIn,
    TransferOwnershipBody,
    WorkspaceIn,
    WorkspaceMemberIn,
    WorkspaceMemberUpdate,
)

from gateway_admin_mcp import runtime
from gateway_admin_mcp.allowlist import read_tool, write_tool
from gateway_admin_mcp.helpers import _shared
from gateway_admin_mcp.results import ListResult
from gateway_admin_mcp.schema import Confirm, GroupId, Limit, Page, UserId, WorkspaceId


# --- reads -----------------------------------------------------------------
@read_tool("list_workspaces")
@runtime.gateway_errors
def list_workspaces(page: Page = 1, limit: Limit = 50) -> ListResult:
    """List the caller's workspaces (sliced locally; the endpoint has no paging)."""
    return _shared.paged("getWorkspaces", page=page, limit=limit)


@read_tool("get_workspace")
@runtime.gateway_errors
def get_workspace(workspace_id: WorkspaceId) -> dict[str, Any]:
    """Get one caller-visible workspace by id."""
    return _shared.one("getWorkspacesByWorkspaceId", path_params={"workspace_id": workspace_id})


@read_tool("list_workspace_agents")
@runtime.gateway_errors
def list_workspace_agents(
    workspace_id: WorkspaceId, page: Page = 1, limit: Limit = 50
) -> ListResult:
    """List the agents in a workspace."""
    return _shared.paged(
        "getWorkspacesByWorkspaceIdAgents",
        path_params={"workspace_id": workspace_id},
        page=page,
        limit=limit,
    )


@read_tool("list_workspace_audit")
@runtime.gateway_errors
def list_workspace_audit(
    workspace_id: WorkspaceId,
    page: Page = 1,
    limit: Limit = 50,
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
    """List a workspace's audit rows with structured filters (never ad-hoc SQL)."""
    return _shared.paged(
        "getWorkspacesByWorkspaceIdAudit",
        path_params={"workspace_id": workspace_id},
        query={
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


@read_tool("get_workspace_cache_stats")
@runtime.gateway_errors
def get_workspace_cache_stats(workspace_id: WorkspaceId) -> dict[str, Any]:
    """Tool-cache statistics for one workspace (read-only)."""
    return _shared.one(
        "getWorkspacesByWorkspaceIdCacheStats", path_params={"workspace_id": workspace_id}
    )


@read_tool("list_workspace_groups")
@runtime.gateway_errors
def list_workspace_groups(
    workspace_id: WorkspaceId, page: Page = 1, limit: Limit = 50
) -> ListResult:
    """List the groups a workspace is shared with."""
    return _shared.paged(
        "getWorkspacesByWorkspaceIdGroups",
        path_params={"workspace_id": workspace_id},
        page=page,
        limit=limit,
    )


@read_tool("list_workspace_invitable_groups")
@runtime.gateway_errors
def list_workspace_invitable_groups(
    workspace_id: WorkspaceId, page: Page = 1, limit: Limit = 50
) -> ListResult:
    """List groups that can still be shared into a workspace."""
    return _shared.paged(
        "getWorkspacesByWorkspaceIdInvitableGroups",
        path_params={"workspace_id": workspace_id},
        page=page,
        limit=limit,
    )


@read_tool("list_workspace_invitable_users")
@runtime.gateway_errors
def list_workspace_invitable_users(
    workspace_id: WorkspaceId, page: Page = 1, limit: Limit = 50
) -> ListResult:
    """List users who can still be invited to a workspace."""
    return _shared.paged(
        "getWorkspacesByWorkspaceIdInvitableUsers",
        path_params={"workspace_id": workspace_id},
        page=page,
        limit=limit,
    )


@read_tool("list_workspace_catalog")
@runtime.gateway_errors
def list_workspace_catalog(
    workspace_id: WorkspaceId, page: Page = 1, limit: Limit = 50
) -> ListResult:
    """List the MCP catalog entries available to a workspace."""
    return _shared.paged(
        "getWorkspacesByWorkspaceIdMcpCatalog",
        path_params={"workspace_id": workspace_id},
        page=page,
        limit=limit,
    )


@read_tool("list_workspace_mcps")
@runtime.gateway_errors
def list_workspace_mcps(workspace_id: WorkspaceId, page: Page = 1, limit: Limit = 50) -> ListResult:
    """List the MCPs configured in a workspace."""
    return _shared.paged(
        "getWorkspacesByWorkspaceIdMcps",
        path_params={"workspace_id": workspace_id},
        page=page,
        limit=limit,
    )


@read_tool("list_workspace_members")
@runtime.gateway_errors
def list_workspace_members(
    workspace_id: WorkspaceId, page: Page = 1, limit: Limit = 50
) -> ListResult:
    """List a workspace's members."""
    return _shared.paged(
        "getWorkspacesByWorkspaceIdMembers",
        path_params={"workspace_id": workspace_id},
        page=page,
        limit=limit,
    )


@read_tool("list_workspace_policies")
@runtime.gateway_errors
def list_workspace_policies(
    workspace_id: WorkspaceId, page: Page = 1, limit: Limit = 50
) -> ListResult:
    """List the policies attached to a workspace."""
    return _shared.paged(
        "getWorkspacesByWorkspaceIdPolicies",
        path_params={"workspace_id": workspace_id},
        page=page,
        limit=limit,
    )


# --- writes ----------------------------------------------------------------
@runtime.gateway_errors
def create_workspace(workspace: WorkspaceIn) -> dict[str, Any]:
    """Create a workspace owned by the caller."""
    return _shared.write("postWorkspaces", body=workspace)


@runtime.gateway_errors
def share_workspace_group(workspace_id: WorkspaceId, share: ShareGroupIn) -> dict[str, Any]:
    """Share a workspace with a group."""
    return _shared.write(
        "postWorkspacesByWorkspaceIdGroups",
        path_params={"workspace_id": workspace_id},
        body=share,
    )


@runtime.gateway_errors
def unshare_workspace_group(
    workspace_id: WorkspaceId, group_id: GroupId, confirm: Confirm = False
) -> dict[str, Any]:
    """Remove a group's access to a workspace (destructive; requires confirm)."""
    runtime.require_confirm(confirm, "unshare_workspace_group")
    return _shared.deleted(
        "deleteWorkspacesByWorkspaceIdGroupsByGroupId",
        path_params={"workspace_id": workspace_id, "group_id": group_id},
    )


@runtime.gateway_errors
def add_workspace_member(workspace_id: WorkspaceId, member: WorkspaceMemberIn) -> dict[str, Any]:
    """Add a member to a workspace."""
    return _shared.write(
        "postWorkspacesByWorkspaceIdMembers",
        path_params={"workspace_id": workspace_id},
        body=member,
    )


@runtime.gateway_errors
def update_workspace_member(
    workspace_id: WorkspaceId, user_id: UserId, update: WorkspaceMemberUpdate
) -> dict[str, Any]:
    """Change a workspace member's role."""
    return _shared.write(
        "patchWorkspacesByWorkspaceIdMembersByUserId",
        path_params={"workspace_id": workspace_id, "user_id": user_id},
        body=update,
    )


@runtime.gateway_errors
def remove_workspace_member(
    workspace_id: WorkspaceId, user_id: UserId, confirm: Confirm = False
) -> dict[str, Any]:
    """Remove a member from a workspace (destructive; requires confirm)."""
    runtime.require_confirm(confirm, "remove_workspace_member")
    return _shared.deleted(
        "deleteWorkspacesByWorkspaceIdMembersByUserId",
        path_params={"workspace_id": workspace_id, "user_id": user_id},
    )


@runtime.gateway_errors
def transfer_workspace_ownership(
    workspace_id: WorkspaceId, transfer: TransferOwnershipBody, confirm: Confirm = False
) -> dict[str, Any]:
    """Transfer workspace ownership (destructive; requires confirm)."""
    runtime.require_confirm(confirm, "transfer_workspace_ownership")
    return _shared.write(
        "postWorkspacesByWorkspaceIdTransfer",
        path_params={"workspace_id": workspace_id},
        body=transfer,
    )


def register_writes() -> None:
    """Register this domain's write tools (called only when writes are enabled)."""
    write_tool("create_workspace")(create_workspace)
    write_tool("share_workspace_group")(share_workspace_group)
    write_tool("unshare_workspace_group")(unshare_workspace_group)
    write_tool("add_workspace_member")(add_workspace_member)
    write_tool("update_workspace_member")(update_workspace_member)
    write_tool("remove_workspace_member")(remove_workspace_member)
    write_tool("transfer_workspace_ownership")(transfer_workspace_ownership)
