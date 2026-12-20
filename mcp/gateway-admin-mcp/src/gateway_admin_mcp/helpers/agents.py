"""Agent read tools: admin inventory, detail, tool preview, and my agents.

Agent writes (create/update/delete/key rotation) are not in the public token
contract - key rotation is credential minting - so they are not exposed.
"""

from __future__ import annotations

from typing import Any

from gateway_admin_mcp import runtime
from gateway_admin_mcp.allowlist import read_tool
from gateway_admin_mcp.helpers import _shared
from gateway_admin_mcp.results import ListResult
from gateway_admin_mcp.schema import AgentId, Limit, Page, WorkspaceId


@read_tool("admin_list_agents")
@runtime.gateway_errors
def admin_list_agents(workspace_id: WorkspaceId, page: Page = 1, limit: Limit = 50) -> ListResult:
    """List the agents in a workspace (admin view)."""
    return _shared.paged(
        "getAdminAgents",
        query={"workspace_id": workspace_id},
        page=page,
        limit=limit,
    )


@read_tool("admin_get_agent")
@runtime.gateway_errors
def admin_get_agent(agent_id: AgentId) -> dict[str, Any]:
    """Get one agent (admin view; keys stay masked by the API)."""
    return _shared.one("getAdminAgentsByAgentId", path_params={"agent_id": agent_id})


@read_tool("admin_preview_agent_tools")
@runtime.gateway_errors
def admin_preview_agent_tools(agent_id: AgentId) -> list[Any]:
    """Preview the tools an agent would see right now."""
    payload = _shared.call("getAdminAgentsByAgentIdTools", path_params={"agent_id": agent_id}).data
    value = _shared.to_json(payload)
    if not isinstance(value, list):
        raise ValueError("agent tools preview returned a non-list payload")
    return value


@read_tool("list_my_agents")
@runtime.gateway_errors
def list_my_agents(workspace_id: WorkspaceId, page: Page = 1, limit: Limit = 50) -> ListResult:
    """List the caller's agents in a workspace."""
    return _shared.paged(
        "getUserAgents",
        query={"workspace_id": workspace_id},
        page=page,
        limit=limit,
    )


@read_tool("get_my_agent")
@runtime.gateway_errors
def get_my_agent(agent_id: AgentId) -> dict[str, Any]:
    """Get one of the caller's agents."""
    return _shared.one("getUserAgentsByAgentId", path_params={"agent_id": agent_id})
