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
from mcp_gateway.api.schemas.approvals import ApproveRequest, RejectRequest
from mcp_gateway.api.schemas.audit_log import AuditListResult, AuditQueryRequest, SpoolPendingMeta
from mcp_gateway.api.schemas.auth import (
    AdminUserOut,
    BootstrapIn,
    BootstrapStatusOut,
    LoginIn,
)
from mcp_gateway.api.schemas.config import (
    ConfigEntryOut,
    ConfigListOut,
    ConfigUpdateIn,
    ConfigUpdateOut,
    ConfigVisibility,
    ReloadOut,
    SecretUpdateIn,
)
from mcp_gateway.api.schemas.errors import ErrorEnvelope, FieldError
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
from mcp_gateway.api.schemas.settings import SettingIn, SettingOut
from mcp_gateway.api.schemas.setup import CompleteSetupIn, CompleteSetupOut, SetupStatusOut
from mcp_gateway.api.schemas.trusted_cas import TrustedCADetailOut, TrustedCAIn, TrustedCAOut
from mcp_gateway.api.schemas.user_agents import UserAgentIn
from mcp_gateway.api.schemas.user_workspaces import (
    InvitableUserOut,
    ShareGroupIn,
    TransferOwnershipBody,
)
from mcp_gateway.api.schemas.workspaces import WorkspaceIn, WorkspaceOut

__all__ = [
    "AdminUserOut",
    "ApproveRequest",
    "AuditListResult",
    "AuditQueryRequest",
    "SpoolPendingMeta",
    "AgentCreateOut",
    "AgentIn",
    "AgentOut",
    "AgentPermissionPreview",
    "AllowedIPIn",
    "AllowedIPOut",
    "BootstrapIn",
    "CompleteSetupIn",
    "CompleteSetupOut",
    "ConfigEntryOut",
    "ConfigListOut",
    "ConfigUpdateIn",
    "ConfigUpdateOut",
    "ConfigVisibility",
    "ErrorEnvelope",
    "FieldError",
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
    "RejectRequest",
    "ReloadOut",
    "SecretUpdateIn",
    "SettingIn",
    "SettingOut",
    "SetupStatusOut",
    "ShareGroupIn",
    "TransferOwnershipBody",
    "TrustedCAIn",
    "TrustedCADetailOut",
    "TrustedCAOut",
    "UserAgentIn",
    "InvitableUserOut",
    "WorkspaceIn",
    "WorkspaceOut",
]
