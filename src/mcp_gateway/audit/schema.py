"""Canonical audit event schema.

One physical ClickHouse table (``audit_logs``), per-dataset logical schemas.
``DATASETS`` is the single source of truth for how an ``operation`` maps onto
the discovery envelope (dataset / category / action / object) and
``normalize_event`` promotes the well-known legacy ``details`` keys out of the
JSON tail.

Naming follows the shape shared by OCSF, ECS and Splunk CIM: who (``actor_*``),
what (``action`` / ``operation``), on what (``object_*``), with what result
(``status`` / ``severity``), plus a small dataset-specific payload.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

# ``details`` payloads are capped so a misbehaving caller cannot bloat a row.
MAX_DETAILS_BYTES = 100_000


@dataclass(frozen=True)
class EventSpec:
    """Logical dataset a single operation belongs to."""

    dataset: str
    category: str
    action: str
    object_type: str


DATASETS: dict[str, EventSpec] = {
    # Tool execution
    "tool_call": EventSpec("tool_activity", "tool", "call", "tool"),
    "tool_call_denied": EventSpec("tool_activity", "tool", "deny", "tool"),
    "tool_call_unavailable": EventSpec("tool_activity", "tool", "unavailable", "tool"),
    # Authentication
    "admin_login": EventSpec("authentication", "authentication", "login", "admin_user"),
    "admin_login_failed": EventSpec("authentication", "authentication", "login", "admin_user"),
    "admin_logout": EventSpec("authentication", "authentication", "logout", "admin_user"),
    "admin_bootstrapped": EventSpec(
        "authentication", "authentication", "bootstrap", "admin_user"
    ),
    "user_login": EventSpec("authentication", "authentication", "login", "user"),
    "user_login_failed": EventSpec("authentication", "authentication", "login", "user"),
    "user_logout": EventSpec("authentication", "authentication", "logout", "user"),
    "user_updated": EventSpec("user_change", "iam", "update", "user"),
    "user_deleted": EventSpec("user_change", "iam", "delete", "user"),
    # Groups / teams
    "group_created": EventSpec("group_change", "iam", "create", "group"),
    "group_updated": EventSpec("group_change", "iam", "update", "group"),
    "group_deleted": EventSpec("group_change", "iam", "delete", "group"),
    "group_member_added": EventSpec("group_change", "iam", "add_member", "group"),
    "group_member_updated": EventSpec("group_change", "iam", "update_member", "group"),
    "group_member_removed": EventSpec("group_change", "iam", "remove_member", "group"),
    # Agent lifecycle + credentials
    "agent_created": EventSpec("agent_change", "iam", "create", "agent"),
    "agent_updated": EventSpec("agent_change", "iam", "update", "agent"),
    "agent_deleted": EventSpec("agent_change", "iam", "delete", "agent"),
    "agent_key_rotated": EventSpec("agent_change", "iam", "rotate_key", "agent"),
    # Authorization policies
    "policy_created": EventSpec("policy_change", "iam", "create", "policy"),
    "policy_updated": EventSpec("policy_change", "iam", "update", "policy"),
    "policy_permissions_updated": EventSpec("policy_change", "iam", "update_permissions", "policy"),
    "policy_deleted": EventSpec("policy_change", "iam", "delete", "policy"),
    # Workspaces
    "workspace_created": EventSpec("workspace_change", "configuration", "create", "workspace"),
    "workspace_updated": EventSpec("workspace_change", "configuration", "update", "workspace"),
    "workspace_deleted": EventSpec("workspace_change", "configuration", "delete", "workspace"),
    "workspace_member_added": EventSpec(
        "workspace_change", "configuration", "add_member", "workspace"
    ),
    "workspace_member_updated": EventSpec(
        "workspace_change", "configuration", "update_member", "workspace"
    ),
    "workspace_member_removed": EventSpec(
        "workspace_change", "configuration", "remove_member", "workspace"
    ),
    "workspace_group_shared": EventSpec(
        "workspace_change", "configuration", "share_group", "workspace"
    ),
    "workspace_group_unshared": EventSpec(
        "workspace_change", "configuration", "unshare_group", "workspace"
    ),
    "workspace_ownership_transferred": EventSpec(
        "workspace_change", "configuration", "transfer_ownership", "workspace"
    ),
    # MCP definitions
    "mcp_created": EventSpec("mcp_change", "configuration", "create", "mcp"),
    "mcp_updated": EventSpec("mcp_change", "configuration", "update", "mcp"),
    "mcp_deleted": EventSpec("mcp_change", "configuration", "delete", "mcp"),
    "catalog_entry_created": EventSpec(
        "configuration_change", "configuration", "create", "catalog_entry"
    ),
    "catalog_entry_updated": EventSpec(
        "configuration_change", "configuration", "update", "catalog_entry"
    ),
    "catalog_entry_deleted": EventSpec(
        "configuration_change", "configuration", "delete", "catalog_entry"
    ),
    # MCP runtime / diagnostics
    "mcp_preflight": EventSpec("mcp_operation", "operations", "preflight", "mcp"),
    "mcp_tested": EventSpec("mcp_operation", "operations", "test", "mcp"),
    "mcp_reconnected": EventSpec("mcp_operation", "operations", "reconnect", "mcp"),
    "mcp_image_pulled": EventSpec("mcp_operation", "operations", "pull_image", "mcp"),
    # Manager-internal lifecycle events (Postgres today; mapped for future use)
    "connect": EventSpec("mcp_operation", "operations", "connect", "mcp"),
    "test": EventSpec("mcp_operation", "operations", "test", "mcp"),
    "preflight": EventSpec("mcp_operation", "operations", "preflight", "mcp"),
    # Human-in-the-loop approvals
    "tool_approval_requested": EventSpec("approval_decision", "approval", "request", "approval"),
    "tool_approval_approved": EventSpec("approval_decision", "approval", "approve", "approval"),
    "tool_approval_rejected": EventSpec("approval_decision", "approval", "reject", "approval"),
    # Cache + configuration
    "cache_flushed": EventSpec("cache_operation", "cache", "flush", "cache"),
    "setting_updated": EventSpec("configuration_change", "configuration", "update", "setting"),
    "config_updated": EventSpec("configuration_change", "configuration", "update", "config"),
    "config_secret_rotated": EventSpec(
        "configuration_change", "configuration", "rotate", "secret"
    ),
    "config_reloaded": EventSpec("configuration_change", "configuration", "reload", "config"),
    "setup_completed": EventSpec("configuration_change", "configuration", "complete", "setup"),
    "trusted_ca_created": EventSpec(
        "configuration_change", "configuration", "create", "trusted_ca"
    ),
    "trusted_ca_deleted": EventSpec(
        "configuration_change", "configuration", "delete", "trusted_ca"
    ),
}


def spec_for(operation: str) -> EventSpec:
    """Look up the dataset for an operation; unknown ops stay queryable."""
    return DATASETS.get(
        operation, EventSpec("unknown", "unknown", operation or "unknown", "unknown")
    )


def severity_for(status: str) -> str:
    """Map the outcome status onto a normalized severity."""
    if status == "error":
        return "error"
    if status in ("denied", "invalid"):
        return "warning"
    return "info"


def _flatten_diagnostic(det: dict[str, Any]) -> None:
    """Promote the nested ``diagnostic`` object from MCP test/preflight events."""
    diag = det.pop("diagnostic", None)
    if not isinstance(diag, dict):
        return
    if diag.get("phase") is not None:
        det.setdefault("phase", diag["phase"])
    if diag.get("code") is not None:
        det.setdefault("diagnostic_code", diag["code"])
    if diag.get("message") is not None:
        det.setdefault("diagnostic_message", diag["message"])


def _canonical_details(operation: str, det: dict[str, Any]) -> None:
    """Rewrite legacy ``details`` keys into their canonical dataset names."""
    # One spelling for the tool name.
    if "tool_name" in det:
        det.setdefault("tool", det.pop("tool_name"))

    # Arguments: if full arguments were explicitly enabled (arguments key present),
    # keep them; otherwise only keep keys + hash.
    full_args = det.pop("arguments", None)
    if full_args is not None:
        # User explicitly enabled full argument logging
        if isinstance(full_args, dict):
            det["arguments"] = full_args
    else:
        # Default behavior: never keep values, only the names + hash.
        raw_args = det.pop("args", None)
        if raw_args is not None and "arg_keys" not in det:
            if isinstance(raw_args, dict):
                det["arg_keys"] = sorted(str(k) for k in raw_args)
            else:
                det["arg_keys"] = []

    # Cache flushes.
    if "cleared" in det:
        det.setdefault("cache_entries", det.pop("cleared"))

    # Approval decisions: one approver field, one reason field.
    if operation == "tool_approval_approved":
        det["decision"] = "approved"
        approver = det.pop("approved_by", None) or det.pop("actor", None)
        if approver is not None:
            det.setdefault("approver_name", approver)
    elif operation == "tool_approval_rejected":
        det["decision"] = "rejected"
        approver = det.pop("rejected_by", None) or det.pop("actor", None)
        if approver is not None:
            det.setdefault("approver_name", approver)
        reason = det.pop("rejection_reason", None)
        if reason is not None:
            det.setdefault("decision_reason", reason)
    else:
        det.pop("actor", None)

    # MCP diagnostics.
    _flatten_diagnostic(det)
    if operation == "mcp_reconnected" and "status" in det:
        det.setdefault("lifecycle_status", det.pop("status"))

    # Policy payload summaries (the full list stays available for forensics).
    perms = det.get("permissions")
    if isinstance(perms, list):
        det.setdefault("permission_count", len(perms))
        mcp_ids = {
            p.get("mcp_id")
            for p in perms
            if isinstance(p, dict) and p.get("mcp_id") is not None
        }
        if mcp_ids:
            det.setdefault("mcp_ids", sorted(mcp_ids, key=str))
        det.setdefault(
            "hitl_grant_count",
            sum(1 for p in perms if isinstance(p, dict) and p.get("requires_hitl")),
        )


def _object_identity(
    spec: EventSpec,
    *,
    det: dict[str, Any],
    actor_id: str | None,
    workspace_id: int | None,
) -> tuple[str | None, str | None]:
    """Return ``(object_id, object_name)`` for the event's subject."""
    if spec.object_type == "tool":
        mcp_id = det.get("mcp_id")
        tool = det.get("tool")
        if mcp_id is not None and tool:
            return f"{mcp_id}:{tool}", str(tool)
        return (str(tool) if tool else None), (str(tool) if tool else None)

    if spec.object_type in ("admin_user", "user"):
        username = det.get("username")
        return (actor_id, str(username) if username else None)

    if spec.object_type == "agent":
        agent_id = det.get("agent_id")
        agent_name = det.get("agent_name")
        return (
            str(agent_id) if agent_id is not None else None,
            str(agent_name) if agent_name else None,
        )

    if spec.object_type == "policy":
        policy_id = det.get("policy_id")
        policy_name = det.get("policy_name")
        return (
            str(policy_id) if policy_id is not None else None,
            str(policy_name) if policy_name else None,
        )

    if spec.object_type == "group":
        group_id = det.get("group_id")
        group_name = det.get("group_name")
        return (
            str(group_id) if group_id is not None else None,
            str(group_name) if group_name else None,
        )

    if spec.object_type == "trusted_ca":
        ca_id = det.get("ca_id")
        ca_name = det.get("ca_name")
        return (
            str(ca_id) if ca_id is not None else None,
            str(ca_name) if ca_name else None,
        )

    if spec.object_type == "workspace":
        name = det.get("workspace_name")
        return (
            str(workspace_id) if workspace_id is not None else None,
            str(name) if name else None,
        )

    if spec.object_type == "mcp":
        mcp_id = det.get("mcp_id")
        mcp_name = det.get("mcp_name")
        return (
            str(mcp_id) if mcp_id is not None else None,
            str(mcp_name) if mcp_name else None,
        )

    if spec.object_type == "approval":
        approval_id = det.get("approval_id")
        tool = det.get("tool")
        return (
            str(approval_id) if approval_id is not None else None,
            str(tool) if tool else None,
        )

    if spec.object_type == "cache":
        return ("global" if workspace_id is None else str(workspace_id)), None

    if spec.object_type == "setting":
        key = det.get("setting_key")
        return (str(key) if key else None), (str(key) if key else None)

    if spec.object_type in ("catalog_entry", "config", "secret"):
        key = det.get("catalog_key") or det.get("setting_key")
        name = det.get("name")
        return (
            str(key) if key else None,
            str(name) if name else (str(key) if key else None),
        )

    return None, None


