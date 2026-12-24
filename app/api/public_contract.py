"""Explicit allowlist for the versioned public API contract (hub ADR 0022).

The public programmatic contract is served under ``/api/v1`` and contains
only the operations listed here. Everything else -- the auth lifecycle
(login/logout/OIDC/bootstrap/setup), token management, settings/config and
secrets, user administration, HITL approvals, ad-hoc audit SQL, agent and
skill credential creation/rotation, MCP catalog administration (its read
models carry header/default values that may be literal credentials), MCP
configuration writes (env secrets, reconnect/pull-image), skill-source
credential writes, group identity mutations, public skill-catalog token
routes and the agent ``/mcp/{guid}`` data plane -- is deliberately excluded.

Operation IDs are stable public names pinned in ``contracts/operation-ids.json``:
the derivation below only seeds a new entry; a rename or removal fails the
contract check until the ratchet file is deliberately updated. New routes
must be added explicitly here (an allowlist never grows implicitly).
"""

from __future__ import annotations

PUBLIC_API_PREFIX = "/api/v1"
PUBLIC_SECURITY_SCHEME = "bearerAuth"

#: ``(METHOD, internal path template)`` for every public v1 operation.
#: Every entry must pass ``is_token_forbidden(method, path)`` in the exporter.
PUBLIC_OPERATIONS: tuple[tuple[str, str], ...] = (
    # Identity
    ("GET", "/api/me"),
    # Workspaces (user-scoped)
    ("GET", "/api/workspaces"),
    ("POST", "/api/workspaces"),
    ("GET", "/api/workspaces/{workspace_id}"),
    ("GET", "/api/workspaces/{workspace_id}/members"),
    ("POST", "/api/workspaces/{workspace_id}/members"),
    ("PATCH", "/api/workspaces/{workspace_id}/members/{user_id}"),
    ("DELETE", "/api/workspaces/{workspace_id}/members/{user_id}"),
    ("GET", "/api/workspaces/{workspace_id}/groups"),
    ("POST", "/api/workspaces/{workspace_id}/groups"),
    ("DELETE", "/api/workspaces/{workspace_id}/groups/{group_id}"),
    ("GET", "/api/workspaces/{workspace_id}/invitable-users"),
    ("GET", "/api/workspaces/{workspace_id}/invitable-groups"),
    ("POST", "/api/workspaces/{workspace_id}/transfer"),
    ("GET", "/api/workspaces/{workspace_id}/mcp-catalog"),
    ("GET", "/api/workspaces/{workspace_id}/mcps"),
    ("GET", "/api/workspaces/{workspace_id}/agents"),
    ("GET", "/api/workspaces/{workspace_id}/policies"),
    ("GET", "/api/workspaces/{workspace_id}/cache/stats"),
    ("GET", "/api/workspaces/{workspace_id}/audit"),
    # Workspaces (admin)
    ("GET", "/api/admin/workspaces"),
    ("POST", "/api/admin/workspaces"),
    ("GET", "/api/admin/workspaces/{workspace_id}"),
    ("PUT", "/api/admin/workspaces/{workspace_id}"),
    ("DELETE", "/api/admin/workspaces/{workspace_id}"),
    ("GET", "/api/admin/workspaces/{workspace_id}/members"),
    ("POST", "/api/admin/workspaces/{workspace_id}/members"),
    ("PATCH", "/api/admin/workspaces/{workspace_id}/members/{user_id}"),
    ("DELETE", "/api/admin/workspaces/{workspace_id}/members/{user_id}"),
    # Groups (reads; writes are identity mutations)
    ("GET", "/api/admin/groups"),
    ("GET", "/api/admin/groups/{group_id}"),
    ("GET", "/api/admin/groups/{group_id}/members"),
    # Configured MCPs (reads and read-only diagnostics; configuration writes
    # carry env secrets and the catalog carries header/default values)
    ("GET", "/api/admin/mcps"),
    ("GET", "/api/admin/mcps/{mcp_id}"),
    ("GET", "/api/admin/mcps/{mcp_id}/events"),
    ("POST", "/api/admin/mcps/{mcp_id}/preflight"),
    ("POST", "/api/admin/mcps/{mcp_id}/test"),
    # Agents (reads only; creation returns an mcpk_ key)
    ("GET", "/api/admin/agents"),
    ("GET", "/api/admin/agents/{agent_id}"),
    ("GET", "/api/admin/agents/{agent_id}/tools"),
    ("GET", "/api/user/agents"),
    ("GET", "/api/user/agents/{agent_id}"),
    # Policies
    ("GET", "/api/admin/policies"),
    ("POST", "/api/admin/policies"),
    ("GET", "/api/admin/policies/{policy_id}"),
    ("PUT", "/api/admin/policies/{policy_id}"),
    ("DELETE", "/api/admin/policies/{policy_id}"),
    ("PUT", "/api/admin/policies/{policy_id}/permissions"),
    # Cache
    ("GET", "/api/admin/cache"),
    ("DELETE", "/api/admin/cache"),
    # Skills and skill sources (reads only; catalog mutations reveal tokens
    # and source writes accept credentials)
    ("GET", "/api/admin/skills"),
    ("GET", "/api/admin/skills/{entry_id}"),
    ("GET", "/api/admin/skills/sources"),
    ("GET", "/api/admin/skills/sources/{source_id}"),
    ("GET", "/api/admin/skills/sources/{source_id}/revisions"),
    # Audit reads (never the ad-hoc SQL query)
    ("GET", "/api/admin/audit"),
    ("GET", "/api/admin/audit/columns"),
)


def _pascal(value: str) -> str:
    return "".join(part.capitalize() for part in value.replace("-", "_").split("_") if part)


def derive_operation_id(method: str, path: str) -> str:
    """Seed a stable public operation ID (pinned afterwards by the ratchet)."""
    suffix = path.removeprefix("/api")
    parts: list[str] = []
    for segment in suffix.split("/"):
        if not segment:
            continue
        if segment.startswith("{") and segment.endswith("}"):
            parts.append("By" + _pascal(segment[1:-1]))
        else:
            parts.append(_pascal(segment))
    return method.lower() + "".join(parts)


def public_path(internal_path: str) -> str:
    """The versioned public path for an internal ``/api`` path template."""
    return PUBLIC_API_PREFIX + internal_path.removeprefix("/api")
