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
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any, Literal, get_args

# ``details`` payloads are capped so a misbehaving caller cannot bloat a row.
MAX_DETAILS_BYTES = 100_000

SummaryKind = Literal[
    "generic",
    "raw",
    "tool_call",
    "tool_failure",
    "login",
    "approval_request",
    "approval_decision",
    "cache_flush",
    "skill_index",
    "skill_file",
    "catalog_entry",
    "mcp_operation",
    "setting_update",
]

SUMMARY_KINDS: frozenset[str] = frozenset(get_args(SummaryKind))


@dataclass(frozen=True)
class SummarySpec:
    """Display rule owned by an audit event, not by the audit viewer."""

    kind: SummaryKind = "generic"
    subject: str | None = None
    name_keys: tuple[str, ...] = ()
    verb: str | None = None


@dataclass(frozen=True)
class EventSpec:
    """Logical dataset a single operation belongs to."""

    dataset: str
    category: str
    action: str
    object_type: str
    summary: SummarySpec | None = None


DATASETS: dict[str, EventSpec] = {
    # Tool execution
    "tool_call": EventSpec("tool_activity", "tool", "call", "tool"),
    "tool_call_denied": EventSpec("tool_activity", "tool", "deny", "tool"),
    "tool_call_unavailable": EventSpec("tool_activity", "tool", "unavailable", "tool"),
    # Resource reads are data egress: the audit row is the control (T30b).
    "resource_read": EventSpec("resource_activity", "resource", "read", "resource"),
    "resource_read_denied": EventSpec("resource_activity", "resource", "deny", "resource"),
    "resource_read_unavailable": EventSpec(
        "resource_activity", "resource", "unavailable", "resource"
    ),
    # Prompt gets are data egress when messages embed resources: the audit
    # row (namespaced embedded URIs + byte counts, never bodies) is the
    # control (T31, G20).
    "prompt_get": EventSpec("prompt_activity", "prompt", "get", "prompt"),
    "prompt_get_denied": EventSpec("prompt_activity", "prompt", "deny", "prompt"),
    "prompt_get_unavailable": EventSpec("prompt_activity", "prompt", "unavailable", "prompt"),
    # Authentication
    "admin_login": EventSpec("authentication", "authentication", "login", "admin_user"),
    "admin_login_failed": EventSpec("authentication", "authentication", "login", "admin_user"),
    "admin_logout": EventSpec("authentication", "authentication", "logout", "admin_user"),
    "admin_bootstrapped": EventSpec("authentication", "authentication", "bootstrap", "admin_user"),
    "admin_bootstrap_failed": EventSpec(
        "authentication", "authentication", "bootstrap_failed", "admin_user"
    ),
    "user_login": EventSpec("authentication", "authentication", "login", "user"),
    "user_login_failed": EventSpec("authentication", "authentication", "login", "user"),
    "user_logout": EventSpec("authentication", "authentication", "logout", "user"),
    "api_token_created": EventSpec("api_token_change", "iam", "create", "api_token"),
    "api_token_revoked": EventSpec("api_token_change", "iam", "revoke", "api_token"),
    "api_token_rotated": EventSpec("api_token_change", "iam", "rotate", "api_token"),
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
    "catalog_revision_promoted": EventSpec(
        "configuration_change", "configuration", "promote", "catalog_entry"
    ),
    "catalog_revision_rolled_back": EventSpec(
        "configuration_change", "configuration", "rollback", "catalog_entry"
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
    "tool_definitions_changed": EventSpec(
        "mcp_operation", "operations", "definitions_changed", "mcp"
    ),
    "annotation_override": EventSpec("mcp_operation", "operations", "annotation_override", "mcp"),
    # Human-in-the-loop approvals
    "tool_approval_requested": EventSpec("approval_decision", "approval", "request", "approval"),
    "tool_approval_approved": EventSpec("approval_decision", "approval", "approve", "approval"),
    "tool_approval_rejected": EventSpec("approval_decision", "approval", "reject", "approval"),
    # Cache + configuration
    "cache_flushed": EventSpec("cache_operation", "cache", "flush", "cache"),
    "setting_updated": EventSpec("configuration_change", "configuration", "update", "setting"),
    "config_updated": EventSpec("configuration_change", "configuration", "update", "config"),
    "config_secret_rotated": EventSpec("configuration_change", "configuration", "rotate", "secret"),
    "config_reloaded": EventSpec("configuration_change", "configuration", "reload", "config"),
    "setup_completed": EventSpec("configuration_change", "configuration", "complete", "setup"),
    "trusted_ca_created": EventSpec(
        "configuration_change", "configuration", "create", "trusted_ca"
    ),
    "trusted_ca_deleted": EventSpec(
        "configuration_change", "configuration", "delete", "trusted_ca"
    ),
    # Hosted skill catalogs
    "skill_catalog_created": EventSpec(
        "skill_catalog_change", "configuration", "create", "skill_catalog"
    ),
    "skill_catalog_updated": EventSpec(
        "skill_catalog_change", "configuration", "update", "skill_catalog"
    ),
    "skill_catalog_deleted": EventSpec(
        "skill_catalog_change", "configuration", "delete", "skill_catalog"
    ),
    "skill_catalog_token_rotated": EventSpec(
        "skill_catalog_change", "configuration", "rotate_token", "skill_catalog"
    ),
    "skill_catalog_reloaded": EventSpec(
        "skill_catalog_change", "configuration", "reload", "skill_catalog"
    ),
    "skill_catalog_index_served": EventSpec(
        "skill_catalog_activity", "operations", "serve_index", "skill_catalog"
    ),
    "skill_catalog_file_served": EventSpec(
        "skill_catalog_activity", "operations", "serve_file", "skill_catalog"
    ),
    # Git-backed skill sources
    "skill_source_created": EventSpec(
        "skill_source_change", "configuration", "create", "skill_source"
    ),
    "skill_source_updated": EventSpec(
        "skill_source_change", "configuration", "update", "skill_source"
    ),
    "skill_source_deleted": EventSpec(
        "skill_source_change", "configuration", "delete", "skill_source"
    ),
    "skill_source_credential_rotated": EventSpec(
        "skill_source_change", "configuration", "rotate_credential", "skill_source"
    ),
    "skill_source_rolled_back": EventSpec(
        "skill_source_change", "configuration", "rollback", "skill_source"
    ),
    "skill_source_synced": EventSpec("skill_source_activity", "operations", "sync", "skill_source"),
    "skill_source_sync_failed": EventSpec(
        "skill_source_activity", "operations", "sync_failed", "skill_source"
    ),
}

# Operations whose display text cannot be derived from object_type + action
# alone. This stays next to DATASETS so one registry owns the operation's
# write-side and viewer-side behavior.
_SUMMARY_OVERRIDES: dict[str, SummarySpec] = {
    "tool_call": SummarySpec(kind="tool_call", subject="tool", name_keys=("tool",)),
    "tool_call_denied": SummarySpec(kind="tool_failure", subject="tool", name_keys=("tool",)),
    "tool_call_unavailable": SummarySpec(kind="tool_failure", subject="tool", name_keys=("tool",)),
    "resource_read": SummarySpec(kind="generic", subject="resource", name_keys=("uri",)),
    "resource_read_denied": SummarySpec(kind="generic", subject="resource", name_keys=("uri",)),
    "resource_read_unavailable": SummarySpec(
        kind="generic", subject="resource", name_keys=("uri",)
    ),
    "prompt_get": SummarySpec(kind="generic", subject="prompt", name_keys=("prompt",)),
    "prompt_get_denied": SummarySpec(kind="generic", subject="prompt", name_keys=("prompt",)),
    "prompt_get_unavailable": SummarySpec(kind="generic", subject="prompt", name_keys=("prompt",)),
    "admin_login": SummarySpec(kind="login", subject="admin user", verb="logged in"),
    "admin_login_failed": SummarySpec(kind="login", subject="admin user", verb="failed login"),
    "admin_logout": SummarySpec(kind="login", subject="admin user", verb="logged out"),
    "admin_bootstrapped": SummarySpec(
        kind="login", subject="admin user", verb="bootstrap complete"
    ),
    "admin_bootstrap_failed": SummarySpec(
        kind="login", subject="admin user", verb="failed bootstrap"
    ),
    "user_login": SummarySpec(kind="login", subject="user", verb="logged in"),
    "user_login_failed": SummarySpec(kind="login", subject="user", verb="failed login"),
    "user_logout": SummarySpec(kind="login", subject="user", verb="logged out"),
    "tool_approval_requested": SummarySpec(
        kind="approval_request", subject="approval", name_keys=("tool",)
    ),
    "tool_approval_approved": SummarySpec(kind="approval_decision", subject="tool approval"),
    "tool_approval_rejected": SummarySpec(kind="approval_decision", subject="tool approval"),
    "cache_flushed": SummarySpec(kind="cache_flush", subject="tool cache"),
    "setting_updated": SummarySpec(
        kind="setting_update", subject="setting", name_keys=("setting_key", "object_name")
    ),
    "config_updated": SummarySpec(kind="raw"),
    "config_secret_rotated": SummarySpec(kind="raw"),
    "config_reloaded": SummarySpec(kind="raw"),
    "setup_completed": SummarySpec(kind="raw"),
    "connect": SummarySpec(kind="raw"),
    "test": SummarySpec(kind="raw"),
    "preflight": SummarySpec(kind="raw"),
    "tool_definitions_changed": SummarySpec(
        kind="mcp_operation", subject="MCP", name_keys=("mcp_name",)
    ),
    "annotation_override": SummarySpec(
        kind="mcp_operation", subject="MCP", name_keys=("mcp_name",)
    ),
    "mcp_preflight": SummarySpec(kind="mcp_operation", subject="MCP", name_keys=("mcp_name",)),
    "mcp_tested": SummarySpec(kind="mcp_operation", subject="MCP", name_keys=("mcp_name",)),
    "mcp_reconnected": SummarySpec(kind="mcp_operation", subject="MCP", name_keys=("mcp_name",)),
    "mcp_image_pulled": SummarySpec(kind="mcp_operation", subject="MCP", name_keys=("mcp_name",)),
    "catalog_entry_created": SummarySpec(
        kind="catalog_entry", subject="catalog entry", name_keys=("catalog_key", "object_name")
    ),
    "catalog_entry_updated": SummarySpec(
        kind="catalog_entry", subject="catalog entry", name_keys=("catalog_key", "object_name")
    ),
    "catalog_entry_deleted": SummarySpec(
        kind="catalog_entry", subject="catalog entry", name_keys=("catalog_key", "object_name")
    ),
    "catalog_revision_promoted": SummarySpec(
        kind="catalog_entry", subject="catalog revision", name_keys=("catalog_key", "object_name")
    ),
    "catalog_revision_rolled_back": SummarySpec(
        kind="catalog_entry", subject="catalog revision", name_keys=("catalog_key", "object_name")
    ),
    "trusted_ca_created": SummarySpec(
        kind="generic", subject="trusted CA", name_keys=("ca_name", "object_name")
    ),
    "trusted_ca_deleted": SummarySpec(
        kind="generic", subject="trusted CA", name_keys=("ca_name", "object_name")
    ),
    "skill_catalog_created": SummarySpec(
        kind="generic", subject="skill catalog", name_keys=("name", "skill_name", "object_name")
    ),
    "skill_catalog_updated": SummarySpec(
        kind="generic", subject="skill catalog", name_keys=("name", "skill_name", "object_name")
    ),
    "skill_catalog_deleted": SummarySpec(
        kind="generic", subject="skill catalog", name_keys=("name", "skill_name", "object_name")
    ),
    "skill_catalog_token_rotated": SummarySpec(
        kind="generic", subject="skill catalog", name_keys=("name", "skill_name", "object_name")
    ),
    "skill_catalog_reloaded": SummarySpec(
        kind="generic", subject="skill catalog", name_keys=("name", "skill_name", "object_name")
    ),
    "skill_catalog_index_served": SummarySpec(
        kind="skill_index", subject="skill catalog", name_keys=("name", "skill_name")
    ),
    "skill_catalog_file_served": SummarySpec(
        kind="skill_file", subject="skill catalog", name_keys=("name", "skill_name")
    ),
    "skill_source_created": SummarySpec(
        kind="generic", subject="skill source", name_keys=("source_label", "object_name")
    ),
    "skill_source_updated": SummarySpec(
        kind="generic", subject="skill source", name_keys=("source_label", "object_name")
    ),
    "skill_source_deleted": SummarySpec(
        kind="generic", subject="skill source", name_keys=("source_label", "object_name")
    ),
    "skill_source_credential_rotated": SummarySpec(
        kind="generic", subject="skill source", name_keys=("source_label", "object_name")
    ),
    "skill_source_rolled_back": SummarySpec(
        kind="generic", subject="skill source", name_keys=("source_label", "object_name")
    ),
    "skill_source_synced": SummarySpec(
        kind="generic", subject="skill source", name_keys=("source_label", "object_name")
    ),
    "skill_source_sync_failed": SummarySpec(
        kind="generic", subject="skill source", name_keys=("source_label", "object_name")
    ),
}

DATASETS = {
    operation: replace(spec, summary=_SUMMARY_OVERRIDES.get(operation, spec.summary))
    for operation, spec in DATASETS.items()
}


def spec_for(operation: str) -> EventSpec:
    """Look up the dataset for an operation; unknown ops stay queryable."""
    return DATASETS.get(
        operation, EventSpec("unknown", "unknown", operation or "unknown", "unknown")
    )


_SUBJECT_LABELS = {
    "admin_user": "admin user",
    "user": "user",
    "api_token": "API token",
    "agent": "agent",
    "group": "group",
    "policy": "policy",
    "workspace": "workspace",
    "mcp": "MCP",
    "tool": "tool",
    "skill_catalog": "skill catalog",
    "skill_source": "skill source",
    "catalog_entry": "catalog entry",
    "trusted_ca": "trusted CA",
    "setting": "setting",
    "config": "config",
    "secret": "secret",
    "setup": "setup",
    "approval": "approval",
    "resource": "resource",
    "prompt": "prompt",
}

_NAME_KEYS = {
    "admin_user": ("object_name", "username"),
    "user": ("object_name", "username"),
    "api_token": ("token_name", "object_name"),
    "agent": ("agent_name", "object_name"),
    "group": ("group_name", "object_name"),
    "policy": ("policy_name", "object_name"),
    "workspace": ("workspace_name", "object_name"),
    "mcp": ("mcp_name",),
    "tool": ("tool", "object_name"),
    "setting": ("setting_key", "object_name"),
}

_ACTION_VERBS = {
    "annotation_override": "annotation overridden",
    "approve": "approved",
    "definitions_changed": "tool definitions changed",
    "add_member": "member added",
    "bootstrap": "bootstrap complete",
    "call": "called",
    "complete": "completed",
    "connect": "connected",
    "create": "created",
    "deny": "denied",
    "delete": "deleted",
    "flush": "flushed",
    "login": "logged in",
    "logout": "logged out",
    "pull_image": "image pulled",
    "reconnect": "reconnected",
    "reject": "rejected",
    "revoke": "revoked",
    "reload": "reloaded",
    "remove_member": "member removed",
    "request": "requested",
    "rotate": "rotated",
    "rotate_key": "key rotated",
    "rotate_token": "token rotated",
    "serve_file": "served file",
    "serve_index": "served index",
    "share_group": "group shared",
    "transfer_ownership": "ownership transferred",
    "unavailable": "unavailable",
    "unshare_group": "group unshared",
    "update": "updated",
    "update_member": "member updated",
    "update_permissions": "permissions updated",
}


def summary_for(spec: EventSpec) -> SummarySpec:
    """Return the display rule for an event, deriving the common case."""
    if spec.summary is not None:
        return spec.summary
    if spec.object_type == "unknown":
        return SummarySpec(kind="raw")
    return SummarySpec(
        kind="generic",
        subject=_SUBJECT_LABELS.get(spec.object_type, spec.object_type.replace("_", " ")),
        name_keys=_NAME_KEYS.get(spec.object_type, ()),
        verb=_ACTION_VERBS.get(spec.action, spec.action.replace("_", " ")),
    )


def parse_details(raw: str | Mapping[str, Any] | None) -> dict[str, Any]:
    """Parse the ClickHouse ``details`` column into a dict, tolerating bad JSON."""
    if isinstance(raw, Mapping):
        return dict(raw)
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except json.JSONDecodeError, TypeError:
        return {}
    return value if isinstance(value, dict) else {}


def _first_value(
    row: Mapping[str, Any], det: Mapping[str, Any], keys: tuple[str, ...]
) -> str | None:
    """Resolve the first non-empty display value from typed columns or details."""
    for key in keys:
        for source in (row, det):
            value = source.get(key)
            if value is not None and value != "":
                return str(value)
    return None


def _actor_label(row: Mapping[str, Any], det: Mapping[str, Any]) -> str:
    actor = str(row.get("actor_type") or "")
    name = row.get("actor_name") or det.get("actor_name")
    if isinstance(name, str) and name:
        return name
    return actor


def _tool_target(row: Mapping[str, Any], det: Mapping[str, Any]) -> str:
    mcp = _first_value(row, det, ("mcp_name",)) or ""
    tool = _first_value(row, det, ("tool",)) or ""
    return (f"{mcp} / {tool}" if mcp or tool else "tool").strip(" /")


def summarize_audit_row(row: Mapping[str, Any]) -> str:
    """Render an audit row using the operation's registered display rule."""
    operation = str(row.get("operation") or "")
    spec = spec_for(operation)
    summary = summary_for(spec)
    det = parse_details(row.get("details"))
    actor = _actor_label(row, det)
    verb = summary.verb or _ACTION_VERBS.get(spec.action, spec.action.replace("_", " "))
    name = _first_value(row, det, summary.name_keys)

    if summary.kind == "raw":
        return f"{actor}: {operation.replace('_', ' ')}"

    if summary.kind == "tool_call":
        latency = row.get("duration_ms")
        if latency is None:
            latency = det.get("duration_ms")
        ms = f" ({latency} ms)" if isinstance(latency, int) else ""
        cache_note = " (cached)" if det.get("cached") else ""
        return f"{actor} called {_tool_target(row, det)}{ms}{cache_note}"

    if summary.kind == "tool_failure":
        why = f" — {row.get('reason')}" if row.get("reason") else ""
        failed = verb == "denied"
        outcome = "was denied" if failed else "could not reach"
        return f"{actor} {outcome} {_tool_target(row, det)}{why}"

    if summary.kind == "login":
        username = _first_value(row, det, ("object_name", "username"))
        if verb == "failed login":
            return f"{actor}: failed login for {username!r}"
        if verb == "logged in":
            return f"{actor}: {username} logged in"
        if verb == "logged out":
            return f"{actor} logged out"
        if verb == "bootstrap complete":
            return f"{actor}: bootstrap complete — created admin {username}"
        return f"{actor}: {verb}"

    if summary.kind == "approval_request":
        tool = name or "tool"
        mcp = _first_value(row, det, ("mcp_name",))
        target = f"{mcp} / {tool}" if mcp else tool
        return f"{actor} requested approval for {target}"

    if summary.kind == "approval_decision":
        return f"{actor}: {summary.subject or 'approval'} {verb}"

    if summary.kind == "cache_flush":
        cleared = det.get("cache_entries")
        n = f" ({cleared} entries)" if isinstance(cleared, int) else ""
        return f"{actor} flushed the tool cache{n}"

    if summary.kind == "setting_update":
        return f"{actor}: updated setting {name}" if name else f"{actor}: updated a setting"

    if summary.kind == "skill_index":
        subject = f"skill catalog {name}" if name else "skill catalog"
        count = det.get("skill_count")
        note = f" ({count} skills)" if isinstance(count, int) else ""
        return f"{actor} served {subject} index{note}"

    if summary.kind == "skill_file":
        subject = f"skill catalog {name}" if name else "skill catalog"
        file_path = det.get("file_path")
        target = f" {file_path}" if file_path else ""
        return f"{actor} served {subject} file{target}"

    if summary.kind == "catalog_entry":
        key = name or "entry"
        entry_name = _first_value(row, det, ("name",))
        subject = f"{entry_name} ({key})" if entry_name else key
        return f"{actor}: catalog entry {subject} — {verb}"

    if summary.kind == "mcp_operation":
        label = summary.subject or "MCP"
        subject = f"{label} {name}" if name else f"{label} MCP"
        return f"{actor}: {subject} — {verb}"

    subject = summary.subject or spec.object_type.replace("_", " ")
    if name:
        subject = f"{subject} {name}"
    return f"{actor}: {subject} — {verb}"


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


def _arguments_hash(arguments: Any) -> str | None:
    """Canonical SHA-256 of arguments; mirrors ``audit.record.hash_args``.

    Kept here (not imported) so the audit normalizer never fails on a
    non-serializable value: unhashable payloads simply get no hash.
    """
    try:
        return hashlib.sha256(
            json.dumps(arguments, sort_keys=True, separators=(",", ":"), default=str).encode()
        ).hexdigest()
    except TypeError, ValueError:
        return None


def _canonical_details(
    operation: str, det: dict[str, Any], *, arguments_mode: str = "full"
) -> None:
    """Rewrite legacy ``details`` keys into their canonical dataset names."""
    # One spelling for the tool name.
    if "tool_name" in det:
        det.setdefault("tool", det.pop("tool_name"))

    # Arguments: in "full" mode (default) a dict ``arguments`` payload is kept
    # verbatim — gateway_server deliberately logs complete tool-call arguments.
    # In "keys_hash" mode tool_call rows keep only the argument KEYS plus a
    # hash of the values (an existing ``args_hash`` wins), so neither values
    # nor the full details reach ClickHouse or the spool.
    keys_hash = arguments_mode == "keys_hash" and operation.startswith("tool_call")
    full_args = det.pop("arguments", None)
    if full_args is not None:
        if keys_hash:
            if isinstance(full_args, dict):
                det.setdefault("arg_keys", sorted(str(k) for k in full_args))
                if "args_hash" not in det:
                    args_hash = _arguments_hash(full_args)
                    if args_hash is not None:
                        det["args_hash"] = args_hash
            else:
                det.setdefault("arg_keys", [])
        elif isinstance(full_args, dict):
            det["arguments"] = full_args
    else:
        # Legacy ``args`` payloads never keep values: only keys (+ hash in
        # keys_hash mode when the caller did not supply one).
        raw_args = det.pop("args", None)
        if raw_args is not None and "arg_keys" not in det:
            if isinstance(raw_args, dict):
                det["arg_keys"] = sorted(str(k) for k in raw_args)
                if keys_hash and "args_hash" not in det:
                    args_hash = _arguments_hash(raw_args)
                    if args_hash is not None:
                        det["args_hash"] = args_hash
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
            p.get("mcp_id") for p in perms if isinstance(p, dict) and p.get("mcp_id") is not None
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

    if spec.object_type == "skill_catalog":
        catalog_id = det.get("skill_catalog_id")
        name = det.get("name") or det.get("skill_name")
        return (
            str(catalog_id) if catalog_id is not None else None,
            str(name) if name else None,
        )

    if spec.object_type == "skill_source":
        source_id = det.get("skill_source_id")
        label = det.get("source_label")
        return (
            str(source_id) if source_id is not None else None,
            str(label) if label else None,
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

    if spec.object_type == "resource":
        mcp_id = det.get("mcp_id")
        uri = det.get("uri") or (det.get("arguments") or {}).get("uri")
        if mcp_id is not None and uri:
            return f"{mcp_id}:{uri}", str(uri)
        return (str(uri) if uri else None), (str(uri) if uri else None)

    if spec.object_type == "prompt":
        mcp_id = det.get("mcp_id")
        prompt = det.get("prompt") or (det.get("arguments") or {}).get("name")
        if mcp_id is not None and prompt:
            return f"{mcp_id}:{prompt}", str(prompt)
        return (str(prompt) if prompt else None), (str(prompt) if prompt else None)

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
    arguments_mode: str = "full",
) -> dict[str, Any]:
    """Split a raw audit call into envelope columns + canonical ``data``.

    ``arguments_mode="keys_hash"`` reduces tool_call ``arguments`` to
    ``arg_keys`` + ``args_hash`` (see ``_canonical_details``); the default
    ``"full"`` keeps complete argument values. Legacy keys are renamed, and
    ``mcp_id`` / ``workspace_id`` / ``username`` / ``tool`` are removed from
    the JSON tail because they become first-class columns.
    """
    det: dict[str, Any] = dict(details or {})
    spec = spec_for(operation)
    _canonical_details(operation, det, arguments_mode=arguments_mode)

    # Values promoted into columns, captured before they leave the payload.
    mcp_id = det.get("mcp_id")
    mcp_name = det.get("mcp_name")
    tool = det.get("tool")
    username = det.get("username")
    # ``workspace_deleted`` has no live workspace to scope the row to, but the
    # payload still identifies it, so the subject can resolve.
    subject_workspace_id = workspace_id if workspace_id is not None else det.get("workspace_id")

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
    except TypeError, ValueError:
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
