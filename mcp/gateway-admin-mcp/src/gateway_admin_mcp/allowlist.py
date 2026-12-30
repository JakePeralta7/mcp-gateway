"""The admin MCP's curated tool allowlist and the forbidden families.

Every tool is declared here exactly once, with the public mcp-gateway operation
it wraps. Registration helpers look the spec up by name, so a tool cannot exist
without an allowlist entry (and the tests prove the allowlist and the registered
surface are equal). Operations are only ever taken from the committed public
contract ``contracts/openapi-v1.json`` (57 operations); the MCP never invents an
endpoint.

Security posture (hub ADRs 0022, 0027, 0033 and 0042):

* This is a separate external stdio server. Admin tools are never added to the
  agent data-plane endpoint ``/mcp/{agent_guid}``, and no catalog entry is added:
  a cataloged admin MCP would let an agent reconfigure the gateway, which is a
  separate, explicit, high-privilege operator decision.
* Forbidden families are never reachable: token management, login/logout/OIDC,
  bootstrap/setup, config/settings/secrets, user administration, approvals,
  ad-hoc audit SQL, MCP catalog administration, credential minting/rotation.
* Writes are limited to the resource mutations the public contract exposes
  (policies, workspaces and workspace membership). MCP, agent, group and skill
  mutations are not in the public token contract, so the MCP cannot offer them.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from mcp.types import ToolAnnotations

from . import runtime

__all__ = [
    "ALLOWED_OPERATION_IDS",
    "EXCLUDED_OPERATIONS",
    "FORBIDDEN_PATH_PREFIXES",
    "FORBIDDEN_PATH_SUFFIXES",
    "FORBIDDEN_WRITE_PREFIXES",
    "Access",
    "ToolSpec",
    "READ_SPECS",
    "TOOL_SPECS",
    "WRITE_SPECS",
    "read_tool",
    "spec_for",
    "write_tool",
]


class Access(StrEnum):
    """Whether a tool reads or mutates gateway state."""

    READ = "read"
    WRITE = "write"


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """One allowlisted MCP tool and the public operation it wraps."""

    name: str
    operation_id: str
    resource: str
    access: Access
    destructive: bool = False

    @property
    def annotations(self) -> ToolAnnotations:
        if self.access is Access.READ:
            return runtime.READ_ONLY
        return runtime.WRITE_DESTRUCTIVE if self.destructive else runtime.WRITE_SAFE


TOOL_SPECS: tuple[ToolSpec, ...] = (
    # --- identity and workspaces (caller-visible) -------------------------
    ToolSpec("gateway_identity", "getMe", "identity", Access.READ),
    ToolSpec("list_workspaces", "getWorkspaces", "workspaces", Access.READ),
    ToolSpec("get_workspace", "getWorkspacesByWorkspaceId", "workspaces", Access.READ),
    ToolSpec(
        "list_workspace_agents", "getWorkspacesByWorkspaceIdAgents", "workspaces", Access.READ
    ),
    ToolSpec("list_workspace_audit", "getWorkspacesByWorkspaceIdAudit", "workspaces", Access.READ),
    ToolSpec(
        "get_workspace_cache_stats",
        "getWorkspacesByWorkspaceIdCacheStats",
        "workspaces",
        Access.READ,
    ),
    ToolSpec(
        "list_workspace_groups", "getWorkspacesByWorkspaceIdGroups", "workspaces", Access.READ
    ),
    ToolSpec(
        "list_workspace_invitable_groups",
        "getWorkspacesByWorkspaceIdInvitableGroups",
        "workspaces",
        Access.READ,
    ),
    ToolSpec(
        "list_workspace_invitable_users",
        "getWorkspacesByWorkspaceIdInvitableUsers",
        "workspaces",
        Access.READ,
    ),
    ToolSpec(
        "list_workspace_catalog", "getWorkspacesByWorkspaceIdMcpCatalog", "workspaces", Access.READ
    ),
    ToolSpec("list_workspace_mcps", "getWorkspacesByWorkspaceIdMcps", "workspaces", Access.READ),
    ToolSpec(
        "list_workspace_members", "getWorkspacesByWorkspaceIdMembers", "workspaces", Access.READ
    ),
    ToolSpec(
        "list_workspace_policies", "getWorkspacesByWorkspaceIdPolicies", "workspaces", Access.READ
    ),
    # --- admin workspaces -------------------------------------------------
    ToolSpec("admin_list_workspaces", "getAdminWorkspaces", "admin_workspaces", Access.READ),
    ToolSpec(
        "admin_get_workspace", "getAdminWorkspacesByWorkspaceId", "admin_workspaces", Access.READ
    ),
    ToolSpec(
        "admin_list_workspace_members",
        "getAdminWorkspacesByWorkspaceIdMembers",
        "admin_workspaces",
        Access.READ,
    ),
    # --- MCPs -------------------------------------------------------------
    ToolSpec("admin_list_mcps", "getAdminMcps", "mcps", Access.READ),
    ToolSpec("admin_get_mcp", "getAdminMcpsByMcpId", "mcps", Access.READ),
    ToolSpec("admin_list_mcp_events", "getAdminMcpsByMcpIdEvents", "mcps", Access.READ),
    ToolSpec("admin_preflight_mcp", "postAdminMcpsByMcpIdPreflight", "mcps", Access.READ),
    ToolSpec("admin_test_mcp", "postAdminMcpsByMcpIdTest", "mcps", Access.READ),
    # --- agents -----------------------------------------------------------
    ToolSpec("admin_list_agents", "getAdminAgents", "agents", Access.READ),
    ToolSpec("admin_get_agent", "getAdminAgentsByAgentId", "agents", Access.READ),
    ToolSpec("admin_preview_agent_tools", "getAdminAgentsByAgentIdTools", "agents", Access.READ),
    ToolSpec("list_my_agents", "getUserAgents", "agents", Access.READ),
    ToolSpec("get_my_agent", "getUserAgentsByAgentId", "agents", Access.READ),
    # --- policies and groups ---------------------------------------------
    ToolSpec("admin_list_policies", "getAdminPolicies", "policies", Access.READ),
    ToolSpec("admin_get_policy", "getAdminPoliciesByPolicyId", "policies", Access.READ),
    ToolSpec("admin_list_groups", "getAdminGroups", "groups", Access.READ),
    ToolSpec("admin_get_group", "getAdminGroupsByGroupId", "groups", Access.READ),
    ToolSpec("admin_list_group_members", "getAdminGroupsByGroupIdMembers", "groups", Access.READ),
    # --- skills -----------------------------------------------------------
    ToolSpec("admin_list_skill_catalogs", "getAdminSkills", "skills", Access.READ),
    ToolSpec("admin_list_skill_sources", "getAdminSkillsSources", "skills", Access.READ),
    ToolSpec("admin_get_skill_source", "getAdminSkillsSourcesBySourceId", "skills", Access.READ),
    ToolSpec(
        "admin_list_skill_source_revisions",
        "getAdminSkillsSourcesBySourceIdRevisions",
        "skills",
        Access.READ,
    ),
    ToolSpec("admin_get_skill_entry", "getAdminSkillsByEntryId", "skills", Access.READ),
    # --- audit and cache --------------------------------------------------
    ToolSpec("admin_list_audit", "getAdminAudit", "audit", Access.READ),
    ToolSpec("admin_audit_columns", "getAdminAuditColumns", "audit", Access.READ),
    ToolSpec("admin_cache_stats", "getAdminCache", "cache", Access.READ),
    # --- writes: caller workspaces ----------------------------------------
    ToolSpec("create_workspace", "postWorkspaces", "workspaces", Access.WRITE),
    ToolSpec(
        "share_workspace_group", "postWorkspacesByWorkspaceIdGroups", "workspaces", Access.WRITE
    ),
    ToolSpec(
        "unshare_workspace_group",
        "deleteWorkspacesByWorkspaceIdGroupsByGroupId",
        "workspaces",
        Access.WRITE,
        destructive=True,
    ),
    ToolSpec(
        "add_workspace_member", "postWorkspacesByWorkspaceIdMembers", "workspaces", Access.WRITE
    ),
    ToolSpec(
        "update_workspace_member",
        "patchWorkspacesByWorkspaceIdMembersByUserId",
        "workspaces",
        Access.WRITE,
    ),
    ToolSpec(
        "remove_workspace_member",
        "deleteWorkspacesByWorkspaceIdMembersByUserId",
        "workspaces",
        Access.WRITE,
        destructive=True,
    ),
    ToolSpec(
        "transfer_workspace_ownership",
        "postWorkspacesByWorkspaceIdTransfer",
        "workspaces",
        Access.WRITE,
        destructive=True,
    ),
    # --- writes: admin workspaces ----------------------------------------
    ToolSpec("admin_create_workspace", "postAdminWorkspaces", "admin_workspaces", Access.WRITE),
    ToolSpec(
        "admin_update_workspace",
        "putAdminWorkspacesByWorkspaceId",
        "admin_workspaces",
        Access.WRITE,
    ),
    ToolSpec(
        "admin_delete_workspace",
        "deleteAdminWorkspacesByWorkspaceId",
        "admin_workspaces",
        Access.WRITE,
        destructive=True,
    ),
    ToolSpec(
        "admin_add_workspace_member",
        "postAdminWorkspacesByWorkspaceIdMembers",
        "admin_workspaces",
        Access.WRITE,
    ),
    ToolSpec(
        "admin_update_workspace_member",
        "patchAdminWorkspacesByWorkspaceIdMembersByUserId",
        "admin_workspaces",
        Access.WRITE,
    ),
    ToolSpec(
        "admin_remove_workspace_member",
        "deleteAdminWorkspacesByWorkspaceIdMembersByUserId",
        "admin_workspaces",
        Access.WRITE,
        destructive=True,
    ),
    # --- writes: policies -------------------------------------------------
    ToolSpec("admin_create_policy", "postAdminPolicies", "policies", Access.WRITE),
    ToolSpec("admin_update_policy", "putAdminPoliciesByPolicyId", "policies", Access.WRITE),
    ToolSpec(
        "admin_update_policy_permissions",
        "putAdminPoliciesByPolicyIdPermissions",
        "policies",
        Access.WRITE,
    ),
    ToolSpec(
        "admin_delete_policy",
        "deleteAdminPoliciesByPolicyId",
        "policies",
        Access.WRITE,
        destructive=True,
    ),
)

READ_SPECS: tuple[ToolSpec, ...] = tuple(spec for spec in TOOL_SPECS if spec.access is Access.READ)
WRITE_SPECS: tuple[ToolSpec, ...] = tuple(
    spec for spec in TOOL_SPECS if spec.access is Access.WRITE
)

ALLOWED_OPERATION_IDS: frozenset[str] = frozenset(spec.operation_id for spec in TOOL_SPECS)

#: Public operations deliberately not exposed as tools, with the reason.
EXCLUDED_OPERATIONS: dict[str, str] = {
    "deleteAdminCache": (
        "gateway-wide cache flush is an operational action with cross-tenant impact,"
        " not a resource mutation; cache statistics are exposed read-only"
    ),
}

#: Path prefixes (relative to /api/v1) no tool may ever reach. Mirrors hub ADR
#: 0022's shared minimum forbidden families and the mcp-gateway token matrix
#: in hub ADR 0033.
FORBIDDEN_PATH_PREFIXES: tuple[str, ...] = (
    "/auth",
    "/setup",
    "/approvals",
    "/admin/approvals",
    "/admin/bootstrap",
    "/admin/config",
    "/admin/secrets",
    "/admin/settings",
    "/admin/users",
    "/admin/mcp-catalog",
    "/admin/mcps/catalog",
    "/mcp",
    "/oauth",
)

#: Path suffixes that mint or rotate credentials.
FORBIDDEN_PATH_SUFFIXES: tuple[str, ...] = (
    "/rotate-key",
    "/rotate-token",
    "/rotate-credential",
)

#: Prefixes where unsafe methods are refused for tokens (so no write tool may
#: target them). Reads on several of these remain allowed.
FORBIDDEN_WRITE_PREFIXES: tuple[str, ...] = (
    "/admin/agents",
    "/admin/audit",
    "/admin/groups",
    "/admin/mcps",
    "/admin/skills",
    "/user/agents",
)

_SPECS_BY_NAME: dict[str, ToolSpec] = {spec.name: spec for spec in TOOL_SPECS}


def spec_for(name: str) -> ToolSpec:
    """Return the allowlist spec for ``name`` or fail closed."""
    try:
        return _SPECS_BY_NAME[name]
    except KeyError:
        raise RuntimeError(f"tool {name!r} has no allowlist entry") from None


def read_tool(name: str):
    """Register a read tool; the spec must be a READ entry."""
    spec = spec_for(name)
    if spec.access is not Access.READ:
        raise RuntimeError(f"tool {name!r} is a write and must register in register_writes()")
    return runtime.mcp.tool(name=spec.name, annotations=spec.annotations)


def write_tool(name: str):
    """Register a write tool; only reachable from register_writes()."""
    spec = spec_for(name)
    if spec.access is not Access.WRITE:
        raise RuntimeError(f"tool {name!r} is a read and must register at import time")
    runtime.ensure_writes_allowed()
    return runtime.mcp.tool(name=spec.name, annotations=spec.annotations)
