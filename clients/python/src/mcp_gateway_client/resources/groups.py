"""``groups`` resource."""

from __future__ import annotations

from collections.abc import Callable

from ..executor import OperationResult

__all__ = ["GroupsResource"]


class GroupsResource:
    """Typed wrappers for the read-only ``groups.*`` operations."""

    operation_ids: tuple[str, ...] = (
        "getAdminGroups",
        "getAdminGroupsByGroupId",
        "getAdminGroupsByGroupIdMembers",
    )

    def __init__(self, execute: Callable[..., OperationResult]) -> None:
        self._execute = execute

    def list(self) -> OperationResult:
        """Every group (``getAdminGroups``)."""
        return self._execute("getAdminGroups")

    def get(self, group_id: int) -> OperationResult:
        """One group (``getAdminGroupsByGroupId``)."""
        return self._execute("getAdminGroupsByGroupId", path_params={"group_id": group_id})

    def list_members(self, group_id: int) -> OperationResult:
        """Members of a group (``getAdminGroupsByGroupIdMembers``)."""
        return self._execute("getAdminGroupsByGroupIdMembers", path_params={"group_id": group_id})
