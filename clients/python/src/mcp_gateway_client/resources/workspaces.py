"""``workspaces`` resource."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..executor import OperationResult
from ..models import (
    ShareGroupIn,
    TransferOwnershipBody,
    WorkspaceIn,
    WorkspaceMemberIn,
    WorkspaceMemberUpdate,
)

__all__ = ["WorkspacesResource"]


class WorkspacesResource:
    """Typed wrappers for the ``workspaces.*`` operations."""

    operation_ids: tuple[str, ...] = (
        "getWorkspaces",
        "postWorkspaces",
        "getWorkspacesByWorkspaceId",
        "getWorkspacesByWorkspaceIdMembers",
        "postWorkspacesByWorkspaceIdMembers",
        "patchWorkspacesByWorkspaceIdMembersByUserId",
        "deleteWorkspacesByWorkspaceIdMembersByUserId",
        "getWorkspacesByWorkspaceIdGroups",
        "postWorkspacesByWorkspaceIdGroups",
        "deleteWorkspacesByWorkspaceIdGroupsByGroupId",
        "getWorkspacesByWorkspaceIdInvitableUsers",
        "getWorkspacesByWorkspaceIdInvitableGroups",
        "postWorkspacesByWorkspaceIdTransfer",
        "getWorkspacesByWorkspaceIdMcpCatalog",
        "getWorkspacesByWorkspaceIdMcps",
        "getWorkspacesByWorkspaceIdAgents",
        "getWorkspacesByWorkspaceIdPolicies",
        "getWorkspacesByWorkspaceIdCacheStats",
        "getWorkspacesByWorkspaceIdAudit",
    )

    def __init__(self, execute: Callable[..., OperationResult]) -> None:
        self._execute = execute

    def list(self) -> OperationResult:
        """Every workspace the caller belongs to (``getWorkspaces``)."""
        return self._execute("getWorkspaces")

    def create(self, body: WorkspaceIn) -> OperationResult:
        """Create a workspace (``postWorkspaces``)."""
        return self._execute("postWorkspaces", body=body)

    def get(self, workspace_id: int) -> OperationResult:
        """One workspace (``getWorkspacesByWorkspaceId``)."""
        return self._execute(
            "getWorkspacesByWorkspaceId", path_params={"workspace_id": workspace_id}
        )

    def list_members(self, workspace_id: int) -> OperationResult:
        """Members of a workspace (``getWorkspacesByWorkspaceIdMembers``)."""
        return self._execute(
            "getWorkspacesByWorkspaceIdMembers", path_params={"workspace_id": workspace_id}
        )

    def add_member(self, workspace_id: int, body: WorkspaceMemberIn) -> OperationResult:
        """Add a member (``postWorkspacesByWorkspaceIdMembers``)."""
        return self._execute(
            "postWorkspacesByWorkspaceIdMembers",
            path_params={"workspace_id": workspace_id},
            body=body,
        )

    def update_member(
        self, workspace_id: int, user_id: int, body: WorkspaceMemberUpdate
    ) -> OperationResult:
        """Change a member's role (``patchWorkspacesByWorkspaceIdMembersByUserId``)."""
        return self._execute(
            "patchWorkspacesByWorkspaceIdMembersByUserId",
            path_params={"workspace_id": workspace_id, "user_id": user_id},
            body=body,
        )

    def remove_member(self, workspace_id: int, user_id: int) -> OperationResult:
        """Remove a member (``deleteWorkspacesByWorkspaceIdMembersByUserId``)."""
        return self._execute(
            "deleteWorkspacesByWorkspaceIdMembersByUserId",
            path_params={"workspace_id": workspace_id, "user_id": user_id},
        )

    def list_groups(self, workspace_id: int) -> OperationResult:
        """Groups shared with a workspace (``getWorkspacesByWorkspaceIdGroups``)."""
        return self._execute(
            "getWorkspacesByWorkspaceIdGroups", path_params={"workspace_id": workspace_id}
        )

    def share_group(self, workspace_id: int, body: ShareGroupIn) -> OperationResult:
        """Share a workspace with a group (``postWorkspacesByWorkspaceIdGroups``)."""
        return self._execute(
            "postWorkspacesByWorkspaceIdGroups",
            path_params={"workspace_id": workspace_id},
            body=body,
        )

    def unshare_group(self, workspace_id: int, group_id: int) -> OperationResult:
        """Remove a group share (``deleteWorkspacesByWorkspaceIdGroupsByGroupId``)."""
        return self._execute(
            "deleteWorkspacesByWorkspaceIdGroupsByGroupId",
            path_params={"workspace_id": workspace_id, "group_id": group_id},
        )

    def list_invitable_users(self, workspace_id: int) -> OperationResult:
        """Users who can still be invited (``getWorkspacesByWorkspaceIdInvitableUsers``)."""
        return self._execute(
            "getWorkspacesByWorkspaceIdInvitableUsers",
            path_params={"workspace_id": workspace_id},
        )

    def list_invitable_groups(self, workspace_id: int) -> OperationResult:
        """Groups that can still be invited (``getWorkspacesByWorkspaceIdInvitableGroups``)."""
        return self._execute(
            "getWorkspacesByWorkspaceIdInvitableGroups",
            path_params={"workspace_id": workspace_id},
        )

    def transfer_ownership(self, workspace_id: int, body: TransferOwnershipBody) -> OperationResult:
        """Transfer workspace ownership (``postWorkspacesByWorkspaceIdTransfer``)."""
        return self._execute(
            "postWorkspacesByWorkspaceIdTransfer",
            path_params={"workspace_id": workspace_id},
            body=body,
        )

    def list_mcp_catalog(self, workspace_id: int) -> OperationResult:
        """Catalog entries available to a workspace (``getWorkspacesByWorkspaceIdMcpCatalog``)."""
        return self._execute(
            "getWorkspacesByWorkspaceIdMcpCatalog",
            path_params={"workspace_id": workspace_id},
        )

    def list_mcps(self, workspace_id: int) -> OperationResult:
        """MCPs configured in a workspace (``getWorkspacesByWorkspaceIdMcps``)."""
        return self._execute(
            "getWorkspacesByWorkspaceIdMcps", path_params={"workspace_id": workspace_id}
        )

    def list_agents(self, workspace_id: int) -> OperationResult:
        """Agents of a workspace (``getWorkspacesByWorkspaceIdAgents``)."""
        return self._execute(
            "getWorkspacesByWorkspaceIdAgents", path_params={"workspace_id": workspace_id}
        )

    def list_policies(self, workspace_id: int) -> OperationResult:
        """Policies of a workspace (``getWorkspacesByWorkspaceIdPolicies``)."""
        return self._execute(
            "getWorkspacesByWorkspaceIdPolicies", path_params={"workspace_id": workspace_id}
        )

    def cache_stats(self, workspace_id: int) -> OperationResult:
        """Tool-cache statistics (``getWorkspacesByWorkspaceIdCacheStats``)."""
        return self._execute(
            "getWorkspacesByWorkspaceIdCacheStats", path_params={"workspace_id": workspace_id}
        )

    def query_audit(self, workspace_id: int, **filters: Any) -> OperationResult:
        """Audit rows of a workspace (``getWorkspacesByWorkspaceIdAudit``)."""
        return self._execute(
            "getWorkspacesByWorkspaceIdAudit",
            path_params={"workspace_id": workspace_id},
            query=filters,
        )
