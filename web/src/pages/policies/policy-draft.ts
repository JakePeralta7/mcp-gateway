import type { PolicyIn, PolicyOut, PolicyPermissionIn } from "../../api/types";

/** Tool classes accepted by the backend (D5); mirrors TOOL_CLASSES in mcps/tool_annotations.py. */
export const TOOL_CLASSES = ["read", "write", "destructive"] as const;
export type ToolClass = (typeof TOOL_CLASSES)[number];

export interface ToolClassGrantDraft {
  toolClass: string;
  requiresHitl: boolean;
}

export interface PermissionDraft {
  mcpId: number;
  toolNames: string[];
  /**
   * Class grants (tool_name NULL + tool_class, D5) loaded from the API.
   * A class row is NOT the whole-MCP wildcard: treating it as allTools would
   * silently widen one class to every tool. Optional so hand-built drafts
   * (new policies) may omit it (= no class grants); toDraft always populates
   * it, merging duplicate rows per class with HITL OR, and the editor shows
   * one editable row per known class (unknown classes stay preserved and
   * removable).
   */
  toolClassGrants?: ToolClassGrantDraft[];
  /** Explicit wildcard grant. An empty tool list alone no longer means "all". */
  allTools: boolean;
  /** Default HITL state for the grant. */
  requiresHitl: boolean;
  /** Per-tool exceptions to the default, preserved when editing a policy. */
  hitlOverrides: Record<string, boolean>;
}

export interface IPDraft {
  label: string;
  cidr: string;
  enabled: boolean;
}

export interface PolicyDraft {
  name: string;
  description: string;
  perms: PermissionDraft[];
  allowedIps: IPDraft[];
  useIpRestriction: boolean;
  hitlWebhookUrl: string;
  agentIds: number[];
}

/**
 * Maps the API shape to the editable form draft.
 *
 * A single HITL switch cannot represent mixed per-tool approval settings, so
 * exceptions are kept in `hitlOverrides` and written back on save.
 */
export function toDraft(policy?: PolicyOut): PolicyDraft {
  const permissions = policy?.permissions ?? [];
  const perms: PermissionDraft[] = [];
  const seen = new Set<number>();
  for (const permission of permissions) {
    if (seen.has(permission.mcp_id)) continue;
    seen.add(permission.mcp_id);
    const group = permissions.filter((p) => p.mcp_id === permission.mcp_id);
    // Wildcard is the legacy row: tool_name null/""/"*" AND no tool_class
    // (the server treats all three spellings as whole-MCP). A tool_name WITH
    // a tool_class is a class grant (D5) or an ambiguous legacy row and must
    // not be folded into allTools.
    const wildcardRows = group.filter(
      (p) => (!p.tool_name || p.tool_name === "*") && !p.tool_class,
    );
    const wildcard = wildcardRows[0];
    // Several wildcard spellings can coexist; the grant is a union, so HITL
    // wins or an edit could silently drop an approval requirement.
    const wildcardRequiresHitl = wildcardRows.some((p) => p.requires_hitl);
    // One editable row per class: the API may carry duplicate class rows, but
    // a single checkbox cannot represent two HITL values. HITL wins when
    // merging so an edit can never silently weaken an approval requirement.
    const toolClassGrants: ToolClassGrantDraft[] = [];
    for (const p of group) {
      if (p.tool_name || !p.tool_class) continue;
      const existing = toolClassGrants.find((grant) => grant.toolClass === p.tool_class);
      if (existing) {
        existing.requiresHitl = existing.requiresHitl || p.requires_hitl;
      } else {
        toolClassGrants.push({ toolClass: p.tool_class, requiresHitl: p.requires_hitl });
      }
    }
    const named = group.filter((p) => !!p.tool_name && !(p.tool_name === "*" && !p.tool_class));
    const toolNames = Array.from(new Set(named.map((p) => p.tool_name as string)));
    const requiresHitl = wildcard
      ? wildcardRequiresHitl
      : named.length > 0 && named.every((p) => p.requires_hitl);
    const hitlOverrides: Record<string, boolean> = {};
    for (const p of named) {
      if (p.requires_hitl === requiresHitl) continue;
      // A wildcard HITL grant is a union with per-tool rows, so "false" cannot
      // exempt a tool from it. Don't offer an override the backend ignores.
      if (wildcardRequiresHitl && !p.requires_hitl) continue;
      hitlOverrides[p.tool_name as string] = p.requires_hitl;
    }
    perms.push({
      mcpId: permission.mcp_id,
      toolNames,
      toolClassGrants,
      allTools: wildcard !== undefined,
      requiresHitl,
      hitlOverrides,
    });
  }
  const ips = policy?.allowed_ips ?? [];
  return {
    name: policy?.name ?? "",
    description: policy?.description ?? "",
    perms,
    allowedIps: ips.map(({ label, cidr, enabled }) => ({ label, cidr, enabled })),
    useIpRestriction: ips.length > 0,
    hitlWebhookUrl: policy?.hitl_webhook_url ?? "",
    agentIds: policy?.agents?.map((a) => a.id) ?? [],
  };
}