def normalize_event(
    *,
    operation: str,
    status: str,
    reason: str | None,
    details: dict[str, Any] | None,
    workspace_id: int | None,
    actor_type: str,
    actor_id: str | None,
    actor_name: str | None = None,
) -> dict[str, Any]:
    """Split a raw audit call into envelope columns + canonical ``data``.

    Also sanitizes the payload: arguments become ``arg_keys``, legacy keys are
    renamed, and ``mcp_id`` / ``workspace_id`` / ``username`` / ``tool`` are
    removed from the JSON tail because they become first-class columns.
    """
    det: dict[str, Any] = dict(details or {})
    spec = spec_for(operation)
    _canonical_details(operation, det)

    # Values promoted into columns, captured before they leave the payload.
    mcp_id = det.get("mcp_id")
    mcp_name = det.get("mcp_name")
    tool = det.get("tool")
    username = det.get("username")
    # ``workspace_deleted`` has no live workspace to scope the row to, but the
    # payload still identifies it, so the subject can resolve.
    subject_workspace_id = (
        workspace_id if workspace_id is not None else det.get("workspace_id")
    )

    # The subject is derived *before* its fields are removed from the payload.
    object_id, object_name = _object_identity(
        spec,
        det=det,
        actor_id=actor_id,
        workspace_id=subject_workspace_id,
    )

    det.pop("mcp_id", None)
    det.pop("workspace_id", None)
    det.pop("username", None)
    det.pop("tool", None)
    det.pop("mcp_name", None)

    duration = det.pop("duration_ms", None)
    if duration is None:
        duration = det.pop("latency_ms", None)
    try:
        duration_ms = max(0, int(duration)) if duration is not None else None
    except (TypeError, ValueError):
        duration_ms = None

    # Best display name for the actor, without a DB lookup.
    resolved_actor_name = actor_name or det.get("approver_name") or username
    if resolved_actor_name is not None:
        resolved_actor_name = str(resolved_actor_name)

    return {
        "dataset": spec.dataset,
        "category": spec.category,
        "action": spec.action,
        "severity": severity_for(status),
        "actor_name": resolved_actor_name,
        "object_type": spec.object_type,
        "object_id": object_id,
        "object_name": object_name,
        "duration_ms": duration_ms,
        "mcp_id": mcp_id,
        "mcp_name": str(mcp_name) if mcp_name is not None else None,
        "tool": str(tool) if tool is not None else None,
        # ``reason`` stays a column; ``data`` is the JSON tail.
        "data": det,
        "reason": reason,
    }


def cap_details(payload: str) -> str:
    """Bound a serialized ``details`` payload, keeping a hash for verification."""
    encoded = payload.encode("utf-8")
    if len(encoded) <= MAX_DETAILS_BYTES:
        return payload
    replacement = {
        "_truncated": True,
        "sha256": hashlib.sha256(encoded).hexdigest(),
        "bytes": len(encoded),
        "preview": payload[:4096],
    }
    return json.dumps(replacement)
