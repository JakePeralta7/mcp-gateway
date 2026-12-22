import type { ReactNode } from "react";
import type { ConfigEntryOut } from "../../api/types";

/**
 * One titled card inside a Settings section. Entries keep the registry order;
 * group order is the registry's ui_group_order, never alphabetical.
 */
export interface SettingsGroupData {
  id: string;
  label: string;
  order: number;
  advanced: boolean;
  /** Non-secret entries rendered as typed fields. */
  entries: ConfigEntryOut[];
  /** Write-only secrets rendered as metadata rows. */
  secrets: ConfigEntryOut[];
}

export interface SettingsGroupCondition {
  key: string;
  equals: string;
}

export interface SettingsGroupCounts {
  /** Entries whose current value differs from the registry default. */
  customised: number;
  unsaved: number;
  restartPending: number;
  errors: number;
  configuredSecrets: number;
  totalSecrets: number;
  unconfiguredSecrets: number;
}

/** Split a section's entries into registry-declared groups, in order. */
export function groupSectionEntries(entries: ConfigEntryOut[]): SettingsGroupData[] {
  const groups = new Map<string, SettingsGroupData>();
  for (const entry of entries) {
    const id = entry.ui_group ?? "section";
    let group = groups.get(id);
    if (!group) {
      group = {
        id,
        label: entry.ui_group_label ?? "",
        order: entry.ui_group_order ?? 0,
        advanced: entry.advanced ?? false,
        entries: [],
        secrets: [],
      };
      groups.set(id, group);
    }
    if (entry.secret) group.secrets.push(entry);
    else group.entries.push(entry);
  }
  return [...groups.values()].sort((a, b) => a.order - b.order);
}

/**
 * The condition a group is gated on, only when every entry in it is conditional
 * and they all agree. A group that mixes conditional and unconditional entries
 * stays unconditional: collapsing the whole card behind one field's note would
 * overstate the gate for its always-relevant fields.
 */
export function groupCondition(group: SettingsGroupData): SettingsGroupCondition | null {
  const all = [...group.entries, ...group.secrets];
  if (all.length === 0) return null;
  const conditions: SettingsGroupCondition[] = [];
  for (const entry of all) {
    if (!entry.visible_when) return null;
    conditions.push(entry.visible_when);
  }
  const [first] = conditions;
  return conditions.every((item) => item.key === first.key && item.equals === first.equals)
    ? { key: first.key, equals: first.equals }
    : null;
}

export function isConditionActive(
  condition: SettingsGroupCondition,
  values: Record<string, unknown>,
): boolean {
  return String(values[condition.key] ?? "") === condition.equals;
}

export interface GroupExpansion {
  group: SettingsGroupData;
  condition: SettingsGroupCondition | null;
  conditionActive: boolean;
  hashTarget: string | null;
  /** Explicit user choice for this group; undefined means "use the default". */
  manual: boolean | undefined;
  counts: Pick<
    SettingsGroupCounts,
    "unsaved" | "errors" | "restartPending" | "unconfiguredSecrets"
  >;
}

/**
 * Expansion policy: an explicit user choice wins once made; otherwise problems
 * and deep links auto-open a group, inactive conditional groups stay closed
 * with a note, advanced groups start collapsed, and a fully configured secrets
 * group starts collapsed.
 *
 * Manual state starts undefined, so the first render still auto-opens on
 * errors, unsaved edits, pending restarts, unconfigured secrets or a hash
 * target. Collapsing such a group afterwards is allowed and remembered; the
 * error summary and field links keep the problems discoverable.
 */
export function shouldExpandGroup({
  group,
  condition,
  conditionActive,
  hashTarget,
  manual,
  counts,
}: GroupExpansion): boolean {
  if (manual !== undefined) return manual;
  if (hashTarget === group.id) return true;
  if (counts.unsaved > 0 || counts.errors > 0 || counts.restartPending > 0) return true;
  if (counts.unconfiguredSecrets > 0) return true;
  if (condition) return conditionActive;
  if (group.entries.length === 0 && group.secrets.length > 0) return false;
  return !group.advanced;
}

export function SettingsGroupSummary({ counts }: { counts: SettingsGroupCounts }) {
  const parts: ReactNode[] = [];
  if (counts.totalSecrets > 0) {
    parts.push(
      `${counts.configuredSecrets} of ${counts.totalSecrets} secret${counts.totalSecrets === 1 ? "" : "s"} configured`,
    );
  }
  if (counts.customised > 0) parts.push(`${counts.customised} customised`);
  if (counts.unsaved > 0) parts.push(`${counts.unsaved} unsaved`);
  if (counts.restartPending > 0) parts.push(`${counts.restartPending} restart pending`);
  if (counts.errors > 0) parts.push(`${counts.errors} error${counts.errors === 1 ? "" : "s"}`);
  if (parts.length === 0) return null;
  return (
    <p className="flex flex-wrap items-center gap-x-2 text-xs text-fg-muted">
      {parts.map((part, index) => (
        <span
          key={String(part)}
          className={index === parts.length - 1 ? undefined : "after:mx-2 after:content-['·']"}
        >
          {part}
        </span>
      ))}
    </p>
  );
}
