import { DOCS_SLUGS } from "./content";

export interface DocsNavItem {
  /** URL slug under /docs; an empty string is the overview page. */
  slug: string;
  title: string;
  /** Sidebar group; empty for the top-level overview link. */
  section: string;
}

export interface DocsNavSection {
  title: string;
  items: DocsNavItem[];
}

/** Page order, titles, and sidebar groups for the in-app documentation. */
export const DOCS_NAV: DocsNavItem[] = [
  { slug: "", title: "Overview", section: "" },
  { slug: "getting-started/quickstart", title: "Quick start", section: "Getting started" },
  {
    slug: "getting-started/bootstrap",
    title: "Bootstrap & first-run setup",
    section: "Getting started",
  },
  {
    slug: "getting-started/connect-agent",
    title: "Connect an agent",
    section: "Getting started",
  },
  { slug: "architecture", title: "Architecture", section: "Architecture" },
  { slug: "architecture/connections", title: "Connections", section: "Architecture" },
  { slug: "architecture/tool-exposure", title: "Tool exposure", section: "Architecture" },
  {
    slug: "architecture/protocol-and-supply-chain",
    title: "Protocol & supply chain",
    section: "Architecture",
  },
  { slug: "operations", title: "Operations", section: "Operations" },
  { slug: "operations/configuration", title: "Configuration", section: "Operations" },
  { slug: "operations/observability", title: "Observability", section: "Operations" },
  { slug: "operations/database", title: "Database", section: "Operations" },
  { slug: "operations/troubleshooting", title: "Troubleshooting", section: "Operations" },
  { slug: "security", title: "Security", section: "Security" },
  { slug: "security/approvals", title: "HITL approvals", section: "Security" },
  {
    slug: "security/users-groups-sharing",
    title: "Users, groups & sharing",
    section: "Security",
  },
  { slug: "agent-auth", title: "Agent authentication", section: "Security" },
  { slug: "mcp-catalog", title: "MCP catalog", section: "MCP catalog" },
  { slug: "mcp-catalog/transports", title: "Transports", section: "MCP catalog" },
  { slug: "mcp-catalog/lifecycle", title: "MCP lifecycle", section: "MCP catalog" },
  { slug: "api", title: "API reference", section: "API reference" },
  { slug: "development", title: "Development", section: "Development" },
  { slug: "development/api-reference", title: "Admin API reference", section: "Development" },
  { slug: "development/testing", title: "Testing", section: "Development" },
  { slug: "development/writing-docs", title: "Writing docs", section: "Development" },
];

/** Sections in sidebar order, with their pages in page order. */
export const DOCS_SECTIONS: DocsNavSection[] = (() => {
  const sections: DocsNavSection[] = [];
  const byTitle = new Map<string, DocsNavSection>();
  for (const item of DOCS_NAV) {
    if (!item.section) continue;
    let section = byTitle.get(item.section);
    if (!section) {
      section = { title: item.section, items: [] };
      byTitle.set(item.section, section);
      sections.push(section);
    }
    section.items.push(item);
  }
  return sections;
})();

/** The overview link rendered above the sections. */
export const DOCS_HOME = DOCS_NAV.find((item) => !item.section);

export const DOCS_TITLES = new Map(DOCS_NAV.map((item) => [item.slug, item.title]));

if (import.meta.env.DEV) {
  const listed = new Set(DOCS_NAV.map((item) => item.slug));
  const files = new Set(DOCS_SLUGS);
  const unlisted = DOCS_SLUGS.filter((slug) => !listed.has(slug));
  const stale = DOCS_NAV.map((item) => item.slug).filter((slug) => !files.has(slug));
  if (unlisted.length > 0) {
    console.warn(`Docs pages missing from nav.ts: ${unlisted.join(", ")}`);
  }
  if (stale.length > 0) {
    console.warn(`Docs nav entries without a page: ${stale.join(", ")}`);
  }
}
