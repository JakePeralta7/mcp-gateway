import { describe, expect, it } from "vitest";
import type { ConfigEntryOut } from "../../api/types";
import {
  type GroupExpansion,
  groupCondition,
  groupSectionEntries,
  shouldExpandGroup,
} from "./settings-group";

function entry(overrides: Partial<ConfigEntryOut>): ConfigEntryOut {
  return {
    key: "key",
    value: "",
    effective_value: "",
    type: "string",
    section: "sso-oidc",
    section_label: "SSO / OIDC",
    description: "",
    label: "Setting",
    order: 1,
    wizard_group: null,
    visible_when: null,
    ui_group: null,
    ui_group_label: null,
    ui_group_order: 0,
    advanced: false,
    default: null,
    secret: false,
    restart_required: false,
    ui_hidden: false,
    optional: false,
    pending_restart: false,
    minimum: null,
    maximum: null,
    exclusive_minimum: false,
    choices: null,
    revision: 1,
    updated_at: null,
    updated_by: null,
    configured: false,
    hint: null,
    ...overrides,
  };
}

const provider = entry({
  key: "oidc_issuer_url",
  label: "OIDC issuer URL",
  ui_group: "provider",
  ui_group_label: "Provider connection",
  ui_group_order: 0,
  visible_when: { key: "agent_auth_mode", equals: "oauth2" },
});
const tuning = entry({
  key: "oidc_jwks_cache_ttl",
  label: "OIDC JWKS cache TTL",
  type: "int",
  ui_group: "tuning",
  ui_group_label: "Tuning",
  ui_group_order: 1,
  advanced: true,
});
const clientSecret = entry({
  key: "oidc_client_secret",
  label: "OIDC client secret",
  secret: true,
  ui_group: "secrets",
  ui_group_label: "Secrets",
  ui_group_order: 2,
});

describe("groupSectionEntries", () => {
  it("orders groups by ui_group_order and keeps entry order inside a group", () => {
    const groups = groupSectionEntries([tuning, clientSecret, provider]);
    expect(groups.map((group) => group.id)).toEqual(["provider", "tuning", "secrets"]);
    expect(groups[0]?.entries.map((item) => item.key)).toEqual(["oidc_issuer_url"]);
    expect(groups[1]?.advanced).toBe(true);
  });

  it("separates write-only secrets from editable entries", () => {
    const [group] = groupSectionEntries([clientSecret]);
    expect(group?.entries).toEqual([]);
    expect(group?.secrets.map((item) => item.key)).toEqual(["oidc_client_secret"]);
  });

  it("falls back to one implicit group for payloads without metadata", () => {
    const groups = groupSectionEntries([entry({ key: "a" }), entry({ key: "b" })]);
    expect(groups).toHaveLength(1);
    expect(groups[0]?.id).toBe("section");
    expect(groups[0]?.label).toBe("");
    expect(groups[0]?.entries).toHaveLength(2);
  });
});

describe("groupCondition", () => {
  it("returns the shared visible_when condition", () => {
    expect(groupCondition(firstGroup([provider]))).toEqual({
      key: "agent_auth_mode",
      equals: "oauth2",
    });
  });

  it("stays unconditional when entries disagree or nothing is conditional", () => {
    const other = entry({
      key: "other",
      ui_group: "provider",
      visible_when: { key: "log_level", equals: "debug" },
    });
    expect(groupCondition(firstGroup([provider, other]))).toBeNull();
    expect(groupCondition(firstGroup([tuning]))).toBeNull();
  });

  it("stays unconditional when only some entries are conditional", () => {
    const plain = entry({ key: "plain", ui_group: "provider" });
    expect(groupCondition(firstGroup([provider, plain]))).toBeNull();
  });
});

function firstGroup(entries: ConfigEntryOut[]) {
  const [group] = groupSectionEntries(entries);
  if (!group) throw new Error("expected a group");
  return group;
}

function expansion(overrides: Partial<GroupExpansion> = {}): GroupExpansion {
  const group = firstGroup([tuning]);
  return {
    group,
    condition: null,
    conditionActive: true,
    hashTarget: null,
    manual: undefined,
    counts: {
      unsaved: 0,
      errors: 0,
      restartPending: 0,
      unconfiguredSecrets: 0,
    },
    ...overrides,
  };
}

describe("shouldExpandGroup", () => {
  it("keeps advanced groups collapsed until something needs attention", () => {
    expect(shouldExpandGroup(expansion())).toBe(false);
    expect(shouldExpandGroup(expansion({ counts: { ...expansion().counts, unsaved: 1 } }))).toBe(
      true,
    );
    expect(shouldExpandGroup(expansion({ counts: { ...expansion().counts, errors: 1 } }))).toBe(
      true,
    );
    expect(
      shouldExpandGroup(expansion({ counts: { ...expansion().counts, restartPending: 1 } })),
    ).toBe(true);
    expect(shouldExpandGroup(expansion({ hashTarget: "tuning" }))).toBe(true);
  });

  it("respects a manual choice when nothing forces the group open", () => {
    expect(shouldExpandGroup(expansion({ manual: true }))).toBe(true);
    expect(shouldExpandGroup(expansion({ manual: false }))).toBe(false);
  });

  it("lets a manual choice override every forced-open reason", () => {
    const forced = [
      expansion({ hashTarget: "tuning" }),
      expansion({ counts: { ...expansion().counts, unsaved: 1 } }),
      expansion({ counts: { ...expansion().counts, errors: 1 } }),
      expansion({ counts: { ...expansion().counts, restartPending: 1 } }),
      expansion({ counts: { ...expansion().counts, unconfiguredSecrets: 1 } }),
      expansion({
        group: firstGroup([provider]),
        condition: { key: "agent_auth_mode", equals: "oauth2" },
        conditionActive: true,
      }),
    ];
    for (const item of forced) {
      expect(shouldExpandGroup(item)).toBe(true);
      expect(shouldExpandGroup({ ...item, manual: false })).toBe(false);
    }
  });

  it("opens basic groups by default and collapses configured secrets", () => {
    const basic = firstGroup([provider]);
    expect(shouldExpandGroup(expansion({ group: basic }))).toBe(true);

    const secrets = firstGroup([clientSecret]);
    expect(shouldExpandGroup(expansion({ group: secrets }))).toBe(false);
    expect(
      shouldExpandGroup(
        expansion({
          group: secrets,
          counts: { ...expansion().counts, unconfiguredSecrets: 1 },
        }),
      ),
    ).toBe(true);
  });

  it("collapses an inactive conditional group with a manual escape hatch", () => {
    const conditional = firstGroup([provider]);
    const condition = { key: "agent_auth_mode", equals: "oauth2" };
    expect(
      shouldExpandGroup(expansion({ group: conditional, condition, conditionActive: false })),
    ).toBe(false);
    expect(
      shouldExpandGroup(
        expansion({ group: conditional, condition, conditionActive: false, manual: true }),
      ),
    ).toBe(true);
    expect(
      shouldExpandGroup(expansion({ group: conditional, condition, conditionActive: true })),
    ).toBe(true);
  });
});