const V4_CIDR = /^(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})\/(\d{1,2})$/;
const V6_CIDR = /^([0-9a-fA-F:]+)\/(\d{1,3})$/;

/** Shared with the RHF+zod policy schema so both validators apply the identical CIDR rule. */
export function isValidCidr(value: string): boolean {
  const v4 = V4_CIDR.exec(value);
  if (v4) {
    const octets = v4.slice(1, 5).map(Number);
    const prefix = Number(v4[5]);
    return octets.every((o) => o <= 255) && prefix >= 1 && prefix <= 32;
  }
  const v6 = V6_CIDR.exec(value);
  if (v6) {
    const prefix = Number(v6[2]);
    return v6[1].includes(":") && prefix >= 1 && prefix <= 128;
  }
  return false;
}

export function toPolicyInput(draft: PolicyDraft, workspaceId: number): PolicyIn {
  const permissions: PolicyPermissionIn[] = draft.perms
    .filter((p) => p.mcpId !== 0)
    .flatMap((p): PolicyPermissionIn[] => {
      const classRows: PolicyPermissionIn[] = (p.toolClassGrants ?? []).map((g) => ({
        mcp_id: p.mcpId,
        tool_name: null,
        tool_class: g.toolClass,
        requires_hitl: g.requiresHitl,
      }));
      if (p.allTools) {
        const rows: PolicyPermissionIn[] = [
          { mcp_id: p.mcpId, tool_name: null, requires_hitl: p.requiresHitl },
        ];
        // A wildcard HITL grant cannot be exempted per tool (the check is a
        // union), so named rows are only meaningful when it is off.
        for (const tool of p.requiresHitl ? [] : p.toolNames) {
          if (Object.hasOwn(p.hitlOverrides, tool)) {
            rows.push({
              mcp_id: p.mcpId,
              tool_name: tool,
              requires_hitl: p.hitlOverrides[tool],
            });
          }
        }
        return [...classRows, ...rows];
      }
      return [
        ...classRows,
        ...p.toolNames.map((tool) => ({
          mcp_id: p.mcpId,
          tool_name: tool,
          requires_hitl: p.hitlOverrides[tool] ?? p.requiresHitl,
        })),
      ];
    });
  return {
    name: draft.name.trim(),
    description: draft.description,
    permissions,
    workspace_id: workspaceId,
    allowed_ips: draft.useIpRestriction
      ? draft.allowedIps
          .filter((ip) => ip.label.trim() && ip.cidr.trim())
          .map(({ label, cidr, enabled }) => ({ label, cidr, enabled }))
      : [],
    hitl_webhook_url: draft.hitlWebhookUrl.trim() || null,
    agent_ids: draft.agentIds,
  };
}
