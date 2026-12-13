import { Button } from "@ui/ui/Button";
import { Skeleton } from "@ui/ui/Skeleton";
import { ChevronDown, ChevronLeft, ChevronRight, ChevronUp } from "lucide-react";
import { useMemo, useState } from "react";
import type { AuditEntry } from "../../api/types";

// Display metadata for each discoverable field.
const FIELD_META: Record<string, { label: string; prettyValue?: Record<string, string> }> = {
  status: {
    label: "Status",
    prettyValue: {
      ok: "Success",
      error: "Error",
      denied: "Denied",
      invalid: "Invalid",
    },
  },
  severity: {
    label: "Severity",
    prettyValue: {
      info: "Info",
      warning: "Warning",
      error: "Error",
      critical: "Critical",
    },
  },
  dataset: {
    label: "Dataset",
    prettyValue: {
      tool_activity: "Tool activity",
      authentication: "Authentication",
      user_change: "User changes",
      group_change: "Group changes",
      agent_change: "Agent changes",
      policy_change: "Policy changes",
      workspace_change: "Workspace changes",
      mcp_change: "MCP changes",
      mcp_operation: "MCP operations",
      approval_decision: "Approvals",
      cache_operation: "Cache",
      configuration_change: "Configuration",
      unknown: "Unknown",
    },
  },
  category: {
    label: "Category",
    prettyValue: {
      tool: "Tool",
      authentication: "Authentication",
      iam: "Identity & access",
      configuration: "Configuration",
      operations: "Operations",
      approval: "Approval",
      cache: "Cache",
      unknown: "Unknown",
    },
  },
  action: {
    label: "Action",
    prettyValue: {
      call: "Call",
      deny: "Deny",
      unavailable: "Unavailable",
      login: "Login",
      logout: "Logout",
      bootstrap: "Bootstrap",
      create: "Create",
      update: "Update",
      delete: "Delete",
      add_member: "Add member",
      update_member: "Update member",
      remove_member: "Remove member",
      share_group: "Share group",
      unshare_group: "Unshare group",
      transfer_ownership: "Transfer ownership",
      rotate_key: "Rotate key",
      update_permissions: "Update permissions",
      preflight: "Preflight",
      test: "Test",
      reconnect: "Reconnect",
      connect: "Connect",
      pull_image: "Pull image",
      request: "Request",
      approve: "Approve",
      reject: "Reject",
      flush: "Flush",
    },
  },
  operation: {
    label: "Operation",
    prettyValue: {
      tool_call: "Tool call",
      tool_call_denied: "Tool denied",
      tool_call_unavailable: "Tool unavailable",
      admin_login: "Admin login",
      admin_logout: "Admin logout",
      admin_login_failed: "Admin login failed",
      admin_bootstrapped: "Bootstrap",
      user_login: "User login",
      user_logout: "User logout",
      user_login_failed: "User login failed",
      user_updated: "User updated",
      user_deleted: "User deleted",
      group_created: "Group created",
      group_updated: "Group updated",
      group_deleted: "Group deleted",
      group_member_added: "Group member added",
      group_member_updated: "Group member updated",
      group_member_removed: "Group member removed",
      mcp_connected: "MCP connected",
      mcp_reconnected: "MCP reconnected",
      mcp_disconnected: "MCP disconnected",
      mcp_created: "MCP created",
      mcp_updated: "MCP updated",
      mcp_deleted: "MCP deleted",
      mcp_preflight: "MCP preflight",
      mcp_tested: "MCP tested",
      mcp_image_pulled: "MCP image pulled",
      agent_created: "Agent created",
      agent_updated: "Agent updated",
      agent_deleted: "Agent deleted",
      agent_key_rotated: "Agent key rotated",
      policy_created: "Policy created",
      policy_updated: "Policy updated",
      policy_permissions_updated: "Policy permissions updated",
      policy_deleted: "Policy deleted",
      workspace_member_added: "Workspace member added",
      workspace_member_updated: "Workspace member updated",
      workspace_member_removed: "Workspace member removed",
      workspace_group_shared: "Workspace group shared",
      workspace_group_unshared: "Workspace group unshared",
      workspace_ownership_transferred: "Workspace ownership transferred",
      tool_approval_requested: "Approval requested",
      tool_approval_approved: "Approval approved",
      tool_approval_rejected: "Approval rejected",
      trusted_ca_created: "Trusted CA created",
      trusted_ca_deleted: "Trusted CA deleted",
      setting_updated: "Setting updated",
      cache_flushed: "Cache flushed",
    },
  },
  actor_type: {
    label: "Actor type",
    prettyValue: {
      admin: "Admin",
      user: "User",
      agent: "Agent",
      approver: "Approver",
      system: "System",
    },
  },
  actor_name: { label: "Actor" },
  actor_id: { label: "Actor ID" },
  object_name: { label: "Object" },
  mcp_name: { label: "MCP" },
  tool: { label: "Tool" },
  ip: { label: "IP address" },
};

