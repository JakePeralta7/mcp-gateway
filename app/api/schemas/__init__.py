"""Pydantic request/response schemas for the admin API, grouped by resource.

Submodule re-exports keep ``from app.api.schemas import X`` working for
any code that has not been migrated to the per-resource submodules.
"""

from app.api.schemas.agents import (
    AgentCreateOut,
    AgentIn,
    AgentOut,
    AgentPermissionPreview,
)
from app.api.schemas.approvals import ApproveRequest, RejectRequest
from app.api.schemas.audit_log import AuditListResult, AuditQueryRequest, SpoolPendingMeta
from app.api.schemas.auth import (
    AdminUserOut,
    BootstrapIn,
    BootstrapStatusOut,
    LoginIn,
)
from app.api.schemas.config import (
    ConfigEntryOut,
    ConfigListOut,
    ConfigUpdateIn,
    ConfigUpdateOut,
    ConfigVisibility,
    ReloadOut,
    SecretUpdateIn,
)
from app.api.schemas.errors import ErrorEnvelope, FieldError
from app.api.schemas.mcps import (
    McpCatalogEntryOut,
    McpConnectionEventOut,
    McpDiagnosticOut,
    McpIn,
    McpOut,
    McpPreflightOut,
    McpTestOut,
)
from app.api.schemas.policies import (
    AllowedIPIn,
    AllowedIPOut,
    PolicyAgentOut,
    PolicyIn,
    PolicyOut,
    PolicyPermissionIn,
    PolicyPermissionOut,
)
from app.api.schemas.settings import SettingIn, SettingOut
from app.api.schemas.setup import CompleteSetupIn, CompleteSetupOut, SetupStatusOut
from app.api.schemas.trusted_cas import TrustedCADetailOut, TrustedCAIn, TrustedCAOut
from app.api.schemas.user_agents import UserAgentIn
from app.api.schemas.user_workspaces import (
    InvitableUserOut,
    ShareGroupIn,
    TransferOwnershipBody,
)
from app.api.schemas.workspaces import WorkspaceIn, WorkspaceOut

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
