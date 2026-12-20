"""``cache`` resource."""

from __future__ import annotations

from collections.abc import Callable

from ..executor import OperationResult

__all__ = ["CacheResource"]


class CacheResource:
    """Typed wrappers for the ``cache.*`` operations."""

    operation_ids: tuple[str, ...] = ("getAdminCache", "deleteAdminCache")

    def __init__(self, execute: Callable[..., OperationResult]) -> None:
        self._execute = execute

    def stats(self, workspace_id: int) -> OperationResult:
        """Tool-cache statistics (``getAdminCache``)."""
        return self._execute("getAdminCache", query={"workspace_id": workspace_id})

    def clear(self, workspace_id: int) -> OperationResult:
        """Flush the tool cache of a workspace (``deleteAdminCache``)."""
        return self._execute("deleteAdminCache", query={"workspace_id": workspace_id})
