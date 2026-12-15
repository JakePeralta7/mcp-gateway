import type { PolicyIn, PolicyOut, PolicyPermissionIn } from "../../api/types";

export interface ToolClassGrantDraft {
  toolClass: string;
  requiresHitl: boolean;
}

export interface PermissionDraft {
  mcpId: number;
  toolNames: string[];
  /**
   * Class grants (tool_name NULL + tool_class, D5) loaded from the API and
   * re-emitted verbatim on save. A class row is NOT the whole-MCP wildcard:
   * treating it as allTools would silently widen one class to every tool.
   * Optional so hand-built drafts (new policies) may omit it (= no class
   * grants); toDraft always populates it. The editor shows these read-only.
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
    // Wildcard is ONLY the legacy row: tool_name null AND no tool_class.
    // A null tool_name WITH a tool_class is a class grant (D5) and must
    // round-trip as one, never as allTools.
    const wildcard = group.find((p) => !p.tool_name && !p.tool_class);
    const toolClassGrants: ToolClassGrantDraft[] = group
      .filter((p) => !p.tool_name && !!p.tool_class)
      .map((p) => ({ toolClass: p.tool_class as string, requiresHitl: p.requires_hitl }));
    const named = group.filter((p) => !!p.tool_name);
    const toolNames = Array.from(new Set(named.map((p) => p.tool_name as string)));
    const requiresHitl = wildcard
      ? wildcard.requires_hitl
      : named.length > 0 && named.every((p) => p.requires_hitl);
    const hitlOverrides: Record<string, boolean> = {};
    for (const p of named) {
      if (p.requires_hitl === requiresHitl) continue;
      // A wildcard HITL grant is a union with per-tool rows, so "false" cannot
      // exempt a tool from it. Don't offer an override the backend ignores.
      if (wildcard?.requires_hitl && !p.requires_hitl) continue;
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

export function validateDraft(draft: PolicyDraft, mcpNames?: Map<number, string>): string | null {
  if (!draft.name.trim()) return "Name is required.";
  for (const perm of draft.perms) {
    if (perm.mcpId === 0) continue;
    if (!perm.allTools && perm.toolNames.length === 0 && !(perm.toolClassGrants?.length ?? 0)) {
      const name = mcpNames?.get(perm.mcpId) ?? `MCP #${perm.mcpId}`;
      return `${name}: select at least one tool or choose "All tools".`;
    }
  }
  if (!draft.useIpRestriction) return null;
  for (const ip of draft.allowedIps) {
    if (!ip.label.trim()) return "IP range label is required.";
    if (!ip.cidr.trim()) return "CIDR is required for IP range.";
    if (!isValidCidr(ip.cidr.trim())) {
      return `Invalid CIDR (or too broad /0): ${ip.cidr}`;
    }
  }
  return null;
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
