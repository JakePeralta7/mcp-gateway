import { describe, expect, it } from "vitest";
import type { PolicyOut } from "../../api/types";
import { isValidCidr, type PolicyDraft, toDraft, toPolicyInput } from "./policy-draft";

function policy(partial: Partial<PolicyOut>): PolicyOut {
  return {
    id: 1,
    name: "P",
    description: null,
    created_at: "2026-01-01T00:00:00Z",
    workspace_id: 7,
    permissions: [],
    allowed_ips: [],
    hitl_webhook_url: null,
    agents: [],
    ...partial,
  };
}

function draft(partial: Partial<PolicyDraft>): PolicyDraft {
  return {
    name: "P",
    description: "",
    perms: [],
    allowedIps: [],
    useIpRestriction: false,
    hitlWebhookUrl: "",
    agentIds: [],
    ...partial,
  };
}

// Test-only fixture: the form validates through its RHF+zod schema, so this
// helper is kept here instead of shipping an unused validator from the module.
function validateDraft(draft: PolicyDraft, mcpNames?: Map<number, string>): string | null {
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

describe("toDraft", () => {
  it("returns empty defaults for a new policy", () => {
    expect(toDraft()).toEqual({
      name: "",
      description: "",
      perms: [],
      allowedIps: [],
      useIpRestriction: false,
      hitlWebhookUrl: "",
      agentIds: [],
    });
  });

  it("groups permissions per MCP, deduplicates tools, and detects the wildcard row", () => {
    const result = toDraft(
      policy({
        name: "Mixed",
        description: "d",
        permissions: [
          { id: 1, mcp_id: 5, mcp_name: "m", tool_name: null, requires_hitl: false },
          { id: 2, mcp_id: 5, mcp_name: "m", tool_name: "read", requires_hitl: true },
          { id: 3, mcp_id: 5, mcp_name: "m", tool_name: "read", requires_hitl: true },
          { id: 4, mcp_id: 9, mcp_name: "n", tool_name: "write", requires_hitl: false },
        ],
        allowed_ips: [{ label: "office", cidr: "10.0.0.0/8", enabled: true }],
        hitl_webhook_url: "https://example.com/hook",
        agents: [{ id: 3, name: "a", enabled: true }],
      }),
    );
    expect(result.perms).toEqual([
      {
        mcpId: 5,
        toolNames: ["read"],
        toolClassGrants: [],
        allTools: true,
        requiresHitl: false,
        hitlOverrides: { read: true },
      },
      {
        mcpId: 9,
        toolNames: ["write"],
        toolClassGrants: [],
        allTools: false,
        requiresHitl: false,
        hitlOverrides: {},
      },
    ]);
    expect(result.useIpRestriction).toBe(true);
    expect(result.agentIds).toEqual([3]);
    expect(result.hitlWebhookUrl).toBe("https://example.com/hook");
  });

  it("normalizes the legacy '*' wildcard spelling and keeps HITL unioned", () => {
    const result = toDraft(
      policy({
        permissions: [
          { id: 1, mcp_id: 5, mcp_name: "m", tool_name: "*", requires_hitl: false },
          { id: 2, mcp_id: 5, mcp_name: "m", tool_name: null, requires_hitl: true },
          { id: 3, mcp_id: 5, mcp_name: "m", tool_name: "read", requires_hitl: false },
        ],
      }),
    );
    expect(result.perms[0]).toMatchObject({
      allTools: true,
      toolNames: ["read"],
      requiresHitl: true,
    });
    // The wildcard union wins, so the false named row cannot weaken approval.
    expect(toPolicyInput(result, 7).permissions).toEqual([
      { mcp_id: 5, tool_name: null, requires_hitl: true },
    ]);
  });

  it("keeps named-only HITL exceptions as overrides and drops false exemptions under a HITL wildcard", () => {
    const namedOnly = toDraft(
      policy({
        permissions: [
          { id: 1, mcp_id: 5, mcp_name: "m", tool_name: "a", requires_hitl: true },
          { id: 2, mcp_id: 5, mcp_name: "m", tool_name: "b", requires_hitl: false },
        ],
      }),
    );
    // Default follows the every() rule, so `a` matches and only `b` is an override.
    expect(namedOnly.perms[0]).toEqual({
      mcpId: 5,
      toolNames: ["a", "b"],
      toolClassGrants: [],
      allTools: false,
      requiresHitl: false,
      hitlOverrides: { a: true },
    });

    const wildcardHitl = toDraft(
      policy({
        permissions: [
          { id: 1, mcp_id: 5, mcp_name: "m", tool_name: null, requires_hitl: true },
          { id: 2, mcp_id: 5, mcp_name: "m", tool_name: "a", requires_hitl: false },
          { id: 3, mcp_id: 5, mcp_name: "m", tool_name: "b", requires_hitl: true },
        ],
      }),
    );
    // A false per-tool row cannot exempt a tool from the HITL wildcard union.
    expect(wildcardHitl.perms[0]?.hitlOverrides).toEqual({});
    expect(wildcardHitl.perms[0]?.requiresHitl).toBe(true);
  });

  it("treats NULL+tool_class as a class grant, never the wildcard", () => {
    const result = toDraft(
      policy({
        permissions: [
          {
            id: 1,
            mcp_id: 5,
            mcp_name: "m",
            tool_name: null,
            tool_class: "destructive",
            requires_hitl: true,
          },
          {
            id: 2,
            mcp_id: 5,
            mcp_name: "m",
            tool_name: null,
            tool_class: "read",
            requires_hitl: false,
          },
          { id: 3, mcp_id: 5, mcp_name: "m", tool_name: "get_file", requires_hitl: false },
        ],
      }),
    );
    expect(result.perms).toHaveLength(1);
    expect(result.perms[0]?.allTools).toBe(false);
    expect(result.perms[0]?.toolClassGrants).toEqual([
      { toolClass: "destructive", requiresHitl: true },
      { toolClass: "read", requiresHitl: false },
    ]);
    expect(result.perms[0]?.toolNames).toEqual(["get_file"]);
  });

  it("round-trips class grants through toPolicyInput without widening to all tools", () => {
    const roundTripped = toPolicyInput(
      toDraft(
        policy({
          permissions: [
            {
              id: 1,
              mcp_id: 5,
              mcp_name: "m",
              tool_name: null,
              tool_class: "destructive",
              requires_hitl: true,
            },
            {
              id: 2,
              mcp_id: 6,
              mcp_name: "n",
              tool_name: null,
              tool_class: "read",
              requires_hitl: false,
            },
          ],
        }),
      ),
      7,
    );
    expect(roundTripped.permissions).toEqual([
      { mcp_id: 5, tool_name: null, tool_class: "destructive", requires_hitl: true },
      { mcp_id: 6, tool_name: null, tool_class: "read", requires_hitl: false },
    ]);
    // A routine edit (e.g. rename) must not change the grants.
    expect(
      validateDraft(
        toDraft(
          policy({
            name: "Renamed",
            permissions: [
              {
                id: 1,
                mcp_id: 5,
                mcp_name: "m",
                tool_name: null,
                tool_class: "destructive",
                requires_hitl: true,
              },
            ],
          }),
        ),
      ),
    ).toBeNull();
  });

  it("merges duplicate class rows for one class without weakening HITL", () => {
    const result = toDraft(
      policy({
        permissions: [
          {
            id: 1,
            mcp_id: 5,
            mcp_name: "m",
            tool_name: null,
            tool_class: "read",
            requires_hitl: false,
          },
          {
            id: 2,
            mcp_id: 5,
            mcp_name: "m",
            tool_name: null,
            tool_class: "read",
            requires_hitl: true,
          },
        ],
      }),
    );
    expect(result.perms[0]?.toolClassGrants).toEqual([{ toolClass: "read", requiresHitl: true }]);
  });

  it("round-trips a wildcard, a class grant and a per-tool override together", () => {
    const input = toPolicyInput(
      toDraft(
        policy({
          permissions: [
            { id: 1, mcp_id: 5, mcp_name: "m", tool_name: null, requires_hitl: false },
            {
              id: 2,
              mcp_id: 5,
              mcp_name: "m",
              tool_name: null,
              tool_class: "read",
              requires_hitl: true,
            },
            { id: 3, mcp_id: 5, mcp_name: "m", tool_name: "a", requires_hitl: true },
            { id: 4, mcp_id: 5, mcp_name: "m", tool_name: "b", requires_hitl: false },
          ],
        }),
      ),
      7,
    );
    expect(input.permissions).toEqual([
      { mcp_id: 5, tool_name: null, tool_class: "read", requires_hitl: true },
      { mcp_id: 5, tool_name: null, requires_hitl: false },
      { mcp_id: 5, tool_name: "a", requires_hitl: true },
    ]);
  });
});

describe("validateDraft", () => {
  it("requires a name", () => {
    expect(validateDraft(draft({ name: "  " }))).toBe("Name is required.");
  });

  it("requires tools (or all-tools) per selected MCP, named via the map when provided", () => {
    const names = new Map([[5, "filesystem"]]);
    expect(
      validateDraft(
        draft({
          perms: [
            { mcpId: 5, toolNames: [], allTools: false, requiresHitl: false, hitlOverrides: {} },
          ],
        }),
        names,
      ),
    ).toBe('filesystem: select at least one tool or choose "All tools".');
    expect(
      validateDraft(
        draft({
          perms: [
            { mcpId: 42, toolNames: [], allTools: false, requiresHitl: false, hitlOverrides: {} },
          ],
        }),
      ),
    ).toBe('MCP #42: select at least one tool or choose "All tools".');
    // The placeholder MCP (id 0) is ignored.
    expect(
      validateDraft(
        draft({
          perms: [
            { mcpId: 0, toolNames: [], allTools: false, requiresHitl: false, hitlOverrides: {} },
          ],
        }),
      ),
    ).toBeNull();
  });

  it("validates IP ranges only when the restriction is on", () => {
    const badIp = { label: "", cidr: "bogus", enabled: true };
    expect(validateDraft(draft({ useIpRestriction: false, allowedIps: [badIp] }))).toBeNull();
    expect(validateDraft(draft({ useIpRestriction: true, allowedIps: [badIp] }))).toBe(
      "IP range label is required.",
    );
    expect(
      validateDraft(
        draft({ useIpRestriction: true, allowedIps: [{ label: "x", cidr: "", enabled: true }] }),
      ),
    ).toBe("CIDR is required for IP range.");
    expect(
      validateDraft(
        draft({
          useIpRestriction: true,
          allowedIps: [{ label: "x", cidr: "10.0.0.0/0", enabled: true }],
        }),
      ),
    ).toBe("Invalid CIDR (or too broad /0): 10.0.0.0/0");
    expect(
      validateDraft(
        draft({
          useIpRestriction: true,
          allowedIps: [{ label: "x", cidr: "999.0.0.0/8", enabled: true }],
        }),
      ),
    ).toBe("Invalid CIDR (or too broad /0): 999.0.0.0/8");
    expect(
      validateDraft(
        draft({
          useIpRestriction: true,
          allowedIps: [{ label: "x", cidr: "2001:db8::/129", enabled: true }],
        }),
      ),
    ).toBe("Invalid CIDR (or too broad /0): 2001:db8::/129");
    expect(
      validateDraft(
        draft({
          useIpRestriction: true,
          allowedIps: [
            { label: "v4", cidr: "192.168.0.0/24", enabled: true },
            { label: "v6", cidr: "2001:db8::/32", enabled: true },
          ],
        }),
      ),
    ).toBeNull();
  });
});

describe("toPolicyInput", () => {
  it("trims the name, nulls an empty webhook, drops placeholder MCPs, and gates IPs on the toggle", () => {
    const input = toPolicyInput(
      draft({
        name: "  Padded  ",
        hitlWebhookUrl: "   ",
        useIpRestriction: false,
        allowedIps: [{ label: "x", cidr: "10.0.0.0/8", enabled: true }],
        perms: [
          { mcpId: 0, toolNames: ["t"], allTools: false, requiresHitl: false, hitlOverrides: {} },
        ],
      }),
      7,
    );
    expect(input).toEqual({
      name: "Padded",
      description: "",
      permissions: [],
      workspace_id: 7,
      allowed_ips: [],
      hitl_webhook_url: null,
      agent_ids: [],
    });
  });

  it("emits per-tool HITL from overrides, falling back to the grant default", () => {
    const input = toPolicyInput(
      draft({
        perms: [
          {
            mcpId: 5,
            toolNames: ["a", "b"],
            allTools: false,
            requiresHitl: false,
            hitlOverrides: { a: true },
          },
        ],
      }),
      7,
    );
    expect(input.permissions).toEqual([
      { mcp_id: 5, tool_name: "a", requires_hitl: true },
      { mcp_id: 5, tool_name: "b", requires_hitl: false },
    ]);
  });

  it("emits the wildcard row plus overrides, but drops named rows under a HITL wildcard", () => {
    const open = toPolicyInput(
      draft({
        perms: [
          {
            mcpId: 5,
            toolNames: ["a", "b"],
            allTools: true,
            requiresHitl: false,
            hitlOverrides: { a: true },
          },
        ],
      }),
      7,
    );
    expect(open.permissions).toEqual([
      { mcp_id: 5, tool_name: null, requires_hitl: false },
      { mcp_id: 5, tool_name: "a", requires_hitl: true },
    ]);

    const hitl = toPolicyInput(
      draft({
        perms: [
          {
            mcpId: 5,
            toolNames: ["a"],
            allTools: true,
            requiresHitl: true,
            hitlOverrides: { a: false },
          },
        ],
      }),
      7,
    );
    expect(hitl.permissions).toEqual([{ mcp_id: 5, tool_name: null, requires_hitl: true }]);
  });

  it("keeps only labelled, CIDR-bearing IP rows when the restriction is on", () => {
    const input = toPolicyInput(
      draft({
        useIpRestriction: true,
        allowedIps: [
          { label: "keep", cidr: "10.0.0.0/8", enabled: true },
          { label: " ", cidr: "10.0.0.0/8", enabled: true },
          { label: "drop", cidr: " ", enabled: false },
        ],
      }),
      7,
    );
    expect(input.allowed_ips).toEqual([{ label: "keep", cidr: "10.0.0.0/8", enabled: true }]);
  });
});