// Ordered list — outcome first so the most actionable fields are at the top.
const FIELD_ORDER = [
  "status",
  "severity",
  "dataset",
  "category",
  "action",
  "operation",
  "actor_type",
  "actor_name",
  "actor_id",
  "object_name",
  "mcp_name",
  "tool",
  "ip",
] as const;
type FacetField = (typeof FIELD_ORDER)[number];

const VALUES_COLLAPSED = 6;

interface FieldValue {
  value: string;
  count: number;
  pct: number;
}

function prettyValue(field: string, value: string): string {
  const map = FIELD_META[field]?.prettyValue;
  return map?.[value] ?? value.replace(/_/g, " ");
}

/**
 * Discover field distributions from the rows the query returned — Splunk-style.
 * Percentages are relative to the rows where the field is populated.
 */
function computeFields(rows: AuditEntry[]): Record<FacetField, FieldValue[]> {
  const result = {} as Record<FacetField, FieldValue[]>;

  for (const field of FIELD_ORDER) {
    const counts = new Map<string, number>();
    for (const row of rows) {
      const raw = (row as unknown as Record<string, unknown>)[field];
      if (raw === null || raw === undefined) continue;
      const value = String(raw);
      if (value === "") continue;
      counts.set(value, (counts.get(value) ?? 0) + 1);
    }

    const populated = [...counts.values()].reduce((sum, n) => sum + n, 0);
    result[field] = [...counts.entries()]
      .map(([value, count]) => ({
        value,
        count,
        pct: populated > 0 ? Math.round((count / populated) * 1000) / 10 : 0,
      }))
      .sort((a, b) => b.count - a.count || a.value.localeCompare(b.value));
  }

  return result;
}

