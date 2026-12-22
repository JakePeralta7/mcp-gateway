import { formatSectionLabel } from "./settings-sections";

const FIXED_TITLES: Record<string, string> = {
  "/": "Dashboard",
  "/mcps": "MCPs",
  "/mcps/configured": "MCPs · Configured",
  "/mcps/catalog": "MCPs · Catalog",
  "/mcps/revisions": "MCPs · Revisions",
  "/agents": "Agents",
  "/skills": "Skills",
  "/skills/sources": "Skills · Git sources",
  "/workspaces": "Access · Workspaces",
  "/users": "Access · Users",
  "/groups": "Access · Groups",
  "/policies": "Access · Policies",
  "/api-access": "API access",
  "/audit": "Operations · Audit",
  "/cache": "Operations · Cache",
  "/settings": "Settings",
  "/settings/trusted-cas": "Settings · Trusted CAs",
};

/** Human-readable browser tab title for an authenticated route. */
export function pageTitleFor(
  pathname: string,
  sectionLabels?: Record<string, string>,
): string | undefined {
  const fixed = FIXED_TITLES[pathname];
  if (fixed) return fixed;

  if (pathname.startsWith("/settings/")) {
    const section = pathname.slice("/settings/".length).replace(/\/$/, "");
    if (section) return `Settings · ${formatSectionLabel(section, sectionLabels)}`;
  }

  return undefined;
}
