"""``agents`` resource."""

from __future__ import annotations

from collections.abc import Callable

from ..executor import OperationResult

__all__ = ["AgentsResource"]


class AgentsResource:
    """Typed wrappers for the read-only ``agents.*`` operations."""

    operation_ids: tuple[str, ...] = (
        "getAdminAgents",
        "getAdminAgentsByAgentId",
        "getAdminAgentsByAgentIdTools",
        "getUserAgents",
        "getUserAgentsByAgentId",
    )

    def __init__(self, execute: Callable[..., OperationResult]) -> None:
        self._execute = execute

    def admin_list(self, workspace_id: int) -> OperationResult:
        """Agents of a workspace, admin view (``getAdminAgents``)."""
        return self._execute("getAdminAgents", query={"workspace_id": workspace_id})

    def admin_get(self, agent_id: int) -> OperationResult:
        """One agent, admin view (``getAdminAgentsByAgentId``)."""
        return self._execute("getAdminAgentsByAgentId", path_params={"agent_id": agent_id})

    def admin_tools(self, agent_id: int) -> OperationResult:
        """The agent's effective tool permissions (``getAdminAgentsByAgentIdTools``)."""
        return self._execute("getAdminAgentsByAgentIdTools", path_params={"agent_id": agent_id})

    def list(self, workspace_id: int) -> OperationResult:
        """The caller's agents in a workspace (``getUserAgents``)."""
        return self._execute("getUserAgents", query={"workspace_id": workspace_id})

    def get(self, agent_id: int) -> OperationResult:
        """One of the caller's agents (``getUserAgentsByAgentId``)."""
        return self._execute("getUserAgentsByAgentId", path_params={"agent_id": agent_id})
