"""``admin_workspaces`` resource."""

from __future__ import annotations

from collections.abc import Callable

from ..executor import OperationResult
from ..models import WorkspaceIn, WorkspaceMemberIn, WorkspaceMemberUpdate

__all__ = ["AdminWorkspacesResource"]


class AdminWorkspacesResource:
    """Typed wrappers for the ``admin_workspaces.*`` operations."""

    operation_ids: tuple[str, ...] = (
        "getAdminWorkspaces",
        "postAdminWorkspaces",
        "getAdminWorkspacesByWorkspaceId",
        "putAdminWorkspacesByWorkspaceId",
        "deleteAdminWorkspacesByWorkspaceId",
        "getAdminWorkspacesByWorkspaceIdMembers",
        "postAdminWorkspacesByWorkspaceIdMembers",
        "patchAdminWorkspacesByWorkspaceIdMembersByUserId",
        "deleteAdminWorkspacesByWorkspaceIdMembersByUserId",
    )

    def __init__(self, execute: Callable[..., OperationResult]) -> None:
        self._execute = execute

    def list(self) -> OperationResult:
        """Every workspace (admin view, ``getAdminWorkspaces``)."""
        return self._execute("getAdminWorkspaces")

    def create(self, body: WorkspaceIn) -> OperationResult:
        """Create a workspace (``postAdminWorkspaces``)."""
        return self._execute("postAdminWorkspaces", body=body)

    def get(self, workspace_id: int) -> OperationResult:
        """One workspace (``getAdminWorkspacesByWorkspaceId``)."""
        return self._execute(
            "getAdminWorkspacesByWorkspaceId", path_params={"workspace_id": workspace_id}
        )

    def update(self, workspace_id: int, body: WorkspaceIn) -> OperationResult:
        """Replace a workspace (``putAdminWorkspacesByWorkspaceId``)."""
        return self._execute(
            "putAdminWorkspacesByWorkspaceId",
            path_params={"workspace_id": workspace_id},
            body=body,
        )

    def delete(self, workspace_id: int) -> OperationResult:
        """Delete a workspace (``deleteAdminWorkspacesByWorkspaceId``)."""
        return self._execute(
            "deleteAdminWorkspacesByWorkspaceId", path_params={"workspace_id": workspace_id}
        )

    def list_members(self, workspace_id: int) -> OperationResult:
        """Members of a workspace (``getAdminWorkspacesByWorkspaceIdMembers``)."""
        return self._execute(
            "getAdminWorkspacesByWorkspaceIdMembers",
            path_params={"workspace_id": workspace_id},
        )

    def add_member(self, workspace_id: int, body: WorkspaceMemberIn) -> OperationResult:
        """Add a member (``postAdminWorkspacesByWorkspaceIdMembers``)."""
        return self._execute(
            "postAdminWorkspacesByWorkspaceIdMembers",
            path_params={"workspace_id": workspace_id},
            body=body,
        )

    def update_member(
        self, workspace_id: int, user_id: int, body: WorkspaceMemberUpdate
    ) -> OperationResult:
        """Change a member's role (``patchAdminWorkspacesByWorkspaceIdMembersByUserId``)."""
        return self._execute(
            "patchAdminWorkspacesByWorkspaceIdMembersByUserId",
            path_params={"workspace_id": workspace_id, "user_id": user_id},
            body=body,
        )

    def remove_member(self, workspace_id: int, user_id: int) -> OperationResult:
        """Remove a member (``deleteAdminWorkspacesByWorkspaceIdMembersByUserId``)."""
        return self._execute(
            "deleteAdminWorkspacesByWorkspaceIdMembersByUserId",
            path_params={"workspace_id": workspace_id, "user_id": user_id},
        )
