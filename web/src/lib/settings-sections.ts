/** Shared helpers for the config sections shown in the Settings sidebar. */

/** Old section slugs keep working as URLs after the Settings reorg. */
export const SECTION_ALIASES: Record<string, string> = {
  auth: "authentication",
  oidc: "sso-oidc",
  secrets: "security-approvals",
  cache: "tools-discovery",
  tool_exposure: "tools-discovery",
  "tool-exposure": "tools-discovery",
  mcp: "mcp-servers",
  runtime: "security-approvals",
  security: "security-approvals",
  audit: "monitoring-audit",
  observability: "monitoring-audit",
  "trusted-ca-certificates": "trusted-cas",
};

/**
 * Prefer the backend registry's labels; the derivation is only an offline
 * fallback for not-yet-loaded config and legacy URL aliases.
 */
export function formatSectionLabel(
  section: string,
  labels: Record<string, string> | undefined,
): string {
  const known = labels?.[section];
  if (known) return known;
  return section
    .split(/[_-]/)
    .map((word) => (word ? word[0].toUpperCase() + word.slice(1) : word))
    .join(" ");
}

export function canonicalSection(section: string): string {
  return SECTION_ALIASES[section] ?? section;
}

export function settingsSectionPath(section: string): string {
  return `/settings/${section}`;
}

/** Sidebar label for a config section, marked while it holds unsaved edits. */
export function settingsSectionLabel(
  section: string,
  labels: Record<string, string> | undefined,
  dirty = false,
): string {
  const label = formatSectionLabel(section, labels);
  return dirty ? `${label} (unsaved)` : label;
}
