import type { PolicyIn, PolicyOut, PolicyPermissionIn } from "../../api/types";

export interface PermissionDraft {
  mcpId: number;
  toolNames: string[];
  requiresHitl: boolean;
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

/** Maps the API shape to the editable form draft (wildcards become all-tools). */
export function toDraft(policy?: PolicyOut): PolicyDraft {
  const permissions = policy?.permissions ?? [];
  const perms: PermissionDraft[] = [];
  const seen = new Set<number>();
  for (const p of permissions) {
    if (seen.has(p.mcp_id)) continue;
    seen.add(p.mcp_id);
    const group = permissions.filter((x) => x.mcp_id === p.mcp_id);
    perms.push({
      mcpId: p.mcp_id,
      toolNames: group.some((x) => !x.tool_name)
        ? []
        : Array.from(new Set(group.map((x) => x.tool_name).filter((t): t is string => !!t))),
      requiresHitl: group.some((x) => x.requires_hitl),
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

const IPV4_CIDR = /^(\d{1,3}\.){3}\d{1,3}\/(\d{1,2})$/;
const IPV6_CIDR = /^([0-9a-fA-F:]+:+)+[0-9a-fA-F]{1,4}\/(\d{1,3})$/;

export function validateDraft(draft: PolicyDraft): string | null {
  if (!draft.name.trim()) return "Name is required.";
  if (!draft.useIpRestriction) return null;
  for (const ip of draft.allowedIps) {
    if (!ip.label.trim()) return "IP range label is required.";
    if (!ip.cidr.trim()) return "CIDR is required for IP range.";
    if (!IPV4_CIDR.test(ip.cidr) && !IPV6_CIDR.test(ip.cidr)) {
      return `Invalid CIDR format: ${ip.cidr}`;
    }
  }
  return null;
}

export function toPolicyInput(draft: PolicyDraft, workspaceId: number): PolicyIn {
  const permissions: PolicyPermissionIn[] = draft.perms
    .filter((p) => p.mcpId !== 0)
    .flatMap((p): PolicyPermissionIn[] =>
      p.toolNames.length === 0
        ? [{ mcp_id: p.mcpId, tool_name: null, requires_hitl: p.requiresHitl }]
        : p.toolNames.map((tool) => ({
            mcp_id: p.mcpId,
            tool_name: tool,
            requires_hitl: p.requiresHitl,
          })),
    );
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
