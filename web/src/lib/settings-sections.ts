/** Shared helpers for the config sections shown in the Settings sidebar. */

export const SECTION_LABELS: Record<string, string> = {
  general: "General",
  authentication: "Authentication",
  "sso-oidc": "SSO / OIDC",
  "tools-discovery": "Tools & discovery",
  "mcp-servers": "MCP servers",
  "containers-resources": "Containers & resources",
  "security-approvals": "Security & approvals",
  "monitoring-audit": "Monitoring & audit",
  "trusted-cas": "Trusted CAs",
};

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

export function formatSectionLabel(section: string): string {
  const known = SECTION_LABELS[section];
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
