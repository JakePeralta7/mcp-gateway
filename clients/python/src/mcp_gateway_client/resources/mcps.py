"""``mcps`` resource."""

from __future__ import annotations

from collections.abc import Callable

from ..executor import OperationResult

__all__ = ["McpsResource"]


class McpsResource:
    """Typed wrappers for the ``mcps.*`` operations."""

    operation_ids: tuple[str, ...] = (
        "getAdminMcps",
        "getAdminMcpsByMcpId",
        "getAdminMcpsByMcpIdEvents",
        "postAdminMcpsByMcpIdPreflight",
        "postAdminMcpsByMcpIdTest",
    )

    def __init__(self, execute: Callable[..., OperationResult]) -> None:
        self._execute = execute

    def list(self, workspace_id: int) -> OperationResult:
        """MCPs configured in a workspace (``getAdminMcps``)."""
        return self._execute("getAdminMcps", query={"workspace_id": workspace_id})

    def get(self, mcp_id: int) -> OperationResult:
        """One configured MCP (``getAdminMcpsByMcpId``)."""
        return self._execute("getAdminMcpsByMcpId", path_params={"mcp_id": mcp_id})

    def list_events(self, mcp_id: int, *, limit: int | None = None) -> OperationResult:
        """Connection events of an MCP (``getAdminMcpsByMcpIdEvents``)."""
        return self._execute(
            "getAdminMcpsByMcpIdEvents",
            path_params={"mcp_id": mcp_id},
            query={"limit": limit},
        )

    def preflight(self, mcp_id: int) -> OperationResult:
        """Read-only preflight diagnostic (``postAdminMcpsByMcpIdPreflight``)."""
        return self._execute("postAdminMcpsByMcpIdPreflight", path_params={"mcp_id": mcp_id})

    def test(self, mcp_id: int) -> OperationResult:
        """Read-only connection test (``postAdminMcpsByMcpIdTest``)."""
        return self._execute("postAdminMcpsByMcpIdTest", path_params={"mcp_id": mcp_id})
