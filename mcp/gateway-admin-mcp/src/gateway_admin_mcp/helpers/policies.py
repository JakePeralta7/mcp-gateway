"""Policy read tools plus policy and permission mutations."""

from __future__ import annotations

from typing import Any

from mcp_gateway_client.models import PolicyIn, PutAdminPoliciesByPolicyIdPermissionsRequest

from gateway_admin_mcp import runtime
from gateway_admin_mcp.allowlist import read_tool, write_tool
from gateway_admin_mcp.helpers import _shared
from gateway_admin_mcp.results import ListResult
from gateway_admin_mcp.schema import Confirm, Limit, Page, PolicyId, WorkspaceId


# --- reads -----------------------------------------------------------------
@read_tool("admin_list_policies")
@runtime.gateway_errors
def admin_list_policies(workspace_id: WorkspaceId, page: Page = 1, limit: Limit = 50) -> ListResult:
    """List the policies in a workspace (admin view)."""
    return _shared.paged(
        "getAdminPolicies",
        query={"workspace_id": workspace_id},
        page=page,
        limit=limit,
    )


@read_tool("admin_get_policy")
@runtime.gateway_errors
def admin_get_policy(policy_id: PolicyId) -> dict[str, Any]:
    """Get one policy by id."""
    return _shared.one("getAdminPoliciesByPolicyId", path_params={"policy_id": policy_id})


# --- writes ----------------------------------------------------------------
@runtime.gateway_errors
def admin_create_policy(policy: PolicyIn) -> dict[str, Any]:
    """Create a policy in a workspace."""
    return _shared.write("postAdminPolicies", body=policy)


@runtime.gateway_errors
def admin_update_policy(policy_id: PolicyId, policy: PolicyIn) -> dict[str, Any]:
    """Replace a policy's fields."""
    return _shared.write(
        "putAdminPoliciesByPolicyId", path_params={"policy_id": policy_id}, body=policy
    )


@runtime.gateway_errors
def admin_update_policy_permissions(
    policy_id: PolicyId, permissions: PutAdminPoliciesByPolicyIdPermissionsRequest
) -> dict[str, Any]:
    """Replace a policy's MCP/tool permissions."""
    return _shared.write(
        "putAdminPoliciesByPolicyIdPermissions",
        path_params={"policy_id": policy_id},
        body=permissions,
    )


@runtime.gateway_errors
def admin_delete_policy(policy_id: PolicyId, confirm: Confirm = False) -> dict[str, Any]:
    """Delete a policy (destructive; requires confirm)."""
    runtime.require_confirm(confirm, "admin_delete_policy")
    return _shared.deleted("deleteAdminPoliciesByPolicyId", path_params={"policy_id": policy_id})


def register_writes() -> None:
    """Register this domain's write tools (called only when writes are enabled)."""
    write_tool("admin_create_policy")(admin_create_policy)
    write_tool("admin_update_policy")(admin_update_policy)
    write_tool("admin_update_policy_permissions")(admin_update_policy_permissions)
    write_tool("admin_delete_policy")(admin_delete_policy)