function FieldSection({
  field,
  values,
  onSelect,
}: {
  field: FacetField;
  values: FieldValue[];
  onSelect: (field: FacetField, value: string) => void;
}) {
  const [open, setOpen] = useState(true);
  const [showAll, setShowAll] = useState(false);

  const meta = FIELD_META[field];
  const displayValues = showAll ? values : values.slice(0, VALUES_COLLAPSED);
  const hiddenCount = values.length - VALUES_COLLAPSED;
  const maxCount = values[0]?.count ?? 1;

  // Only render fields that exist in the current result set.
  if (values.length === 0) return null;

  return (
    <div className="border-t border-border-default first:border-t-0">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        aria-expanded={open}
        className="focus-ring flex w-full items-center justify-between px-3 py-2 text-left text-xs font-semibold uppercase tracking-wide text-fg-muted hover:text-fg"
      >
        <span>{meta?.label ?? field}</span>
        {open ? (
          <ChevronUp className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
        ) : (
          <ChevronDown className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
        )}
      </button>

      {open && (
        <div className="pb-1">
          {displayValues.map(({ value, count, pct }) => {
            const barWidth = maxCount > 0 ? Math.max(2, Math.round((count / maxCount) * 100)) : 2;
            return (
              <button
                key={value}
                type="button"
                onClick={() => onSelect(field, value)}
                className="focus-ring group flex w-full items-center gap-2 px-3 py-1 text-left text-xs transition-colors hover:bg-bg-muted"
                title={`Add ${meta?.label ?? field} = ${value} to the query`}
              >
                <span
                  className="line-clamp-2 min-w-0 flex-1 break-words text-fg"
                  title={prettyValue(field, value)}
                >
                  {prettyValue(field, value)}
                </span>

                <span className="flex shrink-0 items-center gap-1.5">
                  <span className="relative h-1.5 w-10 overflow-hidden rounded-full bg-bg-inset">
                    <span
                      className="absolute inset-y-0 left-0 rounded-full bg-fg-subtle group-hover:bg-fg-muted"
                      style={{ width: `${barWidth}%` }}
                    />
                  </span>
                  <span className="w-7 text-right tabular-nums text-fg-muted">{count}</span>
                  <span className="w-9 text-right tabular-nums text-fg-faint">{pct}%</span>
                </span>
              </button>
            );
          })}

          {hiddenCount > 0 && (
            <button
              type="button"
              onClick={() => setShowAll((v) => !v)}
              aria-expanded={showAll}
              className="focus-ring w-full px-3 py-1 text-left text-xs text-fg-muted hover:text-fg"
            >
              {showAll ? "Show less" : `${hiddenCount} more…`}
            </button>
          )}
        </div>
      )}
    </div>
  );
}

export function FieldDiscovery({
  rows,
  onSelect,
  isLoading,
}: {
  /** The rows returned by the current query — distributions are derived from these. */
  rows: AuditEntry[];
  /** Called when a value is clicked. The page edits the SQL and re-runs it. */
  onSelect: (field: string, value: string) => void;
  isLoading: boolean;
}) {
  const [collapsed, setCollapsed] = useState(false);

  const fields = useMemo(() => computeFields(rows), [rows]);
  const hasAnyField = FIELD_ORDER.some((field) => fields[field].length > 0);

  if (collapsed) {
    return (
      <div className="flex items-start justify-center lg:w-auto">
        <Button
          size="sm"
          variant="ghost"
          onClick={() => setCollapsed(false)}
          aria-label="Show fields"
          aria-expanded={false}
          title="Show fields"
          className="hover:bg-bg-muted"
        >
          <ChevronRight className="h-4 w-4" aria-hidden="true" />
        </Button>
      </div>
    );
  }

  return (
    <div className="flex w-full flex-col overflow-hidden rounded-lg border border-border-default bg-bg-surface lg:w-64 lg:shrink-0">
      <div className="flex items-center justify-between border-b border-border-default px-3 py-2">
        <span className="text-xs font-semibold uppercase tracking-wide text-fg-muted">Fields</span>
        <Button
          size="sm"
          variant="ghost"
          onClick={() => setCollapsed(true)}
          aria-label="Hide fields"
          aria-expanded
          title="Hide fields"
          className="-mr-1"
        >
          <ChevronLeft className="h-4 w-4" aria-hidden="true" />
        </Button>
      </div>

      <div className="max-h-120 flex-1 overflow-y-auto">
        {isLoading && !hasAnyField ? (
          <div className="px-3 py-3">
            <Skeleton lines={0} height="h-3" />
          </div>
        ) : !hasAnyField ? (
          <p className="px-3 py-3 text-xs text-fg-faint">
            No fields to discover — run a query to see value distributions.
          </p>
        ) : (
          FIELD_ORDER.map((field) => (
            <FieldSection key={field} field={field} values={fields[field]} onSelect={onSelect} />
          ))
        )}
      </div>
    </div>
  );
}
