"""Admin workspace read tools and workspace/member mutations."""

from __future__ import annotations

from typing import Any

from mcp_gateway_client.models import WorkspaceIn, WorkspaceMemberIn, WorkspaceMemberUpdate

from gateway_admin_mcp import runtime
from gateway_admin_mcp.allowlist import read_tool, write_tool
from gateway_admin_mcp.helpers import _shared
from gateway_admin_mcp.results import ListResult
from gateway_admin_mcp.schema import Confirm, Limit, Page, UserId, WorkspaceId


# --- reads -----------------------------------------------------------------
@read_tool("admin_list_workspaces")
@runtime.gateway_errors
def admin_list_workspaces(page: Page = 1, limit: Limit = 50) -> ListResult:
    """List every workspace on the instance (admin view)."""
    return _shared.paged("getAdminWorkspaces", page=page, limit=limit)


@read_tool("admin_get_workspace")
@runtime.gateway_errors
def admin_get_workspace(workspace_id: WorkspaceId) -> dict[str, Any]:
    """Get any workspace by id (admin view)."""
    return _shared.one(
        "getAdminWorkspacesByWorkspaceId", path_params={"workspace_id": workspace_id}
    )


@read_tool("admin_list_workspace_members")
@runtime.gateway_errors
def admin_list_workspace_members(
    workspace_id: WorkspaceId, page: Page = 1, limit: Limit = 50
) -> ListResult:
    """List any workspace's members (admin view)."""
    return _shared.paged(
        "getAdminWorkspacesByWorkspaceIdMembers",
        path_params={"workspace_id": workspace_id},
        page=page,
        limit=limit,
    )


# --- writes ----------------------------------------------------------------
@runtime.gateway_errors
def admin_create_workspace(workspace: WorkspaceIn) -> dict[str, Any]:
    """Create a workspace as an administrator."""
    return _shared.write("postAdminWorkspaces", body=workspace)


@runtime.gateway_errors
def admin_update_workspace(workspace_id: WorkspaceId, workspace: WorkspaceIn) -> dict[str, Any]:
    """Update a workspace's name/description as an administrator."""
    return _shared.write(
        "putAdminWorkspacesByWorkspaceId",
        path_params={"workspace_id": workspace_id},
        body=workspace,
    )


@runtime.gateway_errors
def admin_delete_workspace(workspace_id: WorkspaceId, confirm: Confirm = False) -> dict[str, Any]:
    """Delete a workspace (destructive; requires confirm)."""
    runtime.require_confirm(confirm, "admin_delete_workspace")
    return _shared.deleted(
        "deleteAdminWorkspacesByWorkspaceId", path_params={"workspace_id": workspace_id}
    )


@runtime.gateway_errors
def admin_add_workspace_member(
    workspace_id: WorkspaceId, member: WorkspaceMemberIn
) -> dict[str, Any]:
    """Add a member to any workspace (admin view)."""
    return _shared.write(
        "postAdminWorkspacesByWorkspaceIdMembers",
        path_params={"workspace_id": workspace_id},
        body=member,
    )


@runtime.gateway_errors
def admin_update_workspace_member(
    workspace_id: WorkspaceId, user_id: UserId, update: WorkspaceMemberUpdate
) -> dict[str, Any]:
    """Change a workspace member's role (admin view)."""
    return _shared.write(
        "patchAdminWorkspacesByWorkspaceIdMembersByUserId",
        path_params={"workspace_id": workspace_id, "user_id": user_id},
        body=update,
    )


@runtime.gateway_errors
def admin_remove_workspace_member(
    workspace_id: WorkspaceId, user_id: UserId, confirm: Confirm = False
) -> dict[str, Any]:
    """Remove a member from any workspace (destructive; requires confirm)."""
    runtime.require_confirm(confirm, "admin_remove_workspace_member")
    return _shared.deleted(
        "deleteAdminWorkspacesByWorkspaceIdMembersByUserId",
        path_params={"workspace_id": workspace_id, "user_id": user_id},
    )


def register_writes() -> None:
    """Register this domain's write tools (called only when writes are enabled)."""
    write_tool("admin_create_workspace")(admin_create_workspace)
    write_tool("admin_update_workspace")(admin_update_workspace)
    write_tool("admin_delete_workspace")(admin_delete_workspace)
    write_tool("admin_add_workspace_member")(admin_add_workspace_member)
    write_tool("admin_update_workspace_member")(admin_update_workspace_member)
    write_tool("admin_remove_workspace_member")(admin_remove_workspace_member)
