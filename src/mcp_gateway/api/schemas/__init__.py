"""Pydantic request/response schemas for the admin API, grouped by resource.

Submodule re-exports keep ``from mcp_gateway.api.schemas import X`` working for
any code that has not been migrated to the per-resource submodules.
"""

from mcp_gateway.api.schemas.agents import (
    AgentCreateOut,
    AgentIn,
    AgentOut,
    AgentPermissionPreview,
)
from mcp_gateway.api.schemas.auth import (
    AdminUserOut,
    BootstrapIn,
    BootstrapStatusOut,
    LoginIn,
)
from mcp_gateway.api.schemas.mcps import (
    McpCatalogEntryOut,
    McpConnectionEventOut,
    McpDiagnosticOut,
    McpIn,
    McpOut,
    McpPreflightOut,
    McpTestOut,
)
from mcp_gateway.api.schemas.policies import (
    AllowedIPIn,
    AllowedIPOut,
    PolicyAgentOut,
    PolicyIn,
    PolicyOut,
    PolicyPermissionIn,
    PolicyPermissionOut,
)
from mcp_gateway.api.schemas.workspaces import WorkspaceIn, WorkspaceOut

__all__ = [
    "AdminUserOut",
    "AgentCreateOut",
    "AgentIn",
    "AgentOut",
    "AgentPermissionPreview",
    "AllowedIPIn",
    "AllowedIPOut",
    "BootstrapIn",
    "BootstrapStatusOut",
    "LoginIn",
    "McpCatalogEntryOut",
    "McpConnectionEventOut",
    "McpDiagnosticOut",
    "McpIn",
    "McpOut",
    "McpPreflightOut",
    "McpTestOut",
    "PolicyAgentOut",
    "PolicyIn",
    "PolicyOut",
    "PolicyPermissionIn",
    "PolicyPermissionOut",
    "WorkspaceIn",
    "WorkspaceOut",
]
